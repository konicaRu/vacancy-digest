"""Утренний дайджест вакансий.

    python main.py              обычный запуск (раз в день, отправка письма)
    python main.py --dry-run    собрать и отобрать, письмо не слать, состояние не менять
    python main.py --force      запустить, даже если сегодня письмо уже ушло
    python main.py --no-llm     без локальной модели, отбор по ключевым словам
    python main.py --stats      сколько вакансий дал каждый источник за 30 дней
"""
from __future__ import annotations

import argparse
import subprocess
import logging
import sys
import time
from typing import Optional
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests

from vd import digest, mailer, workcal
from vd.classify import classify_all, dedup_key
from vd.config import ConfigError, load_config
from vd.expand import expand_bundles
from vd.marks import fetch_marks, mark_link
from vd.llm import LMStudioClient
from vd.sources import alfabank, arenadata, aviasales, avito, careerspace, cdek, cft, domclick, geekjob, getmatch, gorodrabot, habr, hirehi, huntflow, jabka, kontur, leveltravel, netology, nexign, nspk, raiffeisen, rabota, selectel, superjob, talentmove, trudvsem, yandex, linkedin_mail, magnit, make_session, megafon, mts, ostrovok, sber, tbank, telegram, tochka, twogis, vk, x5, youngjunior
from vd.store import Store
from vd.sources import linkedin_posts
from vd.models import SourceResult
from vd.progress import NoProgress, Progress, UserStop, close_status, take_control
from vd.duplicates import analyze as analyze_duplicates, VERSION as DUPLICATE_VERSION

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("digest")


