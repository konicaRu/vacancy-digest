"""ГородРабот (gorodrabot.ru): агрегатор, страницы поиска «удалённый …аналитик» по всей России (решение 18.12).

robots.txt разрешает поиск, но закрывает листание (p=), сортировку (sort=) и карточки (/advert) — читаем только
первую страницу каждого поиска, карточки не открываем (ссылка в письме ведёт на /advert — её открывает человек).
Одна вакансия на странице повторяется по 20 городам: склеиваем копии, id — заголовок + компания, чтобы завтра
та же вакансия с другим городом наверху не пришла как новая. С VM (не РФ) сайт отвечает «VPN detected».
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from ..models import Item, SourceError, SourceResult

SOURCE = 'site:gorodrabot'
UNITS = (('минут', timedelta(minutes=1)), ('час', timedelta(hours=1)), ('дн', timedelta(days=1)),
         ('день', timedelta(days=1)), ('недел', timedelta(weeks=1)), ('месяц', timedelta(days=30)))


def _clean(node) -> str:
    return re.sub(r'\s+', ' ', node.get_text(' ', strip=True)).strip() if node else ''


def ago(text: str, now: datetime) -> datetime | None:
    """«3 часа назад», «вчера», «месяц назад» → примерное время размещения; непонятное — None."""
    text = text.strip().lower()
    if text.startswith('вчера'):
        return now - timedelta(days=1)
    m = re.match(r'(\d+)?\s*([а-я]+)\s+назад', text)
    if not m:
        return None
    for stem, unit in UNITS:
        if m.group(2).startswith(stem):
            return now - unit * int(m.group(1) or 1)
    return None


def parse_page(html: str, now: datetime) -> list[Item]:
    soup = BeautifulSoup(html, 'html.parser')
    cards = soup.select('div.vacancy.snippet')
    if not cards:
        if 'ничего не найдено' in soup.get_text(' ').lower():
            return []
        raise SourceError('страница поиска ГородРабот не распознана — проверь разметку gorodrabot.ru')
    found: dict[str, Item] = {}
    cities: dict[str, list[str]] = {}
    for card in cards:
        link = card.select_one('a.snippet__title-link')
        title = _clean(link)
        url = link.get('href', '') if link else ''
        if not title or not url.startswith('https://gorodrabot.ru/advert/'):
            raise SourceError('карточка ГородРабот без заголовка или ссылки — проверь разметку')
        company = _clean(card.select_one('.snippet__meta-item_company')) or None
        city = _clean(card.select_one('.snippet__meta-item_location'))
        key = hashlib.sha1(f'{title.lower()}|{(company or "").lower()}'.encode()).hexdigest()[:16]
        if key in found:
            if city and city not in cities[key]:
                cities[key].append(city)
            continue
        cities[key] = [city] if city else []
        source = card.select_one('.snippet__source')
        origin = _clean(source.select_one('.snippet__source-title')) if source else ''
        posted = ago(source.find(string=True, recursive=False) or '', now) if source else None
        salary = ' '.join(_clean(s) for s in card.select('.snippet__body .snippet__salary'))
        found[key] = Item(SOURCE, 'site', key, url, '', published_at=posted, hint_title=title, employer=company,
                          remote_format=card.select_one('.snippet__badge_remote') is not None)
        found[key].text = '\n'.join(filter(None, [
            f'{title} | @{company or "ГородРабот"}', salary,
            'Формат: удалённая работа' if found[key].remote_format else '',
            _clean(card.select_one('.snippet__desc')).strip(' .'),
            f'Источник: {origin}' if origin else '']))
    for key, item in found.items():
        if cities[key]:
            item.text += '\nГорода: ' + ', '.join(cities[key])
    return list(found.values())


def collect(urls, fetch, is_seen, first_run, lookback_days=14, max_pages=1, profile=None):
    now = datetime.now()
    cutoff = now - timedelta(days=lookback_days)
    found: dict[str, Item] = {}
    old: list[str] = []
    try:
        for url in urls:
            for item in parse_page(fetch(url), now):
                if item.external_id in found or item.external_id in old or is_seen(SOURCE, item.external_id):
                    continue
                if first_run and item.published_at and item.published_at < cutoff:
                    old.append(item.external_id)  # первый запуск: старое запоминаем, но не присылаем
                    continue
                found[item.external_id] = item
    except Exception as e:
        return SourceResult(SOURCE, error=f'{type(e).__name__}: {e}')
    return SourceResult(SOURCE, items=list(found.values()), seen_ids=old,
                        new_bookmark=now.isoformat(timespec='seconds'))
