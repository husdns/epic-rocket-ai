import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.simulator import synthetic_rounds
from app.telegram_integration import auth
from app.telegram_integration.config import IntegrationSettings
from app.telegram_integration.feed import FeedError, check_signature, parse_rounds, signature_for
from app.telegram_integration.sessions import COOKIE_NAME, CSRF_HEADER

# The legacy Login Widget is opt-in (legacy_widget=True); see test_oidc.py for the primary OIDC login.

TOKEN = "123456789:AAH" + "x" * 32
BOT = "epic_rocket_test_bot"
SECRET = "feed-shared-secret"


def login_fields(uid=42, auth_date=None, token=TOKEN, **extra):
    f = {"id": str(uid), "first_name": "Ada", "username": "ada_l", "photo_url": "https://t.me/i/userpic/320/a.jpg",
         "auth_date": str(int(auth_date if auth_date is not None else time.time()))}
    f.update(extra)
    f["hash"] = auth.sign(f, token)
    return f


# ------------------------------------------------------------------ feed server
class Feed:
    def __init__(self):
        self.rounds = []
        self.secret = SECRET
        self.tamper = False
        self.status = 200
        self.requests = []
        feed = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                feed.requests.append(dict(self.headers))
                body = json.dumps({"rounds": feed.rounds}).encode()
                self.send_response(feed.status)
                self.send_header("Content-Type", "application/json")
                if feed.secret:
                    sig = signature_for(body, feed.secret)
                    self.send_header("X-Feed-Signature", sig[:-2] + "00" if feed.tamper else sig)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/rounds"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, n, start_id=1000, t0=1_780_000_000, seed=1):
        for i, m in enumerate(synthetic_rounds(n, 0.03, seed=seed)):
            k = len(self.rounds)
            self.rounds.append({"round_id": str(start_id + k), "multiplier": m,
                                "played_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0 + 30 * k))})


@pytest.fixture()
def feed():
    f = Feed()
    yield f
    f.server.shutdown()


def make_client(tmp_path, **kw):
    base = dict(legacy_widget=True, bot_token=TOKEN, bot_username=BOT, cookie_secure=False)
    base.update(kw)
    app = create_app(str(tmp_path / "t.db"), IntegrationSettings(**base))
    return app, TestClient(app)


@pytest.fixture()
def client(tmp_path):
    app, c = make_client(tmp_path)
    with c:
        yield c
    app.state.db.close()


def connect(client, **kw):
    r = client.get("/api/telegram/callback", params=login_fields(**kw), follow_redirects=False)
    assert r.status_code == 303
    return r


# ------------------------------------------------------------------ auth unit
def test_verify_login_valid_and_tampered():
    f = login_fields()
    u = auth.verify_login(f, TOKEN, 86400)
    assert u.id == 42 and u.username == "ada_l"
    for bad in ({**f, "first_name": "Eve"}, {**f, "id": "43"}, {**f, "extra": "1"}):
        with pytest.raises(auth.TelegramAuthError) as e:
            auth.verify_login(bad, TOKEN, 86400)
        assert e.value.code == "bad_hash"
    with pytest.raises(auth.TelegramAuthError) as e:
        auth.verify_login(login_fields(token="999:" + "y" * 35), TOKEN, 86400)
    assert e.value.code == "bad_hash"


def test_data_check_string_format():
    assert auth.data_check_string({"b": "2", "a": "1", "hash": "x"}) == "a=1\nb=2"
    secret = hashlib.sha256(TOKEN.encode()).digest()
    assert auth.sign({"a": "1"}, TOKEN) == hmac.new(secret, b"a=1", hashlib.sha256).hexdigest()


@pytest.mark.parametrize("fields,code", [
    (lambda: login_fields(auth_date=time.time() - 90000), "expired"),
    (lambda: login_fields(auth_date=time.time() + 3600), "future_date"),
    (lambda: {"id": "1", "auth_date": "1"}, "missing_fields"),
    (lambda: {**login_fields(), "hash": "nothex"}, "invalid_format"),
])
def test_verify_login_rejections(fields, code):
    with pytest.raises(auth.TelegramAuthError) as e:
        auth.verify_login(fields(), TOKEN, 86400)
    assert e.value.code == code


def test_non_https_photo_is_dropped():
    u = auth.verify_login(login_fields(photo_url="javascript:alert(1)"), TOKEN, 86400)
    assert u.photo_url is None


def test_settings_reject_epic_bot_and_bad_values():
    s = IntegrationSettings(legacy_widget=True, bot_token=TOKEN, bot_username="epic_gift_bot")
    assert not s.login_configured and any("OWN bot" in p for p in s.login_problems())
    assert not IntegrationSettings(legacy_widget=True, bot_token="abc", bot_username=BOT).login_configured
    # configured but not explicitly enabled: the legacy widget stays off
    off = IntegrationSettings(bot_token=TOKEN, bot_username=BOT)
    assert not off.login_configured and off.auth_method is None
    assert IntegrationSettings(feed_url="http://x").feed_problems() == ["EPIC_FEED_URL must use https://."]


# ------------------------------------------------------------------ routes
def test_status_unconnected_has_no_secrets(client):
    r = client.get("/api/telegram/status")
    body = r.text
    d = r.json()
    assert d["connected"] is False and d["csrf_token"] is None
    assert d["auth"]["method"] == "legacy_widget" and d["auth"]["legacy_widget"]["bot_username"] == BOT
    assert d["auth"]["oidc"]["configured"] is False
    assert TOKEN not in body and TOKEN.split(":")[1] not in body
    assert d["mini_app"]["results_accessible"] is False and d["account_grants_game_data"] is False
    assert d["mini_app"]["mini_app_url"] == "https://t.me/epic_gift_bot/app"
    assert "sync" not in d                                                # account and game data are separate
    assert client.get("/api/game-data/status").json()["state"] == "not_available"
    assert r.headers["cache-control"] == "no-store"


def test_login_flow_cookie_and_disconnect(client):
    r = connect(client)
    assert r.headers["location"] == "/?telegram=connected"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE_NAME}=") and "HttpOnly" in cookie and "SameSite=lax" in cookie
    token = cookie.split(";")[0].split("=", 1)[1]
    st = client.get("/api/telegram/status").json()
    assert st["connected"] and st["user"]["username"] == "ada_l" and st["user"]["id"] == 42
    assert st["user"]["auth_method"] == "legacy_widget"
    assert token not in json.dumps(st)                                   # session token never readable by JS
    with client.app.state.db.transaction() as c:                          # only its hash is stored
        assert c.execute("SELECT COUNT(*) FROM telegram_sessions WHERE token_hash = ?",
                         (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM telegram_sessions WHERE token_hash = ?", (token,)).fetchone()[0] == 0
    # CSRF required
    assert client.post("/api/telegram/disconnect").status_code == 403
    assert client.post("/api/telegram/disconnect", headers={CSRF_HEADER: "wrong"}).status_code == 403
    r = client.post("/api/telegram/disconnect", headers={CSRF_HEADER: st["csrf_token"]}, json={})
    assert r.status_code == 200 and f'{COOKIE_NAME}=""' in r.headers["set-cookie"]
    assert client.get("/api/telegram/status").json()["connected"] is False
    client.cookies.set(COOKIE_NAME, token)                               # a revoked token is useless
    assert client.get("/api/telegram/status").json()["connected"] is False


def test_disconnect_and_forget_profile(client):
    connect(client)
    csrf = client.get("/api/telegram/status").json()["csrf_token"]
    r = client.post("/api/telegram/disconnect", headers={CSRF_HEADER: csrf}, json={"forget_profile": True})
    assert r.json()["profile_deleted"] is True
    with client.app.state.db.transaction() as c:
        assert c.execute("SELECT COUNT(*) FROM telegram_users").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM telegram_sessions").fetchone()[0] == 0


def test_login_replay_and_bad_data_redirect_with_codes(client):
    f = login_fields()
    assert client.get("/api/telegram/callback", params=f, follow_redirects=False).headers["location"] == "/?telegram=connected"
    again = client.get("/api/telegram/callback", params=f, follow_redirects=False)
    assert again.headers["location"] == "/?telegram=error&code=replayed"
    bad = client.get("/api/telegram/callback", params={**login_fields(uid=7), "first_name": "<script>"},
                     follow_redirects=False)
    assert bad.headers["location"] == "/?telegram=error&code=bad_hash" and "set-cookie" not in bad.headers
    old = client.get("/api/telegram/callback", params=login_fields(auth_date=time.time() - 200000),
                     follow_redirects=False)
    assert old.headers["location"].endswith("code=expired")


def test_login_not_configured(tmp_path):
    app, c = make_client(tmp_path, bot_token="", bot_username="")
    with c:
        r = c.get("/api/telegram/callback", params=login_fields(), follow_redirects=False)
        assert r.headers["location"].endswith("code=not_configured")
        st = c.get("/api/telegram/status").json()["auth"]
        assert st["method"] is None and st["configured"] is False
        assert st["legacy_widget"]["bot_username"] is None and st["legacy_widget"]["problems"]
        assert c.get("/api/telegram/login", follow_redirects=False).headers["location"].endswith(
            "code=oidc_not_configured")
    app.state.db.close()


def test_legacy_widget_disabled_by_default(tmp_path):
    app, c = make_client(tmp_path, legacy_widget=False)
    with c:
        r = c.get("/api/telegram/callback", params=login_fields(), follow_redirects=False)
        assert r.headers["location"].endswith("code=legacy_disabled") and "set-cookie" not in r.headers
        st = c.get("/api/telegram/status").json()["auth"]
        assert st["method"] is None and st["legacy_widget"]["widget_script"] is None
        csp = c.get("/").headers["content-security-policy"]
        assert "telegram.org" not in csp.split("img-src")[0]               # no third-party script or frame
    app.state.db.close()


def test_secure_cookie_by_default(tmp_path):
    app = create_app(str(tmp_path / "s.db"), IntegrationSettings(legacy_widget=True, bot_token=TOKEN, bot_username=BOT))
    with TestClient(app) as c:
        r = c.get("/api/telegram/callback", params=login_fields(), follow_redirects=False)
        assert "Secure" in r.headers["set-cookie"]
    app.state.db.close()


def test_expired_session_is_rejected(tmp_path):
    app, c = make_client(tmp_path, session_ttl=300)
    with c:
        connect(c)
        with app.state.db.transaction() as conn:
            conn.execute("UPDATE telegram_sessions SET expires_at = 0")
        assert c.get("/api/telegram/status").json()["connected"] is False
    app.state.db.close()


def test_security_headers(client):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    # the legacy widget is active in this client, so its script may load; otherwise see the test above
    assert "script-src 'self' https://telegram.org" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in client.get("/docs").headers


def test_sync_requires_action_header_and_feed(client):
    assert client.post("/api/game-data/sync").status_code == 403           # cross-site POSTs cannot set it
    r = client.post("/api/game-data/sync", headers={"X-Epic-Action": "sync"})
    assert r.status_code == 409 and "No authorised results feed" in r.json()["detail"]
    assert client.get("/api/game-data/runs").json()["runs"] == []
    assert client.get("/api/data-source").json()["live_feed_available"] is False


def test_telegram_login_does_not_connect_game_data(client):
    connect(client)
    assert client.get("/api/telegram/status").json()["connected"] is True
    gd = client.get("/api/game-data/status").json()
    assert gd["state"] == "not_available" and gd["game_data_connected"] is False
    assert client.get("/api/data-source").json()["live_feed_available"] is False


# ------------------------------------------------------------------ feed + sync
def feed_client(tmp_path, feed, **kw):
    return make_client(tmp_path, feed_url=feed.url, feed_allow_http=True, feed_token="feed-token",
                       feed_hmac_secret=SECRET, **kw)


def sync(c):
    return c.post("/api/game-data/sync", headers={"X-Epic-Action": "sync"})


def gd(c):
    return c.get("/api/game-data/status").json()


def test_verified_sync_triggers_estimation(tmp_path, feed):
    feed.add(30)
    app, c = feed_client(tmp_path, feed)
    with c:                                         # no Telegram login: the feed is independent of it
        assert gd(c)["state"] == "awaiting_data" and gd(c)["game_data_connected"] is False
        r = sync(c)
        assert r.status_code == 200, r.text
        run = r.json()["run"]
        assert run["status"] == "ok" and run["fetched"] == 30 and run["new_rounds"] == 30
        assert run["bulk_rounds"] == 29 and run["verified"] == 1          # backlog in bulk, newest one live
        assert feed.requests[-1]["Authorization"] == "Bearer feed-token"
        st = r.json()["status"]
        assert st["state"] == "receiving_verified" and st["verified_rounds"] == 30 and st["game_data_connected"]
        assert "not from Telegram login" in st["text"]
        assert c.get("/api/data-source").json()["live_feed_available"] is True
        assert st["latest_round"]["round_id"] == "1029" and st["latest_round"]["verified"] == 1
        assert c.get("/api/estimate/current").json()["based_on_round"]["round_id"] == "1029"

        feed.add(3, seed=2)                                               # three new completed rounds
        run = sync(c).json()["run"]
        assert run["new_rounds"] == 3 and run["bulk_rounds"] == 0 and run["estimates_scored"] == 3
        hist = c.get("/api/estimate/history").json()["history"]
        assert [h["round"]["round_id"] for h in hist[:3]] == ["1032", "1031", "1030"]
        assert sync(c).json()["run"]["new_rounds"] == 0                   # idempotent
        rows = c.get("/api/rounds?source=feed&limit=1").json()["rounds"]
        assert rows[0]["round_id"] == "1032" and rows[0]["verified"] == 1
        assert c.get("/api/analysis?source=feed").json()["summary"]["count"] == 33
        assert len(c.get("/api/game-data/runs").json()["runs"]) == 3
        feed.status = 500                                                 # a failing feed is not "receiving"
        assert sync(c).json()["run"]["status"] == "error"
        assert gd(c)["state"] == "error" and gd(c)["game_data_connected"] is False
    app.state.db.close()


def test_bad_signature_stores_nothing(tmp_path, feed):
    feed.add(15)
    feed.tamper = True
    app, c = feed_client(tmp_path, feed)
    with c:
        connect(c)                                  # a logged-in account does not make bad data acceptable
        run = sync(c).json()["run"]
        assert run["status"] == "error" and "signature is invalid" in run["error"]
        assert c.get("/api/health").json()["rounds"]["feed"] == 0
        assert gd(c)["state"] == "error" and gd(c)["game_data_connected"] is False
        feed.tamper, feed.secret = False, ""                              # unsigned response, secret required
        run = sync(c).json()["run"]
        assert run["status"] == "error" and "no X-Feed-Signature" in run["error"]
    app.state.db.close()


def test_unsigned_feed_is_not_called_verified(tmp_path, feed):
    feed.add(12)
    feed.secret = ""
    app, c = make_client(tmp_path, feed_url=feed.url, feed_allow_http=True)
    with c:
        connect(c)                                  # logged in, yet unsigned rounds stay unverified
        assert sync(c).json()["run"]["status"] == "ok"
        st = gd(c)
        assert st["state"] == "receiving_unverified" and st["verified_rounds"] == 0 and "unverified" in st["text"]
        rows = c.get("/api/rounds?source=feed").json()["rounds"]
        assert rows and all(r["verified"] == 0 for r in rows)
    app.state.db.close()


def test_feed_http_errors_and_out_of_order(tmp_path, feed):
    feed.add(5)
    feed.status = 403
    app, c = feed_client(tmp_path, feed)
    with c:
        run = sync(c).json()["run"]
        assert run["status"] == "error" and "refused access" in run["error"]
        feed.status = 200
        c.post("/api/live/round", json={"multiplier": 2.0, "round_id": "M1", "played_at": "2030-01-01T00:00:00Z"})
        run = sync(c).json()["run"]                                       # all feed rounds are older
        assert run["status"] == "ok" and run["skipped"] == 5 and run["new_rounds"] == 0
    app.state.db.close()


def test_https_required_without_override(tmp_path, feed):
    app, c = make_client(tmp_path, feed_url=feed.url)
    with c:
        assert sync(c).status_code == 409
        assert gd(c)["feed_problems"] == ["EPIC_FEED_URL must use https://."]
    app.state.db.close()


def test_background_polling_is_independent_of_telegram_login(tmp_path, feed):
    feed.add(3)
    app, c = feed_client(tmp_path, feed, feed_poll_seconds=15)
    svc = app.state.sync
    object.__setattr__(svc.settings, "feed_poll_seconds", 0.2)  # speed up the test only
    with c:
        assert gd(c)["polling_active"] is True
        assert c.get("/api/telegram/status").json()["connected"] is False
        for _ in range(30):
            if c.get("/api/health").json()["rounds"]["feed"] == 3:
                break
            time.sleep(0.1)
        assert c.get("/api/health").json()["rounds"]["feed"] == 3
        assert c.get("/api/game-data/runs").json()["runs"][0]["trigger"] == "poll"
        assert gd(c)["state"] == "receiving_verified"
    assert svc._thread is None or not svc._thread.is_alive()
    app.state.db.close()


@pytest.mark.parametrize("payload", [
    {"rounds": [{"round_id": "1", "multiplier": 0.5, "played_at": "2026-01-01T00:00:00Z"}]},
    {"rounds": [{"multiplier": 2.0, "played_at": "2026-01-01T00:00:00Z"}]},
    {"rounds": [{"round_id": "1", "multiplier": 2.0}]},
    {"rounds": [{"round_id": "1", "multiplier": True, "played_at": "2026-01-01T00:00:00Z"}]},
    {"rounds": [{"round_id": "a", "multiplier": 2, "played_at": "2026-01-01T00:00:00Z"},
                {"round_id": "a", "multiplier": 3, "played_at": "2026-01-01T00:01:00Z"}]},
    {"items": []},
])
def test_feed_payload_validation(payload):
    with pytest.raises(FeedError):
        parse_rounds(payload)


def test_signature_helpers():
    body = b'{"rounds": []}'
    assert check_signature(body, signature_for(body, "s"), "s") == "valid"
    assert check_signature(body, None, "") == "not_configured"
    with pytest.raises(FeedError):
        check_signature(body, "sha256=00", "s")
