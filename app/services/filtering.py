from __future__ import annotations

import re


GEOPOLITICAL_KEYWORDS = {
    "iran",
    "tehran",
    "israel",
    "saudi",
    "china",
    "russia",
    "usa",
    "u.s.",
    "america",
    "war",
    "missile",
    "military",
    "sanctions",
    "nuclear",
    "energy",
    "oil",
    "diplomacy",
    "middle east",
    "persian gulf",
    "hezbollah",
    "hamas",
    "syria",
    "iraq",
    "yemen",
    "uae",
    "qatar",
    "turkey",
    "india",
    "europe",
}

HIGH_PRIORITY_KEYWORDS = {"attack", "strike", "missile", "airstrike", "war escalation"}

FOCUS_KEYWORDS = {
    "iran",
    "tehran",
    "israel",
    "gaza",
    "saudi",
    "china",
    "russia",
    "india",
    "usa",
    "europe",
    "middle east",
    "oil",
    "energy",
    "sanctions",
    "nuclear",
    "military",
    "security",
    "technology",
    "diplomacy",
    "trade",
}

_URLISH_RE = re.compile(
    r"https?://\S+|www\.\S+|\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/\S*)?",
    re.IGNORECASE,
)
_MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]+")
_NON_LETTER_RE = re.compile(r"[^A-Za-z\u0600-\u06FF0-9]+")


def normalize_text(value: str) -> str:
    lowered = (value or "").replace("\u200c", " ").replace("\r", " ").lower()
    return re.sub(r"\s+", " ", lowered).strip()


def strip_link_noise(value: str) -> str:
    cleaned = _URLISH_RE.sub(" ", value or "")
    cleaned = _MENTION_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("…", " ")
    cleaned = _NON_LETTER_RE.sub(" ", cleaned)
    return normalize_text(cleaned)


def has_meaningful_content(value: str) -> bool:
    stripped = strip_link_noise(value)
    if not stripped:
        return False

    tokens = [token for token in stripped.split() if len(token) >= 2]
    letters = sum(1 for ch in stripped if ch.isalpha())
    if len(tokens) >= 3 and letters >= 12:
        return True
    return len(tokens) >= 2 and letters >= 18


def is_geopolitical_text(value: str) -> bool:
    haystack = normalize_text(value)
    if not haystack:
        return False

    primary_hits = sum(1 for keyword in GEOPOLITICAL_KEYWORDS if keyword in haystack)
    focus_hits = sum(1 for keyword in FOCUS_KEYWORDS if keyword in haystack)
    return primary_hits >= 1 and focus_hits >= 1


def is_high_priority_text(value: str) -> bool:
    haystack = normalize_text(value)
    return any(keyword in haystack for keyword in HIGH_PRIORITY_KEYWORDS)
