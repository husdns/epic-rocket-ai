import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(str(tmp_path / "test.db"))
    with TestClient(app) as c:
        yield c
    app.state.db.close()


def test_health_and_dashboard(client):
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["rounds"]["total"] == 0
    page = client.get("/")
    assert page.status_code == 200 and "EPIC ROCKET AI" in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/chart.umd.min.js").status_code == 200


def test_add_list_delete_rounds(client):
    r = client.post("/api/rounds", json={"multipliers": [1.5, 2.0, 10.25]})
    assert r.status_code == 201 and r.json()["added"] == 3
    rounds = client.get("/api/rounds").json()["rounds"]
    assert [x["multiplier"] for x in rounds] == [10.25, 2.0, 1.5]  # newest first
    assert client.delete(f"/api/rounds/{rounds[0]['id']}").status_code == 200
    assert client.delete("/api/rounds/99999").status_code == 404
    assert client.delete("/api/rounds").status_code == 400  # needs confirm
    assert client.delete("/api/rounds?confirm=true").json()["deleted"] == 2


@pytest.mark.parametrize("payload", [
    {"multipliers": []}, {"multipliers": [0.9]}, {"multipliers": ["abc"]}, {"multipliers": [2.0], "source": "synthetic"},
])
def test_add_rounds_validation(client, payload):
    r = client.post("/api/rounds", json=payload)
    assert r.status_code == 422
    assert r.json()["detail"]


def test_csv_import(client):
    r = client.post("/api/rounds/import-csv", json={"text": "multiplier\n1.2\n3.4x\n"})
    assert r.status_code == 201 and r.json()["counts"]["csv"] == 2
    bad = client.post("/api/rounds/import-csv", json={"text": "1.2\nfoo"})
    assert bad.status_code == 400 and "line 2" in bad.json()["detail"]
    assert client.get("/api/health").json()["rounds"]["csv"] == 2  # nothing partial imported


def test_analysis_flow_and_synthetic_flag(client):
    assert client.get("/api/analysis").status_code == 404
    client.post("/api/rounds", json={"multipliers": [1.0, 1.5, 2.0, 3.0, 1.2, 8.0]})
    a = client.get("/api/analysis?threshold=2&window=3").json()
    assert a["summary"]["count"] == 6 and a["contains_synthetic"] is False
    s = client.post("/api/rounds/synthetic", json={"count": 500, "house_edge": 0.03, "seed": 1})
    assert s.status_code == 201 and "NOT real" in s.json()["warning"]
    a = client.get("/api/analysis").json()
    assert a["contains_synthetic"] is True and a["summary"]["count"] == 506
    manual = client.get("/api/analysis?source=manual").json()
    assert manual["summary"]["count"] == 6 and manual["contains_synthetic"] is False
    assert client.get("/api/analysis?threshold=1").status_code == 422
    rep = client.get("/api/report.md")
    assert rep.status_code == 200 and "SYNTHETIC" in rep.text
    assert client.delete("/api/rounds?source=synthetic&confirm=true").json()["deleted"] == 500


def test_settings_roundtrip(client):
    d = client.get("/api/settings").json()
    assert d["stake_percent"] == 2.0
    d.update(stake_percent=5, target_multiplier=3.5, max_loss=200)
    assert client.put("/api/settings", json=d).status_code == 200
    got = client.get("/api/settings").json()
    assert got["stake_percent"] == 5 and got["max_loss"] == 200
    d["stake_percent"] = 75
    r = client.put("/api/settings", json=d)
    assert r.status_code == 422 and "stake_percent" in r.json()["detail"]


