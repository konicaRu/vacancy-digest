"""Подтверждённые связи публикаций и осторожные предположения, без записи состояния."""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from urllib.parse import parse_qsl, urlparse

from .classify import canonical_url, dedup, dedup_key, norm, remote_of, _same_vacancy
from .models import Verdict

VERSION = 'conservative-v1'

log = logging.getLogger('digest')


def identity(url: str) -> str:
    """Только конкретная карточка/ID. Общие формы, контакты и агрегаторы исключены."""
    p = urlparse(canonical_url(url))
    host = (p.hostname or '').lower().removeprefix('www.')
    if p.scheme not in ('http', 'https') or host in ('t.me', 'telegram.me', 'jabka.work', 'youngjunior.ru'):
        return ''
    if p.username or p.password:
        return ''
    path = p.path.rstrip('/')
    route = re.search(r'/(?:jobs?|vacanc(?:y|ies)|positions|requisitions)(?:/|$)', path, re.I)
    if not route:
        return ''
    tail = path[route.end():].strip('/')
    if any(segment.lower() in ('page', 'search', 'filter', 'filters', 'category', 'categories',
                               'apply', 'application', 'list', 'all') for segment in tail.split('/')):
        return ''
    query = parse_qsl(p.query, keep_blank_values=True)
    if any(k.lower() in ('page', 'offset', 'search', 'q', 'filter', 'category') for k, _ in query):
        return ''
    ids = [(k.lower(), v) for k, v in query
           if k.lower() in ('jobid', 'job_id', 'vacancyid', 'vacancy_id', 'gh_jid', 'requisitionid')
           or (k.lower() == 'id' and not tail)]
    if len(ids) > 1:
        return ''
    if len(ids) == 1 and ids[0][1]:
        return host + ':' + p.path.rstrip('/') + '?' + p.query
    if re.search(r'/(?:jobs?|vacanc(?:y|ies)|positions|requisitions)/(?:[^/]+/)*[^/]*\d[^/]*$', path, re.I):
        return host + ':' + path + ('?' + p.query if p.query else '')
    return ''


def identities(v: Verdict) -> set[str]:
    urls = [v.item.url, *v.item.links]
    if v.contact and v.contact.startswith('http'):
        urls.append(v.contact)
    # LLM-invented contacts must not establish identity: only URLs present in the input.
    return set(v.confirmed_identities) | {key for url in urls if (url != v.contact or url in [v.item.url, *v.item.links])
                                         if (key := identity(url))}


def publication_key(v: Verdict) -> str:
    raw = '\n'.join((v.item.source, v.item.external_id, canonical_url(v.item.url), v.publication_variant))
    return hashlib.sha256(raw.encode()).hexdigest()


def _date(value):
    return datetime.fromisoformat(value).replace(tzinfo=None) if value else None


def _title_context(title):
    words = norm(title).split()
    generic = {'аналитик', 'аналитика', 'данных', 'data', 'analyst', 'для', 'в', 'по', 'команды',
               'команду', 'команда', 'senior', 'middle', 'junior', 'ведущий', 'старший'}
    return {w for w in words if w not in generic}


_CONDITIONS = re.compile(r'условия(?:\s+работы)?\s*(?::|\n|$)|что мы предлагаем|работа у нас|мы предлагаем|benefits|what we offer',
                         re.I)


def _content(text):
    # Conditions and promotional tails are shared by many unrelated vacancies.
    text = _CONDITIONS.split(text, maxsplit=1)[0]
    return {w for w in norm(text).split() if len(w) > 3 and w not in
            {'удаленно', 'работа', 'обучение', 'аналитик', 'данных', 'команда', 'требования', 'задачи'}}


def _semantic(a, b):
    if not a.get('company') or norm(a['company']) != norm(b.get('company')):
        return ''
    if a.get('identity') and b.get('identity') and a['identity'] != b['identity']:
        return ''
    ga, gb = a.get('grade', 'unknown'), b.get('grade', 'unknown')
    if ga != 'unknown' and gb != 'unknown' and ga != gb:
        return ''
    ca, cb = _title_context(a['title']), _title_context(b['title'])
    if not ca or ca != cb:
        return ''
    ta, tb = _content(a.get('text', '')), _content(b.get('text', ''))
    common = len(ta & tb)
    if common >= 12 and common / max(min(len(ta), len(tb)), 1) >= .5:
        return 'Совпадают работодатель, направление команды и содержательная часть описания'
    return ''


def _title_stems(title):
    """Слова должности без служебных слов, грейда и окончаний: «коммерческая» = «коммерческой»."""
    skip = {'для', 'в', 'по', 'на', 'и', 'команду', 'команда', 'команды',
            'senior', 'middle', 'junior', 'ведущий', 'старший'}
    return {w[:6] for w in norm(title).split() if w not in skip}


