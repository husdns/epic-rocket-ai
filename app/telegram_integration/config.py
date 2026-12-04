"""Integration settings. All secrets come from environment variables, never from the database or frontend."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

BOT_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
BOT_TOKEN_RE = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")
CLIENT_ID_RE = re.compile(r"^\d{5,15}$")

# "Log In with Telegram" (OpenID Connect), documented at https://core.telegram.org/bots/telegram-login
TELEGRAM_OIDC_ISSUER = "https://oauth.telegram.org"
ID_TOKEN_ALGS = ("RS256", "ES256", "ES256K", "EdDSA")      # the algorithms BotFather lets you choose


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def _int(v: str | None, default: int, lo: int, hi: int) -> int:
    try:
        n = int(v) if v not in (None, "") else default
    except ValueError:
        n = default
    return max(lo, min(hi, n))


@dataclass(frozen=True)
class IntegrationSettings:
    # --- Telegram account authentication: OpenID Connect (current, preferred) ---
    client_id: str = ""                 # TELEGRAM_CLIENT_ID      - your bot's numeric ID (BotFather > Login Widget)
    client_secret: str = ""             # TELEGRAM_CLIENT_SECRET  - the OIDC client secret (NOT the bot token)
    redirect_uri: str = ""              # TELEGRAM_REDIRECT_URI   - must be registered in BotFather's Allowed URLs
    id_token_alg: str = "RS256"         # TELEGRAM_ID_TOKEN_ALG   - must match the algorithm chosen in BotFather
    oidc_issuer: str = TELEGRAM_OIDC_ISSUER   # fixed in production; overridden only by tests (mock provider)
    oidc_allow_http: bool = False       # tests only (local mock provider); never read from the environment
    # --- legacy Telegram Login Widget (off unless TELEGRAM_LEGACY_WIDGET=1) ---
    legacy_widget: bool = False         # TELEGRAM_LEGACY_WIDGET
    bot_token: str = ""                 # TELEGRAM_BOT_TOKEN  - YOUR bot, used only to verify legacy widget logins
    bot_username: str = ""              # TELEGRAM_BOT_USERNAME
    auth_max_age: int = 86_400          # TELEGRAM_AUTH_MAX_AGE seconds a widget login stays acceptable
    session_ttl: int = 7 * 86_400       # EPIC_SESSION_TTL seconds
    cookie_secure: bool = True          # EPIC_COOKIE_SECURE (set 0 only for plain-http local development)
    feed_url: str = ""                  # EPIC_FEED_URL      - operator-authorised results feed (optional)
    feed_token: str = ""                # EPIC_FEED_TOKEN    - bearer token for that feed
    feed_hmac_secret: str = ""          # EPIC_FEED_HMAC_SECRET - verifies X-Feed-Signature
    feed_poll_seconds: int = 0          # EPIC_FEED_POLL_SECONDS (0 = manual sync only, else >= 15)
    feed_allow_http: bool = False       # EPIC_FEED_ALLOW_HTTP (testing only)
    feed_timeout: int = 10              # EPIC_FEED_TIMEOUT seconds

    @classmethod
    def from_env(cls) -> "IntegrationSettings":
        e = os.environ.get
        poll = _int(e("EPIC_FEED_POLL_SECONDS"), 0, 0, 86_400)
        return cls(
            client_id=(e("TELEGRAM_CLIENT_ID") or "").strip(),
            client_secret=(e("TELEGRAM_CLIENT_SECRET") or "").strip(),
            redirect_uri=(e("TELEGRAM_REDIRECT_URI") or "").strip(),
            id_token_alg=(e("TELEGRAM_ID_TOKEN_ALG") or "RS256").strip(),
            legacy_widget=_bool(e("TELEGRAM_LEGACY_WIDGET"), False),
            bot_token=(e("TELEGRAM_BOT_TOKEN") or "").strip(),
            bot_username=(e("TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@"),
            auth_max_age=_int(e("TELEGRAM_AUTH_MAX_AGE"), 86_400, 60, 30 * 86_400),
            session_ttl=_int(e("EPIC_SESSION_TTL"), 7 * 86_400, 300, 90 * 86_400),
            cookie_secure=_bool(e("EPIC_COOKIE_SECURE"), True),
            feed_url=(e("EPIC_FEED_URL") or "").strip(),
            feed_token=(e("EPIC_FEED_TOKEN") or "").strip(),
            feed_hmac_secret=(e("EPIC_FEED_HMAC_SECRET") or "").strip(),
            feed_poll_seconds=0 if poll == 0 else max(15, poll),
            feed_allow_http=_bool(e("EPIC_FEED_ALLOW_HTTP"), False),
            feed_timeout=_int(e("EPIC_FEED_TIMEOUT"), 10, 2, 60),
        )

    # ------------------------------------------------------------ checks
    def oidc_problems(self) -> list[str]:
        p = []
        if not self.client_id:
            p.append("TELEGRAM_CLIENT_ID is not set.")
        elif not CLIENT_ID_RE.match(self.client_id):
            p.append("TELEGRAM_CLIENT_ID must be your bot's numeric ID (shown in BotFather > Bot Settings > "
                     "Login Widget).")
        if not self.client_secret:
            p.append("TELEGRAM_CLIENT_SECRET is not set.")
        elif BOT_TOKEN_RE.match(self.client_secret):
            p.append("TELEGRAM_CLIENT_SECRET looks like a bot token. Use the Client Secret from BotFather > "
                     "Login Widget, not the bot token.")
        if not self.redirect_uri:
            p.append("TELEGRAM_REDIRECT_URI is not set (e.g. https://your-host/api/telegram/oidc/callback).")
        else:
            ok_scheme = self.redirect_uri.startswith("https://") or (
                self.redirect_uri.startswith("http://") and (self.oidc_allow_http or _is_loopback(self.redirect_uri)))
            if not ok_scheme:
                p.append("TELEGRAM_REDIRECT_URI must use https:// (http:// is accepted only for localhost).")
            if not self.redirect_uri.rstrip("/").endswith("/api/telegram/oidc/callback"):
                p.append("TELEGRAM_REDIRECT_URI must point to /api/telegram/oidc/callback on this server.")
        if self.id_token_alg not in ID_TOKEN_ALGS:
            p.append(f"TELEGRAM_ID_TOKEN_ALG must be one of {', '.join(ID_TOKEN_ALGS)}.")
        return p

    @property
    def oidc_configured(self) -> bool:
        return not self.oidc_problems()

    def login_problems(self) -> list[str]:
        """Problems of the LEGACY widget configuration."""
        p = []
        if not self.bot_token:
            p.append("TELEGRAM_BOT_TOKEN is not set.")
        elif not BOT_TOKEN_RE.match(self.bot_token):
            p.append("TELEGRAM_BOT_TOKEN does not look like a BotFather token.")
        if not self.bot_username:
            p.append("TELEGRAM_BOT_USERNAME is not set.")
        elif not BOT_USERNAME_RE.match(self.bot_username) or not self.bot_username.lower().endswith("bot"):
            p.append("TELEGRAM_BOT_USERNAME must be a bot username ending in 'bot'.")
        if self.bot_username.lower() == "epic_gift_bot":
            p.append("Use your OWN bot for login. @epic_gift_bot belongs to Epic Gift; its token is not available "
                     "to third parties.")
        return p

    @property
    def login_configured(self) -> bool:
        """True when the legacy widget is explicitly enabled AND correctly configured."""
        return self.legacy_widget and not self.login_problems()

    @property
    def auth_method(self) -> str | None:
        if self.oidc_configured:
            return "oidc"
        if self.login_configured:
            return "legacy_widget"
        return None

    def feed_problems(self) -> list[str]:
        if not self.feed_url:
            return ["EPIC_FEED_URL is not set (no authorised results feed)."]
        p = []
        if not (self.feed_url.startswith("https://") or (self.feed_allow_http and self.feed_url.startswith("http://"))):
            p.append("EPIC_FEED_URL must use https://.")
        return p

    @property
    def feed_configured(self) -> bool:
        return not self.feed_problems()

    @property
    def feed_transport_secure(self) -> bool:
        return self.feed_url.startswith("https://")


def _is_loopback(url: str) -> bool:
    from urllib.parse import urlsplit
    return (urlsplit(url).hostname or "") in ("localhost", "127.0.0.1", "::1")
