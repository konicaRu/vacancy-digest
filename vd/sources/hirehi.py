"""HireHi (hirehi.ru): агрегатор IT-вакансий, открытые страницы удалёнки по ролям (решение пользователя 02.12).

MCP и API HireHi — только в платной подписке PRO, их не используем. Читаем публичные списки
(`/remote-<роль>-jobs?page=N`, robots.txt их разрешает) и карточки новых подходящих вакансий.
Источник вакансии виден по кнопке отклика: «Отклик на hh» → ссылка на hh.ru, такие отсеивает общее правило.
Страна удалёнки — `applicantLocationRequirements` в JobPosting: Россия → удалёнка из РФ; другая страна —
показываем строкой в тексте, решает общий разбор.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..models import Item, SourceError
from . import career

SOURCE = 'site:hirehi'
CARD = re.compile(r'/[a-z0-9-]+/[a-z0-9-]+-(\d+)')
PAGE_DAYS = 4  # список «новые сверху»: страница, дошедшая до постов старше 4 дней, — последняя нужная
RUSSIA = re.compile(r'^(russia|russian federation|россия|рф)$', re.I)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(el) -> str:
    return ' '.join(el.get_text(' ').split()) if el else ''


def parse_page(html: str, url: str):
    soup = BeautifulSoup(html, 'html.parser')
    items = []
    for card in soup.select('a.job-card[href]'):
        match = CARD.fullmatch(card['href'])
        title = _text(card.select_one('.job-title'))
        if not match or not title:
            raise SourceError('карточка HireHi неполная — проверь вёрстку сайта')
        company = _text(card.select_one('.job-company-name-text'))
        tags = [_text(t) for t in card.select('.job-tag')]
        salary = _text(card.select_one('.job-salary-value'))
        date = card.select_one('.job-published-date')
        lines = [f'{title} | @{company}' if company else title, *tags]
        if salary and salary != 'зп не указана':
            lines.append(salary)
        items.append(Item(SOURCE, 'site', match.group(1), urljoin(url, card['href']), '\n'.join(lines),
                          hint_title=title, employer=company or None,
                          published_at=career.parse_date(date.get('data-date') if date else None),
                          remote_format=True if card.select_one('.format-remote-rf') else None))
    if not items:
        raise SourceError('список HireHi не распознан — проверь ссылку или вёрстку сайта')
    nxt = soup.select_one('a.listing-pagination__link--next[href]')
    oldest = items[-1].published_at
    if oldest and oldest < _now() - timedelta(days=PAGE_DAYS):
        nxt = None  # дальше — то, что прочитано в прошлых выпусках
    return list({i.external_id: i for i in items}.values()), urljoin(url, nxt['href']) if nxt else None


def parse_detail(html: str, item: Item) -> Item:
    soup = BeautifulSoup(html, 'html.parser')
    posting = career.job_posting(soup)
    title = ' '.join(str(posting.get('title', '')).split())
    if not title or title.casefold() != item.hint_title.casefold():
        raise SourceError('карточка HireHi не распознана — проверь вёрстку сайта')
    extra = []
    country = ((posting.get('applicantLocationRequirements') or {}).get('name') or '').strip()
    if posting.get('jobLocationType') == 'TELECOMMUTE' and country:
        if RUSSIA.match(country):
            item.remote_format = True
        else:
            extra.append(f'Удалённо: только {country} (по данным HireHi)')
    if 'на hh' in _text(soup.select_one('.sidebar-apply-btn')):
        item.links.append('https://hh.ru/')  # вакансия с hh.ru: общее правило «на hh откликаюсь сам»
    description = BeautifulSoup(str(posting.get('description') or '').replace('\n', '<br>'), 'html.parser')
    return career.add_detail(item, [description], extra='\n'.join(extra), published=posting.get('datePosted'))


def collect(urls, fetch, is_seen, first_run, lookback_days=14, max_pages=2, profile=None):
    return career.collect(SOURCE, urls, fetch, is_seen, first_run, parse_page, parse_detail,
                          lookback_days, max_pages, profile)
