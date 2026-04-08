from __future__ import annotations
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.settings import Settings
from app.db_models import Account, Category, Media, ProcessedPost, PublishTarget, Tweet
from app.schemas import CollectedTweet
from app.services.classification import match_category
from app.services.editor import EditingService
from app.services.filtering import has_meaningful_content, is_geopolitical_text, is_high_priority_text, normalize_text
from app.services.formatter import build_post_text
from app.services.media import MediaStorageService
from app.services.post_cleanup import cleanup_publication_text
from app.services.publish_targets import resolve_publish_chat_ids
from app.services.translation import TranslationService


_LEGACY_POST_MARKERS = (
    "🔎 منبع:",
    "📅 تاریخ انتشار:",
    "👤 معرفی تحلیلگر:",
    "📝 متن تحلیل:",
    "🔗 لینک منبع:",
    "📡 کانال:",
    "⚠️ هشدار تحلیلی",
)


def upsert_tweet(session: Session, account: Account, collected: CollectedTweet) -> Tweet:
    existing = session.scalar(
        select(Tweet).where(
            or_(
                Tweet.external_id == collected.external_id,
                Tweet.link == collected.link,
            )
        )
    )
    if existing is not None:
        return existing

    normalized = normalize_text(collected.text)
    tweet = Tweet(
        external_id=collected.external_id,
        account_id=account.id,
        author_username=collected.author_username,
        raw_text=collected.text,
        cleaned_text=normalized,
        link=collected.link,
        language="en",
        original_created_at=collected.created_at.astimezone(timezone.utc),
        raw_payload=collected.raw_payload,
        relevant=False,
        high_priority=is_high_priority_text(normalized),
        status="scraped",
    )
    session.add(tweet)
    session.flush()

    if collected.author_display_name:
        account.display_name = collected.author_display_name
        if account.author is not None and ((account.author.name or "").strip() in {"", account.handle}):
            account.author.name = collected.author_display_name

    for media in collected.media:
        session.add(
            Media(
                tweet_id=tweet.id,
                media_type=media.media_type,
                source_url=media.source_url,
                mime_type=media.mime_type,
                sort_order=media.sort_order,
            )
        )
    session.flush()
    return tweet


def filter_content(session: Session) -> int:
    rows = session.scalars(select(Tweet).where(Tweet.status.in_(["scraped", "new"]))).all()
    kept = 0
    for tweet in rows:
        relevant = has_meaningful_content(tweet.cleaned_text) and is_geopolitical_text(tweet.cleaned_text)
        tweet.relevant = relevant
        tweet.status = "filtered" if relevant else "discarded"
        if relevant:
            kept += 1
    session.flush()
    return kept


def translate_content(session: Session, settings: Settings, translator: TranslationService) -> int:
    rows = session.scalars(select(Tweet).where(Tweet.status == "filtered")).all()
    count = 0
    for tweet in rows:
        translated, engine = translator.translate(session, tweet.cleaned_text)
        tweet.translated_text = translated
        tweet.translation_engine = engine
        tweet.status = "translated"
        count += 1
    session.flush()
    return count


def _clean_publication_text(value: str) -> str:
    return cleanup_publication_text((value or "").replace("\r\n", "\n").replace("\r", "\n").strip())


def clean_text_content(session: Session) -> int:
    rows = session.scalars(select(Tweet).where(Tweet.status == "translated")).all()
    count = 0
    for tweet in rows:
        candidate = tweet.translated_text or tweet.cleaned_text
        tweet.edited_text = _clean_publication_text(candidate)
        tweet.status = "cleaned"
        count += 1
    session.flush()
    return count


def ai_edit_content(session: Session, editor) -> int:
    rows = session.scalars(select(Tweet).where(Tweet.status == "cleaned")).all()
    count = 0
    for tweet in rows:
        base_text = tweet.edited_text or tweet.translated_text or tweet.cleaned_text
        edited_text, _engine = editor.edit(base_text)
        tweet.edited_text = cleanup_publication_text(edited_text)
        tweet.status = "edited"
        count += 1
    session.flush()
    return count


def classify_topics(session: Session) -> int:
    rows = session.scalars(select(Tweet).where(Tweet.status.in_(["edited", "cleaned", "translated"]))).all()
    count = 0
    for tweet in rows:
        category = match_category(tweet.edited_text or tweet.translated_text or tweet.cleaned_text)
        db_category = session.scalar(select(Category).where(Category.slug == category.slug))
        if db_category is not None:
            tweet.category_id = db_category.id
        tweet.status = "classified"
        count += 1
    session.flush()
    return count


