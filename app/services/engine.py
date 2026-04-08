from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from app.config import (
    AppConfig,
    DEFAULT_CONTENT_TYPES,
    SOURCE_CREDIBILITY_MAP,
)
from app.db import Database
from app.models import FilteredPage, NewsItem, StoredNewsItem, TaxonomyItem
from app.services.nlp import PersianLanguageService, infer_content_type
from app.services.pdf_export import build_news_pdf, build_single_item_pdf
from app.sources import SourceCollector
from app.utils import clean_fa_text, clip_words

logger = logging.getLogger(__name__)


_GEO_KEYWORDS: dict[str, list[str]] = {
    "ایران": ["iran", "tehran", "tehran", "ایران", "تهران"],
    "اسرائیل": ["israel", "idf", "تل آویو", "اسرائیل"],
    "یمن": ["yemen", "yemeni", "یمن", "صنعا", "houthi"],
    "روسیه و اوکراین": ["ukraine", "russia", "روسیه", "اوکراین", "moscow", "kyiv"],
    "چین": ["china", "beijing", "چین", "پکن"],
    "هند و پاکستان": ["india", "pakistan", "هند", "پاکستان", "کشمیر"],
    "هند و چین": ["india", "china", "هند", "چین", "هیمالیا"],
    "امریکا": ["usa", "u.s.", "america", "american", "امریکا", "آمریکا", "واشنگتن"],
    "اروپا": ["europe", "eu", "اروپا", "بروکسل", "london", "paris", "berlin"],
}

_TOPIC_KEYWORDS: dict[str, list[str]] = {
    "اخبار بروز جنگ ایران": [
        "iran",
        "israel",
        "tehran",
        "tel aviv",
        "missile",
        "drone",
        "airstrike",
        "attack",
        "conflict",
        "جنگ",
        "حمله",
        "موشک",
        "پهپاد",
        "پدافند",
        "اسرائیل",
        "ایران",
        "آمریکا",
        "امریکا",
    ],
    "امنیت و روابط بین الملل": ["security", "defense", "war", "attack", "امنیت", "دفاع", "حمله", "روابط بین الملل"],
    "سیاست و حکمرانی": ["politics", "election", "government", "پارلمان", "سیاست", "حکمرانی", "دولت"],
    "اقتصاد و تجارت": ["economy", "trade", "market", "inflation", "اقتصاد", "تجارت", "بازار"],
    "انرژی، آب و امنیت غذایی": ["energy", "oil", "gas", "water", "food", "انرژی", "نفت", "گاز", "آب", "غذا"],
    "علم، فناوری و نوآوری": ["science", "technology", "ai", "innovation", "علم", "فناوری", "نوآوری"],
    "ورزش": ["sport", "football", "fifa", "nba", "ورزش", "فوتبال"],
    "فرهنگ و مردم": ["culture", "society", "people", "هنر", "فرهنگ", "جامعه", "مردم"],
    "محیط زیست": ["climate", "environment", "pollution", "ecology", "محیط زیست", "اقلیم"],
}


