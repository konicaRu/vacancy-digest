from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


class SourceError(Exception):
    """Источник не прочитан: сеть, блокировка, изменилась вёрстка. Закладку не двигаем."""


@dataclass
class Item:
    """Сырая единица из источника: пост канала, карточка сайта, блок письма LinkedIn."""
    source: str                     # "tg:nodatanojobs", "site:jabka", "linkedin"
    kind: str                       # telegram | site | linkedin_job | linkedin_post
    external_id: str                # id поста / вакансии внутри источника
    url: str
    text: str
    published_at: Optional[datetime] = None
    hint_title: Optional[str] = None
    links: list[str] = field(default_factory=list)
    anchors: list[tuple[str, str]] = field(default_factory=list)   # (ссылка, текст ссылки)
    blocks: list[tuple[str, str]] = field(default_factory=list)    # цитаты со ссылкой: (текст цитаты, ссылка)
    via: Optional[str] = None       # пришло из подборки этого источника (для статистики и подписи)
    grade_hint: Optional[str] = None  # грейд из заголовка подборки («Junior:», «Подборка Junior/Стажёр …»)
    remote_format: Optional[bool] = None  # проверенный формат карточки; None — обычный разбор текста
    employer: Optional[str] = None      # работодатель из структурированных данных карточки
    original_text: Optional[str] = None # текст каталога до обогащения полной карточкой
    career_site: Optional[str] = None   # пост со страницы работодателя: источник его карьерного сайта («site:magnit»)
    countries: list[str] = field(default_factory=list)  # коды стран из данных карточки («US»), первая — в подписи
    author: Optional[str] = None
    text_complete: bool = True
    discovery_tags: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    """Результат разбора одного Item."""
    item: Item
    is_vacancy: bool = False
    title: str = ""
    company: Optional[str] = None
    role: str = "other"
    grade: str = "unknown"
    remote_from_russia: str = "unknown"   # yes | no | unknown
    salary: Optional[str] = None
    contact: Optional[str] = None
    reason: str = ""
    by_llm: bool = False
    num: int = 0                          # номер в письме (для отметки «Отозвался»)
    bucket: str = "drop"                  # main | unknown_format | network | drop
    drop_reason: str = ""
    also_in: list[str] = field(default_factory=list)
    source_links: list[tuple[str, str]] = field(default_factory=list)
    possible_duplicate: Optional[dict] = None
    duplicate_group: str = ""
    confirmed_identities: list[str] = field(default_factory=list)
    publication_variant: str = ""  # несколько разных вакансий в одном исходном посте


@dataclass
class SourceResult:
    source: str
    items: list[Item] = field(default_factory=list)
    new_bookmark: Optional[str] = None
    error: Optional[str] = None
    warning: Optional[str] = None  # прочитан, но не целиком (упёрлись в лимит страниц) — в письмо жёлтой плашкой
    seen_ids: list[str] = field(default_factory=list)  # старые карточки первого обхода; запомнить после отправки
    stats: dict = field(default_factory=dict)
