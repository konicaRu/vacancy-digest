"""SuperJob: официальный API (api.superjob.ru). Сайт отвечает программам капчей — его не трогаем.

Ключ приложения — SUPERJOB_API_KEY в secrets.env (регистрация: https://api.superjob.ru/register/).
Ключ уходит только в заголовке X-Api-App-Id, не в адресе: адреса запросов пишутся в лог.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..classify import REMOTE as REMOTE_WORDS
from ..models import Item, SourceError, SourceResult

SOURCE = 'site:superjob'
API = 'https://api.superjob.ru/2.0/vacancies/'
REMOTE = 2  # place_of_work: «Удалённая работа (на дому)»
OFFICE = 1  # place_of_work: «На территории работодателя»
REMOTE_TAG = '81'  # work_format_tag: фильтр сайта «Удалённая работа» (80 — офис, 82 — гибрид); в документации API нет


def _plain(html: str) -> str:
    return BeautifulSoup(html or '', 'html.parser').get_text('\n', strip=True)


def _salary(row: dict) -> str:
    low, high = row.get('payment_from') or 0, row.get('payment_to') or 0
    sign = '₽' if row.get('currency', 'rub') == 'rub' else row.get('currency', '')
    fmt = lambda n: f'{n:,}'.replace(',', ' ')
    if low and high:
        return f'{fmt(low)}–{fmt(high)} {sign}'
    if low or high:
        return f'{"от" if low else "до"} {fmt(low or high)} {sign}'
    return ''


def _item(row: dict, remote_tag: bool = False) -> Item:
    ext_id, title, link = str(row['id']), (row['profession'] or '').strip(), row['link']
    parts = urlsplit(link)
    if not ext_id.isdigit() or not title or parts.scheme != 'https' or parts.hostname not in (
            'www.superjob.ru', 'superjob.ru') and not (parts.hostname or '').endswith('.superjob.ru'):
        raise ValueError('неполная карточка')
    place = row.get('place_of_work') or {}
    town = (row.get('town') or {}).get('title') or ''
    company = (row.get('firm_name') or '').strip() or None
    description = _plain(row.get('vacancyRichText')) or '\n'.join(
        filter(None, (row.get('candidat'), row.get('work'), row.get('compensation'))))
    head = [f'{title} | @{company or "SuperJob"}',
            f'Формат работы: {place.get("title") or "не указан"}' + (f', {town}' if town else ''),
            _salary(row)]
    published = row.get('date_published')
    text = '\n'.join(filter(None, [*head, description]))
    # «На территории работодателя» и ни слова об удалёнке в тексте — офис; «не имеет значения» — решает разбор
    # Выдача с фильтром «Удалённая работа» — удалёнка, даже если place_of_work «на территории» (так у 14 из 16, 17.12)
    fmt = (True if remote_tag or place.get('id') == REMOTE
           else False if place.get('id') == OFFICE and not REMOTE_WORDS.search(text) else None)
    return Item(SOURCE, 'site', ext_id, link, text,
                published_at=datetime.fromtimestamp(published) if isinstance(published, int) else None,
                hint_title=title, remote_format=fmt, employer=company)


def parse_page(text: str, url: str):
    try:
        data = json.loads(text)
        rows, more = data['objects'], data['more']
        if not isinstance(rows, list) or type(more) is not bool:
            raise ValueError('неполная выдача')
        parts = urlsplit(url)
        query = parse_qs(parts.query, keep_blank_values=True)
        remote_tag = any(k.startswith('work_format_tag') and REMOTE_TAG in v for k, v in query.items())
        items = [_item(row, remote_tag) for row in rows]
        next_url = None
        if more and rows:
            query['page'] = [str(int(query.get('page', ['0'])[0]) + 1)]
            next_url = urlunsplit(parts._replace(query=urlencode(query, doseq=True)))
        return items, next_url
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise SourceError('ответ API SuperJob не распознан — проверь формат API') from e


def collect(urls, fetch, is_seen, first_run, lookback_days=14, max_pages=5, profile=None, api_key=None):
    api_key = (os.getenv('SUPERJOB_API_KEY', '') if api_key is None else api_key).strip()
    if not api_key:
        return SourceResult(SOURCE, error='нет ключа SuperJob API — впишите SUPERJOB_API_KEY в secrets.env '
                                          '(ключ выдают на api.superjob.ru/register)')
    headers = {'X-Api-App-Id': api_key}
    cutoff = date.today() - timedelta(days=lookback_days)
    found: dict[str, Item] = {}
    old: list[str] = []
    warnings: list[str] = []
    try:
        for url in urls:
            for _ in range(max_pages):
                items, url = parse_page(fetch(url, headers=headers), url)
                for item in items:
                    if item.external_id in found or item.external_id in old or is_seen(SOURCE, item.external_id):
                        continue
                    if first_run and item.published_at and item.published_at.date() < cutoff:
                        old.append(item.external_id)  # первый запуск: старое запоминаем, но не присылаем
                        continue
                    found[item.external_id] = item
                if not url:
                    break
            else:
                warnings.append(f'достигнут лимит {max_pages} страниц — выдача прочитана не целиком')
    except Exception as e:
        return SourceResult(SOURCE, error=f'{type(e).__name__}: {e}')
    return SourceResult(SOURCE, items=list(found.values()), seen_ids=old,
                        new_bookmark=datetime.now().isoformat(timespec='seconds'),
                        warning='; '.join(dict.fromkeys(warnings)) or None)
