"""CareerSpace: robots.txt закрывает поиск, фильтры (адреса с «?») и /api — их не трогаем.

Разрешены /jobs (8 новейших карточек всех профессий) и карточки /job/ID; ID идут подряд, ≈140 новых в день.
Поэтому (решение пользователя 16.12) идём от новейшего ID вниз до первой уже просмотренной карточки
(первый запуск — до карточек старше lookback). В разбор отдаём только должности аналитиков, остальные
запоминаем как просмотренные. Не открывшиеся карточки не запоминаем и называем в предупреждении.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

from ..classify import ROLE_HINT, title_match
from ..models import Item, SourceError, SourceResult

SOURCE = 'site:careerspace'
JOBS = 'https://careerspace.app/jobs'
CARD = 'https://careerspace.app/job/{}'
TIMEOUT = 60  # сайт отвечает рывками: 16.12 /jobs трижды не открылся за 25 с, через 30 с — открылся
# «Гибридный формат работы (офис и удаленно)» — не удалёнка (23.12)
FORMATS = {'Только удаленно': True, 'Только офис': False, 'Гибридный формат': False}

_JS_STRING = r'"((?:[^"\\]|\\.)*)"'


def newest_id(html: str) -> int:
    ids = [int(x) for x in re.findall(r'href="/job/(\d+)"', html)]
    if not ids:
        raise SourceError('на странице /jobs нет карточек вакансий — CareerSpace изменил вёрстку')
    return max(ids)


def _js(html: str, key: str) -> str | None:
    m = re.search(rf'\b{key}:{_JS_STRING}', html)
    return json.loads(f'"{m.group(1)}"') if m else None


def parse_card(html: str, job_id: int) -> Item:
    soup = BeautifulSoup(html, 'html.parser')
    name, published = _js(html, 'job_name'), _js(html, 'published_at')
    if 'jobDetailInfo' not in html or not name or not published:
        raise SourceError(f'карточка {job_id} не распознана — CareerSpace изменил вёрстку')
    title = soup.title.get_text(strip=True) if soup.title else ''
    company = re.search(r'работа в компании (.+?)\.?$', title)
    meta = soup.find('meta', attrs={'name': 'description'})
    summary = (meta.get('content') or '').replace('\xa0', ' ') if meta else ''
    summary = re.sub(r'\s*по данным careerspace\.', '.', summary)
    remote = next((value for label, value in FORMATS.items() if label in summary), None)
    description = BeautifulSoup(_js(html, 'job_description') or '', 'html.parser').get_text('\n', strip=True)
    employer = company.group(1).strip() if company else None
    return Item(SOURCE, 'site', str(job_id), CARD.format(job_id),
                '\n'.join(filter(None, [f'{name} | @{employer or "CareerSpace"}', summary, description])),
                published_at=datetime.fromisoformat(published.replace('Z', '+00:00')),
                hint_title=name, remote_format=remote, employer=employer)


def collect(urls, fetch, is_seen, first_run, lookback_days=2, max_pages=400, profile=None):
    queries = (profile or {}).get('title_queries')
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    items: list[Item] = []
    remembered: list[str] = []
    failed: list[str] = []
    try:
        top = newest_id(fetch(JOBS, timeout=TIMEOUT))
    except Exception as e:
        return SourceResult(SOURCE, error=f'{type(e).__name__}: {e}')
    job_id, opened = top, 0
    while job_id > 0 and not is_seen(SOURCE, str(job_id)):
        if opened >= max_pages:
            break
        opened += 1
        try:
            item = parse_card(fetch(CARD.format(job_id), timeout=TIMEOUT), job_id)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code in (404, 410):
                remembered.append(str(job_id))  # снята или удалена
            else:
                failed.append(str(job_id))
            job_id -= 1
            continue
        except (requests.RequestException, SourceError):
            failed.append(str(job_id))
            job_id -= 1
            continue
        job_id -= 1
        if first_run and item.published_at < cutoff:
            remembered.append(item.external_id)
            break  # ID идут по времени: ниже только старее
        title = item.hint_title or ''
        relevant = not title_match(title, queries) if queries else bool(ROLE_HINT.search(title))
        (items.append(item) if relevant else remembered.append(item.external_id))
    warnings = []
    if failed:
        warnings.append(f'не открылись {len(failed)} карточек (сайт нестабилен): {", ".join(failed[:5])}'
                        + (' …' if len(failed) > 5 else ''))
    if opened >= max_pages and job_id > 0 and not is_seen(SOURCE, str(job_id)) and not first_run:
        warnings.append(f'достигнут лимит {max_pages} карточек за выпуск — более старые новые карточки пропущены')
    if failed and len(failed) == opened:
        return SourceResult(SOURCE, error='; '.join(warnings))
    return SourceResult(SOURCE, items=items, seen_ids=remembered,
                        new_bookmark=datetime.now().isoformat(timespec='seconds'),
                        warning='; '.join(warnings) or None)
