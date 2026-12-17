"""«Работа России» (trudvsem.ru): открытый API opendata.trudvsem.ru, без ключа.

API не сортирует по дате, зато фильтрует по дате изменения (modifiedFrom): берём окно последних дней,
повторы отсекает таблица seen. Отвечает медленно (30–40 с на страницу из 100) — своё время ожидания.
Контакты работодателя (телефоны, почта, контактное лицо) не берём.
Удалёнка — только по типу занятости «Дистанционная»; квотируемые места (для инвалидов и др.) не берём (17.12).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from ..models import Item, SourceError, SourceResult

SOURCE = 'site:trudvsem'
API = 'https://opendata.trudvsem.ru/api/v1/vacancies'
WINDOW_DAYS = 3       # обычный запуск: изменённые за 3 дня (запас на пропущенные утра)
TIMEOUT = 90
REMOTE = 'Дистанционная (удаленная) работа'


def _item(row: dict) -> Item:
    v = row['vacancy']
    ext_id, title, link = v['id'], (v['job-name'] or '').strip(), v['vac_url']
    parts = urlsplit(link)
    if not ext_id or not title or parts.scheme != 'https' or parts.hostname != 'trudvsem.ru':
        raise ValueError('неполная карточка')
    company = ((v.get('company') or {}).get('name') or '').strip() or None
    region = (v.get('region') or {}).get('name')
    skills = ', '.join(s for s in v.get('skills') or [] if isinstance(s, str))
    lines = [f'{title} | @{company or "Работа России"}',
             f'Регион: {region}' if region else '',
             f'Занятость: {v["employment"]}' if v.get('employment') else '',
             f'График: {v["schedule"]}' if v.get('schedule') else '',
             f'Зарплата: {v["salary"]} ₽' if v.get('salary') else '',
             f'Обязанности: {v["duty"]}' if v.get('duty') else '',
             f'Требования: {v["requirements"]}' if v.get('requirements') else '',
             f'Навыки: {skills}' if skills else '',
             f'Условия: {(v.get("term") or {}).get("text")}' if (v.get('term') or {}).get('text') else '']
    modified = v.get('date_modify')
    text = '\n'.join(filter(None, lines))
    # Формат — только структурное поле портала: текст врёт («офис, контакт с клиентами удалённый») — 17.12
    remote = v.get('employment') == REMOTE
    return Item(SOURCE, 'site', ext_id, link, text,
                published_at=datetime.strptime(modified, '%Y-%m-%dT%H:%M:%S%z') if modified else None,
                hint_title=title, remote_format=remote, employer=company)


def _quota(row: dict) -> bool:
    """Квотируемое место: засчитывается работодателю только при найме льготной категории."""
    return bool((row['vacancy'].get('workPlaceType') or {}).get('workPlaceQuota'))


def parse_page(text: str):
    try:
        data = json.loads(text)
        total = data['meta']['total']
        rows = (data.get('results') or {}).get('vacancies') or []
        if not isinstance(total, int) or not isinstance(rows, list):
            raise ValueError('неполная выдача')
        return [_item(row) for row in rows if not _quota(row)], total
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise SourceError('ответ API «Работа России» не распознан — проверь формат opendata.trudvsem.ru') from e


def collect(urls, fetch, is_seen, first_run, lookback_days=14, max_pages=6, profile=None, page_size=100):
    since = datetime.now(timezone.utc) - timedelta(days=lookback_days if first_run else WINDOW_DAYS)
    found: dict[str, Item] = {}
    warnings: list[str] = []
    try:
        for url in urls:
            parts = urlsplit(url)
            query = parse_qs(parts.query)
            query.update(modifiedFrom=[since.strftime('%Y-%m-%dT%H:%M:%SZ')], limit=[str(page_size)])
            for page in range(max_pages):
                query['offset'] = [str(page)]  # offset в этом API — номер страницы
                items, total = parse_page(fetch(urlunsplit(parts._replace(query=urlencode(query, doseq=True))),
                                                timeout=TIMEOUT))
                for item in items:
                    if item.external_id not in found and not is_seen(SOURCE, item.external_id):
                        found[item.external_id] = item
                if not items or (page + 1) * page_size >= total:
                    break
            else:
                warnings.append(f'достигнут лимит {max_pages} страниц по {page_size} — выдача прочитана не целиком')
    except Exception as e:
        return SourceResult(SOURCE, error=f'{type(e).__name__}: {e}')
    return SourceResult(SOURCE, items=list(found.values()),
                        new_bookmark=datetime.now().isoformat(timespec='seconds'),
                        warning='; '.join(warnings) or None)
