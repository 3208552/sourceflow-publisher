from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.db_models import Account, Author


HANDLE_PATTERN = re.compile(r"@[A-Za-z0-9_]+")

CATEGORY_LABELS: dict[str, str] = {
    "NEWS": "خبرگزاری‌ها",
    "IRANIAN_ACCOUNTS": "اکانت‌های ایرانی",
    "MILITARY_OSINT": "تحلیلگران نظامی، اطلاعاتی و OSINT",
    "POLITICAL_ACTORS": "فعالان سیاسی کنونی",
    "THINK_TANKS": "اندیشکده‌ها و موسسات مشاوره",
    "ANALYSTS": "تحلیلگران و مجریان",
    "GENERAL": "عمومی",
}

CATEGORY_DEFAULTS: dict[str, dict[str, str | int]] = {
    "NEWS": {
        "priority": 90,
        "profession": "رسانه و خبرگزاری",
        "expertise": "خبر و تحلیل بین الملل",
    },
    "IRANIAN_ACCOUNTS": {
        "priority": 70,
        "profession": "تحلیلگر یا منبع ایرانی",
        "expertise": "ایران و خاورمیانه",
    },
    "MILITARY_OSINT": {
        "priority": 95,
        "profession": "تحلیلگر OSINT",
        "expertise": "امنیتی، نظامی و اطلاعاتی",
    },
    "POLITICAL_ACTORS": {
        "priority": 60,
        "profession": "کنشگر یا مقام سیاسی",
        "expertise": "سیاست خارجی و تصمیم سازی",
    },
    "THINK_TANKS": {
        "priority": 85,
        "profession": "اندیشکده یا موسسه پژوهشی",
        "expertise": "تحلیل راهبردی و سیاستگذاری",
    },
    "ANALYSTS": {
        "priority": 80,
        "profession": "تحلیلگر",
        "expertise": "تحلیل ژئوپلیتیک",
    },
    "GENERAL": {
        "priority": 50,
        "profession": "منبع",
        "expertise": "تحلیل عمومی",
    },
}


def normalize_category(raw: str) -> str:
    token = (raw or "").strip()
    lowered = token.lower()
    if "news" in lowered or "خبرگزاری" in token:
        return "NEWS"
    if "iran" in lowered or "ایرانی" in token:
        return "IRANIAN_ACCOUNTS"
    if "osint" in lowered or "نظامی" in token or "اطلاعاتی" in token:
        return "MILITARY_OSINT"
    if "political" in lowered or "سیاسی" in token:
        return "POLITICAL_ACTORS"
    if "think" in lowered or "اندیشکده" in token or "موسسات" in token:
        return "THINK_TANKS"
    if "analyst" in lowered or "تحلیل" in token or "مجری" in token:
        return "ANALYSTS"
    return token.upper().replace(" ", "_") or "GENERAL"


def canonical_category_label(raw: str) -> str:
    token = (raw or "").strip().rstrip(":")
    normalized = normalize_category(token)
    return CATEGORY_LABELS.get(normalized, token or CATEGORY_LABELS["GENERAL"])


def category_defaults(category_label: str) -> dict[str, str | int]:
    normalized = normalize_category(category_label)
    return CATEGORY_DEFAULTS.get(normalized, CATEGORY_DEFAULTS["GENERAL"])


def parse_accounts_text(text: str) -> list[tuple[str, str]]:
    current_category = CATEGORY_LABELS["GENERAL"]
    parsed: list[tuple[str, str]] = []
    seen: set[str] = set()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        handles = HANDLE_PATTERN.findall(line)
        if not handles:
            current_category = canonical_category_label(line)
            continue

        category = current_category
        if ":" in line and not line.startswith("@"):
            prefix, _, _ = line.partition(":")
            category = canonical_category_label(prefix)
            current_category = category

        for handle in handles:
            normalized = handle.lstrip("@")
            key = normalized.lower()
            if key in seen:
                continue
            seen.add(key)
            parsed.append((category, normalized))
    return parsed


def _dialect_insert(session: Session, model):
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "postgresql"
    if dialect_name == "sqlite":
        return sqlite_insert(model)
    return pg_insert(model)


def seed_accounts_from_file(session: Session, path: Path) -> int:
    if not path.exists():
        return 0

    content = path.read_text(encoding="utf-8")
    count = 0
    for category_label, handle in parse_accounts_text(content):
        defaults = category_defaults(category_label)
        account_insert = _dialect_insert(session, Account)
        result = session.execute(
            account_insert
            .values(
                handle=handle,
                category_label=category_label,
                source_type="x",
                enabled=True,
                publish_enabled=True,
                priority=int(defaults["priority"]),
            )
            .on_conflict_do_nothing(index_elements=[Account.handle])
            .returning(Account.id)
        )
        inserted_account_id = result.scalar_one_or_none()
        account = session.scalar(select(Account).where(Account.handle == handle))
        if account is None:
            continue
        if inserted_account_id is not None:
            author_insert = _dialect_insert(session, Author)
            session.execute(
                author_insert
                .values(
                    account_id=account.id,
                    name=handle,
                    profession=str(defaults["profession"]),
                    expertise=str(defaults["expertise"]),
                )
                .on_conflict_do_nothing(index_elements=[Author.account_id])
            )
            count += 1

        if account.category_label != category_label:
            account.category_label = category_label
        if not account.priority:
            account.priority = int(defaults["priority"])
        if account.author is None:
            author_insert = _dialect_insert(session, Author)
            session.execute(
                author_insert
                .values(
                    account_id=account.id,
                    name=handle,
                    profession=str(defaults["profession"]),
                    expertise=str(defaults["expertise"]),
                )
                .on_conflict_do_nothing(index_elements=[Author.account_id])
            )
            continue

        if not account.author.profession:
            account.author.profession = str(defaults["profession"])
        if not account.author.expertise:
            account.author.expertise = str(defaults["expertise"])
    return count
