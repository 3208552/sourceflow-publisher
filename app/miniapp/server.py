from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from aiohttp import web

from app.config import AppConfig
from app.db import Database
from app.scheduler import RuntimeScheduleController
from app.services.orchestrator import NewsOrchestrator
from app.utils import format_shamsi

logger = logging.getLogger(__name__)


def _normalize_target(raw: str) -> str:
    token = (raw or "").strip()
    if not token:
        return ""
    lowered = token.lower()
    if lowered.startswith("https://t.me/") or lowered.startswith("http://t.me/"):
        handle = token.rstrip("/").split("/")[-1]
        return f"@{handle.lstrip('@')}" if handle else ""
    if lowered.startswith("t.me/"):
        handle = token.rstrip("/").split("/")[-1]
        return f"@{handle.lstrip('@')}" if handle else ""
    if token.startswith("@"):
        return token
    try:
        return str(int(token))
    except Exception:
        return token


class MiniAppServer:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        orchestrator: NewsOrchestrator,
        schedule_controller: RuntimeScheduleController,
    ):
        self.config = config
        self.db = db
        self.orchestrator = orchestrator
        self.schedule_controller = schedule_controller

        self._app = web.Application(client_max_size=2 * 1024 * 1024)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

        self._panel_html_template = self._load_panel_template()

        self._app.add_routes(
            [
                web.get("/health", self.health),
                web.get("/panel", self.panel_page),
                web.get("/miniapp", self.panel_page),
                web.get("/miniapp/", self.panel_page),
                web.post("/api/me", self.api_me),
                web.post("/api/state", self.api_state),
                web.post("/api/topic/add", self.api_topic_add),
                web.post("/api/topic/remove", self.api_topic_remove),
                web.post("/api/topic/set", self.api_topic_set),
                web.post("/api/schedule/set", self.api_schedule_set),
                web.post("/api/target/add", self.api_target_add),
                web.post("/api/target/remove", self.api_target_remove),
                web.post("/api/search", self.api_search),
                web.post("/api/admin/add", self.api_admin_add),
                web.post("/api/admin/remove", self.api_admin_remove),
                web.post("/api/action", self.api_action),
                web.post("/api/broadcast", self.api_broadcast),
            ]
        )

    async def start(self) -> None:
        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=self.config.mini_app_bind_host, port=self.config.mini_app_bind_port)
        await self._site.start()
        logger.info(
            "Mini app started on %s:%s",
            self.config.mini_app_bind_host,
            self.config.mini_app_bind_port,
        )

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    def _load_panel_template(self) -> str:
        template_path = Path(__file__).with_name("panel.html")
        return template_path.read_text(encoding="utf-8")

    def _render_panel(self) -> str:
        panel_url = f"{self.config.mini_app_base_url.rstrip('/')}/miniapp" if self.config.mini_app_base_url else ""
        return (
            self._panel_html_template.replace("__CHANNEL_TAG__", self.config.channel_public_tag)
            .replace("__CHANNEL_URL__", self.config.target_channel_url)
            .replace("__MINIAPP_URL__", panel_url)
        )

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "miniapp"})

    async def panel_page(self, request: web.Request) -> web.Response:
        html = self._render_panel()
        return web.Response(text=html, content_type="text/html")

    async def _read_json(self, request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
            if isinstance(data, dict):
                return data
        except Exception:
            return {}
        return {}

    def _extract_init_data(self, request: web.Request, payload: dict[str, Any]) -> str:
        candidate = str(payload.get("init_data") or "").strip()
        if candidate:
            return candidate

        header_value = request.headers.get("X-Telegram-Init-Data", "").strip()
        if header_value:
            return header_value

        query_value = request.query.get("init_data", "").strip()
        if query_value:
            return query_value

        return ""

    def _verify_init_data(self, init_data: str) -> dict[str, Any] | None:
        if not init_data:
            return None

        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        hash_value = pairs.pop("hash", "")
        if not hash_value:
            return None

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))

        secret_key = hmac.new(b"WebAppData", self.config.bot_token.encode("utf-8"), sha256).digest()
        calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), sha256).hexdigest()

        if not hmac.compare_digest(calculated_hash, hash_value):
            return None

        auth_date_raw = pairs.get("auth_date", "0")
        try:
            auth_date = int(auth_date_raw)
        except ValueError:
            auth_date = 0

        if auth_date:
            now = int(time.time())
            if abs(now - auth_date) > self.config.mini_app_auth_max_age_seconds:
                return None

        user_payload: dict[str, Any] = {}
        raw_user = pairs.get("user", "")
        if raw_user:
            try:
                parsed_user = json.loads(raw_user)
                if isinstance(parsed_user, dict):
                    user_payload = parsed_user
            except Exception:
                user_payload = {}

        return {
            "auth_date": auth_date,
            "user": user_payload,
            "raw": pairs,
        }

    async def _auth(self, request: web.Request, require_super: bool = False) -> tuple[dict[str, Any], dict[str, Any], int, bool, bool]:
        payload = await self._read_json(request)
        init_data = self._extract_init_data(request, payload)
        verified = self._verify_init_data(init_data)
        if not verified:
            raise web.HTTPUnauthorized(reason="invalid_init_data")

        user = verified.get("user") or {}
        user_id = int(user.get("id") or 0)
        if not user_id:
            raise web.HTTPUnauthorized(reason="invalid_user")

        is_super = user_id in self.config.super_admin_ids
        is_admin = is_super or self.db.is_bot_admin(user_id)

        if not is_admin:
            raise web.HTTPForbidden(reason="not_admin")
        if require_super and not is_super:
            raise web.HTTPForbidden(reason="super_admin_required")

        return payload, user, user_id, is_admin, is_super

    async def api_me(self, request: web.Request) -> web.Response:
        _, user, user_id, _, is_super = await self._auth(request)
        return web.json_response(
            {
                "ok": True,
                "user": {
                    "id": user_id,
                    "username": user.get("username"),
                    "first_name": user.get("first_name"),
                    "last_name": user.get("last_name"),
                },
                "is_super_admin": is_super,
            }
        )

    async def api_state(self, request: web.Request) -> web.Response:
        _, _, _, _, is_super = await self._auth(request)
        topics = self.db.list_topics()
        runtime = self.schedule_controller.get_current()
        targets = self.db.list_publish_targets(self.config.target_channel_id)

        helper_admins = [
            {
                "user_id": uid,
                "username": username,
                "first_name": first_name,
                "created_at": created_at,
            }
            for uid, username, first_name, created_at in self.db.list_bot_admins()
        ]

        return web.json_response(
            {
                "ok": True,
                "channel": {
                    "tag": self.config.channel_public_tag,
                    "url": self.config.target_channel_url,
                },
                "topics": topics,
                "super_admin_ids": self.config.super_admin_ids,
                "helper_admins": helper_admins if is_super else [],
                "can_manage_admins": is_super,
                "schedule": {
                    "fast_alert_enabled": runtime.fast_alert_enabled,
                    "fast_alert_interval_seconds": runtime.fast_alert_interval_seconds,
                    "poll_interval_minutes": runtime.poll_interval_minutes,
                    "hourly_report_minutes": runtime.hourly_report_minutes,
                    "daily_report_hour": runtime.daily_report_hour,
                },
                "targets": targets,
            }
        )

    async def api_topic_add(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        keyword = str(payload.get("keyword") or "").strip()
        if not keyword:
            raise web.HTTPBadRequest(reason="keyword_required")
        created = self.db.add_topic(keyword)
        return web.json_response({"ok": True, "created": created, "topics": self.db.list_topics()})

    async def api_topic_remove(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        keyword = str(payload.get("keyword") or "").strip()
        if not keyword:
            raise web.HTTPBadRequest(reason="keyword_required")
        removed = self.db.remove_topic(keyword)
        return web.json_response({"ok": True, "removed": removed, "topics": self.db.list_topics()})

    async def api_topic_set(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        raw_topics = payload.get("topics")
        topics: list[str] = []

        if isinstance(raw_topics, list):
            topics = [str(item).strip() for item in raw_topics if str(item).strip()]
        elif isinstance(raw_topics, str):
            topics = [item.strip() for item in raw_topics.split(",") if item.strip()]

        if not topics:
            raise web.HTTPBadRequest(reason="topics_required")

        self.db.replace_topics(topics)
        return web.json_response({"ok": True, "topics": self.db.list_topics()})

    async def api_schedule_set(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        key = str(payload.get("key") or "").strip().lower()
        value_raw = payload.get("value")
        if not key:
            raise web.HTTPBadRequest(reason="key_required")

        try:
            if key == "fast_enabled":
                token = str(value_raw).strip().lower()
                runtime = self.schedule_controller.update(
                    fast_alert_enabled=token in {"1", "true", "yes", "on", "y"}
                )
            elif key == "fast":
                runtime = self.schedule_controller.update(fast_alert_interval_seconds=int(value_raw))
            elif key == "poll":
                runtime = self.schedule_controller.update(poll_interval_minutes=int(value_raw))
            elif key == "hourly":
                runtime = self.schedule_controller.update(hourly_report_minutes=int(value_raw))
            elif key in {"daily", "daily_hour"}:
                runtime = self.schedule_controller.update(daily_report_hour=int(value_raw))
            else:
                raise web.HTTPBadRequest(reason="invalid_key")
        except web.HTTPException:
            raise
        except Exception:
            raise web.HTTPBadRequest(reason="invalid_value")

        return web.json_response({"ok": True, "schedule": runtime.as_dict()})

    async def api_target_add(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        target = _normalize_target(str(payload.get("target") or ""))
        if not target:
            raise web.HTTPBadRequest(reason="target_required")
        created = self.db.add_publish_target(target, default_target=self.config.target_channel_id)
        return web.json_response(
            {
                "ok": True,
                "created": created,
                "targets": self.db.list_publish_targets(self.config.target_channel_id),
            }
        )

    async def api_target_remove(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        target = _normalize_target(str(payload.get("target") or ""))
        if not target:
            raise web.HTTPBadRequest(reason="target_required")
        removed = self.db.remove_publish_target(target, default_target=self.config.target_channel_id)
        return web.json_response(
            {
                "ok": True,
                "removed": removed,
                "targets": self.db.list_publish_targets(self.config.target_channel_id),
            }
        )

    async def api_search(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        query = str(payload.get("query") or "").strip()
        if not query:
            raise web.HTTPBadRequest(reason="query_required")

        limit_raw = payload.get("limit")
        try:
            limit = int(limit_raw) if limit_raw is not None else 10
        except Exception:
            limit = 10
        limit = max(1, min(limit, 30))

        source_filters_raw = payload.get("source_filters")
        source_filters: list[str] | None = None
        if isinstance(source_filters_raw, list):
            source_filters = [str(item).strip() for item in source_filters_raw if str(item).strip()]
        elif isinstance(source_filters_raw, str) and source_filters_raw.strip():
            source_filters = [item.strip() for item in source_filters_raw.split(",") if item.strip()]

        rows = self.db.search_news(query=query, limit=limit, source_filters=source_filters)
        results = [
            {
                "id": item.id,
                "title": (item.translated_title or item.title),
                "source": item.source_name,
                "link": item.link,
                "published_at_shamsi": format_shamsi(item.published_at, self.config.timezone),
            }
            for item in rows
        ]
        return web.json_response({"ok": True, "results": results})

    async def api_admin_add(self, request: web.Request) -> web.Response:
        payload, _, actor_user_id, _, _ = await self._auth(request, require_super=True)

        try:
            target_id = int(payload.get("user_id") or 0)
        except ValueError:
            target_id = 0

        if not target_id:
            raise web.HTTPBadRequest(reason="user_id_required")

        if target_id in self.config.super_admin_ids:
            return web.json_response({"ok": True, "created": False, "reason": "already_super_admin"})

        created = self.db.add_bot_admin(
            user_id=target_id,
            username=(str(payload.get("username") or "") or None),
            first_name=(str(payload.get("first_name") or "") or None),
            added_by=actor_user_id,
        )
        return web.json_response({"ok": True, "created": created, "admins": self.db.list_bot_admins()})

    async def api_admin_remove(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request, require_super=True)

        try:
            target_id = int(payload.get("user_id") or 0)
        except ValueError:
            target_id = 0

        if not target_id:
            raise web.HTTPBadRequest(reason="user_id_required")

        if target_id in self.config.super_admin_ids:
            raise web.HTTPBadRequest(reason="cannot_remove_super_admin")

        removed = self.db.remove_bot_admin(target_id)
        return web.json_response({"ok": True, "removed": removed, "admins": self.db.list_bot_admins()})

    async def api_action(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        action = str(payload.get("name") or "").strip()

        if action == "collect_now":
            asyncio.create_task(self.orchestrator.collect_and_publish())
        elif action == "alert_now":
            asyncio.create_task(self.orchestrator.collect_and_publish_fast_alerts())
        elif action == "hourly_now":
            asyncio.create_task(self.orchestrator.send_hourly_report())
        elif action == "daily_now":
            asyncio.create_task(self.orchestrator.send_daily_summary())
        else:
            raise web.HTTPBadRequest(reason="unknown_action")

        return web.json_response({"ok": True, "started": action})

    async def api_broadcast(self, request: web.Request) -> web.Response:
        payload, _, _, _, _ = await self._auth(request)
        text = str(payload.get("text") or "").strip()
        if not text:
            raise web.HTTPBadRequest(reason="text_required")

        asyncio.create_task(self.orchestrator.broadcast_message(text))
        return web.json_response({"ok": True, "started": True})