def _on_career_site(v, row):
    """Пост со страницы работодателя в LinkedIn — та же вакансия, что карточка его карьерного сайта (22.12)."""
    if not v.item.career_site or row.get('source') != v.item.career_site:
        return False
    grade = row.get('grade', 'unknown')
    if v.grade != 'unknown' and grade != 'unknown' and v.grade != grade:
        return False
    stems = _title_stems(v.title)
    if not stems or stems != _title_stems(row.get('title') or ''):
        return False
    if _title_context(v.title) - {'продуктовый', 'продуктового', 'product', 'bi', 'системный', 'бизнес'}:
        return True
    # Общее название («Аналитик данных») бывает у разных команд — нужно ещё и то же описание.
    ours, theirs = _content(v.item.text), _content(row.get('text') or '')
    common = len(ours & theirs)
    return common >= 12 and common / max(min(len(ours), len(theirs)), 1) >= .5


# --- Повторы (22.12, просьба пользователя): тот же текст или та же компания с той же должностью ---
SAME_TEXT = .6            # доля общих троек слов от более короткого текста
MIN_SHINGLES = 25         # короче — не сравниваем: «Ищем аналитика, пишите в личку» есть у всех
GENERAL_TITLE_DAYS = 7    # «Аналитик данных» без команды: через неделю это может быть уже другая вакансия
_TAIL = re.compile(r'Контекст \(пост-подборка|Понравилась вакансия', re.I)   # подборка и подвал канала
_NOT_COMPANY = {'', 'confidential', 'nda', 'getit', 'linkedin', 'talent move', 'remote company'}
_COMPANY_ALIAS = {'magnit': 'магнит', 'aviasales': 'авиасейлс', 'avito': 'авито'}
_GENERAL = set("""аналитик аналитика аналитику data analyst дата product продуктовый продуктовая продуктового системный
системного бизнес business system bi senior middle junior lead старший ведущий главный для в во по и с на the of for in
sql python ab a b удаленно remote вакансия""".split())


def _words(text):
    text = re.sub(r'https?://\S+|#\w+|[^\w\s]', ' ', _TAIL.split(text or '')[0].lower().replace('ё', 'е'))
    return text.split()


@lru_cache(maxsize=20000)
def _shingles(text):
    words = _words(_CONDITIONS.split(text, maxsplit=1)[0])
    return frozenset(zip(words, words[1:], words[2:]))


@lru_cache(maxsize=20000)
def _intro(text):
    return ' ' + ' '.join(_words(text)[:60]) + ' '


def _company(name):
    name = norm(name)
    if name in _NOT_COMPANY:
        return ''
    name = re.sub(r'\s+(?:tech|тех|omni|group)$', '', name)
    return _COMPANY_ALIAS.get(name, name)


def _position(title, company):
    """(вид аналитика, слова о команде) — «Senior Data Analyst в Wisebits» = («d», пусто)."""
    title = norm(title)
    for word in norm(company).split():
        title = re.sub(rf'\b{re.escape(word)}\b', ' ', title)
    kind = ''.join(k for k, pattern in (('p', r'product|продукт'), ('d', r'data|данны|дата'), ('b', r'\bbi\b'),
                                        ('s', r'систем|system'), ('z', r'бизнес|business')) if re.search(pattern, title))
    return kind, frozenset(w[:6] for w in title.split() if w not in _GENERAL
                           and not w.startswith(('данны', 'аналитик', 'продуктов', 'системн')))


def _repeat(row, other, days):
    """Почему row повторяет other, или ''. days — сколько дней назад other был в письме."""
    if canonical_url(row['url']) == canonical_url(other.get('url')):
        return ''  # одна публикация: этим занимаются точные правила
    ours = row.get('identity')
    for theirs in (other.get('identity'), other.get('covered_identity')):
        if ours and theirs and ours != theirs and ours.split(':', 1)[0] == theirs.split(':', 1)[0]:
            return ''  # разные карточки одного сайта, в том числе через копию на агрегаторе
    grades = {row.get('grade', 'unknown'), other.get('grade', 'unknown')} - {'unknown', None}
    if len(grades) > 1:
        return ''
    a, b = _shingles(row.get('text') or ''), _shingles(other.get('text') or '')
    size = min(len(a), len(b))
    if size >= MIN_SHINGLES and len(a & b) / size >= SAME_TEXT:
        return f'совпадает текст ({len(a & b) / size:.0%})'
    ca, cb = _company(row.get('company')), _company(other.get('company'))
    if ca and cb:
        same = ca == cb
    else:  # компания указана только у одной — должна быть названа в начале текста другой
        name, text = (ca, other.get('text')) if ca else (cb, row.get('text'))
        same = len(name) > 3 and f' {name} ' in _intro(text or '')
    if not same:
        return ''
    kind, team = _position(row['title'], row.get('company') or other.get('company'))
    if (kind, team) != _position(other.get('title') or '', other.get('company') or row.get('company')):
        return ''
    if not team and (not kind or days > GENERAL_TITLE_DAYS):
        return ''
    return f'та же компания и должность ({ca or cb})'


