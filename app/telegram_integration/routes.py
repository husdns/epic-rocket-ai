"""FastAPI routes.

Two separate concerns, deliberately on separate routers:

* ``/api/telegram/*``   Telegram ACCOUNT authentication (who you are). Log In with Telegram (OpenID Connect)
                        is the primary method; the legacy Login Widget only works when explicitly enabled.
* ``/api/game-data/*``  The GAME-DATA source (where Rocket results come from): an operator-authorised feed.
                        It does not depend on Telegram login, and a Telegram login never makes data
                        "connected" or "verified".
"""

from __future__ import annotations

import logging
from typing import Any, Callable
from urllib.parse import urlencode

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from ..db import Database
from . import miniapp
from .auth import KNOWN_FIELDS, TelegramAuthError, verify_login
from .config import IntegrationSettings
from .oidc import FLOW_COOKIE, STATE_TTL, OIDCError, TelegramOIDC
from .sessions import COOKIE_NAME, CSRF_HEADER, SessionStore
from .sync import SyncBusy, SyncService

log = logging.getLogger("epic_rocket.telegram")

WIDGET_SCRIPT = "https://telegram.org/js/telegram-widget.js?22"
ACTION_HEADER = "X-Epic-Action"        # custom header: forces a CORS preflight, so other sites cannot trigger sync

LEGACY_NOTE = ("Legacy fallback. Telegram now documents 'Log In with Telegram' (OpenID Connect) as its login "
               "method, and BotFather offers to switch bots from the old widget to it. Telegram's site could not be "
               "reached from the build environment to confirm the widget's exact support status, so the widget is "
               "OFF by default and is used only if TELEGRAM_LEGACY_WIDGET=1 and OpenID Connect is not configured.")


class DisconnectIn(BaseModel):
    forget_profile: bool = False


def _redirect(target: str) -> RedirectResponse:
    resp = RedirectResponse(target, status_code=303)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _error_redirect(code: str) -> RedirectResponse:
    return _redirect("/?" + urlencode({"telegram": "error", "code": code}))


