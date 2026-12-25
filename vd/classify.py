"""Отбор: предфильтр кодом → разбор (LLM или запасной по ключевым словам) → корзина → дедуп."""
from __future__ import annotations

import logging
import re
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .llm import LLMUnavailable
from .models import Item, Verdict

log = logging.getLogger(__name__)

ROLE_HINT = re.compile(r"аналитик|analyst|analytics|аналитика|\bbi\b", re.I)
DIGEST_HINT = re.compile(r"подборк|за (прошлую )?неделю|актуальных вакансий", re.I)
HIRING_HINT = re.compile(r"ищем|ищу|вакансия|hiring|#hiring|open position|открыта позиция|в команду", re.I)
LETTER = re.compile(r"[^\W\d_]")
CYRILLIC = re.compile(r"[а-яё]", re.I)


def is_english(text: str) -> bool:
    """Текст почти без кириллицы — вакансия на английском (решение пользователя 03.12: такие не присылаем)."""
    letters = LETTER.findall(text)
    return len(letters) >= 200 and len(CYRILLIC.findall(text)) < 0.2 * len(letters)


# ---------------------------------------------------------------- предфильтр
def _is_hh(url: str) -> bool:
    host = urlparse(url or "").netloc.lower().split(":")[0]
    return any(host == d or host.endswith("." + d) for d in ("hh.ru", "headhunter.ru"))


def prefilter(item: Item) -> Optional[str]:
    """Возвращает причину отсева или None, если пост стоит показывать модели."""
    text = item.text or ""
    if len(text.strip()) < 30 and not item.hint_title:
        return "пустой пост"
    if any(_is_hh(link) for link in [item.url, *item.links]):
        return "ссылка на hh.ru"  # на hh.ru откликаюсь сам
    if is_english(text):
        return "вакансия на английском"
    if item.kind == "linkedin_post":
        return None if HIRING_HINT.search(text) else "пост без признаков найма"
    if not ROLE_HINT.search(text):
        return "нет слова «аналитик»"
    tme_links = sum(1 for link in item.links if "t.me/" in link)
    if DIGEST_HINT.search(text[:200]) and tme_links >= 3:
        return "подборка (дубль постов канала)"
    return None


# ------------------------------------------------- запасной разбор без LLM
NO_RF = re.compile(r"не\s*из\s*рф|\(не\s*рф\)|не\s*рф\b|кроме\s+(?:беларуси\s+и\s+)?росси|кроме\s+рф|"
                   r"not\s+(?:from\s+)?russia|excluding\s+russia|except\s+russia", re.I)
REMOTE = re.compile(r"удал[её]нн|удал[её]нк|удаленно|удалённо|дистанцион|remote|из любой точки", re.I)
REMOTE_DENIED = re.compile(
    r'(?:удал[её]н\w*|дистанцион\w*|remote)'
    r'(?:\s+(?:работ\w*|формат\w*|режим\w*|work|is|are)){0,3}\s*[:—-]?\s*'
    r'(?:не\s+(?:предусмотр\w*|доступ\w*|возмож\w*|разреш\w*|предлага\w*|предполага\w*|рассматрива\w*)'
    r'|невозмож\w*|запрещ\w*|нет\b|unavailable\b|not\s+(?:available|allowed|supported|possible|offered|provided|permitted))'
    r'|(?:нет|без)(?:\s+(?:возможност|формат|вариант|опци)\w*)?\s+(?:удал[её]н\w*|дистанцион\w*)'
    r'|не\s+(?:(?:предлага\w*|предоставля\w*|рассматрива\w*)\s+)?(?:удал[её]н\w*|дистанцион\w*)'
    r'|(?:no|not)\s+(?:fully\s+)?remote\b', re.I)
TERRITORY = re.compile(
    r'(?:(?:работа|работать|удал[её]н\w*|remote(?:\s+work)?)\s+(?:только|only)\s+(?:из|в|from|in|для(?:\s+(?:жителей|резидентов))?)'
    r'|candidates?\s+must\s+(?:be\s+based|reside|live)\s+in'
    r'|кандидат\w*\s+долж\w*\s+(?:проживать|находиться)\s+в)'
    r'\s+([^\n.;!?]{2,120})', re.I)
TERRITORY_SUFFIX = re.compile(
    r'(?:remote|удал[её]н\w*|дистанцион\w*)\s*[:(]\s*'
    r'([^\n.;!?)]{2,100}?)\s+(?:only|только)\b', re.I)
