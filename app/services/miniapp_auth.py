from __future__ import annotations

import hmac
import time
from hashlib import sha256


TOKEN_MAX_AGE_SECONDS = 30 * 24 * 60 * 60


def _secret(bot_token: str) -> bytes:
    return hmac.new(b"SourceFlowMiniApp", bot_token.encode("utf-8"), sha256).digest()


def build_miniapp_access_token(bot_token: str, user_id: int, *, issued_at: int | None = None) -> str:
    issued = issued_at or int(time.time())
    payload = f"{int(user_id)}:{issued}"
    signature = hmac.new(_secret(bot_token), payload.encode("utf-8"), sha256).hexdigest()
    return f"{payload}:{signature}"


def verify_miniapp_access_token(bot_token: str, token: str, *, max_age_seconds: int = TOKEN_MAX_AGE_SECONDS) -> int | None:
    raw = str(token or "").strip()
    if not raw:
        return None

    try:
        user_id_raw, issued_raw, signature = raw.split(":", 2)
        user_id = int(user_id_raw)
        issued_at = int(issued_raw)
    except (TypeError, ValueError):
        return None

    payload = f"{user_id}:{issued_at}"
    expected = hmac.new(_secret(bot_token), payload.encode("utf-8"), sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return None

    now = int(time.time())
    if abs(now - issued_at) > max_age_seconds:
        return None

    return user_id
