"""Access protection for public / cloud deployments (HTTP Basic, configured by environment only)."""
import base64

import pytest
from fastapi.testclient import TestClient

from app.access import MAX_FAILURES, AccessConfigError, AccessSettings
from app.main import create_app

USER, PASSWORD = "analyst", "correct-horse-battery"


def _auth(user=USER, password=PASSWORD):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "t.db"), access=AccessSettings(user=USER, password=PASSWORD))
    with TestClient(app) as c:
        yield c


def test_disabled_by_default(tmp_path):
    with TestClient(create_app(str(tmp_path / "t.db"), access=AccessSettings())) as c:
        assert c.get("/api/health").status_code == 200


@pytest.mark.parametrize("path", ["/", "/ar", "/api/health", "/api/rounds", "/static/app.js", "/docs",
                                  "/api/images/status"])
def test_everything_requires_credentials(client, path):
    r = client.get(path)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")
    assert client.get(path, headers=_auth()).status_code == 200


def test_writes_require_credentials(client):
    assert client.post("/api/rounds", json={"multipliers": [1.5, 2.0]}).status_code == 401
    assert client.get("/api/rounds", headers=_auth()).json()["counts"]["total"] == 0


def test_healthz_open_and_reveals_nothing(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


@pytest.mark.parametrize("hdr", [_auth(password="wrong-password-123"), _auth(user="admin"),
                                 {"Authorization": "Basic !!!notbase64"}, {"Authorization": "Bearer x"},
                                 {"Authorization": "Basic " + base64.b64encode(b"nocolon").decode()}])
def test_wrong_credentials_rejected(client, hdr):
    assert client.get("/api/rounds", headers=hdr).status_code == 401


def test_repeated_failures_rate_limited(client):
    for _ in range(MAX_FAILURES):
        assert client.get("/", headers=_auth(password="guess-guess-guess")).status_code == 401
    assert client.get("/", headers=_auth(password="guess-guess-guess")).status_code == 429
    assert client.get("/", headers=_auth()).status_code == 429      # locked out for the window
    assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("settings, msg", [
    (AccessSettings(required=True), "EPIC_REQUIRE_ACCESS"),
    (AccessSettings(user="a"), "both"),
    (AccessSettings(user="a", password="short"), "12 characters"),
])
def test_misconfiguration_refuses_to_start(tmp_path, settings, msg):
    with pytest.raises(AccessConfigError, match=msg):
        create_app(str(tmp_path / "t.db"), access=settings)


def test_from_env(monkeypatch):
    monkeypatch.setenv("EPIC_ACCESS_USER", "u")
    monkeypatch.setenv("EPIC_ACCESS_PASSWORD", "p" * 12)
    monkeypatch.setenv("EPIC_REQUIRE_ACCESS", "1")
    s = AccessSettings.from_env()
    assert s.enabled and s.required
    s.validate()