def setup_logging() -> None:
    (ROOT / "logs").mkdir(exist_ok=True)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(ROOT / "logs" / "run.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    handlers: list[logging.Handler] = [fh]
    if sys.stdout:  # pythonw (запуск Планировщиком без консоли) — stdout нет, пишем только в файл
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        handlers.append(sh)
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def make_fetcher(cfg: dict):
    session = make_session()
    default_timeout = cfg.get("run", {}).get("http_timeout_sec", 25)

    def fetch(url: str, *, json=None, headers=None, timeout=None) -> str:
        wait = timeout or default_timeout
        for attempt in range(3):
            delay = attempt + 1
            try:
                r = (session.get(url, timeout=wait, headers=headers) if json is None
                     else session.post(url, json=json, timeout=wait, headers=headers))
            except requests.exceptions.SSLError as e:
                # Ошибку доверия/имени не повторяем и не обходим. Но обрыв рукопожатия (EOF) — это разрыв связи,
                # а не сертификат: X5 через VPN-туннель так обрывался 16–17.12 → повторяем, как ConnectionError.
                if 'UNEXPECTED_EOF' not in str(e) or attempt == 2:
                    raise
                delay = 5 * (attempt + 1)
            except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                if attempt == 2:
                    raise
            else:
                if r.status_code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                    r.raise_for_status()
                    time.sleep(1)  # вежливая пауза между запросами
                    return r.text
                retry_after = r.headers.get('Retry-After')
                if retry_after:
                    try:
                        try:
                            seconds = float(retry_after)
                        except ValueError:
                            until = parsedate_to_datetime(retry_after)
                            seconds = (until - datetime.now(timezone.utc)).total_seconds()
                        delay = max(delay, seconds)
                    except (ValueError, TypeError, OverflowError):
                        pass
                r.close()
                if delay > 30:
                    r.raise_for_status()  # Do not violate a long server-requested cooldown.
            log.warning('Временный сбой HTTP %s; попытка %s/3 через %s с', url, attempt + 2, delay)
            time.sleep(delay)
    return fetch


def _planned_sources(cfg: dict, slot: str, dry_run: bool) -> list[str]:
    """Источники этого выпуска по порядку — для процента готовности в окне (те же условия, что в collect_all)."""
    src = cfg["sources"]
    planned = [f'tg:{ch["name"]}' for ch in src.get("telegram", {}).get("channels", []) if ch.get("enabled", True)]
    planned += [f'site:{site["name"]}' for site in src.get("sites", []) if site.get("enabled", True)
                and not (site.get("morning_only") and slot != "am" and not dry_run)]
    posts_cfg, posts_start = src.get("linkedin_posts", {}), str(src.get("linkedin_posts", {}).get("start_date", ""))
    if posts_cfg.get("enabled") and (dry_run or not posts_start or _now().date().isoformat() >= posts_start):
        planned.append(linkedin_posts.SOURCE)
    if src.get("linkedin_mail", {}).get("enabled"):
        planned.append("linkedin")
    return planned


def collect_all(cfg: dict, store: Store, fetch, slot: str = "am", dry_run: bool = False,
                progress=NoProgress()) -> list:
    """progress — ход выпуска для окна-монитора; кнопки окна останавливают сбор между источниками (UserStop)."""
    results = []
    progress.plan([digest.source_name(source) for source in _planned_sources(cfg, slot, dry_run)])

    def done(res) -> None:
        results.append(res)
        progress.source_done(digest.source_name(res.source), len(res.items), res.error, res.warning)
    tg_cfg = cfg["sources"].get("telegram", {})
    for ch in tg_cfg.get("channels", []):
        if not ch.get("enabled", True):
            continue
        name = ch["name"]
        progress.source(digest.source_name(f"tg:{name}"))
        res = telegram.collect(name, store.get_bookmark(f"tg:{name}"), fetch,
                               tg_cfg.get("lookback_days_first_run", 3), tg_cfg.get("max_pages_per_run", 5))
        log.info("%s: новых постов %s%s", res.source, len(res.items), f", ОШИБКА: {res.error}" if res.error else "")
        done(res)

    career_collectors = {"habr": habr.collect, "avito": avito.collect, "aviasales": aviasales.collect,
                         "vk": vk.collect, "mts": mts.collect, "megafon": megafon.collect,
                         "sber": sber.collect, "twogis": twogis.collect, "magnit": magnit.collect,
                         "tbank": tbank.collect, "alfabank": alfabank.collect,
                         "tochka": tochka.collect, "ostrovok": ostrovok.collect,
                         "getmatch": getmatch.collect, "geekjob": geekjob.collect, "superjob": superjob.collect, "rabota": rabota.collect, "trudvsem": trudvsem.collect,
                         "careerspace": careerspace.collect, "talentmove": talentmove.collect, "gorodrabot": gorodrabot.collect,
                         "cdek": cdek.collect, "domclick": domclick.collect, "huntflow": huntflow.collect,
                         "x5": x5.collect, "kontur": kontur.collect, "yandex": yandex.collect,
                         "selectel": selectel.collect, "arenadata": arenadata.collect,
                         "netology": netology.collect, "cft": cft.collect, "nspk": nspk.collect,
                         "nexign": nexign.collect, "leveltravel": leveltravel.collect,
                         "raiffeisen": raiffeisen.collect, "hirehi": hirehi.collect}
    for site in cfg["sources"].get("sites", []):
        if not site.get("enabled", True):
            continue
        if site.get("morning_only") and slot != "am" and not dry_run:
            continue
        collector = {"jabka": jabka.collect, "youngjunior": youngjunior.collect, **career_collectors}.get(site["name"])
        if collector:
            progress.source(digest.source_name(f"site:{site['name']}"))
            first_run = store.get_bookmark(f"site:{site['name']}") is None
            extra = {"profile": cfg.get("profile", {})} if site["name"] in career_collectors else {}
            res = collector(site["urls"], fetch, store.is_seen, first_run, site.get("lookback_days_first_run", 3),
                            site.get("max_pages", 10), **extra)
        else:
            log.warning("Сайт %s пока не поддерживается", site["name"])
            continue
        log.info("%s: новых вакансий %s%s", res.source, len(res.items), f", ОШИБКА: {res.error}" if res.error else "")
        done(res)

    posts_cfg = cfg['sources'].get('linkedin_posts', {})
    posts_start = posts_cfg.get('start_date', '')
    if posts_cfg.get('enabled') and (dry_run or not posts_start or _now().date().isoformat() >= str(posts_start)):
        progress.source(digest.source_name(linkedin_posts.SOURCE))
        try:
            last = store.delivered_failures(1)  # окно агрегаторов — от последнего отправленного письма (15.12)
            res = linkedin_posts.collect(posts_cfg, ROOT, store.is_seen,
                store.get_bookmark(linkedin_posts.SOURCE), seen_ids=store.seen_ids_for(linkedin_posts.SOURCE),
                last_issue=last[0][0] if last else None)
        except Exception as exc:
            res = SourceResult(linkedin_posts.SOURCE, error=f'{type(exc).__name__}: {exc}')
        log.info('linkedin:posts: новых вакансий %s%s', len(res.items), f', ОШИБКА: {res.error}' if res.error else '')
        done(res)

    li = cfg["sources"].get("linkedin_mail", {})
    if li.get("enabled"):
        progress.source(digest.source_name("linkedin"))
        res = linkedin_mail.collect(li, cfg["mail"], store.get_bookmark("linkedin"))
        log.info("linkedin: элементов %s%s", len(res.items), f", ОШИБКА: {res.error}" if res.error else "")
        done(res)
    return results


def run(args) -> int:
    try:
        cfg = load_config(ROOT)
    except ConfigError as e:
        log.error("Конфиг не прочитан, останавливаюсь: %s", e)
        return 2

    store = Store(ROOT / "data" / "state.sqlite")
    try:
        return _run(args, cfg, store)
    except UserStop as stop:
        now = _now()
        until = _stop_run(store, stop.action, now)
        following = ("вечерним" if now.hour < _evening_hour(cfg) and cfg.get("run", {}).get("evening_letters", False)
                     else "следующим утренним")
        close_status(_monitor_dir(), True, f"Выпуск отложен до {until:%H:%M}" if until else "Выпуск пропущен",
                     f"Следующая попытка в {until:%H:%M}" if until else f"Всё новое придёт {following} выпуском")
        return 0
    except Exception as e:
        # упавший запуск ≠ «вакансий нет»: закрываем запуск; после последней попытки — письмо с причиной
        log.exception("Запуск упал")
        now = _now()
        store.fail_running(f"{type(e).__name__}: {e}", None if args.dry_run else now)
        if not args.dry_run:
            _attempt_failed(cfg, store, now)
        close_status(_monitor_dir(), False, f"Запуск упал: {type(e).__name__}: {e}",
                     "" if args.dry_run else _next_attempt(cfg, store, now))
        return 3
    finally:
        store.close()


ISSUE_RU = {"am": "утро", "pm": "вечер"}


MONITOR_HOURS = 1  # «Отложить на 1 час»


def _monitor_dir() -> Path:
    return ROOT / "out" / "monitor"


def _stop_run(store: Store, action: str, at: datetime, run_id: Optional[int] = None) -> Optional[datetime]:
    """Кнопка окна: postpone → запуск «postponed» до at + 1 час, skip → «skipped». Это не неудачная попытка."""
    if action == "postpone":
        until = at + timedelta(hours=MONITOR_HOURS)
        store.stop_run(run_id, "postponed", until.isoformat(timespec="seconds"))
        log.info("Выпуск отложен кнопкой окна до %s", f"{until:%H:%M}")
        return until
    store.stop_run(run_id, "skipped", "пропущен кнопкой окна")
    log.info("Выпуск пропущен кнопкой окна — всё новое придёт следующим выпуском")
    return None


def _next_attempt(cfg: dict, store: Store, now: datetime) -> str:
    """Строка «Что дальше» в окне после неудачной попытки."""
    failures = len(store.slot_failures(now, _evening_hour(cfg)))
    limit = cfg.get("run", {}).get("max_attempts", 3)
    if failures < limit:
        return f"Следующая попытка около {now + timedelta(minutes=20):%H:%M} (попытка {failures + 1} из {limit})"
    if store.reported_in_slot(now, _evening_hour(cfg)):
        return "Попытки исчерпаны — на почту ушло письмо с причинами"
    return "Попытки исчерпаны; письмо с причинами тоже не ушло — подробности в logs/run.log"


def _failed_note(failed: dict) -> str:
    return f"; не прочитано источников: {len(failed)}" if failed else ""


def _open_monitor() -> None:
    """Окно хода выпуска (vd/monitor.py) — отдельным процессом без консоли; только в Windows."""
    if sys.platform != "win32":
        return
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    try:
        subprocess.Popen([str(pythonw if pythonw.exists() else exe), "-m", "vd.monitor", str(_monitor_dir())],
                         cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        log.warning("Окно хода выпуска не открылось: %s", e)


def _evening_hour(cfg: dict) -> int:
    return cfg.get("run", {}).get("evening_hour", 17)


def _attempts(n: int) -> str:
    return f"{n} попытк{'а' if n % 10 == 1 and n % 100 != 11 else 'и' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'ок'}"


def _cut_off_reason() -> str:
    """Причина для запуска, который остался «running»: процесс убили снаружи, сам он ничего не записал."""
    last = ""
    try:
        with open(ROOT / "logs" / "run.log", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4000))
            lines = [line for line in f.read().decode("utf-8", "replace").splitlines() if line.strip()]
            last = lines[-1] if lines else ""
    except OSError:
        pass
    return ("запуск оборван извне на середине (закрыто окно, сон, выключение или перезагрузка)"
            + (f"; последняя запись журнала: {last}" if last else ""))


def _attempt_failed(cfg: dict, store: Store, now: datetime, out_file: Optional[Path] = None) -> None:
    """Попытка выпуска не удалась. До run.max_attempts — молча ждём следующего запуска Планировщика
    (повтор каждые 20 минут, register_task.ps1); на последней — письмо с причинами всех попыток."""
    failures = store.slot_failures(now, _evening_hour(cfg))
    limit = cfg.get("run", {}).get("max_attempts", 3)
    if len(failures) < limit:
        log.warning("Попытка %s из %s не удалась — следующая по расписанию Планировщика (через 20 минут)",
                    len(failures), limit)
        return
    _report_not_sent(cfg, store, now, out_file)


def _report_not_sent(cfg: dict, store: Store, now: datetime, out_file: Optional[Path] = None) -> None:
    failures = store.slot_failures(now, _evening_hour(cfg))
    issue = ISSUE_RU["pm" if now.hour >= _evening_hour(cfg) else "am"]
    subject = f"{now:%d.%m} {issue}: вакансии НЕ ОТПРАВЛЕНЫ — {_attempts(len(failures))}"
    lines = [f"{i}. {datetime.fromisoformat(at):%d.%m.%Y %H:%M} — {error or 'причина не записана'}"
             for i, (at, _, error) in enumerate(failures, 1)]
    text = (f"Выпуск «{issue}» {now:%d.%m.%Y} не ушёл: {_attempts(len(failures))} подряд не удались.\n\n"
            + "\n".join(lines) + "\n\n"
            + (f"Подборка последней попытки сохранена: {out_file.relative_to(ROOT).as_posix()}\n"
               if out_file and out_file.exists() else "")
            + "История вакансий не изменена — следующий выпуск соберёт всё заново.\n"
            + ("При таймауте сервер мог принять исходное письмо без подтверждения.\n"
               if any("timeout" in (e or "").lower() for _, _, e in failures) else "")
            + "Отправить вручную: run_digest.bat --force\nПодробности: logs/run.log")
    html = f"<html><body><pre>{escape(text)}</pre></body></html>"
    try:
        mailer.send(cfg["mail"], subject, html, text)
    except Exception as e:
        log.error("Извещение о сбое тоже не ушло: %s", e)
        return
    store.mark_reported(now, f"{len(failures)} неудачных попыток")
    log.info("Извещение о сбое отправлено на %s", cfg["mail"]["to"])


def _now() -> datetime:
    return datetime.now()


def _run(args, cfg: dict, store: Store) -> int:
    if args.stats:
        for src, bucket, n in store.source_stats(30):
            print(f"{digest.source_name(src):35} {bucket:15} {n}")
        return 0

    # два выпуска в день: «утро» — до evening_hour, «вечер» — после; каждый не чаще раза
    now = _now()
    evening_hour = cfg.get("run", {}).get("evening_hour", 17)
    slot = "pm" if now.hour >= evening_hour else "am"
    if slot == "pm" and not cfg.get("run", {}).get("evening_letters", False) and not (args.force or args.dry_run):
        # решение 09.12: вечером писем нет (вход в Windows вечером тоже) — всё новое придёт утренним письмом
        log.info("Вечером писем нет — всё новое придёт утренним выпуском (вручную: --force)")
        return 0
    if cfg.get("run", {}).get("once_per_slot", True) and store.sent_in_slot(now, evening_hour) and not (args.force or args.dry_run):
        log.info("%s выпуск уже отправлен — выхожу (для повторной отправки: --force)",
                 {"am": "Утренний", "pm": "Вечерний"}[slot])
        return 0
    if not (args.force or args.dry_run):
        # кнопка окна от процесса, который окно завершило само (долгий источник): это не сбой
        control = take_control(_monitor_dir())
        if control:
            _stop_run(store, control["action"], datetime.fromisoformat(control.get("at") or now.isoformat()),
                      control.get("run_id"))
        if store.skipped_in_slot(now, evening_hour):
            log.info("Выпуск пропущен кнопкой окна — всё новое придёт следующим выпуском")
            return 0
        until = store.postponed_until(now, evening_hour)
        if until and now < until:
            log.info("Выпуск отложен кнопкой окна до %s — выхожу", f"{until:%H:%M}")
            return 0

    # письма — только в рабочие дни производственного календаря РФ (с переносами); вручную — в любой день
    fetch = make_fetcher(cfg)
    calendar_warning = None
    if cfg.get("run", {}).get("workdays_only", True):
        workday, calendar_warning = workcal.is_workday(
            now.date(), ROOT / "data", fetch, cfg.get("run", {}).get("calendar_url", workcal.URL))
        if not workday and not (args.force or args.dry_run):
            log.info("Нерабочий день %s — письма нет; всё новое придёт в первый рабочий день", f"{now:%d.%m}")
            return 0

    if not args.dry_run:
        # самопроверка: запуск, убитый снаружи, остаётся «running» — это неудачная попытка выпуска
        if store.abort_running(_cut_off_reason()):
            log.warning("Прошлый запуск оборван извне — считаю его неудачной попыткой")
        failures = store.slot_failures(now, evening_hour)
        if len(failures) >= cfg.get("run", {}).get("max_attempts", 3) and not args.force:
            if store.reported_in_slot(now, evening_hour):
                log.info("Попытки этого выпуска исчерпаны, письмо о сбое уже отправлено — выхожу")
            else:
                _report_not_sent(cfg, store, now)
            return 1

    run_id = store.start_run(now, dry_run=args.dry_run)
    attempts = cfg.get("run", {}).get("max_attempts", 3)
    progress = Progress(_monitor_dir(), run_id, ISSUE_RU[slot] + (" · пробный прогон" if args.dry_run else ""),
                        min(len(store.slot_failures(now, evening_hour)) + 1, attempts), attempts)
    if not getattr(args, "no_window", False):
        _open_monitor()
    started = time.time()
    results = collect_all(cfg, store, fetch, slot=slot, dry_run=args.dry_run, progress=progress)
    progress.stage("select")
    failed = {r.source: r.error for r in results if r.error}
    if calendar_warning:
        failed["calendar"] = calendar_warning
    warnings = {r.source: r.warning for r in results if r.warning}

    items = [it for r in results for it in r.items if not store.is_seen(it.source, it.external_id)]
    read_stats = Counter({r.source: 0 for r in results if not r.error})
    read_stats.update(it.source for it in items)

    # подборки → отдельные вакансии (новые посты из подборок забираем целиком)
    tg_cfg = cfg["sources"].get("telegram", {})
    bundle_info: dict = {}
    pending_bundles = None
    to_classify = items
    if tg_cfg.get("expand_digests", True):
        saved_pending = store.list_pending_bundles()
        enabled_tg = {f'tg:{ch["name"]}' for ch in tg_cfg.get('channels', []) if ch.get('enabled', True)}
        pending_bundles = [it for it in saved_pending if (it.via or it.source) not in enabled_tg]
        active_pending = [it for it in saved_pending if (it.via or it.source) in enabled_tg]
        # Old unfinished bundles get the budget first; a freshly fetched parent replaces its cached copy.
        items = list({(it.source, it.external_id): it for it in active_pending + items}.values())
        read_stats = Counter({r.source: 0 for r in results if not r.error})
        read_stats.update(it.source for it in items)
        deferred = []
        to_classify, bundle_info = expand_bundles(
            items, store.is_seen,
            lambda ch, pid: telegram.fetch_single(ch, pid, fetch),
            tg_cfg.get("max_digest_fetches", 30), pending=deferred)
        pending_bundles += deferred
        bundle_info['pending'] = len(deferred)
        for source, count in Counter(it.via or it.source for it in deferred).items():
            message = f'не дочитано подборок: {count}; повторим в следующем выпуске'
            warnings[source] = '; '.join(filter(None, (warnings.get(source), message)))
        if bundle_info.get("bundles"):
            log.info("Подборки: %s, ссылок %s, новых %s, уже видели %s",
                     bundle_info["bundles"], bundle_info["links"], bundle_info["new"], bundle_info["known"])

    enrichment_warnings = jabka.enrich(to_classify, fetch,
                                       cfg.get('run', {}).get('dedup_detail_limit', 20))
    if enrichment_warnings:
        log.warning('Обогащение jabka: %s', '; '.join(enrichment_warnings))
        warnings['site:jabka'] = '; '.join(filter(None, (warnings.get('site:jabka'),
            f'не удалось дополнить карточки: {len(enrichment_warnings)}; исходные карточки сохранены')))

    profile = cfg.get("profile", {})
    llm = None
    llm_requested = cfg.get("llm", {}).get("enabled", True) and not args.no_llm
    if llm_requested and any(it.source != linkedin_posts.SOURCE for it in to_classify):
        client = LMStudioClient(cfg["llm"], profile.get("about", ""))
        if client.ensure_server():
            llm = client
        else:
            log.warning("LM Studio недоступна — отбор по ключевым словам")
    verdicts, llm_info = classify_all(to_classify, profile, llm)
    llm_info["llm_off"] = not llm_requested  # выключена намеренно (конфиг или --no-llm) — без жёлтой плашки
    if not to_classify:
        llm_info["llm_used"] = True  # разбирать было нечего — предупреждение про модель не нужно

    # отметки «Откликнулся» / «Разобрал группу» из Google Формы: показываем в письме, статус — только после отправки
    marks_cfg = cfg.get("marks", {})
    marked: list[dict] = []
    if marks_cfg.get("enabled"):
        try:
            marked = store.pending_marks(fetch_marks(marks_cfg, fetch))
        except Exception as e:
            failed["marks"] = f"{type(e).__name__}: {e}"
            log.warning("Отметки откликов не прочитаны: %s", e)
    marks = {m['code']: m['status'] for m in marked}
    publications = analyze_duplicates(verdicts, store.duplicate_history(marks), now,
                                      cfg.get('run', {}).get('dedup_days', 30),
                                      permanent_confirmed=cfg.get('run', {}).get('permanent_confirmed_dedup', False))
    source_info = {r.source: r.stats for r in results if r.stats}
    for source, info in source_info.items():
        labelled = [(tag, counts) for tag, counts in info.get('tags', {}).items()]
        labelled += [(f'рекрутер: {name}', counts) for name, counts in info.get('recruiters', {}).items()]
        for hashtag, counts in labelled:
            rows = [v for v in verdicts if v.item.source == source and hashtag in v.item.discovery_tags]
            counts['vacancies'] = sum(v.is_vacancy for v in rows)
            counts['passed'] = sum(v.bucket != 'drop' for v in rows)
            counts['duplicates'] = sum(v.drop_reason.startswith(('дубль', 'уже присылал')) for v in rows)
    duplicate_stats = {
        'version': DUPLICATE_VERSION, 'mode': 'suggest-only',
        'confirmed': sum(v.drop_reason in ('дубль по исходной вакансии', 'уже присылал раньше',
                                          'дубль из другого источника') for v in verdicts),
        'possible': sum(bool(v.possible_duplicate) for v in verdicts if v.bucket != 'drop'),
        'observation': not args.force and not args.dry_run and not failed and not warnings,
    }
    duplicate_stats['successful_observations_before'] = store.duplicate_observation_count()
    resend = store.sends_in_slot(now, evening_hour)  # --force в уже отправленный выпуск → свои коды (am2, am3…)
    tag = f"vd-{now:%Y%m%d}-{slot}{resend + 1 if resend else ''}"
    repeated = digest.repeated_failures(failed, dict(read_stats), store.delivered_failures(),
                                        cfg.get("run", {}).get("repeat_alert", 2))
    for name, count, since, reason in repeated:
        log.warning("Повторяется — нужно чинить: %s, %s выпуска подряд с %s: %s", name, count, since, reason)
    subject, html, text = digest.build(
        verdicts, dict(read_stats), failed, llm_info, run_date=now.date(), issue=ISSUE_RU[slot], repeated=repeated,
        bundle_info=bundle_info, tag=tag, marked=marked, warnings=warnings, duplicate_info=duplicate_stats,
        source_info=source_info,
        mark_link=(lambda code, label: mark_link(marks_cfg, code, label)) if marks_cfg.get("enabled") else None)
    out_dir = ROOT / "out"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / f"digest_{now:%Y-%m-%d}-{slot}.html"
    out_file.write_text(html, encoding="utf-8")

    picked = [v for v in verdicts if v.bucket != "drop"]
    stats = {
        "read": dict(read_stats), "failed": failed, "picked": len(picked),
        "by_bucket": dict(Counter(v.bucket for v in verdicts)),
        "bundles": bundle_info,
        "llm": llm_info, "seconds": round(time.time() - started, 1),
        'duplicates': duplicate_stats,
        'sources': source_info,
    }
    log.info("Итог: прочитано %s, в письмо %s, не прочитано источников %s, %.0f с",
             len(items), len(picked), len(failed), stats["seconds"])

    if args.dry_run:
        store.finish_run(run_id, "dry-run", stats)
        log.info("Пробный прогон: письмо не отправлено, состояние не менялось. Дайджест: %s", out_file)
        progress.finish(not failed, f"Пробный прогон: подходят {len(picked)}, письмо не отправлялось"
                        + _failed_note(failed))
        return 0

    bookmarks = {r.source: r.new_bookmark for r in results if not r.error and r.new_bookmark}
    pending_keys = {(it.source, it.external_id) for it in pending_bundles or []}
    seen = list({(it.source, it.external_id) for it in items + to_classify
                 if (it.source, it.external_id) not in pending_keys}
                | {(r.source, external_id) for r in results if not r.error for external_id in r.seen_ids})
    ledger_rows = [{"dedup_key": dedup_key(v), "title": v.title, "company": v.company,
                    "url": v.item.url, "source": v.item.source, "bucket": v.bucket,
                    "code": f"{tag}-{v.num}"} for v in picked]
    marks = {m["code"]: m["status"] for m in marked}

    if not picked and not failed and not cfg["mail"].get("send_when_empty", True):
        store.commit_after_send(bookmarks, seen, ledger_rows, marks, pending_bundles=pending_bundles,
                                publications=publications)
        store.finish_run(run_id, "empty", stats)
        log.info("Новых нет, письмо не отправляю (send_when_empty: false)")
        progress.finish(True, "Новых вакансий нет, письмо не отправлялось")
        return 0

    progress.stage("send")  # последняя проверка кнопок; отправку письма окно уже не прерывает
    try:
        msg_id = mailer.send(cfg["mail"], subject, html, text)
    except mailer.SendError as e:
        # Письмо не ушло → закладки и журнал не трогаем, следующий запуск соберёт всё заново
        store.finish_run(run_id, "failed", stats, str(e))
        log.error("Письмо НЕ отправлено: %s", e)
        _attempt_failed(cfg, store, now, out_file)
        progress.finish(False, f"Письмо не ушло: {e}", _next_attempt(cfg, store, now))
        return 1

    store.commit_after_send(bookmarks, seen, ledger_rows, marks, pending_bundles=pending_bundles,
                            publications=publications)
    stats["message_id"] = msg_id
    store.finish_run(run_id, "sent", stats)
    log.info("Письмо отправлено на %s (%s)", cfg["mail"]["to"], subject)
    progress.finish(not failed, f"Письмо отправлено: подходят {len(picked)}" + _failed_note(failed))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Утренний дайджест вакансий")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--stats", action="store_true")
    p.add_argument("--no-window", action="store_true", help="без окна хода выпуска")
    args = p.parse_args(argv)
    setup_logging()
    try:
        return run(args)
    except Exception:
        log.exception("Необработанная ошибка")
        return 3


if __name__ == "__main__":
    sys.exit(main())
