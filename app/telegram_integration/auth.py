"""LEGACY Telegram Login Widget verification (server side).

Kept only as an opt-in fallback (TELEGRAM_LEGACY_WIDGET=1). The primary method is
"Log In with Telegram" (OpenID Connect) in ``oidc.py``.

Algorithm (Telegram Login Widget, "Checking authorization"):
    data_check_string = "\\n".join(sorted(f"{key}={value}") for every received field except hash)
    secret_key        = SHA256(bot_token)                  # raw digest bytes
    valid             = hex(HMAC_SHA256(secret_key, data_check_string)) == hash
plus a freshness check on auth_date. Only the backend knows the bot token.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Mapping

REQUIRED = ("id", "auth_date", "hash")
KNOWN_FIELDS = ("id", "first_name", "last_name", "username", "photo_url", "auth_date", "hash")
MAX_FIELD_LEN = 512
CLOCK_SKEW = 60

# Error codes are fixed strings so nothing user-controlled is ever reflected back.
ERROR_MESSAGES = {
    "not_configured": "Telegram login is not configured on this server.",
    "legacy_disabled": "The legacy Telegram Login Widget is disabled on this server; use Log In with Telegram.",
    "missing_fields": "The Telegram login data is incomplete.",
    "invalid_format": "The Telegram login data is malformed.",
    "bad_hash": "The Telegram login signature is invalid.",
    "expired": "The Telegram login has expired. Please connect again.",
    "future_date": "The Telegram login timestamp is in the future.",
    "replayed": "This Telegram login has already been used. Please connect again.",
}


class TelegramAuthError(Exception):
    def __init__(self, code: str):
        super().__init__(ERROR_MESSAGES.get(code, code))
        self.code = code


@dataclass(frozen=True)
class TelegramUser:
    id: int
    first_name: str
    last_name: str | None
    username: str | None
    photo_url: str | None
    auth_date: int
    hash: str


def data_check_string(fields: Mapping[str, str]) -> str:
    return "\n".join(f"{k}={fields[k]}" for k in sorted(fields) if k != "hash")


def sign(fields: Mapping[str, str], bot_token: str) -> str:
    """HMAC used by Telegram. Exposed for tests/tools; never called with user-supplied tokens."""
    secret = hashlib.sha256(bot_token.encode()).digest()
    return hmac.new(secret, data_check_string(fields).encode(), hashlib.sha256).hexdigest()


def verify_login(fields: Mapping[str, str], bot_token: str, max_age: int, now: float | None = None) -> TelegramUser:
    """Validate widget data. Raises TelegramAuthError with a fixed code on any problem."""
    if not bot_token:
        raise TelegramAuthError("not_configured")
    if any(k not in fields or not str(fields[k]).strip() for k in REQUIRED):
        raise TelegramAuthError("missing_fields")
    if len(fields) > 20 or any(len(str(k)) > 64 or len(str(v)) > MAX_FIELD_LEN for k, v in fields.items()):
        raise TelegramAuthError("invalid_format")
    received = str(fields["hash"]).lower()
    if len(received) != 64 or any(c not in "0123456789abcdef" for c in received):
        raise TelegramAuthError("invalid_format")
    # Signature first: nothing else in the payload is trusted before it verifies.
    if not hmac.compare_digest(sign({k: str(v) for k, v in fields.items()}, bot_token), received):
        raise TelegramAuthError("bad_hash")
    try:
        uid = int(fields["id"])
        auth_date = int(fields["auth_date"])
    except ValueError as exc:
        raise TelegramAuthError("invalid_format") from exc
    now = time.time() if now is None else now
    if auth_date > now + CLOCK_SKEW:
        raise TelegramAuthError("future_date")
    if now - auth_date > max_age:
        raise TelegramAuthError("expired")
    photo = fields.get("photo_url") or None
    if photo and not photo.startswith("https://"):
        photo = None
    return TelegramUser(id=uid, first_name=str(fields.get("first_name") or ""),
                        last_name=fields.get("last_name") or None, username=fields.get("username") or None,
                        photo_url=photo, auth_date=auth_date, hash=received)