TERRITORY_PLAIN = re.compile(r'(?:remote|удал[её]н\w*)\s+([\w-]+)\s+(?:only|только)\b', re.I)
RF_TERRITORY = re.compile(r'\b(?:рф|росси\w*|russia|russian federation)\b', re.I)
FOREIGN_TERRITORY = re.compile(
    r'\b(?:eu|eea|europe|армени\w*|armenia|казахстан\w*|kazakhstan|грузи\w*|georgia|'
    r'беларус\w*|belarus|серби\w*|serbia|кипр\w*|cyprus|ес|евросоюз\w*|европ\w*)\b', re.I)
# «работа полностью / только / исключительно из офиса» — сильнее слова «удалёнка» рядом (письмо 10.12, Алматы)
OFFICE_ONLY = re.compile(r'(?<!не\s)(?:только|полностью|исключительно)\s+(?:из|в)\s+офис', re.I)
OFFICE = re.compile(r"\bофис|гибрид|hybrid|onsite|on-site", re.I)
# гибрид с обязательными днями в офисе — не удалёнка, даже если рядом «1 день удалённо» (решение 25.11)
_DAYS = r'(?:\d|один|одного|два|двух|три|трёх|трех|четыре|пять)'
HYBRID_DAYS = re.compile(
    rf'{_DAYS}\s*(?:офисн\w*\s+дн\w*|(?:дн\w*|раз\w*)\s+(?:в\s+неделю\s+)?(?:в|из)\s+офис\w*)'
    rf'|офис\w*\s*[:—-]?\s*{_DAYS}\s*(?:дн\w*|раз\w*)\s+в\s+неделю', re.I)
# …но выбор «удалёнка или гибрид» и необязательный офис («по желанию») остаются удалёнкой
REMOTE_CHOICE = re.compile(r'полн\w*\s+удал\w*|удал\w*\s+или\s+(?:гибрид|офис)|(?:гибрид|офис)\w*\s+или\s+удал\w*'
                           r'|на\s+выбор|по\s+желанию|при\s+желании', re.I)
# релокация сильнее слова «удалённо» («релокация в Германию, удалённо на старте»), но «без релокации» — не она
RELOC = re.compile(r"релокац|relocat", re.I)
NO_RELOC = re.compile(r"без\s+релокац|релокац\w*\s+не\s+(?:требу|нужн)|не\s+(?:требу\w*|нужн\w*)\s+релокац|"
                      r"no\s+relocat|without\s+relocat|relocat\w*\s+(?:is\s+)?not\s+(?:required|needed)", re.I)
SALARY = re.compile(r"(\d[\d\s]{2,}(?:\s*[-–]\s*\d[\d\s]{2,})?\s*(?:₽|руб|\$|USD|€|EUR|USDT))", re.I)
CONTACT = re.compile(r"(@[A-Za-z0-9_]{4,})")
EMOJI_PUNCT = re.compile(r"^[\W_]+", re.U)


def _title_from_text(item: Item) -> str:
    if item.hint_title:
        return item.hint_title.strip()
    for line in (item.text or "").splitlines():
        line = EMOJI_PUNCT.sub("", line).strip()
        if len(line) >= 5:
            return line[:140]
    return ""


def _role_of(s: str) -> str:
    s = s.lower()
    if re.search(r"продукт\w*\s+(?:/\s*\w+\s+)?аналитик|product\s*(?:/\s*data\s*)?analyst|аналитик\w*\s+продукт", s):
        return "product_analyst"
    if re.search(r"аналитик\w*\s+данных|data[\s\-]*analyst|data[\s\-]*аналитик|дата[\s\-]*аналитик", s):
        return "data_analyst"
    if re.search(r"\bbi[\s\-]*(?:analyst|аналитик)", s):
        return "bi_analyst"
    if re.search(r"системн\w*\s+аналитик|system\s+analyst", s):
        return "system_analyst"
    if re.search(r"бизнес[\s\-]*аналитик|business\s+analyst", s):
        return "business_analyst"
    if re.search(r"маркетинг\w*\s+аналитик|marketing\s+analy", s):
        return "marketing_analyst"
    if re.search(r"финансов\w*\s+аналитик|financial\s+analyst", s):
        return "financial_analyst"
    return "other"