def prepare_posts(session: Session, settings: Settings) -> int:
    rows = session.scalars(
        select(Tweet)
        .options(joinedload(Tweet.account).joinedload(Account.author), joinedload(Tweet.category))
        .where(Tweet.status == "classified")
    ).all()
    count = 0
    for tweet in rows:
        post = tweet.processed_post or ProcessedPost(tweet_id=tweet.id)
        if tweet.processed_post is None:
            tweet.processed_post = post
        auto_publish_allowed = settings.approval_mode == "auto" and bool(tweet.account and tweet.account.publish_enabled)
        approval_status = "approved" if auto_publish_allowed else "pending"
        post.approval_status = approval_status
        post.status = "queued" if approval_status == "approved" else "pending_approval"
        post.approved_by = "auto" if approval_status == "approved" else None
        post.approved_at = datetime.now(timezone.utc) if approval_status == "approved" else None
        post.warning_header = None
        post.hashtags = ""
        post.failure_reason = None if (tweet.account and tweet.account.publish_enabled) else "publish_disabled"
        post.formatted_text = build_post_text(settings, tweet, post)
        post.queued_at = datetime.now(timezone.utc)
        session.add(post)
        tweet.status = "ready"
        count += 1
    session.flush()
    return count


def approve_post(session: Session, tweet_id: int, approved_by: str) -> ProcessedPost | None:
    tweet = session.scalar(select(Tweet).where(Tweet.id == tweet_id).options(joinedload(Tweet.processed_post)))
    if tweet is None or tweet.processed_post is None:
        return None
    tweet.processed_post.approval_status = "approved"
    tweet.processed_post.status = "queued"
    tweet.processed_post.approved_by = approved_by
    tweet.processed_post.approved_at = datetime.now(timezone.utc)
    tweet.processed_post.failure_reason = None
    session.flush()
    return tweet.processed_post


def discard_post(session: Session, tweet_id: int, reason: str = "manual_discard") -> ProcessedPost | None:
    tweet = session.scalar(select(Tweet).where(Tweet.id == tweet_id).options(joinedload(Tweet.processed_post)))
    if tweet is None or tweet.processed_post is None:
        return None
    tweet.processed_post.status = "discarded"
    tweet.processed_post.failure_reason = reason
    tweet.status = "discarded"
    session.flush()
    return tweet.processed_post


def reprocess_tweet(
    session: Session,
    settings: Settings,
    tweet_id: int,
    translator: TranslationService,
    editor,
) -> Tweet | None:
    tweet = session.scalar(
        select(Tweet)
        .options(joinedload(Tweet.account).joinedload(Account.author), joinedload(Tweet.category), joinedload(Tweet.processed_post))
        .where(Tweet.id == tweet_id)
    )
    if tweet is None:
        return None

    base_text = tweet.raw_text or tweet.cleaned_text or ""
    tweet.cleaned_text = normalize_text(base_text)

    if not has_meaningful_content(tweet.cleaned_text):
        if tweet.processed_post is not None:
            tweet.processed_post.status = "discarded"
            tweet.processed_post.failure_reason = "low_signal_source"
        tweet.relevant = False
        tweet.status = "discarded"
        session.flush()
        return tweet

    tweet.relevant = is_geopolitical_text(tweet.cleaned_text)
    if not tweet.relevant:
        if tweet.processed_post is not None:
            tweet.processed_post.status = "discarded"
            tweet.processed_post.failure_reason = "irrelevant_source"
        tweet.status = "discarded"
        session.flush()
        return tweet

    translated, engine = translator.translate(session, tweet.cleaned_text, force_refresh=True)
    tweet.translated_text = translated
    tweet.translation_engine = engine
    tweet.status = "translated"

    candidate = _clean_publication_text(tweet.translated_text or tweet.cleaned_text)
    tweet.edited_text = candidate
    tweet.status = "cleaned"

    edited_text, _edit_engine = editor.edit(candidate)
    tweet.edited_text = cleanup_publication_text(edited_text or candidate)
    tweet.status = "edited"

    category = match_category(tweet.edited_text or tweet.translated_text or tweet.cleaned_text)
    db_category = session.scalar(select(Category).where(Category.slug == category.slug))
    if db_category is not None:
        tweet.category_id = db_category.id
    tweet.status = "classified"

    post = tweet.processed_post or ProcessedPost(tweet_id=tweet.id)
    if tweet.processed_post is None:
        tweet.processed_post = post
    preserved_queue_time = post.queued_at if post.status == "queued" and post.approval_status == "approved" else None
    auto_publish_allowed = settings.approval_mode == "auto" and bool(tweet.account and tweet.account.publish_enabled)
    manual_override = post.approval_status == "approved" and str(post.approved_by or "").strip().lower() not in {"", "auto"}
    if manual_override:
        post.status = "queued"
        post.failure_reason = None
    else:
        post.approval_status = "approved" if auto_publish_allowed else "pending"
        post.status = "queued" if post.approval_status == "approved" else "pending_approval"
        post.approved_by = "auto" if auto_publish_allowed else None
        post.approved_at = datetime.now(timezone.utc) if auto_publish_allowed else None
        post.failure_reason = None if (tweet.account and tweet.account.publish_enabled) else "publish_disabled"
    post.warning_header = None
    post.hashtags = ""
    post.formatted_text = build_post_text(settings, tweet, post)
    post.queued_at = preserved_queue_time or datetime.now(timezone.utc)
    session.add(post)
    tweet.status = "ready"
    session.flush()
    return tweet