def _find_repeat(row, history, now, days):
    """(строка архива, причина): повтор того, что было в письме за последние days дней."""
    for h in history:
        sent = _date(h.get('reported_at') or h.get('covered_at'))
        if not sent or sent < now - timedelta(days=days):
            continue
        reason = _repeat(row, h, (now - sent).days)
        if reason:
            return h, reason
    return None, ''


def _hide_repeats(visible, history, now, days):
    """Последняя сверка перед письмом: повторы убираются, причина — в архиве (repeat) и в logs/run.log."""
    kept = []
    for v, row in visible:
        other, reason = _find_repeat(row, history, now, days)
        if other:
            # Дата письма с оригиналом: следующий повтор узнаем и по этой публикации, а срок не растёт.
            row['covered_at'] = other.get('reported_at') or other.get('covered_at')
            v.bucket, v.drop_reason = 'drop', 'уже присылал раньше'
        else:
            twin, other, reason = next(((k, r, why) for k, r in kept if (why := _repeat(row, r, 0))), (None, None, ''))
            if not twin:
                kept.append((v, row))
                continue
            row['covered_at'] = now.isoformat(timespec='seconds')
            twin.source_links.extend(link for link in v.source_links if link not in twin.source_links)
            if v.item.source != twin.item.source and v.item.source not in twin.also_in:
                twin.also_in.append(v.item.source)
            v.bucket, v.drop_reason = 'drop', 'дубль из другого источника'
        row['covered_identity'] = other.get('identity') or other.get('covered_identity') or ''
        row['repeat'] = dict(key=other['key'], url=other['url'], why=reason)
        log.info('Повтор не показан: «%s» (%s) = «%s» (%s) — %s', v.title, v.item.source,
                 other['title'], other['source'], reason)


def _recent(row, now, days):
    sent = _date(row.get('reported_at'))
    return row.get('status') in ('applied', 'reviewed') or bool(sent and sent >= now - timedelta(days=days))


def _format_restriction(v):
    return (v.is_vacancy and v.remote_from_russia == 'no' and bool(identity(v.item.url))
            and remote_of(v.item.text, v.item.remote_format) == 'no')