def _grade_of(s: str) -> str:
    s = s.lower()
    if re.search(r"стаж[её]р|intern|trainee", s):
        return "intern"
    if re.search(r"junior|джун|младш", s):
        return "junior"
    if re.search(r"middle|мидл", s):
        return "middle"
    if re.search(r"senior|сеньор|старш|ведущ", s):
        return "senior"
    if re.search(r"lead|лид|head", s):
        return "lead"
    return "unknown"


def _remote_restriction(text: str) -> Optional[str]:
    if NO_RF.search(text):
        return "no"
    if RELOC.search(text) and not NO_RELOC.search(text):
        return "no"
    if REMOTE_DENIED.search(text) or OFFICE_ONLY.search(text):
        return "no"
    for match in [*TERRITORY.finditer(text), *TERRITORY_SUFFIX.finditer(text), *TERRITORY_PLAIN.finditer(text)]:
        where = match.group(1)
        if where.strip().lower() in ('home', 'work', 'working', 'office', 'дома', 'дом', 'офис', 'работа'):
            continue
        if not RF_TERRITORY.search(where):
            return 'no' if FOREIGN_TERRITORY.search(where) else 'unknown'
    return None


# Подвал канала со ссылками на другие каналы: «💙 Удалёнка», «💜 За рубежом» — не формат вакансии (23.12)
CHANNEL_FOOTER = re.compile(r"^Понравилась вакансия\?", re.I | re.M)


def remote_of(text: str, remote_format: Optional[bool] = None) -> str:
    text = CHANNEL_FOOTER.split(text, maxsplit=1)[0]
    restriction = _remote_restriction(text)
    if restriction is not None:
        return restriction
    if remote_format is not None:
        return "yes" if remote_format else "no"
    if HYBRID_DAYS.search(text) and not REMOTE_CHOICE.search(text):
        return "no"
    if REMOTE.search(text):
        return "yes"
    if OFFICE.search(text):
        return "no"
    return "unknown"


def keyword_classify(item: Item) -> Verdict:
    text = item.text or ""
    title = _title_from_text(item)
    role = _role_of(title)
    if role == "other":
        role = _role_of(text[:300])
    company = item.employer
    # jabka: «@Компания» или «@ | Компания» (живая карточка — @ и название разными частями)
    m = re.search(r"@\s*(?:\|\s*)?([^|·\n]{2,40})", text) if item.kind == "site" else None
    if m and not company:
        company = m.group(1).strip()
    elif not company:
        m = re.search(r"\bв[о]?\s+([A-ZА-ЯЁ][\w.\-]+(?:\s+[A-ZА-ЯЁ][\w.\-]+)?)", title)
        if m:
            company = m.group(1)
    ad_like = re.search(r"курс|интенсив|вебинар|мини-курс", text[:200], re.I) and not re.search(
        r"задачи|требования|обязанности|условия", text, re.I)
    sal = SALARY.search(text)
    # на сайтах «@Компания» — это название работодателя, а не контакт
    contact = CONTACT.search(text) if item.kind != "site" else None
    return Verdict(
        item=item,
        is_vacancy=not ad_like,
        title=title,
        company=company,
        role=role,
        grade=_grade_of(title),
        remote_from_russia=remote_of(text, item.remote_format),
        salary=sal.group(1).strip() if sal else None,
        contact=contact.group(1) if contact else None,
        reason="",  # про режим без модели предупреждает плашка в письме
        by_llm=False,
    )


# ---------------------------------------------------------------- корзины
TITLE_TAIL = re.compile(r"\s[—–-]\s")


def _has_word(text: str, term: str, whole: bool = False) -> bool:
    """По началу слова («системный» ловит «системного»); whole — только целое слово
    («аналитик» не ловит «…для аналитики»). Дефис разделяет слова: «BI-Аналитик», «Data-аналитик»."""
    tail = r"(?!\w)" if whole else ""
    return re.search(r"(?<!\w)" + re.escape(term.lower()) + tail, text) is not None


_LOOKALIKE = str.maketrans("aceopxykmthb", "асеорхукмтнв")


def _cyrillic_words(text: str) -> str:
    """«Cистемный» с латинской «C» → «системный»; чисто латинские слова (CRM, DWH) не трогаем."""
    return re.sub(r"\w+", lambda m: m[0].translate(_LOOKALIKE) if CYRILLIC.search(m[0]) else m[0], text)


