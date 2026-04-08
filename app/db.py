from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Iterable

from app.config import DEFAULT_GEOGRAPHIES, DEFAULT_SOURCES, DEFAULT_TIME_RANGES, DEFAULT_TOPICS
from app.models import FilteredPage, NewsItem, SourceDef, StoredNewsItem, TaxonomyItem


class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._lock = Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS subscribers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL UNIQUE,
                    username TEXT,
                    first_name TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_admins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL UNIQUE,
                    username TEXT,
                    first_name TEXT,
                    added_by INTEGER,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS geographies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS topics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    url TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'rss',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS news_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    external_id TEXT NOT NULL,
                    source_id INTEGER,
                    source_name TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    source_kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    translated_title TEXT,
                    translated_body TEXT,
                    link TEXT NOT NULL,
                    media_url TEXT,
                    media_type TEXT,
                    published_at TEXT NOT NULL,
                    content_type TEXT NOT NULL DEFAULT 'خبر',
                    geography_id INTEGER,
                    geography_name TEXT,
                    topic_id INTEGER,
                    topic_name TEXT,
                    credibility_label TEXT NOT NULL DEFAULT 'متوسط',
                    credibility_score INTEGER NOT NULL DEFAULT 50,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(external_id, source_name)
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_news_published_at ON news_items(datetime(published_at) DESC)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_news_source ON news_items(source_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_news_geo ON news_items(geography_id)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_news_topic ON news_items(topic_id)")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_pref_geo (
                    chat_id INTEGER NOT NULL,
                    geography_id INTEGER NOT NULL,
                    UNIQUE(chat_id, geography_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_pref_topic (
                    chat_id INTEGER NOT NULL,
                    topic_id INTEGER NOT NULL,
                    UNIQUE(chat_id, topic_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_pref_source (
                    chat_id INTEGER NOT NULL,
                    source_id INTEGER NOT NULL,
                    UNIQUE(chat_id, source_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_pref_type (
                    chat_id INTEGER NOT NULL,
                    type_key TEXT NOT NULL,
                    UNIQUE(chat_id, type_key)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_pref_range (
                    chat_id INTEGER PRIMARY KEY,
                    range_key TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ratings (
                    chat_id INTEGER NOT NULL,
                    item_id INTEGER NOT NULL,
                    value INTEGER NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(chat_id, item_id)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    comment TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_state (
                    chat_id INTEGER PRIMARY KEY,
                    state_key TEXT,
                    state_value TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            self._conn.commit()

    def _seed_defaults(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executemany(
                "INSERT OR IGNORE INTO geographies(name, sort_order) VALUES (?, ?)",
                [(name, idx) for idx, name in enumerate(DEFAULT_GEOGRAPHIES, start=1)],
            )

            cur.executemany(
                "INSERT OR IGNORE INTO topics(name, sort_order) VALUES (?, ?)",
                [(name, idx) for idx, name in enumerate(DEFAULT_TOPICS, start=1)],
            )

            cur.executemany(
                "INSERT OR IGNORE INTO sources(name, url, kind, enabled, sort_order) VALUES (?, ?, ?, 1, ?)",
                [(name, url, kind, idx) for idx, (name, url, kind) in enumerate(DEFAULT_SOURCES, start=1)],
            )
            self._conn.commit()

    # Subscribers and admins
    def add_subscriber(self, chat_id: int, username: str | None, first_name: str | None) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO subscribers(chat_id, username, first_name)
                VALUES(?, ?, ?)
                ON CONFLICT(chat_id)
                DO UPDATE SET username=excluded.username, first_name=excluded.first_name
                """,
                (chat_id, username, first_name),
            )
            self._conn.commit()

    def list_subscribers(self) -> list[int]:
        with self._lock:
            cur = self._conn.execute("SELECT chat_id FROM subscribers")
            return [int(row[0]) for row in cur.fetchall()]

    def list_subscribers_info(self) -> list[tuple[int, str | None, str | None, str]]:
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT chat_id, username, first_name, created_at
                FROM subscribers
                ORDER BY datetime(created_at) DESC, id DESC
                """
            )
            return [
                (
                    int(r["chat_id"]),
                    r["username"],
                    r["first_name"],
                    str(r["created_at"]),
                )
                for r in cur.fetchall()
            ]

    def add_bot_admin(self, user_id: int, username: str | None, first_name: str | None, added_by: int | None = None) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO bot_admins(user_id, username, first_name, added_by) VALUES(?, ?, ?, ?)",
                (user_id, username, first_name, added_by),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def remove_bot_admin(self, user_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM bot_admins WHERE user_id=?", (user_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def is_bot_admin(self, user_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("SELECT 1 FROM bot_admins WHERE user_id=? LIMIT 1", (user_id,))
            return cur.fetchone() is not None

    def list_bot_admins(self) -> list[tuple[int, str | None, str | None, str | None]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT user_id, username, first_name, created_at FROM bot_admins ORDER BY datetime(created_at) ASC"
            )
            return [(int(r["user_id"]), r["username"], r["first_name"], r["created_at"]) for r in cur.fetchall()]

    # Taxonomy
    def list_geographies(self) -> list[TaxonomyItem]:
        with self._lock:
            cur = self._conn.execute("SELECT id, name FROM geographies ORDER BY sort_order ASC, name ASC")
            return [TaxonomyItem(id=int(r["id"]), name=str(r["name"])) for r in cur.fetchall()]

    def add_geography(self, name: str) -> bool:
        token = (name or "").strip()
        if not token:
            return False
        with self._lock:
            max_row = self._conn.execute("SELECT COALESCE(MAX(sort_order),0) FROM geographies").fetchone()
            sort_order = int(max_row[0]) + 1
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO geographies(name, sort_order) VALUES(?, ?)",
                (token, sort_order),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def remove_geography(self, token: str) -> bool:
        raw = (token or "").strip()
        if not raw:
            return False
        with self._lock:
            if raw.isdigit():
                cur = self._conn.execute("DELETE FROM geographies WHERE id=?", (int(raw),))
            else:
                cur = self._conn.execute("DELETE FROM geographies WHERE LOWER(name)=LOWER(?)", (raw,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_topics(self) -> list[TaxonomyItem]:
        with self._lock:
            cur = self._conn.execute("SELECT id, name FROM topics ORDER BY sort_order ASC, name ASC")
            return [TaxonomyItem(id=int(r["id"]), name=str(r["name"])) for r in cur.fetchall()]

    def add_topic(self, name: str) -> bool:
        token = (name or "").strip()
        if not token:
            return False
        with self._lock:
            max_row = self._conn.execute("SELECT COALESCE(MAX(sort_order),0) FROM topics").fetchone()
            sort_order = int(max_row[0]) + 1
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO topics(name, sort_order) VALUES(?, ?)",
                (token, sort_order),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def remove_topic(self, token: str) -> bool:
        raw = (token or "").strip()
        if not raw:
            return False
        with self._lock:
            if raw.isdigit():
                cur = self._conn.execute("DELETE FROM topics WHERE id=?", (int(raw),))
            else:
                cur = self._conn.execute("DELETE FROM topics WHERE LOWER(name)=LOWER(?)", (raw,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_sources(self, enabled_only: bool = False) -> list[SourceDef]:
        with self._lock:
            sql = "SELECT id, name, url, kind, enabled FROM sources"
            if enabled_only:
                sql += " WHERE enabled=1"
            sql += " ORDER BY sort_order ASC, name ASC"
            cur = self._conn.execute(sql)
            return [
                SourceDef(
                    id=int(r["id"]),
                    name=str(r["name"]),
                    url=str(r["url"]),
                    kind=str(r["kind"]),
                    enabled=bool(r["enabled"]),
                )
                for r in cur.fetchall()
            ]

    def add_source(self, name: str, url: str, kind: str = "rss") -> bool:
        n = (name or "").strip()
        u = (url or "").strip()
        k = (kind or "rss").strip().lower()
        if not n or not u:
            return False
        if k not in {"rss", "html"}:
            k = "rss"
        with self._lock:
            max_row = self._conn.execute("SELECT COALESCE(MAX(sort_order),0) FROM sources").fetchone()
            sort_order = int(max_row[0]) + 1
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO sources(name, url, kind, enabled, sort_order) VALUES(?, ?, ?, 1, ?)",
                (n, u, k, sort_order),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def remove_source(self, token: str) -> bool:
        raw = (token or "").strip()
        if not raw:
            return False
        with self._lock:
            if raw.isdigit():
                cur = self._conn.execute("DELETE FROM sources WHERE id=?", (int(raw),))
            else:
                cur = self._conn.execute("DELETE FROM sources WHERE LOWER(name)=LOWER(?)", (raw,))
            self._conn.commit()
            return cur.rowcount > 0

    # User preferences
    def _toggle_pref_id(self, table: str, col: str, chat_id: int, value_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                f"SELECT 1 FROM {table} WHERE chat_id=? AND {col}=? LIMIT 1",
                (chat_id, value_id),
            ).fetchone()
            if row:
                self._conn.execute(
                    f"DELETE FROM {table} WHERE chat_id=? AND {col}=?",
                    (chat_id, value_id),
                )
                self._conn.commit()
                return False

            self._conn.execute(
                f"INSERT OR IGNORE INTO {table}(chat_id, {col}) VALUES(?, ?)",
                (chat_id, value_id),
            )
            self._conn.commit()
            return True

    def toggle_user_geo(self, chat_id: int, geography_id: int) -> bool:
        return self._toggle_pref_id("user_pref_geo", "geography_id", chat_id, geography_id)

    def toggle_user_topic(self, chat_id: int, topic_id: int) -> bool:
        return self._toggle_pref_id("user_pref_topic", "topic_id", chat_id, topic_id)

    def toggle_user_source(self, chat_id: int, source_id: int) -> bool:
        return self._toggle_pref_id("user_pref_source", "source_id", chat_id, source_id)

    def clear_user_geo(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM user_pref_geo WHERE chat_id=?", (chat_id,))
            self._conn.commit()

    def clear_user_topic(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM user_pref_topic WHERE chat_id=?", (chat_id,))
            self._conn.commit()

    def clear_user_source(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM user_pref_source WHERE chat_id=?", (chat_id,))
            self._conn.commit()

    def list_user_geo_ids(self, chat_id: int) -> set[int]:
        with self._lock:
            cur = self._conn.execute("SELECT geography_id FROM user_pref_geo WHERE chat_id=?", (chat_id,))
            return {int(r[0]) for r in cur.fetchall()}

    def list_user_topic_ids(self, chat_id: int) -> set[int]:
        with self._lock:
            cur = self._conn.execute("SELECT topic_id FROM user_pref_topic WHERE chat_id=?", (chat_id,))
            return {int(r[0]) for r in cur.fetchall()}

    def list_user_source_ids(self, chat_id: int) -> set[int]:
        with self._lock:
            cur = self._conn.execute("SELECT source_id FROM user_pref_source WHERE chat_id=?", (chat_id,))
            return {int(r[0]) for r in cur.fetchall()}

    def toggle_user_type(self, chat_id: int, type_key: str) -> bool:
        token = (type_key or "").strip()
        if not token:
            return False
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM user_pref_type WHERE chat_id=? AND type_key=? LIMIT 1",
                (chat_id, token),
            ).fetchone()
            if row:
                self._conn.execute(
                    "DELETE FROM user_pref_type WHERE chat_id=? AND type_key=?",
                    (chat_id, token),
                )
                self._conn.commit()
                return False

            self._conn.execute(
                "INSERT OR IGNORE INTO user_pref_type(chat_id, type_key) VALUES(?, ?)",
                (chat_id, token),
            )
            self._conn.commit()
            return True

    def clear_user_types(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM user_pref_type WHERE chat_id=?", (chat_id,))
            self._conn.commit()

    def list_user_types(self, chat_id: int) -> set[str]:
        with self._lock:
            cur = self._conn.execute("SELECT type_key FROM user_pref_type WHERE chat_id=?", (chat_id,))
            return {str(r[0]) for r in cur.fetchall()}

    def set_user_range(self, chat_id: int, range_key: str) -> None:
        token = (range_key or "24h").strip()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO user_pref_range(chat_id, range_key, updated_at)
                VALUES(?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id)
                DO UPDATE SET range_key=excluded.range_key, updated_at=CURRENT_TIMESTAMP
                """,
                (chat_id, token),
            )
            self._conn.commit()

    def get_user_range(self, chat_id: int, default: str = "24h") -> str:
        with self._lock:
            cur = self._conn.execute("SELECT range_key FROM user_pref_range WHERE chat_id=?", (chat_id,))
            row = cur.fetchone()
            return str(row[0]) if row else default

    # News data
    def add_news_item(self, item: NewsItem) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO news_items(
                    external_id, source_id, source_name, source_url, source_kind,
                    title, body, link, media_url, media_type, published_at,
                    content_type, geography_id, geography_name, topic_id, topic_name,
                    credibility_label, credibility_score
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.external_id,
                    item.source_id,
                    item.source_name,
                    item.source_url,
                    item.source_kind,
                    item.title,
                    item.body,
                    item.link,
                    item.media_url,
                    item.media_type,
                    item.published_at.isoformat(),
                    item.content_type,
                    item.geography_id,
                    item.geography_name,
                    item.topic_id,
                    item.topic_name,
                    item.credibility_label,
                    item.credibility_score,
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def _row_to_item(self, row: sqlite3.Row) -> StoredNewsItem:
        return StoredNewsItem(
            id=int(row["id"]),
            source_id=int(row["source_id"] or 0),
            source_name=str(row["source_name"]),
            source_url=str(row["source_url"]),
            source_kind=str(row["source_kind"]),
            title=str(row["title"]),
            body=str(row["body"]),
            translated_title=row["translated_title"],
            translated_body=row["translated_body"],
            link=str(row["link"]),
            media_url=row["media_url"],
            media_type=row["media_type"],
            published_at=datetime.fromisoformat(str(row["published_at"])),
            content_type=str(row["content_type"]),
            geography_id=int(row["geography_id"]) if row["geography_id"] is not None else None,
            geography_name=row["geography_name"],
            topic_id=int(row["topic_id"]) if row["topic_id"] is not None else None,
            topic_name=row["topic_name"],
            credibility_label=str(row["credibility_label"]),
            credibility_score=int(row["credibility_score"]),
        )

    def get_item(self, item_id: int) -> StoredNewsItem | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM news_items WHERE id=?", (item_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def save_translation(self, item_id: int, title_fa: str, body_fa: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE news_items SET translated_title=?, translated_body=? WHERE id=?",
                (title_fa, body_fa, item_id),
            )
            self._conn.commit()

    def list_items_page(
        self,
        *,
        source_ids: set[int] | None,
        geo_ids: set[int] | None,
        topic_ids: set[int] | None,
        type_keys: set[str] | None,
        hours_back: int,
        offset: int,
        limit: int,
    ) -> FilteredPage:
        where: list[str] = []
        params: list[object] = []

        since = datetime.utcnow() - timedelta(hours=max(1, hours_back))
        where.append("datetime(published_at) >= datetime(?)")
        params.append(since.isoformat())

        if source_ids:
            placeholders = ",".join("?" for _ in source_ids)
            where.append(f"source_id IN ({placeholders})")
            params.extend(sorted(source_ids))

        if geo_ids:
            placeholders = ",".join("?" for _ in geo_ids)
            where.append(f"geography_id IN ({placeholders})")
            params.extend(sorted(geo_ids))

        if topic_ids:
            placeholders = ",".join("?" for _ in topic_ids)
            where.append(f"topic_id IN ({placeholders})")
            params.extend(sorted(topic_ids))

        if type_keys:
            placeholders = ",".join("?" for _ in type_keys)
            where.append(f"content_type IN ({placeholders})")
            params.extend(sorted(type_keys))

        where_sql = " AND ".join(where) if where else "1=1"
        sql = (
            "SELECT * FROM news_items "
            f"WHERE {where_sql} "
            "ORDER BY datetime(published_at) DESC "
            "LIMIT ? OFFSET ?"
        )
        query_params = [*params, int(limit) + 1, max(0, int(offset))]

        with self._lock:
            rows = self._conn.execute(sql, query_params).fetchall()

        has_next = len(rows) > limit
        rows = rows[:limit]
        items = [self._row_to_item(r) for r in rows]
        return FilteredPage(
            items=items,
            offset=max(0, int(offset)),
            has_prev=offset > 0,
            has_next=has_next,
        )

    # Ratings and comments
    def set_rating(self, chat_id: int, item_id: int, value: int) -> None:
        score = 1 if value >= 1 else -1
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ratings(chat_id, item_id, value, updated_at)
                VALUES(?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id, item_id)
                DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
                """,
                (chat_id, item_id, score),
            )
            self._conn.commit()

    def get_rating_counts(self, item_id: int) -> tuple[int, int]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                  SUM(CASE WHEN value=1 THEN 1 ELSE 0 END) AS up_count,
                  SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END) AS down_count
                FROM ratings
                WHERE item_id=?
                """,
                (item_id,),
            ).fetchone()
            up = int(row["up_count"] or 0) if row else 0
            down = int(row["down_count"] or 0) if row else 0
            return up, down

    def add_comment(self, item_id: int, chat_id: int, comment: str) -> None:
        token = (comment or "").strip()
        if not token:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO comments(item_id, chat_id, comment) VALUES(?, ?, ?)",
                (item_id, chat_id, token[:1200]),
            )
            self._conn.commit()

    def list_comments(self, item_id: int, limit: int = 5) -> list[str]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT comment FROM comments WHERE item_id=? ORDER BY id DESC LIMIT ?",
                (item_id, max(1, limit)),
            )
            return [str(r[0]) for r in cur.fetchall()]

    # User transient state
    def set_user_state(self, chat_id: int, state_key: str | None, state_value: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO user_state(chat_id, state_key, state_value, updated_at)
                VALUES(?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(chat_id)
                DO UPDATE SET state_key=excluded.state_key, state_value=excluded.state_value, updated_at=CURRENT_TIMESTAMP
                """,
                (chat_id, state_key, state_value),
            )
            self._conn.commit()

    def get_user_state(self, chat_id: int) -> tuple[str | None, str | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT state_key, state_value FROM user_state WHERE chat_id=?",
                (chat_id,),
            ).fetchone()
            if not row:
                return None, None
            return row["state_key"], row["state_value"]

    def clear_user_state(self, chat_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM user_state WHERE chat_id=?", (chat_id,))
            self._conn.commit()

    # Range helpers
    @staticmethod
    def range_key_to_hours(range_key: str) -> int:
        mapping = {key: hours for key, _, hours in DEFAULT_TIME_RANGES}
        return int(mapping.get((range_key or "24h").strip(), 24))

    def count_items_last_hours(self, hours: int = 24) -> int:
        since = datetime.utcnow() - timedelta(hours=max(1, hours))
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(1) FROM news_items WHERE datetime(published_at) >= datetime(?)",
                (since.isoformat(),),
            ).fetchone()
            return int(row[0] or 0)
