"""Сборка письма-дайджеста: HTML + текстовая версия."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, timedelta, timezone
from html import escape
from urllib.parse import quote

from .models import Verdict

ROLE_RU = {
    "product_analyst": "Продуктовый аналитик", "data_analyst": "Аналитик данных",
    "bi_analyst": "BI-аналитик", "system_analyst": "Системный аналитик",
    "business_analyst": "Бизнес-аналитик", "marketing_analyst": "Маркетинговый аналитик",
    "financial_analyst": "Финансовый аналитик", "other": "",
}
GRADE_RU = {"intern": "Стажёр", "junior": "Junior", "middle": "Middle", "senior": "Senior",
            "lead": "Lead", "unknown": ""}
REMOTE_RU = {"yes": "удалённо из РФ", "no": "не из РФ", "unknown": "формат не указан"}


def source_name(source: str) -> str:
    if source.startswith("tg:"):
        return f"TG · {source[3:]}"
    if source.startswith("site:"):
        return {"jabka": "jabka.work", "youngjunior": "youngjunior.ru", "habr": "Хабр Карьера",
                "avito": "Авито", "aviasales": "Aviasales", "vk": "VK", "mts": "МТС",
                "megafon": "МегаФон", "sber": "Сбер", "twogis": "2ГИС", "magnit": "Магнит Tech",
                "tbank": "Т-Банк", "alfabank": "Альфа-Банк", "tochka": "Точка Банк",
                "ostrovok": "Островок", "getmatch": "getmatch", "geekjob": "GeekJob", "superjob": "SuperJob", "rabota": "Работа.ру", "trudvsem": "Работа России", "careerspace": "CareerSpace", "talentmove": "Talent-move", "gorodrabot": "ГородРабот",
                "cdek": "СДЭК", "domclick": "Домклик", "huntflow": "Huntflow (Банки.ру)",
                "x5": "X5", "kontur": "Контур", "yandex": "Яндекс", "selectel": "Selectel",
                "arenadata": "Arenadata", "netology": "Нетология", "cft": "ЦФТ", "nspk": "НСПК",
                "nexign": "Nexign", "leveltravel": "Level.Travel",
                "raiffeisen": "Райффайзен", "hirehi": "HireHi"}.get(source[5:], source[5:])
    if source == "linkedin":
        return "LinkedIn"
    if source == 'linkedin:posts':
        return 'LinkedIn · Публикации'
    if source == "marks":
        return "Отметки откликов (Google Таблица)"
    if source == "calendar":
        return "Производственный календарь"
    return source


def explain_error(err: str) -> str:
    """Техническая ошибка источника → причина понятным языком (подробности остаются в logs/run.log)."""
    e = err or ""
    if re.search(r"NameResolution|getaddrinfo|Failed to resolve", e):
        return "не удалось найти адрес сайта (DNS не ответил)"
    if re.search(r"SSLEOF|UNEXPECTED_EOF|handshake|ConnectionReset|10054|Connection aborted|RemoteDisconnected", e):
        return "соединение обрывается — похоже на блокировку провайдером"
    if re.search(r"Timeout|timed out", e):
        return "сайт не ответил вовремя"
    if m := re.search(r"\b([45]\d\d)\b (?:Client|Server) Error", e):
        return f"сайт ответил ошибкой {m.group(1)}"
    if re.search(r"[а-яё]", e, re.I) and not re.search(r"HTTPSConnectionPool|Errno", e):
        return re.sub(r"^\w*(?:Error|Exception):\s*", "", e)  # наши сообщения уже по-русски; без «SourceError:» (10.12)
    return f"техническая ошибка ({e.split(':', 1)[0][:40]}) — подробности в logs/run.log"


def _failed_summary(failed: dict[str, str], read_stats: dict) -> tuple[str, set[str]]:
    """Одна понятная строка о сбоях; если не прочитан ни один канал Telegram — одной фразой, а не списком."""
    tg_failed = [s for s in failed if s.startswith("tg:")]
    tg_total = len(tg_failed) + sum(1 for s in read_stats if s.startswith("tg:"))
    parts, grouped = [], set()
    if len(tg_failed) >= 2 and len(tg_failed) == tg_total:
        reasons = Counter(explain_error(failed[s]) for s in tg_failed)
        reason = reasons.most_common(1)[0][0]
        hint = (" Telegram с этого компьютера доступен только через VPN — проверьте, что VPN был включён к запуску."
                if "блокировк" in reason or "адрес сайта" in reason else "")
        parts.append(f"Telegram: не прочитан ни один из {len(tg_failed)} каналов — {reason}.{hint}")
        grouped = set(tg_failed)
    for s in failed:
        if s not in grouped:
            parts.append(f"Не удалось прочитать {source_name(s)}: {explain_error(failed[s])}.")
    return " ".join(parts), grouped


def _failure_keys(failed: dict[str, str], read_stats: dict) -> dict[str, str]:
    """Непрочитанные источники выпуска; если не прочитан ни один канал Telegram — это одна проблема «tg:*»."""
    tg_failed = [s for s in failed if s.startswith("tg:")]
    if len(tg_failed) >= 2 and not any(s.startswith("tg:") for s in read_stats):
        return {"tg:*": failed[tg_failed[0]], **{s: e for s, e in failed.items() if not s.startswith("tg:")}}
    return dict(failed)


def repeated_failures(failed: dict[str, str], read_stats: dict, history: list, need: int = 2) -> list[tuple]:
    """Источники, не прочитанные `need`+ выпусков подряд (включая этот): (название, сколько, с какого дня, причина).
    history — прошлые выпуски, новые первыми: (начало ISO, failed, read)."""
    current = _failure_keys(failed, read_stats)
    past = [(started, _failure_keys(f, r)) for started, f, r in history]
    out = []
    for key, err in current.items():
        count, since = 1, None
        for started, keys in past:
            if key not in keys:
                break
            count, since = count + 1, started
        if count >= need:
            name = "Telegram (все каналы)" if key == "tg:*" else source_name(key)
            out.append((name, count, f"{since[8:10]}.{since[5:7]}", explain_error(err)))
    return out


def _repeated_line(r: tuple) -> str:
    name, count, since, reason = r
    return f"{name} — не читается {count} выпуска подряд (с {since}): {reason}"


def _meta(v: Verdict) -> str:
    parts = [v.company or "", ROLE_RU.get(v.role, ""), GRADE_RU.get(v.grade, ""),
             REMOTE_RU.get(v.remote_from_russia, ""), v.salary or ""]
    if v.item.source == 'linkedin:posts' and v.item.author:
        parts.append(f'Автор: {v.item.author}')
    published = v.item.published_at
    if published is not None:
        if published.tzinfo is not None:
            published = published.astimezone(timezone(timedelta(hours=3)))
        label = "Дата подборки" if v.item.kind == "digest_link" else "Размещено"
        parts.append(f"{label}: {published:%d.%m.%Y}")
    else:
        parts.append("Дата размещения не указана")
    return " · ".join(p for p in parts if p)


def card_source(v: Verdict) -> str:
    src = source_name(v.item.source)
    if v.item.via and v.item.via != v.item.source:
        src += f" · из подборки {source_name(v.item.via)}"
    elif v.item.via:
        src += " · из подборки"
    return src


def _card_html(v: Verdict, accent: str, applied_href: str = "") -> str:
    src = card_source(v)
    if v.also_in:
        src += " · также: " + ", ".join(source_name(s) for s in v.also_in)
    extra = f" · отклик: {escape(v.contact)}" if v.contact and not v.contact.startswith("http") else ""
    applied = (f' · <a href="{escape(applied_href)}" style="color:#2f855a;font-weight:600;">'
               f'✓ Откликнулся</a>' if applied_href else "")
    title = escape(v.title or "Без названия")
    num = f'<span style="color:#888;font-weight:400;">{v.num}.</span> ' if v.num else ""
    duplicate = _duplicate_note(v)
    duplicate_html = (f'<div style="font-size:12px;color:#8a6510;margin-top:4px;">'
                      f'{escape(duplicate[0])} <a href="{escape(duplicate[1])}">{escape(duplicate[2])}</a>'
                      f' — {escape(duplicate[3])}</div>') if duplicate else ''
    sources_html = ''.join(f' · <a href="{escape(url)}">{escape(source_name(source))}</a>'
                           for source, url in v.source_links if url != v.item.url)
    return (
        f'<div style="border-left:3px solid {accent};padding:6px 12px;margin:12px 0;">'
        f'<div style="font-size:15px;font-weight:600;line-height:1.35;">{num}'
        f'<a href="{escape(v.item.url)}" style="color:#1a1a1a;text-decoration:none;">{title}</a></div>'
        f'<div style="font-size:13px;color:#555;margin-top:2px;">{escape(_meta(v))}</div>'
        + (f'<div style="font-size:13px;color:#333;margin-top:4px;">{escape(v.reason)}</div>' if v.reason else "")
        + duplicate_html
        + f'<div style="font-size:12px;color:#888;margin-top:4px;">{escape(src)}{extra}{sources_html} · '
          f'<a href="{escape(v.item.url)}" style="color:#2b6cb0;">открыть</a>{applied}</div>'
        f'</div>'
    )


def _duplicate_note(v):
    d = v.possible_duplicate
    if not d:
        return None
    label = 'Возможный дубль:' if d['current'] else 'Возможно, уже присылали:'
    date_label = '' if d['current'] else d['date'][:10] + ' · '
    return label, d['url'], date_label + d['title'] + ' · ' + source_name(d['source']), d['reason']


def _section(title: str, note: str, rows: list[Verdict], accent: str, href=None) -> str:
    if not rows:
        return ""
    body = "".join(_card_html(v, accent, href(v) if href else "") for v in rows)
    return (f'<h2 style="font-size:16px;margin:24px 0 2px;color:#1a1a1a;">{escape(title)} '
            f'<span style="color:#888;font-weight:400;">· {len(rows)}</span></h2>'
            f'<div style="font-size:12px;color:#888;">{escape(note)}</div>{body}')


ACCENT = {"main": "#2f855a", "unknown_format": "#b7791f"}


def _groups(main: list[Verdict], unknown: list[Verdict]) -> list[tuple[str, list[Verdict]]]:
    """Группы по источнику (вакансия из подборки — в группе канала-подборки); внутри: подходят, потом уточнить.
    Сначала источники, где больше подходящих."""
    g: dict[str, list[Verdict]] = defaultdict(list)
    for v in main + unknown:
        g[v.item.via or v.item.source].append(v)
    return sorted(g.items(), key=lambda kv: (-sum(v.bucket == "main" for v in kv[1]), -len(kv[1]),
                                             source_name(kv[0])))


def _group_label(src: str, rows: list[Verdict], limit: int = 5000) -> str:
    """Строка в таблицу для «Разобрал группу»: все номера и названия; хвост — «и ещё N», чтобы ссылка не разрослась."""
    head = f"Разобрано · {source_name(src)}: "
    parts: list[str] = []
    for i, v in enumerate(rows):
        candidate = head + "; ".join(parts + [f"{v.num}. {v.title}"])
        if len(quote(candidate)) > limit:
            return head + "; ".join(parts) + f"; и ещё {len(rows) - i}"
        parts.append(f"{v.num}. {v.title}")
    return head + "; ".join(parts)


def _group_html(src: str, rows: list[Verdict], href, group_href: str) -> str:
    n_main = sum(v.bucket == "main" for v in rows)
    note = " · ".join(p for p in (f"подходят {n_main}" if n_main else "",
                                  f"уточнить {len(rows) - n_main}" if len(rows) > n_main else "") if p)
    body = "".join(_card_html(v, ACCENT[v.bucket], href(v) if href else "") for v in rows)
    link = (f'<div style="margin:2px 0 8px 15px;font-size:13px;"><a href="{escape(group_href)}" '
            f'style="color:#2f855a;font-weight:600;">☑ Разобрал группу ({len(rows)})</a></div>' if group_href else "")
    return (f'<h2 style="font-size:16px;margin:24px 0 2px;color:#1a1a1a;">{escape(source_name(src))} '
            f'<span style="color:#888;font-weight:400;">· {len(rows)}</span></h2>'
            f'<div style="font-size:12px;color:#888;">{escape(note)}</div>{body}{link}')


def build(verdicts: list[Verdict], read_stats: dict, failed: dict[str, str],
          llm_info: dict, run_date: date | None = None, issue: str = "",
          bundle_info: dict | None = None, tag: str | None = None,
          mark_link=None, marked: list[dict] | None = None,
          warnings: dict[str, str] | None = None,
          duplicate_info: dict | None = None,
          source_info: dict | None = None,
          repeated: list[tuple] | None = None) -> tuple[str, str, str]:
    """Возвращает (тема, html, текст). Вакансиям проставляет сквозные номера (v.num).
    tag — метка выпуска («vd-20261020-am»); код вакансии — f"{tag}-{num}". mark_link(код) → ссылка
    «Откликнулся» под вакансией; marked — вакансии, отмеченные с прошлого письма (подтверждение вверху)."""
    run_date = run_date or date.today()
    by = defaultdict(list)
    for v in verdicts:
        by[v.bucket].append(v)
    main, unknown, network = by["main"], by["unknown_format"], by["network"]
    groups = _groups(main, unknown)
    for n, v in enumerate(network + [v for _, rows in groups for v in rows], start=1):
        v.num = n

    # --- тема ---
    bits = []
    if network:
        bits.append(f"{len(network)} от знакомых")
    if main:
        bits.append(f"{len(main)} подходят")
    if unknown:
        bits.append(f"{len(unknown)} уточнить")
    when = f"{run_date:%d.%m}" + (f" {issue}" if issue else "")  # «20.10 утро» / «20.10 вечер»
    subject = f"{when}: " + (", ".join(bits) if bits else "новых нет")
    if failed:
        subject += f" (не прочитано источников: {len(failed)})"
    href = (lambda v: mark_link(f"{tag}-{v.num}", " · ".join(p for p in (v.title, v.company) if p))
            if (tag and mark_link) else None)
    group_href = (lambda src, rows: mark_link(f"{tag}-{','.join(str(v.num) for v in rows)}", _group_label(src, rows))
                  if (tag and mark_link) else None)
    marked_line = ""
    if marked:
        applied = [m for m in marked if m.get("status", "applied") == "applied"]
        n_reviewed = len(marked) - len(applied)
        names = ", ".join(m["title"] + (f" ({m['company']})" if m.get("company") else "") for m in applied)
        parts = ([f"Отмечено откликов: {len(applied)} — {names}"] if applied else []) + \
                ([f"разобрано: {n_reviewed}"] if n_reviewed else [])
        marked_line = "; ".join(parts)
        marked_line = marked_line[0].upper() + marked_line[1:] + ". Больше их не пришлю."
    marked_html = (f'<div style="background:#f0f7f2;color:#22543d;padding:8px 12px;margin:12px 0;font-size:13px;">'
                   f'{escape(marked_line)}</div>') if marked_line else ""
    legend = ('<div style="font-size:12px;color:#888;margin:8px 0;">Зелёная полоса — можно удалённо из РФ, '
              'оранжевая — формат не указан, стоит уточнить.</div>') if groups else ""
    groups_html = "".join(_group_html(src, rows, href, group_href(src, rows) if group_href else "")
                          for src, rows in groups)
    # общая отметка «Разобрал всё»: один клик помечает все номера письма (в таблицу уходит короткая строка)
    # В «всё» входят и посты от знакомых; при одной группе кнопка дублировала бы «Разобрал группу».
    all_rows = network + [v for _, rows in groups for v in rows]
    all_href = ""
    if len(groups) > 1 and tag and mark_link:
        all_href = mark_link(f"{tag}-{','.join(str(v.num) for v in all_rows)}", f"Разобрано · всё письмо ({len(all_rows)})")
        groups_html += (f'<div style="margin:24px 0 8px;font-size:14px;"><a href="{escape(all_href)}" '
                        f'style="color:#2f855a;font-weight:700;">☑ Разобрал всё ({len(all_rows)})</a></div>')

    # --- статистика по источникам ---
    # вакансия из подборки засчитывается каналу, где была подборка
    in_digest = Counter((v.item.via or v.item.source) for v in verdicts if v.bucket != "drop")
    drop_reasons = Counter(v.drop_reason for v in verdicts if v.bucket == "drop" and v.drop_reason)

    stat_rows = ""
    for src in sorted(set(read_stats) | set(failed)):
        if src in failed:
            stat_rows += (f'<tr><td style="padding:2px 12px 2px 0;">{escape(source_name(src))}</td>'
                          f'<td colspan="2" style="color:#b03030;">не прочитан: {escape(explain_error(failed[src]))}</td></tr>')
        elif not read_stats.get(src):
            stat_rows += (f'<tr><td style="padding:2px 12px 2px 0;">{escape(source_name(src))}</td>'
                          f'<td colspan="2" style="padding:2px 12px;color:#888;">новых постов нет</td></tr>')
        else:
            found = in_digest.get(src, 0)
            cell = str(found) if found else '<span style="color:#888;">подходящих не найдено</span>'
            stat_rows += (f'<tr><td style="padding:2px 12px 2px 0;">{escape(source_name(src))}</td>'
                          f'<td style="padding:2px 12px;text-align:right;">{read_stats[src]}</td>'
                          f'<td style="padding:2px 12px;">{cell}</td></tr>')

    warn = ""
    if repeated:
        warn += ('<div style="background:#8a1f1f;color:#fff;padding:8px 12px;margin:12px 0;font-size:13px;">'
                 '<b>Повторяется — нужно чинить:</b><br>'
                 + "<br>".join(escape(_repeated_line(r)) for r in repeated) + '</div>')
    if failed:
        warn += ('<div style="background:#fdecec;color:#8a1f1f;padding:8px 12px;margin:12px 0;font-size:13px;">'
                 + escape(_failed_summary(failed, read_stats)[0]) +
                 ' Закладки не сдвинуты — следующий выпуск заберёт пропущенное.</div>')
    for src, w in (warnings or {}).items():
        warn += ('<div style="background:#fff6e0;color:#7a5a00;padding:8px 12px;margin:12px 0;font-size:13px;">'
                 f'{escape(source_name(src))}: {escape(w)}.</div>')
    if llm_info.get("llm_failed") or not (llm_info.get("llm_used") or llm_info.get("llm_off")):
        warn += ('<div style="background:#fff6e0;color:#7a5a00;padding:8px 12px;margin:12px 0;font-size:13px;">'
                 'Локальная модель была недоступна — отбор по ключевым словам, точность ниже обычной.</div>')

    empty = "" if (main or unknown or network) else (
        '<p style="font-size:14px;color:#555;">Новых подходящих вакансий нет. '
        'Агент отработал, источники прочитаны — см. статистику ниже.</p>')

    top_drops = ", ".join(f"{r} — {n}" for r, n in drop_reasons.most_common(5))
    duplicates_line = ''
    if duplicate_info is not None:
        observations = min(6, duplicate_info.get('successful_observations_before', 0))
        duplicates_line = (f"Повторы: подтверждённых {duplicate_info.get('confirmed', 0)}, "
                           f"возможных {duplicate_info.get('possible', 0)}. "
                           f"Наблюдение до этого запуска: {observations}/6 успешных штатных выпусков. "
                           'Смысловые совпадения только помечаются.')
    bi = bundle_info or {}
    bundles_line = ""
    if bi.get("bundles"):
        bundles_line = (f'<div style="font-size:11px;color:#999;margin-top:4px;">Подборки: {bi["bundles"]}, '
                        f'ссылок на вакансии {bi["links"]}, из них новых {bi["new"]}, уже видели {bi["known"]}'
                        + (f', не открылось {bi["fetch_failed"]}' if bi.get("fetch_failed") else "") + '</div>')
    tag_lines = []
    for src, info in (source_info or {}).items():
        for hashtag, counts in info.get('tags', {}).items():
            tag_lines.append(f"{hashtag}: просмотрено {counts.get('viewed', 0)}, новых {counts.get('new', 0)}, "
                f"вакансий {counts.get('vacancies', 0)}, в письме {counts.get('passed', 0)}, "
                f"уже встречалось {counts.get('seen', 0)}, повторов {counts.get('duplicates', 0)}, "
                f"ошибок {counts.get('errors', 0)}, неполных {counts.get('incomplete', 0)}")
        recruiters = info.get('recruiters', {})
        if recruiters:
            # One line instead of a line per profile; the per-profile figures stay in runs.stats_json.
            productive = [name for name, c in recruiters.items() if c.get('passed', 0)]
            tag_lines.append(
                f"Рекрутеры LinkedIn: профилей {len(recruiters)}, "
                f"прочитано {sum(not c.get('errors', 0) for c in recruiters.values())}, "
                f"новых постов {sum(c.get('new', 0) for c in recruiters.values())}, "
                f"в письме {sum(c.get('passed', 0) for c in recruiters.values())}"
                + (f"; дали вакансии: {', '.join(productive)}" if productive else ''))
    tags_html = ''.join(f'<div style="font-size:11px;color:#777;">{escape(line)}</div>' for line in tag_lines)
    html = f"""<html><body style="margin:0;padding:0;background:#ffffff;">