# --- Требуется опыт бизнес- или системного аналитика (22.12, просьба пользователя) ---
_OTHER_ROLE = re.compile(
    r"(?<!с )(?<!with )(?:(?:бизнес|системн\w*)\s*[-–/]?\s*(?:(?:и|или)\s+|/\s*)?(?:(?:бизнес|системн\w*)[-\s]*)?"
    r"(?:аналитик(?:ом|а)?(?!\w)|анализ[ае](?!\w))|системн\w+\s+аналитик[еи](?!\w)"
    r"|(?:business|systems?)\s+(?:analyst|analysis)\b)", re.I)
_EXPERIENCE = re.compile(r"опыт(?!н)|стаж(?!и|ё|е)|\d\+?\s*(?:-?х\s+)?(?:лет|год)|\bexperience\b|\byears?\b", re.I)
_OUR_ROLE = re.compile(r"аналитик\w*\s+данных|продуктов\w*\s+(?:аналитик|или)|продуктов(?:ым|ый|ого)\s*[,/]|дата[- ]аналитик|\bbi[- ]аналитик"
                       r"|(?:data|product|bi)\s+analy|\b(?:bi|data|product)-\s*(?:,|/|или)"
                       r"|(?<!системным )(?<!бизнес-)(?<!бизнес )(?<!системного )аналитик(?:ом|а)?\s*(?:/|,|или)", re.I)
_OPTIONAL = re.compile(r"плюс|желател|преимуществ|приветству|nice to have|\ba plus\b|preferred|desirable", re.I)
_CLAUSE = re.compile(r"[\n;•●▪]|(?<=[^\W\d_]{2})[.!?]\s")


def other_experience(text: str) -> str:
    """Цитата требования «опыт бизнес-/системным аналитиком» или ''. Не считаются: «будет плюсом», работа рядом
    с такими аналитиками и выбор, где подходит и наш опыт («аналитиком данных или системным аналитиком»)."""
    optional = False
    for clause in _CLAUSE.split(re.split(r"Контекст \(пост-подборка", text or "")[0]):
        clause = clause.strip()
        if re.search(r":\s*$", clause) or re.match(r"[^\w]*(?:требовани|обязанност|задач|условия|requirements)", clause, re.I):
            optional = False   # новый раздел
        if _OPTIONAL.search(clause):
            optional = True if re.search(r":\s*$", clause) else optional
            continue
        role = _OTHER_ROLE.search(clause)
        if not role or optional:
            continue
        if _EXPERIENCE.search(clause, max(0, role.start() - 90), role.start()) and not _OUR_ROLE.search(clause):
            return clause[:160]
    return ""


def title_match(title: str, queries: list[dict]) -> str:
    """Запросы в духе hh.ru NAME:(include…) AND NOT NAME:(exclude…), проверяется должность до « — »
    (на jabka после тире идёт описание). Пусто — подходит, иначе причина отсева."""
    role = _cyrillic_words(TITLE_TAIL.split(title, maxsplit=1)[0].lower())
    stop = ""
    for q in queries:
        if not any(_has_word(role, t, whole=True) for t in q.get("include", [])):
            continue
        bad = next((t for t in q.get("exclude", []) if _has_word(role, t)), None)
        if bad is None:
            return ""
        stop = stop or bad
    return f"стоп-слово в должности: {stop}" if stop else "должность не подходит под запрос"


def decide(v: Verdict, profile: dict) -> Verdict:
    if v.item.remote_format is not None or _remote_restriction(v.item.text or '') is not None:
        v.remote_from_russia = remote_of(v.item.text or "", v.item.remote_format)
    targets = set(profile.get("target_roles", ["product_analyst", "data_analyst"]))
    exclude_grades = set(profile.get("exclude_grades", ["intern", "junior"]))
    exclude_words = [w.lower() for w in profile.get("exclude_title_words", [])]
    queries = profile.get("title_queries")

    def drop(reason: str) -> Verdict:
        v.bucket, v.drop_reason = "drop", reason
        return v

    if not v.is_vacancy:
        return drop("не вакансия")
    title_l = (v.title or "").lower()
    if any(w in title_l for w in exclude_words):
        return drop("стоп-слово в должности")
    if v.item.kind == "linkedin_post":
        # от знакомых показываем мягче: любая аналитика, кроме явно не-удалённой
        if v.remote_from_russia == "no":
            return drop("нельзя удалённо из РФ")
        v.bucket = "network"
        return v
    if v.item.grade_hint in exclude_grades:
        return drop(f"грейд: {v.item.grade_hint} (подборка)")  # раздел «Junior:» / «Подборка Junior/Стажёр …»
    if queries:
        reason = title_match(v.title or "", queries)
        if reason:
            return drop(reason)
    elif v.role not in targets:
        return drop(f"роль: {v.role}")
    if v.grade in exclude_grades:
        return drop(f"грейд: {v.grade}")
    quote = other_experience(v.item.text or "")
    if quote:
        log.info("Не подходит: «%s» (%s) — нужен опыт бизнес-/системного аналитика: %s", v.title, v.item.source, quote)
        return drop(f"нужен опыт бизнес-/системного аналитика: «{quote}»")
    if v.remote_from_russia == "no":
        return drop("нельзя удалённо из РФ")
    v.bucket = "main" if v.remote_from_russia == "yes" else "unknown_format"
    return v