class NewsEngine:
    def __init__(self, config: AppConfig, db: Database, collector: SourceCollector, nlp: PersianLanguageService):
        self.config = config
        self.db = db
        self.collector = collector
        self.nlp = nlp

    async def refresh_once(self) -> tuple[int, int]:
        sources = self.db.list_sources(enabled_only=True)
        if not sources:
            return 0, 0

        collected = await self.collector.collect(sources)
        inserted = 0
        geos = self.db.list_geographies()
        topics = self.db.list_topics()
        war_topic = self._find_topic_by_name(topics, "اخبار بروز جنگ ایران")

        for item in collected:
            merged = f"{item.title}\n{item.body}".lower()
            geo = self._match_taxonomy(merged, geos, _GEO_KEYWORDS)
            if war_topic and self._is_iran_war_related(merged):
                topic = war_topic
            else:
                topic = self._match_taxonomy(merged, topics, _TOPIC_KEYWORDS)
            content_type = infer_content_type(merged)
            if content_type not in DEFAULT_CONTENT_TYPES:
                content_type = "خبر"

            score = int(SOURCE_CREDIBILITY_MAP.get(item.source_name, 60))
            label = "بالا" if score >= 75 else ("متوسط" if score >= 55 else "پایین")

            normalized = NewsItem(
                external_id=item.external_id,
                source_id=item.source_id,
                source_name=item.source_name,
                source_url=item.source_url,
                source_kind=item.source_kind,
                title=clean_fa_text(item.title),
                body=clean_fa_text(item.body),
                link=item.link,
                published_at=item.published_at,
                media_url=item.media_url,
                media_type=item.media_type,
                content_type=content_type,
                geography_id=geo.id if geo else None,
                geography_name=geo.name if geo else None,
                topic_id=topic.id if topic else None,
                topic_name=topic.name if topic else None,
                credibility_label=label,
                credibility_score=score,
            )
            if self.db.add_news_item(normalized):
                inserted += 1

        return len(collected), inserted

    @staticmethod
    def _match_taxonomy(text: str, options: list[TaxonomyItem], keyword_map: dict[str, list[str]]) -> TaxonomyItem | None:
        hay = (text or "").lower()
        for item in options:
            keys = keyword_map.get(item.name, [])
            keys = [*keys, item.name]
            if any((k or "").strip().lower() in hay for k in keys if (k or "").strip()):
                return item
        return None

    @staticmethod
    def _find_topic_by_name(options: list[TaxonomyItem], name: str) -> TaxonomyItem | None:
        target = (name or "").strip()
        for item in options:
            if item.name == target:
                return item
        return None

    @staticmethod
    def _is_iran_war_related(text: str) -> bool:
        hay = (text or "").lower()
        keywords = _TOPIC_KEYWORDS.get("اخبار بروز جنگ ایران", [])
        hits = sum(1 for k in keywords if (k or "").strip().lower() in hay)
        if hits >= 2:
            return True
        has_iran = "iran" in hay or "ایران" in hay
        has_israel = "israel" in hay or "اسرائیل" in hay
        has_attack = "attack" in hay or "strike" in hay or "حمله" in hay or "موشک" in hay
        return (has_iran and has_israel) or (has_iran and has_attack)

    async def ensure_translated(self, item: StoredNewsItem) -> StoredNewsItem:
        title = (item.translated_title or "").strip()
        body = (item.translated_body or "").strip()
        if title and body:
            return item

        title_fa = await self.nlp.translate_to_fa(item.title, max_chars=700)
        body_fa = await self.nlp.translate_to_fa(item.body[:3200], max_chars=3200)
        title_fa = clean_fa_text(title_fa)
        body_fa = clean_fa_text(body_fa)
        self.db.save_translation(item.id, title_fa, body_fa)

        latest = self.db.get_item(item.id)
        return latest or item

    def get_user_page(self, chat_id: int, offset: int = 0) -> FilteredPage:
        source_ids = self.db.list_user_source_ids(chat_id)
        geo_ids = self.db.list_user_geo_ids(chat_id)
        topic_ids = self.db.list_user_topic_ids(chat_id)
        type_keys = self.db.list_user_types(chat_id)
        range_key = self.db.get_user_range(chat_id, default="24h")
        hours = self.db.range_key_to_hours(range_key)

        return self.db.list_items_page(
            source_ids=source_ids or None,
            geo_ids=geo_ids or None,
            topic_ids=topic_ids or None,
            type_keys=type_keys or None,
            hours_back=hours,
            offset=max(0, offset),
            limit=self.config.page_size,
        )

    @staticmethod
    def card_title(item: StoredNewsItem) -> str:
        src = item.translated_title or item.title
        return clip_words(clean_fa_text(src), 10)

    @staticmethod
    def card_summary(item: StoredNewsItem) -> str:
        src = item.translated_body or item.body
        return clip_words(clean_fa_text(src), 50)

    def build_user_pdf(self, chat_id: int, output_path: Path, title: str) -> Path:
        page = self.get_user_page(chat_id, offset=0)
        return build_news_pdf(
            output_path=output_path,
            items=page.items,
            title=title,
            bot_tag=self.config.bot_public_tag,
            timezone=self.config.timezone,
            pdf_font_path=self.config.pdf_font_path,
        )

    def build_item_pdf(self, item: StoredNewsItem, output_path: Path) -> Path:
        return build_single_item_pdf(
            output_path=output_path,
            item=item,
            bot_tag=self.config.bot_public_tag,
            timezone=self.config.timezone,
            pdf_font_path=self.config.pdf_font_path,
        )

    async def warm_translate_batch(self, max_items: int = 6) -> int:
        page = self.db.list_items_page(
            source_ids=None,
            geo_ids=None,
            topic_ids=None,
            type_keys=None,
            hours_back=24,
            offset=0,
            limit=max_items,
        )
        count = 0
        for item in page.items:
            if item.translated_title and item.translated_body:
                continue
            await self.ensure_translated(item)
            count += 1
        return count
