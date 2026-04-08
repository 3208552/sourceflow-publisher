from __future__ import annotations

import argparse
import base64
import json
from datetime import datetime, timezone
from pathlib import Path
import urllib.request


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke-test the SourceFlow dashboard and Telegram publish flow.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8010")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="change-me")
    parser.add_argument("--channel-chat-id", default="@your_channel_or_numeric_id")
    parser.add_argument("--owner-chat-id", default="123456789")
    parser.add_argument("--test-messages", type=int, default=2)
    parser.add_argument("--publish-count", type=int, default=1)
    parser.add_argument("--run-pipeline", action="store_true")
    parser.add_argument("--report", default="")
    return parser


class ApiClient:
    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base_url = base_url.rstrip("/")
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {token}"

    def request(self, method: str, path: str, payload: dict | None = None, auth: bool = True) -> tuple[int, object]:
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if auth:
            headers["Authorization"] = self.auth_header
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=90) as response:
            raw = response.read()
            content_type = response.headers.get("Content-Type", "")
            if "application/json" in content_type:
                return response.status, json.loads(raw.decode("utf-8"))
            return response.status, raw.decode("utf-8", "replace")


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> int:
    args = build_parser().parse_args()
    client = ApiClient(args.base_url, args.username, args.password)
    report: dict[str, object] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "checks": [],
        "messages": [],
        "published": [],
    }

    def record(name: str, status: str, details: object) -> None:
        report["checks"].append({"name": name, "status": status, "details": details})

    try:
        status, health = client.request("GET", "/health", auth=False)
        check(status == 200 and isinstance(health, dict) and health.get("ok") is True, "Health check failed")
        record("health", "ok", health)

        status, admin_html = client.request("GET", "/admin")
        check(status == 200 and "SourceFlow Publisher" in str(admin_html), "Admin page did not load correctly")
        record("admin", "ok", {"title_found": "SourceFlow Publisher" in str(admin_html)})

        status, runtime = client.request("GET", "/api/runtime-config")
        check(status == 200 and isinstance(runtime, dict) and runtime.get("ok") is True, "Runtime config fetch failed")
        values = runtime.get("values", {})
        record("runtime-config:get", "ok", values)

        patch_payload = {
            "telegram_channel_id": values.get("telegram_channel_id"),
            "telegram_channel_url": values.get("telegram_channel_url"),
            "telegram_bot_username": values.get("telegram_bot_username"),
            "telegram_update_mode": values.get("telegram_update_mode"),
            "telegram_owner_chat_id": values.get("telegram_owner_chat_id"),
            "approval_mode": values.get("approval_mode"),
            "scrape_account_batch_size": values.get("scrape_account_batch_size"),
            "max_tweets_per_account": values.get("max_tweets_per_account"),
            "max_posts_per_hour": values.get("max_posts_per_hour"),
        }
        status, patched = client.request("PATCH", "/api/runtime-config", patch_payload)
        check(status == 200 and isinstance(patched, dict) and patched.get("ok") is True, "Runtime config patch failed")
        record("runtime-config:patch", "ok", patched)

        status, bot_status = client.request("GET", "/api/bot-status")
        check(status == 200 and isinstance(bot_status, dict) and bot_status.get("ok") is True, "Bot status fetch failed")
        record("bot-status", "ok", {
            "bot_username": bot_status.get("bot", {}).get("username"),
            "channel_title": bot_status.get("channel", {}).get("title"),
            "channel_id": bot_status.get("channel", {}).get("id"),
        })

        status, targets = client.request("GET", "/api/publish-targets")
        check(status == 200 and isinstance(targets, dict) and targets.get("ok") is True, "Publish targets fetch failed")
        record("publish-targets:get", "ok", {"count": len(targets.get("items", []))})

        status, created = client.request("POST", "/api/publish-targets", {
            "chat_id": args.owner_chat_id,
            "label": "temporary smoke target",
            "enabled": True,
        })
        check(status == 200 and isinstance(created, dict) and created.get("ok") is True, "Temp publish target creation failed")
        temp_target_id = int(created["id"])
        record("publish-targets:create", "ok", created)

        status, deleted = client.request("DELETE", f"/api/publish-targets/{temp_target_id}")
        check(status == 200 and isinstance(deleted, dict) and deleted.get("ok") is True, "Temp publish target delete failed")
        record("publish-targets:delete", "ok", deleted)

        status, accounts = client.request("GET", "/api/accounts")
        check(status == 200 and isinstance(accounts, list) and accounts, "Accounts fetch failed")
        account_id = int(accounts[0]["id"])
        record("accounts:list", "ok", {"count": len(accounts), "sample_id": account_id})

        status, catalog = client.request("GET", "/api/accounts/catalog")
        check(status == 200 and isinstance(catalog, dict) and catalog.get("ok") is True, "Accounts catalog fetch failed")
        record("accounts:catalog", "ok", {
            "total": catalog.get("summary", {}).get("total"),
            "publish_enabled": catalog.get("summary", {}).get("publish_enabled"),
            "categories": len(catalog.get("categories", [])),
        })

        status, profile = client.request("GET", f"/api/accounts/{account_id}/profile")
        check(status == 200 and isinstance(profile, dict) and profile.get("ok") is True, "Account profile fetch failed")
        record("accounts:profile", "ok", {"id": profile.get("id"), "handle": profile.get("handle")})

        for index in range(1, max(0, args.test_messages) + 1):
            status, msg = client.request("POST", "/api/telegram/test-message", {
                "chat_id": args.channel_chat_id,
                "text": f"SourceFlow dashboard smoke test #{index} - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            })
            check(status == 200 and isinstance(msg, dict) and msg.get("ok") is True, f"Channel test message {index} failed")
            report["messages"].append({
                "index": index,
                "chat_id": msg.get("chat_id"),
                "message_id": msg.get("message_id"),
            })
        record("telegram:test-message", "ok", report["messages"])

        status, queued = client.request("GET", f"/api/tweets?status_filter=queued&limit={max(3, args.publish_count + 2)}")
        check(status == 200 and isinstance(queued, list), "Queued tweets fetch failed")
        publish_ids = [int(item["id"]) for item in queued[: max(0, args.publish_count)]]
        for tweet_id in publish_ids:
            status, published = client.request("POST", f"/api/tweets/{tweet_id}/publish-now", {
                "published_by": args.username,
            })
            check(status == 200 and isinstance(published, dict) and published.get("ok") is True, f"Publish-now failed for tweet {tweet_id}")
            report["published"].append({
                "tweet_id": tweet_id,
                "chat_id": published.get("chat_id"),
                "message_id": published.get("message_id"),
                "post_status": published.get("post_status"),
            })
        record("tweets:publish-now", "ok", report["published"])

        status, published_items = client.request("GET", f"/api/tweets?status_filter=published&limit={max(3, args.publish_count + 2)}")
        check(status == 200 and isinstance(published_items, list), "Published tweets fetch failed")
        record("tweets:published", "ok", [
            {
                "id": item.get("id"),
                "handle": item.get("handle"),
                "post_status": item.get("post_status"),
                "format_ok": item.get("format_ok"),
            }
            for item in published_items[:5]
        ])

        if args.run_pipeline:
            status, pipeline = client.request("POST", "/api/tasks/run", {})
            check(status == 200 and isinstance(pipeline, dict) and pipeline.get("ok") is True, "Pipeline trigger failed")
            record("tasks:run", "ok", pipeline)

        if args.report:
            report_path = Path(args.report)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        report["error"] = str(exc)
        if args.report:
            report_path = Path(args.report)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