# ---------------------------------------------------------------- дедуп
_STOP = re.compile(r"\b(вакансия|в|во|компанию|компания|ищем|ищет)\b")


def norm(s: Optional[str]) -> str:
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]", " ", s)
    s = _STOP.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def canonical_url(url: Optional[str]) -> str:
    parts = urlparse(url or '')
    query = [(k, value) for k, value in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith('utm_') and k.lower() not in ('gclid', 'yclid', 'fbclid')]
    return urlunparse(parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower(),
                                    query=urlencode(sorted(query)), fragment=''))


def dedup_key(v: Verdict) -> str:
    identity = canonical_url(v.item.url) or f'{v.item.source}:{v.item.external_id}'
    if v.publication_variant:
        identity += '|part:' + v.publication_variant
    return f"{norm(v.company)}|{norm(v.title)}|{identity}"


def _title_words(title: str, company: str) -> set[str]:
    return set(re.sub(rf'\b{re.escape(company)}\b', ' ', title).split()) if company else set(title.split())


def _similar(t1: str, c1: str, t2: str, c2: str) -> bool:
    """Одна вакансия: одна известная компания и одинаковые слова должности без названия компании
    («Data Analyst / Product Analyst в Grand Mobile» = «Data / Product Analyst Grand Mobile»).
    Если компания известна только у одной публикации, она должна быть названа в должности другой."""
    if not t1 or not t2 or (c1 and c2 and c1 != c2):
        return False
    company = c1 or c2
    if not company or (not c1 and company not in t1) or (not c2 and company not in t2):
        return False
    words = _title_words(t1, company)
    return bool(words) and words == _title_words(t2, company)


def _same_site_ids(left: set[str], right: set[str]) -> bool:
    """Номера вакансий сравнимы только внутри одного сайта (identity = «хост:путь»)."""
    return bool({i.split(':', 1)[0] for i in left} & {i.split(':', 1)[0] for i in right})


def _same_vacancy(v: Verdict, title: str, company: str, url: Optional[str], source: Optional[str], other=None, archived=None) -> bool:
    left, right = canonical_url(v.item.url), canonical_url(url)
    from .duplicates import identities, identity
    left_ids = identities(v)
    right_ids = identities(other) if other else ({identity(url)} if identity(url) else set())
    if archived and archived.get('identity'):
        right_ids = {archived['identity']}
    if archived and archived.get('ambiguous'):
        return False
    if len(left_ids) > 1 or len(right_ids) > 1 or (
            left_ids and right_ids and left_ids != right_ids and _same_site_ids(left_ids, right_ids)):
        return False
    if left and right and left == right:
        if v.item.source == 'linkedin:posts' and source == 'linkedin:posts':
            other_id = other.item.external_id if other else (archived or {}).get('external_id')
            if other_id and v.item.external_id != other_id:
                return False  # Separate vacancies inside one publication.
        return True
    right_grade = other.grade if other else (archived or {}).get('grade', 'unknown')
    if v.grade != 'unknown' and right_grade != 'unknown' and v.grade != right_grade:
        return False
    if 'linkedin:posts' in (v.item.source, source):
        # A generic role/company pair in a new post is only a possible match.
        return bool(left_ids and left_ids == right_ids)
    # Different cards at one career source are different positions, even with generic titles.
    if left and right and v.item.source == source and v.item.source.startswith('site:'):
        return False
    return _similar(norm(v.title), norm(v.company), title, company)