def register(app: FastAPI, db: Database, settings: IntegrationSettings,
             ingest: Callable[[dict[str, Any]], dict[str, Any]],
             bulk_add: Callable[[list[dict[str, Any]]], None]) -> SyncService:
    sessions = SessionStore(db, ttl=settings.session_ttl, replay_window=settings.auth_max_age)
    oidc = TelegramOIDC(db, settings)
    sync = SyncService(db, settings, ingest, bulk_add)
    tg = APIRouter(prefix="/api/telegram", tags=["telegram account"])
    gd = APIRouter(prefix="/api/game-data", tags=["game data"])

    def current(request: Request) -> tuple[dict | None, str | None]:
        token = request.cookies.get(COOKIE_NAME)
        return sessions.get(token), token

    def set_cookie(resp, token: str) -> None:
        resp.set_cookie(COOKIE_NAME, token, max_age=settings.session_ttl, httponly=True,
                        secure=settings.cookie_secure, samesite="lax", path="/")

    def clear_cookie(resp) -> None:
        resp.delete_cookie(COOKIE_NAME, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")

    def start_session(request: Request, user, method: str) -> RedirectResponse:
        _, old = current(request)
        token, _csrf = sessions.create(user, method, replace_token=old)
        resp = _redirect("/?telegram=connected")
        set_cookie(resp, token)
        return resp

    # ------------------------------------------------ Log In with Telegram (OIDC)
    @tg.get("/login", include_in_schema=False)
    def login():
        """Start the OpenID Connect authorization-code flow with PKCE."""
        try:
            url, browser = oidc.begin()
        except OIDCError as exc:
            return _error_redirect(exc.code)
        resp = _redirect(url)
        # binds the login attempt to this browser; SameSite=Lax is sent on Telegram's top-level redirect back
        resp.set_cookie(FLOW_COOKIE, browser, max_age=STATE_TTL, httponly=True, secure=settings.cookie_secure,
                        samesite="lax", path="/api/telegram/oidc")
        return resp

    @tg.get("/oidc/callback", include_in_schema=False)
    def oidc_callback(request: Request, code: str | None = None, state: str | None = None,
                      error: str | None = None):
        browser = request.cookies.get(FLOW_COOKIE)
        try:
            if error:
                # consume the state anyway so it cannot be reused
                try:
                    oidc._take_state(state, browser)
                except OIDCError:
                    pass
                raise OIDCError("access_denied" if error == "access_denied" else "provider_error", error[:40])
            user = oidc.finish(code, state, browser)
        except OIDCError as exc:
            if exc.detail:
                log.info("Telegram OIDC login rejected: %s (%s)", exc.code, exc.detail)
            resp = _error_redirect(exc.code)
        else:
            resp = start_session(request, user, "oidc")
        resp.delete_cookie(FLOW_COOKIE, path="/api/telegram/oidc", secure=settings.cookie_secure,
                           httponly=True, samesite="lax")
        return resp

    # ------------------------------------------------ legacy Login Widget (opt-in)
    @tg.get("/callback", include_in_schema=False)
    def legacy_callback(request: Request):
        """data-auth-url target of the legacy Telegram Login Widget. Disabled unless explicitly enabled."""
        try:
            if not settings.legacy_widget:
                raise TelegramAuthError("legacy_disabled")
            if not settings.login_configured:
                raise TelegramAuthError("not_configured")
            if len(request.query_params) > len(KNOWN_FIELDS) + 4:
                raise TelegramAuthError("invalid_format")
            # every received field takes part in the signature, known or not
            user = verify_login(dict(request.query_params), settings.bot_token, settings.auth_max_age)
            if not sessions.consume_login(user):
                raise TelegramAuthError("replayed")
        except TelegramAuthError as exc:
            return _error_redirect(exc.code)
        return start_session(request, user, "legacy_widget")

    # ------------------------------------------------ account status / disconnect
    @tg.get("/status")
    def status(request: Request):
        sess, _ = current(request)
        method = settings.auth_method
        out = {
            "auth": {
                "method": method,                      # "oidc" | "legacy_widget" | None
                "configured": method is not None,
                "oidc": {
                    "configured": settings.oidc_configured,
                    "problems": settings.oidc_problems(),
                    "login_path": "/api/telegram/login",
                    "issuer": oidc.issuer,
                    "scope": "openid profile",
                    "description": "Log In with Telegram (OpenID Connect, authorization code + PKCE). The ID token "
                                   "is verified server-side against Telegram's published keys.",
                },
                "legacy_widget": {
                    "enabled": settings.legacy_widget,
                    "configured": settings.login_configured,
                    "active": method == "legacy_widget",
                    "problems": settings.login_problems() if settings.legacy_widget else [],
                    "bot_username": settings.bot_username if method == "legacy_widget" else None,
                    "widget_script": WIDGET_SCRIPT if method == "legacy_widget" else None,
                    "callback_path": "/api/telegram/callback",
                    "note": LEGACY_NOTE,
                },
            },
            "connected": bool(sess),
            "user": None,
            "csrf_token": None,
            # an authenticated account is never a game-data source
            "account_grants_game_data": False,
            "mini_app": miniapp.describe(),
        }
        if sess:
            out["user"] = {"id": sess["telegram_id"], "first_name": sess["first_name"], "last_name": sess["last_name"],
                           "username": sess["username"], "photo_url": sess["photo_url"],
                           "connected_at": sess["connected_at"], "session_expires_at": sess["expires_at"],
                           "auth_method": sess["auth_method"]}
            out["csrf_token"] = sess["csrf_token"]
        resp = JSONResponse(out)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @tg.post("/disconnect")
    def disconnect(request: Request, body: DisconnectIn | None = None,
                   x_csrf_token: str | None = Header(None, alias=CSRF_HEADER)):
        sess, token = current(request)
        if sess:
            if not SessionStore.csrf_ok(sess, x_csrf_token):
                raise HTTPException(403, "Missing or invalid CSRF token. Reload the page and try again.")
            if body and body.forget_profile:
                sessions.forget_user(sess["telegram_id"])
            else:
                sessions.revoke(token)
        resp = JSONResponse({"connected": False, "profile_deleted": bool(sess and body and body.forget_profile)})
        clear_cookie(resp)
        return resp

    # ------------------------------------------------ game-data source
    @gd.get("/status")
    def game_data_status():
        resp = JSONResponse(sync.status())
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @gd.post("/sync")
    def sync_now(x_epic_action: str | None = Header(None, alias=ACTION_HEADER)):
        if x_epic_action != "sync":
            raise HTTPException(403, f"Missing {ACTION_HEADER}: sync header.")
        if not settings.feed_configured:
            raise HTTPException(409, "No authorised results feed is configured, so there is nothing to synchronise. "
                                     + " ".join(settings.feed_problems()))
        try:
            run = sync.run("manual")
        except SyncBusy as exc:
            raise HTTPException(409, str(exc)) from None
        return {"run": run, "status": sync.status()}

    @gd.get("/runs")
    def sync_runs(limit: int = Query(20, ge=1, le=200)):
        return {"runs": sync.runs(limit)}

    app.include_router(tg)
    app.include_router(gd)
    return sync
