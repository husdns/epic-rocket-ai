"""Server-side sessions for connected Telegram accounts.

* The browser holds only a random 256-bit token in an HttpOnly, SameSite=Lax cookie
  (Secure unless explicitly disabled for local http development).
* The database stores SHA-256(token), never the token itself.
* State-changing requests also require a per-session CSRF token sent in a header.
* Each legacy-widget login hash can be used once (replay protection); OIDC logins are
  single-use through their one-time ``state`` and authorization code.
* No Telegram password, login code (OTP) or Telegram client session is ever received or stored:
  only the verified public profile (ID, name, username, photo URL) and the OIDC subject.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
from typing import Any

from ..db import Database

COOKIE_NAME = "epic_rocket_session"
CSRF_HEADER = "X-CSRF-Token"

SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_users (
    telegram_id   INTEGER PRIMARY KEY,
    first_name    TEXT NOT NULL,
    last_name     TEXT,
    username      TEXT,
    photo_url     TEXT,
    auth_date     INTEGER NOT NULL,
    connected_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_sessions (
    token_hash    TEXT PRIMARY KEY,
    telegram_id   INTEGER NOT NULL,
    csrf_token    TEXT NOT NULL,
    created_at    INTEGER NOT NULL,
    expires_at    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tg_sessions_user ON telegram_sessions(telegram_id);
CREATE TABLE IF NOT EXISTS telegram_used_logins (
    hash_digest   TEXT PRIMARY KEY,
    used_at       INTEGER NOT NULL
);
"""

AUTH_METHODS = ("oidc", "legacy_widget")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class SessionStore:
    def __init__(self, db: Database, ttl: int, replay_window: int) -> None:
        self.db = db
        self.ttl = ttl
        self.replay_window = replay_window
        with db.transaction() as c:
            c.executescript(SCHEMA)
            # v1.1 -> v1.2 migration
            if "oidc_sub" not in {r[1] for r in c.execute("PRAGMA table_info(telegram_users)")}:
                c.execute("ALTER TABLE telegram_users ADD COLUMN oidc_sub TEXT")
            if "auth_method" not in {r[1] for r in c.execute("PRAGMA table_info(telegram_sessions)")}:
                c.execute("ALTER TABLE telegram_sessions ADD COLUMN auth_method TEXT NOT NULL "
                          "DEFAULT 'legacy_widget'")

    # ---------------------------------------------------------- login
    def consume_login(self, user: Any) -> bool:
        """Record a verified login hash; False if it was already used (replay)."""
        now = int(time.time())
        with self.db.transaction() as c:
            c.execute("DELETE FROM telegram_used_logins WHERE used_at < ?", (now - self.replay_window - 3600,))
            try:
                c.execute("INSERT INTO telegram_used_logins (hash_digest, used_at) VALUES (?, ?)",
                          (_digest(user.hash), now))
            except sqlite3.IntegrityError:
                return False
        return True

    def create(self, user: Any, method: str, replace_token: str | None = None) -> tuple[str, str]:
        """Store/refresh the verified profile and start a session. Returns (session token, csrf token).

        ``user`` is a verified ``TelegramUser`` (legacy widget) or ``OIDCUser``; ``method`` records which."""
        if method not in AUTH_METHODS:
            raise ValueError("unknown auth method")
        sub = getattr(user, "sub", None)
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        with self.db.transaction() as c:
            c.execute("DELETE FROM telegram_sessions WHERE expires_at < ?", (now,))
            if replace_token:
                c.execute("DELETE FROM telegram_sessions WHERE token_hash = ?", (_digest(replace_token),))
            c.execute(
                "INSERT INTO telegram_users (telegram_id, first_name, last_name, username, photo_url, auth_date, "
                "connected_at, oidc_sub) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(telegram_id) DO UPDATE SET "
                "first_name = excluded.first_name, last_name = excluded.last_name, username = excluded.username, "
                "photo_url = excluded.photo_url, auth_date = excluded.auth_date, "
                "oidc_sub = COALESCE(excluded.oidc_sub, telegram_users.oidc_sub)",
                (user.id, user.first_name, user.last_name, user.username, user.photo_url, user.auth_date, now, sub))
            c.execute("INSERT INTO telegram_sessions (token_hash, telegram_id, csrf_token, created_at, expires_at, "
                      "last_seen, auth_method) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (_digest(token), user.id, csrf, now, now + self.ttl, now, method))
        return token, csrf

    # -------------------------------------------------------- lookup
    def get(self, token: str | None) -> dict[str, Any] | None:
        if not token or len(token) > 128:
            return None
        now = int(time.time())
        with self.db.transaction() as c:
            row = c.execute(
                "SELECT s.token_hash, s.telegram_id, s.csrf_token, s.created_at, s.expires_at, s.auth_method, u.first_name, "
                "u.last_name, u.username, u.photo_url, u.connected_at FROM telegram_sessions s "
                "JOIN telegram_users u ON u.telegram_id = s.telegram_id WHERE s.token_hash = ?",
                (_digest(token),)).fetchone()
            if not row:
                return None
            if row["expires_at"] < now:
                c.execute("DELETE FROM telegram_sessions WHERE token_hash = ?", (row["token_hash"],))
                return None
            c.execute("UPDATE telegram_sessions SET last_seen = ? WHERE token_hash = ?", (now, row["token_hash"]))
        return dict(row)

    @staticmethod
    def csrf_ok(session: dict[str, Any] | None, header_value: str | None) -> bool:
        return bool(session and header_value and hmac.compare_digest(session["csrf_token"], header_value))

    def has_active(self) -> bool:
        with self.db.transaction() as c:
            return c.execute("SELECT 1 FROM telegram_sessions WHERE expires_at >= ? LIMIT 1",
                             (int(time.time()),)).fetchone() is not None

    # ----------------------------------------------------- disconnect
    def revoke(self, token: str) -> None:
        with self.db.transaction() as c:
            c.execute("DELETE FROM telegram_sessions WHERE token_hash = ?", (_digest(token),))

    def forget_user(self, telegram_id: int) -> None:
        """Delete the stored profile and every session of this Telegram account."""
        with self.db.transaction() as c:
            c.execute("DELETE FROM telegram_sessions WHERE telegram_id = ?", (telegram_id,))
            c.execute("DELETE FROM telegram_users WHERE telegram_id = ?", (telegram_id,))
