"""Log In with Telegram (OpenID Connect) against a local mock provider.

The mock implements the parts of https://oauth.telegram.org that the flow uses (JWKS + token endpoint) with
a real RSA key, so signature, PKCE, Basic-auth and claim checks are exercised end to end.
"""

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.main import create_app
from app.telegram_integration.config import IntegrationSettings
from app.telegram_integration.oidc import FLOW_COOKIE, code_challenge
from app.telegram_integration.sessions import COOKIE_NAME, CSRF_HEADER

CLIENT_ID = "7654321"
CLIENT_SECRET = "client-secret-from-botfather"
REDIRECT = "http://testserver/api/telegram/oidc/callback"


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class MockTelegramIdP:
    def __init__(self):
        self.key = _rsa()
        self.kid = "tg-key-1"
        self.codes = {}               # code -> (code_challenge, redirect_uri)
        self.token_requests = []
        self.override = None          # callable(default_claims) -> (claims, sign_kwargs) or raw dict response
        idp = self

        class H(BaseHTTPRequestHandler):
            def _json(self, obj, status=200):
                body = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                if self.path == "/.well-known/jwks.json":
                    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(idp.key.public_key()))
                    jwk.update({"kid": idp.kid, "use": "sig", "alg": "RS256"})
                    return self._json({"keys": [jwk]})
                self._json({"error": "not_found"}, 404)

            def do_POST(self):  # noqa: N802
                if self.path != "/token":
                    return self._json({"error": "not_found"}, 404)
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
                idp.token_requests.append({"headers": dict(self.headers), "form": form})
                basic = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
                if self.headers.get("Authorization") != basic:
                    return self._json({"error": "invalid_client"}, 401)
                expect = idp.codes.pop(form.get("code"), None)        # codes are single use
                if (not expect or form.get("grant_type") != "authorization_code"
                        or form.get("redirect_uri") != expect[1]
                        or code_challenge(form.get("code_verifier", "")) != expect[0]):
                    return self._json({"error": "invalid_grant"})      # Telegram style: HTTP 200 + error
                now = int(time.time())
                claims = {"iss": idp.base, "aud": CLIENT_ID, "sub": "tg-sub-abc", "iat": now, "exp": now + 3600,
                          "id": 424242, "name": "Ada Lovelace", "preferred_username": "ada_l",
                          "picture": "https://t.me/i/userpic/320/ada.jpg"}
                key, alg, headers = idp.key, "RS256", {"kid": idp.kid}
                if idp.override:
                    out = idp.override(claims)
                    if "raw" in out:
                        return self._json(out["raw"])
                    claims = out.get("claims", claims)
                    key, alg, headers = out.get("key", key), out.get("alg", alg), out.get("headers", headers)
                token = jwt.encode(claims, key, algorithm=alg, headers=headers)
                self._json({"access_token": "opaque", "token_type": "Bearer", "expires_in": 3600, "id_token": token})

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def authorize(self, auth_url):
        """What Telegram does after the user confirms: issue a code bound to the PKCE challenge."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(auth_url).query).items()}
        code = "code-" + hashlib.sha256(q["state"].encode()).hexdigest()[:16]
        self.codes[code] = (q["code_challenge"], q["redirect_uri"])
        return code, q


@pytest.fixture()
def idp():
    p = MockTelegramIdP()
    yield p
    p.server.shutdown()


def settings(idp, **kw):
    base = dict(client_id=CLIENT_ID, client_secret=CLIENT_SECRET, redirect_uri=REDIRECT, oidc_issuer=idp.base,
                oidc_allow_http=True, cookie_secure=False)
    base.update(kw)
    return IntegrationSettings(**base)


@pytest.fixture()
def app_client(tmp_path, idp):
    app = create_app(str(tmp_path / "o.db"), settings(idp))
    with TestClient(app) as c:
        yield app, c
    app.state.db.close()


def start(c):
    r = c.get("/api/telegram/login", follow_redirects=False)
    assert r.status_code == 303
    return r


def full_login(c, idp):
    code, q = idp.authorize(start(c).headers["location"])
    return c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)


# ---------------------------------------------------------------- happy path
def test_authorization_request_is_standard_pkce(app_client, idp):
    _, c = app_client
    r = start(c)
    loc = r.headers["location"]
    assert loc.startswith(idp.base + "/auth?")
    q = {k: v[0] for k, v in parse_qs(urlsplit(loc).query).items()}
    assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID and q["redirect_uri"] == REDIRECT
    assert q["scope"] == "openid profile" and q["code_challenge_method"] == "S256"
    assert len(q["state"]) >= 40 and len(q["code_challenge"]) == 43 and "=" not in q["code_challenge"]
    assert CLIENT_SECRET not in loc                                      # the secret never goes to the browser
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{FLOW_COOKIE}=") and "HttpOnly" in cookie and "Path=/api/telegram/oidc" in cookie


def test_full_login_creates_session(app_client, idp):
    app, c = app_client
    r = full_login(c, idp)
    assert r.headers["location"] == "/?telegram=connected"
    assert f"{COOKIE_NAME}=" in r.headers["set-cookie"]
    tr = idp.token_requests[-1]
    assert set(tr["form"]) == {"code", "code_verifier", "grant_type", "redirect_uri"}
    assert tr["headers"]["Authorization"].startswith("Basic ")
    st = c.get("/api/telegram/status").json()
    u = st["user"]
    assert st["connected"] and st["auth"]["method"] == "oidc" and u["auth_method"] == "oidc"
    assert (u["id"], u["first_name"], u["last_name"], u["username"]) == (424242, "Ada", "Lovelace", "ada_l")
    assert CLIENT_SECRET not in json.dumps(st) and "id_token" not in json.dumps(st)
    with app.state.db.transaction() as conn:
        assert conn.execute("SELECT oidc_sub FROM telegram_users").fetchone()[0] == "tg-sub-abc"
        cols = " ".join(r[1] for t in ("telegram_users", "telegram_sessions")
                        for r in conn.execute(f"PRAGMA table_info({t})"))
        assert not any(w in cols for w in ("password", "otp", "phone", "code"))
        assert conn.execute("SELECT COUNT(*) FROM telegram_oidc_states").fetchone()[0] == 0   # consumed
    # logout still works the same way
    assert c.post("/api/telegram/disconnect", headers={CSRF_HEADER: st["csrf_token"]}, json={}).status_code == 200
    assert c.get("/api/telegram/status").json()["connected"] is False


def test_login_does_not_connect_or_verify_game_data(app_client, idp):
    _, c = app_client
    full_login(c, idp)
    st = c.get("/api/telegram/status").json()
    assert st["connected"] and st["account_grants_game_data"] is False
    assert st["mini_app"]["results_accessible"] is False
    gd = c.get("/api/game-data/status").json()
    assert gd["state"] == "not_available" and gd["game_data_connected"] is False and gd["verified_rounds"] == 0
    c.post("/api/live/round", json={"multiplier": 2.5, "round_id": "R1"})   # manual entry while logged in
    assert c.get("/api/rounds?limit=1").json()["rounds"][0]["verified"] == 0


def test_csp_needs_no_telegram_script(app_client):
    _, c = app_client
    csp = c.get("/").headers["content-security-policy"]
    assert "script-src 'self';" in csp and "frame-src 'none'" in csp


# ---------------------------------------------------------------- state / browser binding
def test_state_is_single_use_and_bound_to_browser(app_client, idp):
    _, c = app_client
    code, q = idp.authorize(start(c).headers["location"])
    flow = c.cookies.get(FLOW_COOKIE)
    c.cookies.delete(FLOW_COOKIE)                                        # no browser binding at all
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_state") and COOKIE_NAME not in r.headers.get("set-cookie", "")
    c.cookies.set(FLOW_COOKIE, "another-browser")                       # callback arrives in another browser
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_state")
    c.cookies.set(FLOW_COOKIE, flow)                                     # the state was consumed by that attempt
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_state")
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": "forged"}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_state")
    assert c.get("/api/telegram/status").json()["connected"] is False


def test_expired_state_is_rejected(app_client, idp):
    app, c = app_client
    code, q = idp.authorize(start(c).headers["location"])
    with app.state.db.transaction() as conn:
        conn.execute("UPDATE telegram_oidc_states SET created_at = created_at - 3600")
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_state")


def test_user_cancel_and_provider_errors(app_client, idp):
    _, c = app_client
    _, q = idp.authorize(start(c).headers["location"])
    r = c.get("/api/telegram/oidc/callback", params={"error": "access_denied", "state": q["state"]},
              follow_redirects=False)
    assert r.headers["location"].endswith("code=access_denied")
    _, q = idp.authorize(start(c).headers["location"])
    r = c.get("/api/telegram/oidc/callback", params={"code": "unknown-code", "state": q["state"]},
              follow_redirects=False)
    assert r.headers["location"].endswith("code=token_exchange_failed")   # HTTP 200 {"error":"invalid_grant"}


# ---------------------------------------------------------------- ID token verification
@pytest.mark.parametrize("name,override,code", [
    ("wrong audience", lambda cl: {"claims": {**cl, "aud": "999"}}, "bad_id_token"),
    ("wrong issuer", lambda cl: {"claims": {**cl, "iss": "https://evil.example"}}, "bad_id_token"),
    ("expired", lambda cl: {"claims": {**cl, "iat": cl["iat"] - 7200, "exp": cl["iat"] - 3600}}, "bad_id_token"),
    ("issued long ago", lambda cl: {"claims": {**cl, "iat": cl["iat"] - 4000}}, "bad_id_token"),
    ("not yet valid", lambda cl: {"claims": {**cl, "nbf": cl["iat"] + 3600}}, "bad_id_token"),
    ("no sub", lambda cl: {"claims": {k: v for k, v in cl.items() if k != "sub"}}, "bad_id_token"),
    ("no telegram id", lambda cl: {"claims": {k: v for k, v in cl.items() if k != "id"}}, "missing_claims"),
    ("forged with another key", lambda cl: {"key": _rsa()}, "bad_id_token"),
    ("unknown kid", lambda cl: {"headers": {"kid": "other"}}, "bad_id_token"),
    ("HS256 confusion", lambda cl: {"alg": "HS256", "key": "public-key-as-secret-0123456789abcdef"}, "bad_id_token"),
    ("token error 200", lambda cl: {"raw": {"error": "invalid_grant"}}, "token_exchange_failed"),
    ("no id_token", lambda cl: {"raw": {"access_token": "x"}}, "token_exchange_failed"),
])
def test_bad_id_tokens_are_rejected(app_client, idp, name, override, code):
    _, c = app_client
    idp.override = override
    r = full_login(c, idp)
    assert r.headers["location"] == f"/?telegram=error&code={code}", name
    assert COOKIE_NAME not in r.headers.get("set-cookie", "")
    assert c.get("/api/telegram/status").json()["connected"] is False


def test_alg_none_is_rejected(app_client, idp):
    _, c = app_client
    code, q = idp.authorize(start(c).headers["location"])

    def unsigned(cl):
        h = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode()
        p = base64.urlsafe_b64encode(json.dumps(cl).encode()).rstrip(b"=").decode()
        return {"raw": {"id_token": f"{h}.{p}."}}
    idp.override = unsigned
    r = c.get("/api/telegram/oidc/callback", params={"code": code, "state": q["state"]}, follow_redirects=False)
    assert r.headers["location"].endswith("code=bad_id_token")


def test_token_without_kid_uses_published_key(app_client, idp):
    _, c = app_client
    idp.override = lambda cl: {"headers": {}}
    assert full_login(c, idp).headers["location"] == "/?telegram=connected"


def test_non_https_picture_is_dropped(app_client, idp):
    _, c = app_client
    idp.override = lambda cl: {"claims": {**cl, "picture": "javascript:alert(1)", "name": "Bob"}}
    full_login(c, idp)
    u = c.get("/api/telegram/status").json()["user"]
    assert u["photo_url"] is None and u["first_name"] == "Bob" and u["last_name"] is None


# ---------------------------------------------------------------- configuration
def test_oidc_preferred_over_legacy_widget(tmp_path, idp):
    s = settings(idp, legacy_widget=True, bot_token="123456789:AAH" + "x" * 32, bot_username="my_test_bot")
    assert s.auth_method == "oidc"
    app = create_app(str(tmp_path / "p.db"), s)
    with TestClient(app) as c:
        st = c.get("/api/telegram/status").json()["auth"]
        assert st["method"] == "oidc" and st["legacy_widget"]["active"] is False
        assert st["legacy_widget"]["widget_script"] is None
    app.state.db.close()


@pytest.mark.parametrize("kw,needle", [
    ({"client_id": ""}, "TELEGRAM_CLIENT_ID is not set"),
    ({"client_id": "my_bot"}, "numeric ID"),
    ({"client_secret": ""}, "TELEGRAM_CLIENT_SECRET is not set"),
    ({"client_secret": "123456789:AAH" + "x" * 32}, "looks like a bot token"),
    ({"redirect_uri": "http://example.com/api/telegram/oidc/callback", "oidc_allow_http": False}, "https://"),
    ({"redirect_uri": "https://example.com/elsewhere"}, "/api/telegram/oidc/callback"),
    ({"id_token_alg": "HS256"}, "TELEGRAM_ID_TOKEN_ALG"),
])
def test_oidc_config_problems(idp, kw, needle):
    s = settings(idp, **kw)
    assert not s.oidc_configured and any(needle in p for p in s.oidc_problems())


def test_localhost_http_redirect_allowed_for_development(idp):
    s = settings(idp, oidc_allow_http=False, redirect_uri="http://localhost:8000/api/telegram/oidc/callback")
    assert s.oidc_configured


def test_env_settings(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("TELEGRAM_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("TELEGRAM_REDIRECT_URI", "https://rocket.example/api/telegram/oidc/callback")
    s = IntegrationSettings.from_env()
    assert s.oidc_configured and s.auth_method == "oidc" and s.oidc_issuer == "https://oauth.telegram.org"
    assert s.legacy_widget is False


def test_code_challenge_rfc7636_vector():
    # RFC 7636 Appendix B
    assert code_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_v11_session_tables_are_migrated(tmp_path, idp):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE telegram_users (telegram_id INTEGER PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT,
            username TEXT, photo_url TEXT, auth_date INTEGER NOT NULL, connected_at INTEGER NOT NULL);
        CREATE TABLE telegram_sessions (token_hash TEXT PRIMARY KEY, telegram_id INTEGER NOT NULL,
            csrf_token TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, last_seen INTEGER NOT NULL);
        INSERT INTO telegram_users VALUES (1, 'Old', NULL, 'old_user', NULL, 1, 1);
    """)
    con.close()
    app = create_app(str(path), settings(idp))
    with TestClient(app) as c:
        assert full_login(c, idp).headers["location"] == "/?telegram=connected"
        assert c.get("/api/telegram/status").json()["user"]["auth_method"] == "oidc"
    with app.state.db.transaction() as conn:
        assert conn.execute("SELECT username FROM telegram_users WHERE telegram_id = 1").fetchone()[0] == "old_user"
    app.state.db.close()
