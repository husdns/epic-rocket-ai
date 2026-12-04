"""Optional site-wide access protection (HTTP Basic) for public / cloud deployments.

Configured only through environment variables, never stored in the database or sent to the browser:

    EPIC_ACCESS_USER        user name
    EPIC_ACCESS_PASSWORD    password (at least 12 characters)
    EPIC_REQUIRE_ACCESS=1   refuse to start unless both are set (the Docker image sets this)

`/healthz` stays open so the hosting platform's health check works; it returns only {"status": "ok"}.
Repeated failed logins from one client are slowed down with HTTP 429.
"""

from __future__ import annotations

import base64
import hmac
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from starlette.responses import PlainTextResponse

OPEN_PATHS = frozenset({"/healthz"})
MIN_PASSWORD = 12
MAX_FAILURES = 10          # per client ...
FAILURE_WINDOW = 300.0     # ... per 5 minutes


class AccessConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class AccessSettings:
    user: str = ""
    password: str = ""
    required: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.user and self.password)

    @classmethod
    def from_env(cls) -> "AccessSettings":
        e = os.environ.get
        return cls(user=e("EPIC_ACCESS_USER", "").strip(), password=e("EPIC_ACCESS_PASSWORD", ""),
                   required=e("EPIC_REQUIRE_ACCESS", "0").strip().lower() in ("1", "true", "yes"))

    def validate(self) -> None:
        if bool(self.user) != bool(self.password):
            raise AccessConfigError("Set both EPIC_ACCESS_USER and EPIC_ACCESS_PASSWORD, or neither.")
        if self.password and len(self.password) < MIN_PASSWORD:
            raise AccessConfigError(f"EPIC_ACCESS_PASSWORD must be at least {MIN_PASSWORD} characters.")
        if self.required and not self.enabled:
            raise AccessConfigError(
                "EPIC_REQUIRE_ACCESS=1 but no access credentials are configured. Set EPIC_ACCESS_USER and "
                "EPIC_ACCESS_PASSWORD (as secrets of your hosting platform) so the public URL is not open to anyone.")


def _client(scope) -> str:
    c = scope.get("client")
    return c[0] if c else "?"


class BasicAuthMiddleware:
    """Pure ASGI middleware (works for every route, static files and docs)."""

    def __init__(self, app, settings: AccessSettings):
        self.app = app
        self.settings = settings
        self._user = settings.user.encode()
        self._password = settings.password.encode()
        self._failures: dict[str, deque] = defaultdict(deque)

    def _check(self, header: str | None) -> bool:
        if not header or not header.lower().startswith("basic "):
            return False
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True)
        except (ValueError, base64.binascii.Error):
            return False
        user, sep, password = raw.partition(b":")
        ok_user = hmac.compare_digest(user, self._user)
        ok_password = hmac.compare_digest(password, self._password)
        return bool(sep) and ok_user and ok_password

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not self.settings.enabled \
                or scope.get("path") in OPEN_PATHS:
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        client = _client(scope)
        now = time.monotonic()
        fails = self._failures[client]
        while fails and now - fails[0] > FAILURE_WINDOW:
            fails.popleft()
        if len(fails) >= MAX_FAILURES:
            resp = PlainTextResponse("Too many failed sign-in attempts. Try again in a few minutes.",
                                     status_code=429, headers={"Retry-After": str(int(FAILURE_WINDOW))})
            return await resp(scope, receive, send)
        if self._check(headers.get("authorization")):
            fails.clear()
            return await self.app(scope, receive, send)
        if "authorization" in headers:
            fails.append(now)
        if not fails and client in self._failures:
            del self._failures[client]
        resp = PlainTextResponse("Authentication required.", status_code=401,
                                 headers={"WWW-Authenticate": 'Basic realm="EPIC ROCKET AI", charset="UTF-8"',
                                          "Cache-Control": "no-store"})
        return await resp(scope, receive, send)