def dedup(verdicts: list[Verdict], recent_ledger: list[dict]) -> None:
    """Помечает дубли (внутри запуска и уже отправленные ранее) корзиной drop."""
    ledger_norm = [(norm(r.get("title")), norm(r.get("company")), r.get("url"), r.get('source'), r)
                   for r in recent_ledger]
    # junior/стажёр по разделу подборки одного канала — то же самое и в другом канале, где грейда нет
    juniors = [(norm(x.title), norm(x.company)) for x in verdicts if x.drop_reason.endswith("(подборка)")]
    kept: list[Verdict] = []
    order = {"network": 0, "main": 1, "unknown_format": 2}
    for v in sorted((x for x in verdicts if x.bucket != "drop"), key=lambda x: order.get(x.bucket, 9)):
        t, c = norm(v.title), norm(v.company)
        if any((t, c) == (jt, jc) or _similar(t, c, jt, jc) for jt, jc in juniors):
            v.bucket, v.drop_reason = "drop", "грейд: junior (подборка другого канала)"
            continue
        # без компании ключ = одно название («|senior data analyst») — тогда дубль только по той же ссылке
        if any(_same_vacancy(v, lt, lc, lu, ls, archived=row) for lt, lc, lu, ls, row in ledger_norm):
            v.bucket, v.drop_reason = "drop", "уже присылал раньше"
            continue
        twin = next((k for k in kept if _same_vacancy(v, norm(k.title), norm(k.company), k.item.url, k.item.source, k)), None)
        if twin:
            from .duplicates import identities
            twin.confirmed_identities = sorted(identities(twin) | identities(v))
            v.duplicate_group = twin.duplicate_group
            twin.source_links.extend(link for link in v.source_links if link not in twin.source_links)
            if v.item.source not in twin.also_in and v.item.source != twin.item.source:
                twin.also_in.append(v.item.source)
            v.bucket, v.drop_reason = "drop", "дубль из другого источника"
            continue
        kept.append(v)


# ---------------------------------------------------------------- всё вместе
CONTACT_OK = re.compile(r"^(?:@[A-Za-z0-9_]{4,}|[\w.+\-]+@[\w\-]+\.[\w.\-]+|https?://\S+)$")


def guard_llm(v: Verdict) -> Verdict:
    """Проверка ответа модели кодом.
    • «нельзя удалённо», а в тексте ни слова о формате — модель путает «не подходит» с «не удалённо» → unknown;
    • контакт — только @ник, почта или ссылка (модель кладёт туда «[LinkedIn]», «@»)."""
    if v.remote_from_russia == "no" and remote_of(v.item.text or "") == "unknown":
        v.remote_from_russia = "unknown"
    if v.contact and not CONTACT_OK.match(v.contact):
        v.contact = None
    return v


def classify_all(items: list[Item], profile: dict, llm) -> tuple[list[Verdict], dict]:
    """llm — LMStudioClient или None. Если модель падает по ходу — дальше работаем по ключевым словам."""
    verdicts: list[Verdict] = []
    info = {"llm_used": llm is not None, "llm_failed": False, "llm_errors": 0}
    for item in items:
        if item.source == 'linkedin:posts':
            from .sources.linkedin_posts import filter_reason
            verdict = keyword_classify(item)
            reason = filter_reason(item) or prefilter(item)
            if reason:
                verdict.bucket, verdict.drop_reason = 'drop', reason
                if reason in ('нет признаков найма', 'резюме соискателя'):
                    verdict.is_vacancy = False
            else:
                local_profile = dict(profile)
                local_profile['target_roles'] = list(set(profile.get('target_roles', ['product_analyst','data_analyst'])) | {'bi_analyst'})
                verdict = decide(verdict,local_profile)
            if ':' in item.external_id:
                verdict.publication_variant = item.external_id.split(':', 1)[1]
            verdicts.append(verdict)
            continue
        reason = prefilter(item)
        if reason:
            verdicts.append(Verdict(item=item, bucket="drop", drop_reason=reason))
            continue
        v = None
        if llm is not None and not info["llm_failed"]:
            try:
                v = llm.classify(item)
            except LLMUnavailable as e:
                log.error("LLM недоступна, переключаюсь на ключевые слова: %s", e)
                info["llm_failed"] = True
            except Exception as e:
                info["llm_errors"] += 1
                log.warning("Не разобран %s: %s", item.url, e)
            else:
                v = guard_llm(v)
        if v is None:
            v = keyword_classify(item)
        verdicts.append(decide(v, profile))
    return verdicts, info
