"""Telegram account integration for EPIC ROCKET AI.

Modules
-------
config    settings read from environment variables (secrets never leave the backend)
oidc      Log In with Telegram (OpenID Connect + PKCE, ID token verified against Telegram's JWKS) - primary
auth      legacy Telegram Login Widget signature verification (opt-in fallback only)
sessions  server-side sessions (HttpOnly cookie holds a random token; only its hash is stored)
miniapp   facts about opening the Epic Gift Mini App and what data is (not) reachable
feed      client for an operator-authorised results feed (no Epic Gift endpoint is assumed)
sync      synchronisation of feed results into SQLite + estimation engine
routes    FastAPI routers: /api/telegram (account) and /api/game-data (results source), kept separate
"""

from .routes import register

__all__ = ["register"]
