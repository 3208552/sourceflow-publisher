from __future__ import annotations

import html
import re


_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
_HTML_LINK_RE = re.compile(r"<a\b[^>]*>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_HASHTAG_RE = re.compile(r"(?<!\w)#[0-9A-Za-z_\u0600-\u06FF]+")
_MENTION_LINK_RE = re.compile(r"\b(?:x|twitter)\.com/\S+", re.IGNORECASE)
_CHINESE_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+")
_ICON_LINE_RE = re.compile(r"^[\s\u2600-\u27BF\U0001F300-\U0001FAFF]+", re.UNICODE)
_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_SHORT_HEADING_RE = re.compile(r"^[^\n:：]{1,48}[:：]\s*$")
_LEADING_BULLET_RE = re.compile(r"^\s*[-*•]+\s*")

_BANNED_PHRASES = (
    "هشدار تحلیلی",
    "analysis alert",
    "analytical alert",
    "greyzonch",
)


def _normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _strip_heading_lines(text: str) -> str:
    kept: list[str] = []
    for raw_line in _normalize_newlines(text).split("\n"):
        line = raw_line.strip()
        if line and _SHORT_HEADING_RE.fullmatch(line):
            continue
        kept.append(raw_line)
    return "\n".join(kept)


def _remove_banned_phrases(text: str) -> str:
    value = text or ""
    for phrase in _BANNED_PHRASES:
        value = re.sub(re.escape(phrase), "", value, flags=re.IGNORECASE)
    return value


def cleanup_publication_text(text: str) -> str:
    value = _normalize_newlines(text)
    value = _MARKDOWN_LINK_RE.sub(r"\1", value)
    value = _HTML_LINK_RE.sub(lambda match: html.unescape(match.group(1) or ""), value)
    value = html.unescape(value)
    value = _URL_RE.sub("", value)
    value = _MENTION_LINK_RE.sub("", value)
    value = _HASHTAG_RE.sub("", value)
    value = _CHINESE_RE.sub("", value)
    value = _remove_banned_phrases(value)
    value = _strip_heading_lines(value)

    cleaned_lines: list[str] = []
    for raw_line in value.split("\n"):
        line = _LEADING_BULLET_RE.sub("", raw_line.strip())
        line = _ICON_LINE_RE.sub("", line).strip()
        line = _SPACE_RE.sub(" ", line)
        cleaned_lines.append(line)

    value = "\n".join(cleaned_lines)
    value = re.sub(r"\s+([،؛:!؟,.])", r"\1", value)
    value = re.sub(r"([(\[\"«])\s+", r"\1", value)
    value = re.sub(r"\s+([)\]\"»])", r"\1", value)
    value = _MULTI_NEWLINE_RE.sub("\n\n", value)
    return value.strip()


def cleanup_author_summary(text: str) -> str:
    value = cleanup_publication_text(text)
    value = value.replace("\n", "، ")
    value = _SPACE_RE.sub(" ", value)
    value = re.sub(r"(،\s*){2,}", "، ", value)
    return value.strip(" ،")
