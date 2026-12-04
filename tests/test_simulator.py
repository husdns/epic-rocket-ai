import random

import pytest

from app import simulator
from app.simulator import StrategyConfig, run_path


def test_fixed_stake_win_and_loss_math():
    cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=10, target_multiplier=2.0, rounds=3)
    r = run_path(cfg, [2.5, 1.2, 2.0])  # win +10, loss -10, win (>= target) +10
    assert r["final_balance"] == pytest.approx(110)
    assert (r["wins"], r["losses"]) == (2, 1)
    assert r["max_drawdown"] == pytest.approx(10)
    assert r["total_staked"] == pytest.approx(30)


def test_percent_stake_compounds():
    cfg = StrategyConfig(starting_balance=100, stake_mode="percent", stake_percent=10, target_multiplier=3.0, rounds=2)
    r = run_path(cfg, [5.0, 1.0])  # +10*2 = 120, then -12 = 108
    assert r["final_balance"] == pytest.approx(108)


def test_stop_loss_and_take_profit():
    loss_cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=10, target_multiplier=2,
                              max_loss=25, rounds=100)
    r = run_path(loss_cfg, [1.0] * 100)
    assert r["stop_reason"] == "max_loss" and r["rounds_played"] == 3
    win_cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=10, target_multiplier=2,
                             max_profit=20, rounds=100)
    r = run_path(win_cfg, [3.0] * 100)
    assert r["stop_reason"] == "max_profit" and r["final_balance"] == pytest.approx(120)


def test_fixed_stake_insufficient_balance_and_percent_bankrupt():
    cfg = StrategyConfig(starting_balance=25, stake_mode="fixed", stake_amount=10, target_multiplier=2, rounds=10)
    r = run_path(cfg, [1.0] * 10)
    assert r["stop_reason"] == "insufficient_balance" and r["rounds_played"] == 2
    cfg = StrategyConfig(starting_balance=1, stake_mode="percent", stake_percent=50, target_multiplier=2, rounds=100)
    r = run_path(cfg, [1.0] * 100)
    assert r["stop_reason"] == "bankrupt"


def test_checkpoints_carry_final_balance():
    cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=50, target_multiplier=2,
                         max_loss=100, rounds=10)
    r = run_path(cfg, [1.0] * 10, checkpoints=list(range(11)))
    assert len(r["checkpoints"]) == 11
    assert r["checkpoints"][:3] == [100, 50, 0]
    assert all(v == 0 for v in r["checkpoints"][2:])


@pytest.mark.parametrize("kwargs", [
    {"stake_percent": 0.5}, {"stake_percent": 51}, {"target_multiplier": 1.0}, {"starting_balance": 0},
    {"stake_mode": "fixed", "stake_amount": 2000}, {"max_loss": 5000}, {"rounds": 0}, {"stake_mode": "martingale"},
])
def test_config_validation(kwargs):
    with pytest.raises(ValueError):
        StrategyConfig(**kwargs).validate()


def test_model_distribution_matches_theory():
    rng = random.Random(42)
    edge = 0.03
    draws = [simulator.model_multiplier(rng, edge) for _ in range(100_000)]
    assert min(draws) >= 1.0
    for t in (1.5, 2.0, 5.0):
        observed = sum(d >= t for d in draws) / len(draws)
        assert observed == pytest.approx((1 - edge) / t, abs=0.01)


def test_monte_carlo_is_reproducible_and_negative_ev_under_model():
    cfg = StrategyConfig(starting_balance=1000, stake_percent=2, target_multiplier=2.0, rounds=300)
    a = simulator.monte_carlo(cfg, 400, "model", [], house_edge=0.05, seed=7)
    b = simulator.monte_carlo(cfg, 400, "model", [], house_edge=0.05, seed=7)
    assert a["summary"] == b["summary"]
    assert a["assumed_ev_per_unit"] == pytest.approx(-0.05)
    assert a["kelly_fraction"] < 0
    # with a 5% edge over 300 rounds the median path should lose money
    assert a["summary"]["median_final_balance"] < 1000
    bands = a["bands"]
    assert bands["p50"][0] == 1000
    assert all(lo <= hi for lo, hi in zip(bands["p5"], bands["p95"]))
    assert len(a["sample_paths"]) == 20


def test_monte_carlo_bootstrap_uses_history():
    cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=1, target_multiplier=2.0, rounds=50)
    r = simulator.monte_carlo(cfg, 50, "bootstrap", [3.0, 4.0], seed=1)  # every round wins
    assert r["summary"]["prob_profit"] == 1.0
    assert r["summary"]["min_final_balance"] == pytest.approx(150)
    with pytest.raises(ValueError):
        simulator.monte_carlo(cfg, 10, "bootstrap", [2.0], seed=1)


def test_monte_carlo_work_cap():
    cfg = StrategyConfig(rounds=100_000)
    with pytest.raises(ValueError):
        simulator.monte_carlo(cfg, 100, "model", [])


def test_backtest_replays_in_order():
    cfg = StrategyConfig(starting_balance=100, stake_mode="fixed", stake_amount=10, target_multiplier=2, rounds=1000)
    r = simulator.backtest(cfg, [1.0, 3.0, 3.0])
    assert r["result"]["rounds_played"] == 3
    assert r["result"]["final_balance"] == pytest.approx(110)
    assert r["result"]["equity_curve"]["balance"] == [100, 90, 100, 110]


def test_compare_uses_common_random_numbers():
    a = StrategyConfig(stake_percent=2, target_multiplier=2, rounds=200)
    b = StrategyConfig(stake_percent=10, target_multiplier=2, rounds=200)
    r = simulator.compare_strategies([a, b], 200, "model", [], 0.03, seed=11)
    # identical sequences => identical simulated win rates for same target
    assert r["strategies"][0]["summary"]["overall_win_rate"] == pytest.approx(
        r["strategies"][1]["summary"]["overall_win_rate"], abs=0.02)
    # bigger stakes => wider spread of outcomes
    assert r["strategies"][1]["summary"]["std_final_balance"] > r["strategies"][0]["summary"]["std_final_balance"]
    with pytest.raises(ValueError):
        simulator.compare_strategies([a], 10, "model", [])
