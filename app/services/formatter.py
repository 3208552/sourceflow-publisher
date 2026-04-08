from __future__ import annotations

import html

from app.core.settings import Settings
from app.db_models import Author, ProcessedPost, Tweet
from app.services.datefmt import format_jalali_persian_datetime
from app.services.post_cleanup import cleanup_author_summary, cleanup_publication_text


WARNING_HEADER = ""


def _humanize_handle(value: str) -> str:
    cleaned = str(value or "").strip().lstrip("@")
    cleaned = cleaned.replace("_", " ").replace("-", " ")
    return " ".join(cleaned.split())


def _compose_author_name(tweet: Tweet, author: Author | None) -> str:
    if tweet.account and (tweet.account.display_name or "").strip():
        return tweet.account.display_name.strip()
    if author and (author.name or "").strip():
        return author.name.strip()
    payload = tweet.raw_payload if isinstance(tweet.raw_payload, dict) else {}
    raw_display_name = str(payload.get("author_display_name") or "").strip()
    if raw_display_name:
        return raw_display_name
    return _humanize_handle(tweet.author_username) or "منبع خبری"


def _compose_author_descriptor(author: Author | None) -> str:
    if author is None:
        return "منبع تحلیلی"

    if (author.summary or "").strip():
        summary = cleanup_author_summary(author.summary or "")
        if summary:
            return summary

    profession = cleanup_author_summary(author.profession or "")
    expertise = cleanup_author_summary(author.expertise or "")
    nationality = cleanup_author_summary(author.nationality or "")
    orientation = cleanup_author_summary(author.political_orientation or "")
    affiliation = cleanup_author_summary(author.affiliation or "")

    base = profession or expertise or "منبع تحلیلی"
    details: list[str] = [base]

    if expertise and expertise != profession:
        details.append(f"با تمرکز بر {expertise}")
    if nationality:
        details.append(nationality)
    if orientation:
        details.append(f"با گرایش {orientation}")
    if affiliation:
        details.append(f"وابسته به {affiliation}")

    summary = "، ".join(part for part in details if part)
    return summary.strip(" ،") or "منبع تحلیلی"


def build_author_summary(author: Author | None) -> str:
    return _compose_author_descriptor(author)


def _build_source_link(tweet: Tweet) -> str:
    link = str(tweet.link or "").strip()
    if not link:
        return ""
    return f'<a href="{html.escape(link, quote=True)}">منبع خبر</a>'


def build_post_text(settings: Settings, tweet: Tweet, post: ProcessedPost) -> str:
    del post

    author = tweet.account.author if tweet.account else None
    translated = cleanup_publication_text(tweet.edited_text or tweet.translated_text or tweet.cleaned_text)
    author_name = _compose_author_name(tweet, author)
    author_summary = build_author_summary(author)
    author_date = format_jalali_persian_datetime(tweet.original_created_at, settings.timezone)
    source_link = _build_source_link(tweet)

    lines = [
        author_name,
        f"{author_summary}، {author_date}",
        "",
        translated.strip(),
    ]
    if source_link:
        lines.extend(["", source_link])
    return "\n".join(line for line in lines if line is not None).strip()
