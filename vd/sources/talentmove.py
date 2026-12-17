"""Talent-move (WordPress-агрегатор IT-вакансий): категория «Аналитика» и карточки вакансий.

robots.txt запрещает адреса с «?» и /search, поэтому листаем /job-category/analytics/page/N/ (по 20 карточек,
сначала новые). Дата — из адреса карточки (…-ДДММГГ-ID/). Формат «Офис» → не удалёнка; «Полностью удаленно»
бывает из любой страны — решает обычный разбор. Листаем, пока на странице нет карточек старше 4 дней. Карточки сайт отдаёт без charset: requests читает их как latin-1.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from ..models import Item, SourceError
from . import career

SOURCE = 'site:talentmove'
START = 'https://talent-move.ru/job-category/analytics/'
WINDOW_DAYS = 4  # дальше страниц не листаем: запуски ежедневные, старше — уже видели
CARD = re.compile(r'^https://talent-move\.ru/jobs/[a-z0-9-]*?-(\d{6})-(\d+)/$')


def _utf8(html: str) -> str:
    try:
        return html.encode('latin-1').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return html  # уже правильный текст


def parse_page(html: str, url: str):
    soup = BeautifulSoup(_utf8(html), 'html.parser')
    grid = soup.select_one('.archive-grid--job')
    if grid is None:
        raise SourceError('страница категории Talent-move не распознана — проверь вёрстку сайта')
    items = []
    for card in grid.select('article.card-job'):
        link = card.select_one('a.card-job__link')
        m = CARD.match(link.get('href', '') if link else '')
        title = link.get_text(strip=True) if link else ''
        if not m or not title:
            raise SourceError('карточка Talent-move не распознана — проверь вёрстку сайта')
        company_el = card.select_one('.card-job__company')
        company = company_el.get_text(strip=True).lstrip('@').strip() if company_el else None
        places = [f.get_text(strip=True) for f in card.select('.card-job__feature--location')]
        formats = [f.get_text(strip=True) for f in card.select('.card-job__feature--format')]
        tags = [t.get_text(strip=True) for t in card.select('.job-tags__tag')]
        lines = [f'{title} | @{company or "Talent-move"}', 'Локация: ' + ', '.join(places) if places else '',
                 'Формат: ' + ', '.join(formats) if formats else '', 'Теги: ' + ', '.join(tags) if tags else '']
        items.append(Item(SOURCE, 'site', m.group(2), m.group(0), '\n'.join(filter(None, lines)),
                          published_at=datetime.strptime(m.group(1), '%d%m%y'), hint_title=title,
                          remote_format=False if formats == ['Офис'] else None, employer=company or None))
    if not items:
        return [], None
    if min(i.published_at for i in items) < datetime.now() - timedelta(days=WINDOW_DAYS):
        return items, None  # дошли до карточек, которые прошлые выпуски уже прочитали
    page = re.search(r'/page/(\d+)/$', url)
    return items, f'{START}page/{int(page.group(1)) + 1 if page else 2}/'


def parse_detail(html: str, item: Item) -> Item:
    soup = BeautifulSoup(_utf8(html), 'html.parser')
    posting = career.job_posting(soup)
    body = soup.select_one('article.type-job')
    if not posting or body is None:
        raise SourceError('карточка Talent-move не распознана — проверь вёрстку сайта')
    for el in body.select('.job-source, .related-jobs, script, style'):
        el.decompose()
    org = posting.get('hiringOrganization') or {}
    item.employer = item.employer or (org.get('name') if isinstance(org, dict) else None) or None
    fmt = posting.get('jobLocationType')
    item.published_at = None  # точная дата — из JobPosting
    return career.add_detail(item, [body], extra=f'Формат: {fmt}' if fmt else '', published=posting.get('datePosted'))


def collect(urls, fetch, is_seen, first_run, lookback_days=3, max_pages=5, profile=None):
    return career.collect(SOURCE, urls, fetch, is_seen, first_run, parse_page, parse_detail,
                          lookback_days, max_pages, profile)
