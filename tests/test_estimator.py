import math
import random

import pytest

from app import estimator as E
from app.simulator import synthetic_rounds

CFG = E.EngineConfig(min_train=50, max_eval_steps=1500)


def test_grid_distribution_math():
    p = E.theoretical_probs(0.03)
    assert sum(p) == pytest.approx(1.0)
    assert E.p_at_least(p, 2.0) == pytest.approx(0.97 / 2.0)
    assert E.p_at_least(p, 10.0) == pytest.approx(0.097)
    # quantile and cdf are inverse to each other away from the 1.00x atom
    for q in (0.2, 0.5, 0.8, 0.95, 0.999):
        assert E.cdf(p, E.quantile(p, q)) == pytest.approx(q, abs=1e-9)
    assert E.quantile(p, 0.01) == 1.0          # inside the instant-crash atom
    assert E.pit(p, 1.0) == pytest.approx(p[0] / 2)
    assert sum(b["prob"] for b in E.display_buckets(p)) == pytest.approx(1.0)


def test_scores_reward_better_forecasts():
    p_good = E.theoretical_probs(0.03)
    flat = [1 / E.K] * E.K
    vals = synthetic_rounds(3000, 0.03, seed=4)
    assert sum(E.score(p_good, v)["log_loss"] for v in vals) < sum(E.score(flat, v)["log_loss"] for v in vals)
    assert E.rps(p_good, 1.0) >= 0


def test_walk_forward_has_no_lookahead():
    """Changing future rounds must not change any earlier forecast or score."""
    vals = synthetic_rounds(600, 0.03, seed=9)
    altered = vals[:400] + [1000.0] * 200
    a = E.walk_forward(vals, CFG)["records"]
    b = E.walk_forward(altered, CFG)["records"]
    first_eval = CFG.min_train
    for m in E.MODELS:
        for t in range(400 - first_eval):
            assert a[m][t] == b[m][t], (m, t)


def test_walk_forward_forecast_equals_fresh_fit_on_past():
    """The forecast used at step t equals the final forecast of an engine fed only values[:t]."""
    vals = synthetic_rounds(300, 0.03, seed=2)
    t = 250
    fresh = E._State(CFG)
    for v in vals[:t]:
        fresh.update(v)
    fc = fresh.forecast()
    rec = E.walk_forward(vals, CFG)["records"]
    for m in E.MODELS:
        assert rec[m][t - CFG.min_train]["log_loss"] == pytest.approx(E.score(fc[m], vals[t])["log_loss"])


def test_build_does_not_use_future_and_is_deterministic():
    vals = synthetic_rounds(500, 0.03, seed=3)
    e1 = E.build(vals, CFG)
    e2 = E.build(vals, CFG)
    assert e1["median"] == e2["median"] and e1["intervals"] == e2["intervals"]
    assert e1["n_history"] == 500
    with pytest.raises(ValueError):
        E.build(vals[:5], CFG)


def test_independent_data_keeps_baseline_and_calibrates():
    vals = synthetic_rounds(6000, 0.03, seed=11)
    rep = E.backtest_report(vals, E.EngineConfig())
    assert rep["primary_model"] == E.BASELINE
    assert rep["verdict"]["status"] == "consistent_with_independence"
    base = rep["models"][E.BASELINE]
    assert base["n"] == 2000
    for lvl in (50, 80, 90):
        assert base[f"coverage_calibrated_{lvl}"] == pytest.approx(lvl / 100, abs=0.04)
    assert len(rep["series"]) == E.SERIES_POINTS
    est = E.build(vals, E.EngineConfig())
    lo, hi = est["intervals"]["80"]
    assert 1.0 <= lo < est["median"] < hi
    assert est["p_at_least"]["2"] == pytest.approx(0.485, abs=0.03)
    assert "cannot reliably predict" in est["verdict"]["text"]


def test_dependent_data_is_detected():
    rng = random.Random(5)
    vals = []
    for i in range(5000):
        scale = 3.0 if (i // 40) % 2 == 0 else 0.5    # regimes lasting 40 rounds
        vals.append(max(1.0, math.floor(0.97 / (1 - rng.random()) * scale * 100) / 100))
    rep = E.backtest_report(vals, E.EngineConfig())
    assert rep["primary_model"] != E.BASELINE
    assert rep["verdict"]["status"] == "possible_structure"
    z = rep["models"][rep["primary_model"]]["vs_baseline_log_loss"]["z"]
    assert z <= E.SELECTION_Z


def test_small_history_uses_baseline_with_nominal_intervals():
    vals = synthetic_rounds(40, 0.03, seed=1)
    est = E.build(vals, CFG)
    assert est["primary_model"] == E.BASELINE and est["calibrated"] is False
    assert est["verdict"]["status"] == "insufficient_data"


def test_evaluate_estimate_and_live_summary():
    vals = synthetic_rounds(400, 0.03, seed=8)
    est = E.build(vals, CFG)
    ev = E.evaluate_estimate(est, 1.0)
    assert set(ev["models"]) == set(E.MODELS)
    assert ev["primary"]["log_loss"] > 0
    assert ev["primary"]["inside_90"] in (True, False)
    summ = E.live_summary([ev, E.evaluate_estimate(est, 3.3)])
    assert summ["n"] == 2 and summ["primary"]["n"] == 2
    assert E.live_summary([]) == {"n": 0}


@pytest.mark.parametrize("kw", [{"house_edge": 0.6}, {"recent_window": 5}, {"streak_threshold": 1.0},
                                {"max_eval_steps": 10}, {"min_train": 1}])
def test_config_validation(kw):
    with pytest.raises(ValueError):
        E.EngineConfig(**kw).validate()