def test_monte_carlo_endpoint_and_saved_runs(client):
    body = {"strategy": {"starting_balance": 500, "stake_percent": 5, "target_multiplier": 2, "rounds": 200,
                         "max_loss": 250, "max_profit": ""}, "simulations": 100, "source": "model",
            "house_edge": 0.03, "seed": 5, "save": True}
    r = client.post("/api/simulate/monte-carlo", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["summary"]["simulations"] == 100 and res["config"]["max_profit"] is None
    assert any("assumption" in x.lower() for x in res["assumptions"])
    runs = client.get("/api/runs").json()["runs"]
    assert len(runs) == 1 and runs[0]["kind"] == "monte_carlo"
    assert client.get(f"/api/runs/{res['run_id']}").json()["config"]["seed"] == 5
    assert client.delete(f"/api/runs/{res['run_id']}").status_code == 200
    assert client.get(f"/api/runs/{res['run_id']}").status_code == 404


def test_simulation_validation_errors(client):
    bad = [
        {"strategy": {"stake_percent": 0}},
        {"strategy": {"stake_percent": 51}},
        {"strategy": {"target_multiplier": 1.0}},
        {"strategy": {"stake_mode": "fixed", "stake_amount": 5000, "starting_balance": 100}},
        {"strategy": {"max_loss": 5000}},
        {"strategy": {}, "simulations": 0},
        {"strategy": {}, "source": "live"},
    ]
    for b in bad:
        assert client.post("/api/simulate/monte-carlo", json=b).status_code == 422, b
    # work cap -> 400 with message
    r = client.post("/api/simulate/monte-carlo", json={"strategy": {"rounds": 100000}, "simulations": 100})
    assert r.status_code == 400 and "2,000,000" in r.json()["detail"]
    # bootstrap without history -> 400
    r = client.post("/api/simulate/monte-carlo", json={"strategy": {}, "source": "bootstrap"})
    assert r.status_code == 400


def test_backtest_and_compare(client):
    assert client.post("/api/simulate/backtest", json={"strategy": {}}).status_code == 400
    client.post("/api/rounds", json={"multipliers": [1.0, 2.5, 3.0, 1.1] * 50})
    r = client.post("/api/simulate/backtest", json={"strategy": {"stake_mode": "fixed", "stake_amount": 10,
                                                                 "target_multiplier": 2, "rounds": 1000}, "save": True})
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["rounds_played"] == 200 and res["wins"] == 100
    cmp = client.post("/api/simulate/compare", json={
        "strategies": [{"stake_percent": 2, "rounds": 100}, {"stake_percent": 10, "rounds": 100},
                       {"stake_mode": "fixed", "stake_amount": 20, "rounds": 100}],
        "simulations": 50, "source": "bootstrap", "seed": 3, "save": True})
    assert cmp.status_code == 200, cmp.text
    assert len(cmp.json()["strategies"]) == 3
    kinds = {r["kind"] for r in client.get("/api/runs").json()["runs"]}
    assert kinds == {"backtest", "compare"}
    assert client.post("/api/simulate/compare", json={"strategies": [{}]}).status_code == 422


def _seed(client, n=60, seed=1):
    from app.simulator import synthetic_rounds
    client.post("/api/rounds", json={"multipliers": synthetic_rounds(n, 0.03, seed=seed)})


def test_estimate_requires_data(client):
    cur = client.get("/api/estimate/current")
    assert cur.status_code == 200 and cur.json()["available"] is False and cur.json()["rounds_needed"] == 10
    r = client.post("/api/live/round", json={"multiplier": 2.0})
    assert r.status_code == 201 and r.json()["estimate"] is None and "At least" in r.json()["message"]


def test_live_round_cycle(client):
    _seed(client, 60)
    cur = client.get("/api/estimate/current").json()
    assert cur["available"] is True and cur["status"] == "pending" and cur["n_history"] == 60
    assert "not a prediction" in cur["label"]
    assert cur["based_on_round"]["round_id"] is None          # no fabricated IDs
    lo, hi = cur["intervals"]["80"]
    assert lo <= cur["median"] <= hi

    r = client.post("/api/live/round", json={"multiplier": 3.21, "round_id": "R-1001",
                                             "played_at": "2026-12-04T18:00:00Z"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["round"]["round_id"] == "R-1001"
    assert body["round"]["played_at"] == "2026-12-04T18:00:00+00:00"
    res = body["resolved_estimate"]
    assert res["estimate_id"] == cur["estimate_id"] and res["actual"] == 3.21
    assert res["estimate"]["median"] == cur["median"]          # scored against what was shown before
    assert body["estimate"]["n_history"] == 61 and body["estimate"]["estimate_id"] != cur["estimate_id"]
    assert body["estimate"]["based_on_round"]["round_id"] == "R-1001"

    client.post("/api/live/round", json={"multiplier": 1.0, "round_id": "R-1002", "played_at": "2026-12-04T18:00:30Z"})
    hist = client.get("/api/estimate/history").json()
    assert [h["actual"] for h in hist["history"]] == [1.0, 3.21]
    assert hist["history"][0]["round"]["round_id"] == "R-1002"
    assert hist["counts"]["resolved"] == 2 and hist["counts"]["pending"] == 1
    ev = client.get("/api/estimate/evaluation").json()
    assert ev["live"]["n"] == 2 and ev["live"]["primary"]["n"] == 2


def test_live_round_validation(client):
    _seed(client, 20)
    ok = client.post("/api/live/round", json={"multiplier": 2.0, "round_id": "X1", "played_at": "2026-12-04T18:00:00Z"})
    assert ok.status_code == 201
    dup = client.post("/api/live/round", json={"multiplier": 2.0, "round_id": "X1"})
    assert dup.status_code == 400 and "already stored" in dup.json()["detail"]
    older = client.post("/api/live/round", json={"multiplier": 2.0, "played_at": "2026-12-04T17:00:00Z"})
    assert older.status_code == 400 and "chronological" in older.json()["detail"]
    for bad in ({"multiplier": 0.5}, {"multiplier": 2, "round_id": "bad id!"}, {"multiplier": 2, "played_at": "soon"},
                {"round_id": "X9"}):
        assert client.post("/api/live/round", json=bad).status_code == 422, bad
    # failed requests must not have stored anything or resolved the estimate
    assert client.get("/api/health").json()["rounds"]["total"] == 21
    assert client.get("/api/estimate/history").json()["counts"]["resolved"] == 1


def test_bulk_changes_void_pending_estimate(client):
    _seed(client, 30)
    first = client.get("/api/estimate/current").json()["estimate_id"]
    _seed(client, 10, seed=2)                                  # bulk add between rounds
    cur = client.get("/api/estimate/current").json()
    assert cur["estimate_id"] != first and cur["n_history"] == 40
    counts = client.get("/api/estimate/history").json()["counts"]
    assert counts["void"] == 1 and counts["resolved"] == 0


def test_engine_config_and_synthetic_exclusion(client):
    client.post("/api/rounds/synthetic", json={"count": 300, "seed": 1})
    _seed(client, 15, seed=3)
    assert client.get("/api/estimate/current").json()["includes_synthetic"] == 300
    cfg = client.get("/api/estimate/config").json()
    cfg["include_synthetic"] = False
    assert client.put("/api/estimate/config", json=cfg).status_code == 200
    cur = client.get("/api/estimate/current").json()
    assert cur["n_history"] == 15 and cur["includes_synthetic"] == 0
    cfg["recent_window"] = 5
    assert client.put("/api/estimate/config", json=cfg).status_code == 422


def test_backtest_endpoint_and_csv_ids(client):
    r = client.post("/api/rounds/import-csv", json={"text": "round_id,multiplier,played_at\n"
                                                    + "\n".join(f"G{i},{1 + (i % 9) * 0.37:.2f},{1767261600 + i * 30}"
                                                                for i in range(120))})
    assert r.status_code == 201 and r.json()["with_round_id"] == 120 and r.json()["with_timestamp"] == 120
    dup = client.post("/api/rounds/import-csv", json={"text": "round_id,multiplier\nG5,2.0"})
    assert dup.status_code == 400
    bt = client.get("/api/estimate/backtest").json()
    assert bt["n_evaluated"] == 70 and set(bt["models"]) == set(client.get("/api/estimate/current").json()["models"])
    assert bt["models"]["historical_all"]["baseline"] is True
    rounds = client.get("/api/rounds?limit=1").json()["rounds"]
    assert rounds[0]["round_id"] == "G119" and rounds[0]["played_at"].startswith("2026-01-01")
    assert client.get("/api/data-source").json()["live_feed_available"] is False


def test_v1_database_is_migrated(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("CREATE TABLE rounds (id INTEGER PRIMARY KEY AUTOINCREMENT, multiplier REAL NOT NULL, "
                      "source TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL);"
                      "INSERT INTO rounds (multiplier, source, created_at) VALUES (2.5, 'manual', '2026-01-01');")
    con.commit()
    con.close()
    app = create_app(str(path))
    with TestClient(app) as c:
        rows = c.get("/api/rounds").json()["rounds"]
        assert rows[0]["multiplier"] == 2.5 and rows[0]["round_id"] is None
        assert c.post("/api/live/round", json={"multiplier": 1.5, "round_id": "N1"}).status_code == 201
    app.state.db.close()