def analyze(verdicts: list[Verdict], history: list[dict], now: datetime, exact_days: int = 30,
            permanent_confirmed: bool = False) -> list[dict]:
    """Изменяет только verdicts; возвращает пакет для атомарной записи после отправки."""
    now = now.replace(tzinfo=None)
    candidates = [v for v in verdicts if v.bucket != 'drop' or _format_restriction(v)]
    posts = {}
    for v in candidates:
        v.confirmed_identities = []
        posts.setdefault((v.item.source, v.item.external_id, canonical_url(v.item.url)), []).append(v)
    for members in posts.values():
        signatures = {(tuple(sorted(identities(v))), norm(v.title), norm(v.company)) for v in members}
        if len(signatures) > 1:
            for v in members:
                signature = '\n'.join([*sorted(identities(v)), norm(v.title), norm(v.company)])
                v.publication_variant = hashlib.sha256(signature.encode()).hexdigest()[:16]
    rows = []
    for v in candidates:
        if v.item.employer:
            v.company = v.item.employer
        elif not v.company and any((urlparse(u).hostname or '') == 'career.avito.com' for u in v.item.links):
            v.company = 'Авито'
        keys = identities(v)
        key = publication_key(v)
        v.possible_duplicate = None
        v.source_links = [(v.item.source, v.item.url)]
        v.duplicate_group = 'vacancy:' + key
        rows.append(dict(key=key, entity_id=v.duplicate_group, identity=next(iter(keys)) if len(keys) == 1 else '',
                         ambiguous=len(keys) > 1, title=v.title, company=v.company, grade=v.grade,
                         text=v.item.text, url=v.item.url, source=v.item.source,
                         original_text=v.item.original_text or v.item.text,
                         team=' '.join(sorted(_title_context(v.title))),
                         format_restriction=bool(_format_restriction(v)),
                         observed_at=now.isoformat(timespec='seconds'),
                         external_id=v.item.external_id, links=v.item.links,
                         published_at=v.item.published_at.isoformat() if v.item.published_at else None,
                         first_seen=now.isoformat(timespec='seconds'), ledger_key=dedup_key(v), suggestion=None))
    pairs = sorted(zip(candidates, rows), key=lambda pair: (
        0 if pair[1]['format_restriction'] else 1,
        0 if identity(pair[0].item.url) else 1, -len(pair[0].item.text), pair[1]['key']))
    kept = []
    for v, row in pairs:
        matches = [h for h in history if (row['identity'] and h.get('identity') == row['identity'])
                   or (canonical_url(h.get('url')) == canonical_url(row['url'])
                       and _same_vacancy(v, norm(h.get('title')), norm(h.get('company')),
                                         h.get('url'), h.get('source'), archived=h))
                   or _on_career_site(v, h)]
        on_site = [h for h in matches if _on_career_site(v, h)]
        entity_ids = {h['entity_id'] for h in matches}
        # Reuse an archived entity even when a normal delivery has aged out of suppression.
        if len(entity_ids) == 1:
            v.duplicate_group = row['entity_id'] = next(iter(entity_ids))
            row['first_seen'] = min([row['first_seen'], *(h['first_seen'] for h in matches)])
        twin = next(((k, r) for k, r in kept if (row['identity'] and r['identity'] == row['identity'])
                     or _on_career_site(v, r)), None)
        if twin:
            k, r = twin
            v.duplicate_group = row['entity_id'] = r['entity_id']
            row['first_seen'] = r['first_seen']
            k.source_links.extend(v.source_links)
            if v.item.source != k.item.source and v.item.source not in k.also_in:
                k.also_in.append(v.item.source)
            if v.bucket == 'unknown_format' and k.bucket == 'main':
                k.bucket, k.remote_from_russia = 'unknown_format', 'unknown'
            v.bucket, v.drop_reason = 'drop', ('источник вакансии запрещает удалёнку из РФ'
                                             if r['format_restriction'] else 'дубль по исходной вакансии')
        elif (on_site and all(h.get('format_restriction') for h in on_site)) or any(
                h.get('format_restriction') and _date(h.get('observed_at'))
                and _date(h['observed_at']) >= now - timedelta(days=exact_days) for h in matches):
            v.bucket, v.drop_reason = 'drop', 'источник вакансии запрещает удалёнку из РФ'
        elif on_site or any(_recent(h, now, exact_days) or (permanent_confirmed and h.get('reported_at')) for h in matches):
            v.bucket, v.drop_reason = 'drop', 'уже присылал раньше'
        else:
            kept.append((v, row))
    recent = [h for h in history if _recent(h, now, exact_days)]
    dedup(verdicts, recent)
    # Existing exact-title/URL rules may establish a group as well; never lose suppressed publications.
    redirects = {}
    for v, row in pairs:
        if v.drop_reason == 'уже присылал раньше' and row['entity_id'] == 'vacancy:' + row['key']:
            previous = next((h for h in recent if _same_vacancy(
                v, norm(h.get('title')), norm(h.get('company')), h.get('url'), h.get('source'), archived=h)), None)
            if previous:
                v.duplicate_group = previous['entity_id']
                row['first_seen'] = min(row['first_seen'], previous['first_seen'])
        if row['entity_id'] != v.duplicate_group:
            redirects[row['entity_id']] = v.duplicate_group
    for v, row in pairs:
        entity = v.duplicate_group
        visited = set()
        while entity in redirects and entity not in visited:
            visited.add(entity)
            entity = redirects[entity]
        row['entity_id'] = v.duplicate_group = entity
    group_ids = {}
    for _, row in pairs:
        if row['identity']:
            group_ids.setdefault(row['entity_id'], set()).add(row['identity'])
    for _, row in pairs:
        known = group_ids.get(row['entity_id'], set())
        if len(known) == 1:
            row['identity'] = next(iter(known))
        elif len(known) > 1:
            row['ambiguous'] = True
    _hide_repeats([(v, r) for v, r in pairs if v.bucket != 'drop'], history, now, exact_days)
    visible = [(v, r) for v, r in pairs if v.bucket != 'drop']
    for index, (v, row) in enumerate(visible):
        if row['ambiguous']:
            continue
        options = [(h, False) for h in history if not h.get('ambiguous')
                   and _date(h.get('first_seen')) and _date(h['first_seen']) >= now - timedelta(days=10)
                   and h['entity_id'] != row['entity_id']]
        options += [(r, True) for _, r in visible[:index] if not r['ambiguous']]
        for other, current in options:
            reason = _semantic(row, other)
            if reason:
                suggestion = dict(key=other['key'], url=other['url'], title=other['title'],
                                  source=other['source'], date=other.get('reported_at') or other['first_seen'],
                                  current=current, reason=reason, version=VERSION)
                v.possible_duplicate = row['suggestion'] = suggestion
                break
    return rows
