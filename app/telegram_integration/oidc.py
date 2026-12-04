"""Log In with Telegram: OpenID Connect authorization-code flow with PKCE (server side).

This is the method Telegram currently documents at https://core.telegram.org/bots/telegram-login.
The older JavaScript "Telegram Login Widget" (``auth.py``) is kept only as an opt-in legacy fallback.

Flow
----
1. ``GET /api/telegram/login``: the server creates a random ``state`` and a PKCE ``code_verifier``.
   They are stored server-side and bound to this browser by a short-lived HttpOnly cookie. Then
   the browser is redirected to ``https://oauth.telegram.org/auth``
   (``response_type=code``, ``client_id``, ``redirect_uri``, ``scope=openid profile``, ``state``,
   ``code_challenge=BASE64URL(SHA256(verifier))``, ``code_challenge_method=S256``).
2. The user confirms in Telegram, which redirects back to ``/api/telegram/oidc/callback?code=&state=``.
3. The server checks that ``state`` is known, unused, unexpired and bound to this browser. It then
   exchanges the code at ``https://oauth.telegram.org/token`` (HTTP Basic auth with client_id:client_secret;
   body: code, code_verifier, grant_type=authorization_code, redirect_uri).
4. The returned ``id_token`` (a JWT) is verified with the provider's public keys from
   ``https://oauth.telegram.org/.well-known/jwks.json``. The checks are: signature with the configured
   algorithm only, ``iss``, ``aud`` = client_id, ``exp``/``iat``/``nbf`` (60 s leeway), and ``sub``.
5. Only the verified claims (``sub``, ``id``, ``name``, ``preferred_username``, ``picture``) are used.
   The client secret, the code and the tokens never reach the browser. Nothing is requested
   from the user except the confirmation inside Telegram: no password, no OTP.

What this does NOT do: an ID token identifies the person to EPIC ROCKET AI. It gives no access to their chats,
to @epic_gift_bot or to Epic Gift Mini App data. See ``miniapp.py``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

import jwt

from ..db import Database
from .config import IntegrationSettings

SCOPE = "openid profile"
STATE_TTL = 600                   # seconds a login attempt may take
LEEWAY = 60                       # clock skew allowed on exp / iat / nbf
MAX_IAT_AGE = 600                 # an ID token older than this is rejected even if not yet expired
JWKS_CACHE_SECONDS = 3600
FLOW_COOKIE = "epic_rocket_oidc"
USER_AGENT = "EPIC-ROCKET-AI-oidc-client/1.0"

SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_oidc_states (
    state_hash     TEXT PRIMARY KEY,
    browser_hash   TEXT NOT NULL,
    code_verifier  TEXT NOT NULL,
    created_at     INTEGER NOT NULL
);
"""

# fixed codes, so nothing user-controlled is ever reflected back
ERROR_MESSAGES = {
    "oidc_not_configured": "Log In with Telegram is not configured on this server.",
    "access_denied": "The Telegram login was cancelled.",
    "provider_error": "Telegram returned an error for this login. Please try again.",
    "bad_state": "The login attempt is unknown, expired or was started in another browser. Please try again.",
    "token_exchange_failed": "The login code could not be exchanged with Telegram. Please try again.",
    "bad_id_token": "Telegram's identity token could not be verified, so you were not connected.",
    "missing_claims": "Telegram's identity token did not contain the required account ID.",
}


class OIDCError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(ERROR_MESSAGES.get(code, code) + (f" ({detail})" if detail else ""))
        self.code = code
        self.detail = detail          # for the server log only


@dataclass(frozen=True)
class OIDCUser:
    """Verified identity from Telegram's ID token."""
    id: int
    sub: str
    first_name: str
    last_name: str | None
    username: str | None
    photo_url: str | None
    auth_date: int


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def code_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


