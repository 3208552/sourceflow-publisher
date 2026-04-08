from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class SourceDef:
    id: int
    name: str
    url: str
    kind: str
    enabled: bool


@dataclass(slots=True)
class NewsItem:
    external_id: str
    source_id: int
    source_name: str
    source_url: str
    source_kind: str
    title: str
    body: str
    link: str
    published_at: datetime
    media_url: str | None = None
    media_type: str | None = None
    content_type: str = "خبر"
    geography_id: int | None = None
    geography_name: str | None = None
    topic_id: int | None = None
    topic_name: str | None = None
    credibility_label: str = "متوسط"
    credibility_score: int = 50


@dataclass(slots=True)
class StoredNewsItem:
    id: int
    source_id: int
    source_name: str
    source_url: str
    source_kind: str
    title: str
    body: str
    translated_title: str | None
    translated_body: str | None
    link: str
    media_url: str | None
    media_type: str | None
    published_at: datetime
    content_type: str
    geography_id: int | None
    geography_name: str | None
    topic_id: int | None
    topic_name: str | None
    credibility_label: str
    credibility_score: int


@dataclass(slots=True)
class FilteredPage:
    items: list[StoredNewsItem]
    offset: int
    has_prev: bool
    has_next: bool


@dataclass(slots=True)
class TaxonomyItem:
    id: int
    name: str