def publishable_posts_left_this_hour(session: Session, settings: Settings) -> int:
    window_start = datetime.now(timezone.utc) - timedelta(hours=1)
    published_count = session.scalar(
        select(func.count(ProcessedPost.id)).where(
            ProcessedPost.status == "published",
            ProcessedPost.published_at >= window_start,
        )
    )
    used = int(published_count or 0)
    return max(0, settings.max_posts_per_hour - used)


def post_requires_refresh(tweet: Tweet, post: ProcessedPost) -> bool:
    formatted = (post.formatted_text or "").strip()
    if not formatted:
        return True
    formatted_lines = [line.strip() for line in formatted.splitlines() if line.strip()]
    if formatted_lines and formatted_lines[0].startswith("@"):
        return True
    if "منبع خبر" not in formatted or "<a href=" not in formatted:
        return True
    if any(marker in formatted for marker in _LEGACY_POST_MARKERS):
        return True
    source_text = (tweet.edited_text or tweet.translated_text or tweet.cleaned_text or "").strip()
    cleaned_source = cleanup_publication_text(source_text)
    if cleaned_source and source_text != cleaned_source:
        return True
    return (tweet.translation_engine or "").strip().lower() in {"", "argos", "argostranslate"}


def publish_queued_posts(
    session: Session,
    settings: Settings,
    publisher,
    media_storage: MediaStorageService,
) -> int:
    capacity = publishable_posts_left_this_hour(session, settings)
    if capacity <= 0:
        return 0

    posts = session.scalars(
        select(ProcessedPost)
        .options(
            joinedload(ProcessedPost.tweet)
            .joinedload(Tweet.media_items),
            joinedload(ProcessedPost.tweet)
            .joinedload(Tweet.account)
            .joinedload(Account.author),
            joinedload(ProcessedPost.tweet).joinedload(Tweet.category),
        )
        .where(
            ProcessedPost.status == "queued",
            ProcessedPost.approval_status == "approved",
        )
        .order_by(ProcessedPost.queued_at.asc(), ProcessedPost.id.asc())
        .limit(capacity)
    ).unique().all()

    sent = 0
    target_chat_ids = resolve_publish_chat_ids(session, settings)
    translator: TranslationService | None = None
    editor: EditingService | None = None
    for post in posts:
        tweet = post.tweet
        if tweet is None:
            continue
        if tweet.account is not None and not tweet.account.publish_enabled and str(post.approved_by or "").strip().lower() in {"", "auto"}:
            post.approval_status = "pending"
            post.status = "pending_approval"
            post.approved_by = None
            post.approved_at = None
            post.failure_reason = "publish_disabled"
            continue
        if post_requires_refresh(tweet, post):
            if translator is None:
                translator = TranslationService(settings)
            if editor is None:
                editor = EditingService(settings)
            refreshed = reprocess_tweet(session, settings, tweet.id, translator, editor)
            if refreshed is None or refreshed.processed_post is None:
                continue
            tweet = refreshed
            post = refreshed.processed_post
            if post.status != "queued" or post.approval_status != "approved":
                continue

        post.warning_header = None
        post.hashtags = ""
        post.formatted_text = build_post_text(settings, tweet, post)
        media_items = media_storage.download_for_tweet(session, tweet)
        message_id, published_chat_id = publisher.publish(
            tweet,
            post,
            media_items,
            target_chat_ids=target_chat_ids,
        )
        post.status = "published"
        post.published_at = datetime.now(timezone.utc)
        post.telegram_message_id = message_id
        post.telegram_chat_id = published_chat_id
        tweet.status = "published"
        sent += 1
    session.flush()
    return sent


def analytics_snapshot(session: Session) -> dict[str, int]:
    def count_tweets(status: str | None = None) -> int:
        stmt = select(func.count(Tweet.id))
        if status:
            stmt = stmt.where(Tweet.status == status)
        return int(session.scalar(stmt) or 0)

    return {
        "accounts": int(session.scalar(select(func.count(Account.id))) or 0),
        "accounts_scrape_enabled": int(
            session.scalar(select(func.count(Account.id)).where(Account.enabled.is_(True))) or 0
        ),
        "accounts_publish_enabled": int(
            session.scalar(select(func.count(Account.id)).where(Account.publish_enabled.is_(True))) or 0
        ),
        "publish_targets": int(session.scalar(select(func.count(PublishTarget.id))) or 0),
        "tweets_total": count_tweets(),
        "tweets_scraped": count_tweets("scraped"),
        "tweets_filtered": count_tweets("filtered"),
        "tweets_translated": count_tweets("translated"),
        "tweets_cleaned": count_tweets("cleaned"),
        "tweets_edited": count_tweets("edited"),
        "tweets_classified": count_tweets("classified"),
        "tweets_ready": count_tweets("ready"),
        "tweets_published": count_tweets("published"),
        "tweets_discarded": count_tweets("discarded"),
        "posts_pending": int(
            session.scalar(select(func.count(ProcessedPost.id)).where(ProcessedPost.status == "pending_approval")) or 0
        ),
        "posts_queued": int(session.scalar(select(func.count(ProcessedPost.id)).where(ProcessedPost.status == "queued")) or 0),
    }
