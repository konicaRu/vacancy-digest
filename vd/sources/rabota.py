"""Работа.ру: внутренний поиск сайта (тот же запрос, что делает страница поиска; разрешено пользователем 16.12).

Публичная страница поиска без фильтра «удалённо» не зависит от запроса и не листается, поэтому читаем
POST api.rabota.ru/v5/vacancies/search.json. Только чтение, по всей России (region_id: None), сначала новые.
Адрес в config.yaml — API?query=…[&remote=1]; remote=1 добавляет фильтр «Удалённая работа» (schedule_ids 6),
и такие вакансии считаются удалёнными; остальные проверяет обычный разбор текста.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from ..classify import REMOTE as REMOTE_WORDS
from ..models import Item, SourceError, SourceResult

SOURCE = 'site:rabota'
API = 'https://api.rabota.ru/v5/vacancies/search.json'
REMOTE_SCHEDULE = 6


def _salary(value: dict | None) -> str:
    value = value or {}
    low, high = value.get('from') or 0, value.get('to') or 0
    fmt = lambda n: f'{n:,}'.replace(',', ' ')
    if low and high:
        return f'{fmt(low)}–{fmt(high)} ₽'
    if low or high:
        return f'{"от" if low else "до"} {fmt(low or high)} ₽'
    return ''


def _item(row: dict, remote: bool) -> Item:
    ext_id, title = str(row['id']), (row['title'] or '').strip()
    if not ext_id.isdigit() or not title:
        raise ValueError('неполная карточка')
    company = ((row.get('company') or {}).get('name') or '').strip() or None
    towns = list(dict.fromkeys(((p.get('region') or {}).get('name') or '') for p in row.get('places') or []))
    description = BeautifulSoup(row.get('description') or '', 'html.parser').get_text('\n', strip=True)
    head = [f'{title} | @{company or "Работа.ру"}', 'Город: ' + ', '.join(filter(None, towns)) if any(towns) else '',
            'Формат работы: удалённая работа' if remote else '', _salary(row.get('salary'))]
    published = row.get('modified_date')
    text = '\n'.join(filter(None, [*head, description]))
    # без фильтра «Удалённая работа» и без удалёнки в тексте — офис (иначе всё уходит в «уточнить»)
    fmt = True if remote else (None if REMOTE_WORDS.search(text) else False)
    return Item(SOURCE, 'site', ext_id, f'https://www.rabota.ru/vacancy/{ext_id}/', text,
                published_at=datetime.strptime(published, '%Y-%m-%dT%H:%M:%S%z') if published else None,
                hint_title=title, remote_format=fmt, employer=company)


def parse_page(text: str, remote: bool):
    try:
        data = json.loads(text)['response']
        rows, total = data['vacancies'], data['total']
        if not isinstance(rows, list) or not isinstance(total, int):
            raise ValueError('неполная выдача')
        return [_item(row, remote) for row in rows], total
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise SourceError('ответ поиска Работа.ру не распознан — сайт мог изменить формат') from e


def collect(urls, fetch, is_seen, first_run, lookback_days=14, max_pages=5, profile=None, page_size=20):
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    found: dict[str, Item] = {}
    old: list[str] = []
    warnings: list[str] = []
    try:
        for url in urls:
            params = parse_qs(urlsplit(url).query)
            query, remote = params.get('query', [''])[0], params.get('remote', ['0'])[0] == '1'
            for page in range(max_pages):
                request = {'query': query, 'limit': page_size, 'offset': page * page_size,
                           'sort': {'field': 'date', 'direction': 'desc'}, 'location': {'region_id': None}}
                if remote:
                    request['filters'] = {'schedule_ids': [REMOTE_SCHEDULE]}
                items, total = parse_page(fetch(API, json={'request': request}), remote)
                for item in items:
                    if item.external_id in found or item.external_id in old or is_seen(SOURCE, item.external_id):
                        continue
                    if first_run and item.published_at and item.published_at < cutoff:
                        old.append(item.external_id)  # первый запуск: старое запоминаем, но не присылаем
                        continue
                    found[item.external_id] = item
                if not items or (page + 1) * page_size >= total:
                    break
            else:
                warnings.append(f'«{query}»: достигнут лимит {max_pages} страниц — выдача прочитана не целиком')
    except Exception as e:
        return SourceResult(SOURCE, error=f'{type(e).__name__}: {e}')
    return SourceResult(SOURCE, items=list(found.values()), seen_ids=old,
                        new_bookmark=datetime.now().isoformat(timespec='seconds'),
                        warning='; '.join(warnings) or None)
