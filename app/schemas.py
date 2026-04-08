from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel


@dataclass(slots=True)
class CollectedMedia:
    source_url: str
    media_type: str
    mime_type: str | None = None
    sort_order: int = 0


@dataclass(slots=True)
class CollectedTweet:
    external_id: str
    handle: str
    author_username: str
    author_display_name: str | None
    text: str
    link: str
    created_at: datetime
    media: list[CollectedMedia] = field(default_factory=list)
    raw_payload: dict | None = None


class AccountCreatePayload(BaseModel):
    handle: str
    category_label: str
    enabled: bool = True


class AccountUpdatePayload(BaseModel):
    category_label: str | None = None
    enabled: bool | None = None
    publish_enabled: bool | None = None
    priority: int | None = None


class AccountCategoryUpdatePayload(BaseModel):
    category_label: str
    enabled: bool | None = None
    publish_enabled: bool | None = None


class AccountProfileUpdatePayload(BaseModel):
    display_name: str | None = None
    author_name: str | None = None
    profession: str | None = None
    expertise: str | None = None
    nationality: str | None = None
    political_orientation: str | None = None
    affiliation: str | None = None
    summary: str | None = None
    notes: str | None = None


class ApprovePayload(BaseModel):
    approved_by: str = "admin-panel"


class PublishNowPayload(BaseModel):
    chat_id: str | None = None


class VipAskPayload(BaseModel):
    prompt: str
    model: str = "auto"


class PublishTargetCreatePayload(BaseModel):
    chat_id: str
    label: str | None = None
    enabled: bool = True


class PublishTargetUpdatePayload(BaseModel):
    label: str | None = None
    enabled: bool | None = None


class RuntimeConfigUpdatePayload(BaseModel):
    telegram_channel_id: str | None = None
    telegram_channel_url: str | None = None
    telegram_bot_username: str | None = None
    telegram_update_mode: str | None = None
    telegram_owner_chat_id: str | None = None
    approval_mode: str | None = None
    scrape_account_batch_size: int | None = None
    max_tweets_per_account: int | None = None
    max_posts_per_hour: int | None = None


class TelegramTestMessagePayload(BaseModel):
    chat_id: str | None = None
    text: str | None = None
