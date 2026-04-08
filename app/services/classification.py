from __future__ import annotations

from dataclasses import dataclass

from app.services.filtering import normalize_text


@dataclass(frozen=True, slots=True)
class ClassifiedCategory:
    slug: str
    title_fa: str
    hashtag: str


CATEGORY_DEFINITIONS: tuple[ClassifiedCategory, ...] = (
    ClassifiedCategory(slug="security", title_fa="امنیتی", hashtag="#امنیتی"),
    ClassifiedCategory(slug="military", title_fa="نظامی", hashtag="#نظامی"),
    ClassifiedCategory(slug="economy", title_fa="اقتصادی", hashtag="#اقتصادی"),
    ClassifiedCategory(slug="energy", title_fa="انرژی", hashtag="#انرژی"),
    ClassifiedCategory(slug="technology", title_fa="فناوری", hashtag="#فناوری"),
    ClassifiedCategory(slug="diplomacy", title_fa="دیپلماسی", hashtag="#دیپلماسی"),
)

KEYWORDS_BY_CATEGORY: dict[str, tuple[str, ...]] = {
    "security": ("security", "intelligence", "espionage", "threat", "cyber", "امنیت"),
    "military": ("military", "missile", "drone", "airstrike", "attack", "strike", "war", "نظامی", "موشک"),
    "economy": ("economy", "market", "inflation", "gdp", "bank", "trade", "economic", "اقتصاد"),
    "energy": ("energy", "oil", "gas", "opec", "pipeline", "power", "electricity", "انرژی", "نفت", "گاز"),
    "technology": ("technology", "ai", "chip", "semiconductor", "satellite", "cyber", "tech", "فناوری"),
    "diplomacy": ("diplomacy", "talks", "meeting", "summit", "ceasefire", "embassy", "negotiation", "دیپلماسی"),
}


def match_category(value: str) -> ClassifiedCategory:
    haystack = normalize_text(value)
    for category in CATEGORY_DEFINITIONS:
        keywords = KEYWORDS_BY_CATEGORY.get(category.slug, ())
        if any(keyword in haystack for keyword in keywords):
            return category
    return next(item for item in CATEGORY_DEFINITIONS if item.slug == "diplomacy")