class TelegramOIDC:
    def __init__(self, db: Database, settings: IntegrationSettings) -> None:
        self.db = db
        self.settings = settings
        base = settings.oidc_issuer.rstrip("/")
        self.issuer = base
        self.auth_url = f"{base}/auth"
        self.token_url = f"{base}/token"
        self.jwks_url = f"{base}/.well-known/jwks.json"
        self._jwks = jwt.PyJWKClient(self.jwks_url, cache_keys=True, lifespan=JWKS_CACHE_SECONDS,
                                     headers={"User-Agent": USER_AGENT}, timeout=10)
        with db.transaction() as c:
            c.executescript(SCHEMA)

    # ------------------------------------------------------------ step 1
    def begin(self) -> tuple[str, str]:
        """Create a login attempt. Returns (authorization URL, browser-binding value for the flow cookie)."""
        if not self.settings.oidc_configured:
            raise OIDCError("oidc_not_configured")
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)            # 86 chars, within RFC 7636's 43-128
        browser = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.db.transaction() as c:
            c.execute("DELETE FROM telegram_oidc_states WHERE created_at < ?", (now - STATE_TTL,))
            c.execute("INSERT INTO telegram_oidc_states (state_hash, browser_hash, code_verifier, created_at) "
                      "VALUES (?, ?, ?, ?)", (_digest(state), _digest(browser), verifier, now))
        query = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": self.settings.client_id,
            "redirect_uri": self.settings.redirect_uri,
            "scope": SCOPE,
            "state": state,
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }, quote_via=urllib.parse.quote)
        return f"{self.auth_url}?{query}", browser

    # ------------------------------------------------------------ step 3
    def _take_state(self, state: str | None, browser: str | None) -> str:
        if not state or not browser or len(state) > 128 or len(browser) > 128:
            raise OIDCError("bad_state")
        now = int(time.time())
        with self.db.transaction() as c:
            row = c.execute("SELECT browser_hash, code_verifier, created_at FROM telegram_oidc_states "
                            "WHERE state_hash = ?", (_digest(state),)).fetchone()
            if row:   # single use, whatever happens next
                c.execute("DELETE FROM telegram_oidc_states WHERE state_hash = ?", (_digest(state),))
        if not row or row["created_at"] < now - STATE_TTL:
            raise OIDCError("bad_state")
        if not hmac.compare_digest(row["browser_hash"], _digest(browser)):
            raise OIDCError("bad_state")
        return row["code_verifier"]

    def _exchange(self, code: str, verifier: str) -> str:
        s = self.settings
        body = urllib.parse.urlencode({"code": code, "code_verifier": verifier,
                                       "grant_type": "authorization_code", "redirect_uri": s.redirect_uri}).encode()
        basic = base64.b64encode(f"{s.client_id}:{s.client_secret}".encode()).decode()
        req = urllib.request.Request(self.token_url, data=body, method="POST", headers={
            "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:          # noqa: S310 (fixed https issuer)
                raw = resp.read(1_000_000)
        except urllib.error.HTTPError as exc:
            raise OIDCError("token_exchange_failed", f"HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError) as exc:
            raise OIDCError("token_exchange_failed", type(exc).__name__) from None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise OIDCError("token_exchange_failed", "non-JSON response") from None
        # Telegram can report errors with HTTP 200 and only an "error" field
        if not isinstance(data, dict) or data.get("error") or not isinstance(data.get("id_token"), str):
            err = data.get("error") if isinstance(data, dict) else None
            raise OIDCError("token_exchange_failed", str(err)[:60] if err else "no id_token")
        return data["id_token"]

    def verify_id_token(self, token: str) -> OIDCUser:
        s = self.settings
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != s.id_token_alg:          # never "none", never HS*, never another algorithm
                raise OIDCError("bad_id_token", f"unexpected alg {header.get('alg')!r}")
            if header.get("kid"):
                keys = [self._jwks.get_signing_key(header["kid"])]
            else:                                            # no kid: try each published signing key
                keys = self._jwks.get_signing_keys()
            claims = None
            for i, key in enumerate(keys):
                try:
                    claims = jwt.decode(token, key=key.key, algorithms=[s.id_token_alg], audience=s.client_id,
                                        issuer=self.issuer, leeway=LEEWAY,
                                        options={"require": ["iss", "aud", "exp", "iat", "sub"]})
                    break
                except (jwt.InvalidSignatureError, jwt.InvalidAlgorithmError):
                    if i == len(keys) - 1:
                        raise
            if claims is None:
                raise OIDCError("bad_id_token", "no usable key")
        except OIDCError:
            raise
        except jwt.PyJWKClientError as exc:
            raise OIDCError("bad_id_token", f"keys: {type(exc).__name__}") from None
        except jwt.PyJWTError as exc:
            raise OIDCError("bad_id_token", type(exc).__name__) from None
        if not isinstance(claims.get("iat"), (int, float)) or claims["iat"] < time.time() - MAX_IAT_AGE - LEEWAY:
            raise OIDCError("bad_id_token", "token too old")
        sub = claims.get("sub")
        tid = claims.get("id")
        if isinstance(tid, str) and tid.isdigit():
            tid = int(tid)
        if not isinstance(sub, str) or not sub or isinstance(tid, bool) or not isinstance(tid, int) or tid <= 0:
            raise OIDCError("missing_claims")
        name = _text(claims.get("name"))
        username = _text(claims.get("preferred_username"), 64)
        picture = _text(claims.get("picture"), 512)
        if picture and not picture.startswith("https://"):
            picture = None
        first, _, last = (name or username or f"Telegram user {tid}").partition(" ")
        return OIDCUser(id=tid, sub=sub[:128], first_name=first[:128], last_name=last[:128] or None,
                        username=username, photo_url=picture, auth_date=int(claims["iat"]))

    def finish(self, code: str | None, state: str | None, browser: str | None) -> OIDCUser:
        if not self.settings.oidc_configured:
            raise OIDCError("oidc_not_configured")
        verifier = self._take_state(state, browser)
        if not code or len(code) > 2048:
            raise OIDCError("provider_error", "no code")
        return self.verify_id_token(self._exchange(code, verifier))


def _text(v: Any, limit: int = 256) -> str | None:
    if not isinstance(v, str):
        return None
    v = "".join(ch for ch in v if ch.isprintable()).strip()
    return v[:limit] or None