<div style="max-width:640px;margin:0 auto;padding:16px;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#1a1a1a;">
<div style="font-size:20px;font-weight:700;">Вакансии на {run_date:%d.%m.%Y}{(", " + issue) if issue else ""}</div>
{warn}{marked_html}{empty}{legend}
{_section("От знакомых", "Посты людей из LinkedIn — можно попросить рекомендацию", network, "#8a5cf6", href)}
{groups_html}
<h2 style="font-size:14px;margin:28px 0 4px;color:#555;">Источники</h2>
<table style="font-size:12px;color:#555;border-collapse:collapse;">
<tr><td style="padding:2px 12px 2px 0;color:#888;">источник</td><td style="padding:2px 12px;color:#888;">новых</td><td style="padding:2px 12px;color:#888;">в письме</td></tr>
{stat_rows}</table>
{tags_html}
<div style="font-size:11px;color:#999;margin-top:8px;">Отсеяно: {escape(top_drops) or "—"}</div>
{bundles_line}
<div style="font-size:11px;color:#777;margin-top:8px;">{escape(duplicates_line)}</div>
</div></body></html>"""

    # --- текстовая версия ---
    lines = [f"Вакансии на {run_date:%d.%m.%Y}", ""]
    if repeated:
        lines += ["Повторяется — нужно чинить:"] + [_repeated_line(r) for r in repeated] + [""]
    if failed:
        lines += [_failed_summary(failed, read_stats)[0], ""]
    lines += [f"{source_name(s)}: {w}." for s, w in (warnings or {}).items()]
    if marked_line:
        lines += [marked_line, ""]
    text_groups = ([("От знакомых", network, "")] if network else []) + \
                  [(source_name(src), rows, group_href(src, rows) if group_href else "") for src, rows in groups]
    for title, rows, ghref in text_groups:
        lines.append(f"== {title} ({len(rows)}) ==")
        for v in rows:
            lines.append(f"{v.num}. {v.title} — {_meta(v)}")
            if v.reason:
                lines.append(f"  {v.reason}")
            lines.append(f"  {v.item.url}")
            duplicate = _duplicate_note(v)
            if duplicate:
                lines.append(f'  {duplicate[0]} {duplicate[2]} — {duplicate[1]} — {duplicate[3]}')
            for source, url in v.source_links:
                if url != v.item.url:
                    lines.append(f'  также: {source_name(source)} — {url}')
            if href:
                lines.append(f"  откликнулся: {href(v)}")
        if ghref:
            lines.append(f"разобрал группу: {ghref}")
        lines.append("")
    if all_href:
        lines += [f"разобрал всё: {all_href}", ""]
    if not (main or unknown or network):
        lines.append("Новых подходящих вакансий нет.")
    if duplicates_line:
        lines += ['', duplicates_line]
    lines += ["", "== Источники =="]
    for src in sorted(set(read_stats) | set(failed)):
        if src in failed:
            status = f"не прочитан: {explain_error(failed[src])}"
        elif not read_stats.get(src):
            status = "новых постов нет"
        elif in_digest.get(src):
            status = f"новых {read_stats[src]}, в письме {in_digest[src]}"
        else:
            status = f"новых {read_stats[src]}, подходящих не найдено"
        lines.append(f"{source_name(src)}: {status}")
    lines += tag_lines
    text = "\n".join(lines)
    return subject, html, text
