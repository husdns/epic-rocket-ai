"""Virtual betting simulation engine (paper money only).

Nothing here places a real bet. Every simulation uses virtual balances and
either (a) replays the user's stored history, (b) bootstrap-resamples it, or
(c) draws from an explicit theoretical crash-game model. The assumptions of
each mode are returned with every result.

Bet rule used throughout: a virtual stake ``s`` with target ``t`` wins
``s * (t - 1)`` if the round's multiplier is >= t, otherwise loses ``s``.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable, Sequence

from .analysis import percentile

MIN_STAKE = 0.01
MAX_TOTAL_STEPS = 2_000_000  # simulations * rounds safety cap per request
MAX_PATH_POINTS = 1000


@dataclass(frozen=True)
class StrategyConfig:
    starting_balance: float = 1000.0
    stake_mode: str = "percent"            # "percent" | "fixed"
    stake_percent: float = 2.0             # 1..50, used in percent mode
    stake_amount: float = 10.0             # used in fixed mode
    target_multiplier: float = 2.0
    max_loss: float | None = None          # stop when balance <= start - max_loss
    max_profit: float | None = None        # stop when balance >= start + max_profit
    rounds: int = 500
    label: str = ""

    def validate(self) -> None:
        if not math.isfinite(self.starting_balance) or self.starting_balance <= 0:
            raise ValueError("starting_balance must be a positive number")
        if self.stake_mode not in ("percent", "fixed"):
            raise ValueError("stake_mode must be 'percent' or 'fixed'")
        if self.stake_mode == "percent" and not (1 <= self.stake_percent <= 50):
            raise ValueError("stake_percent must be between 1 and 50")
        if self.stake_mode == "fixed":
            if not (self.stake_amount >= MIN_STAKE):
                raise ValueError(f"stake_amount must be at least {MIN_STAKE}")
            if self.stake_amount > self.starting_balance:
                raise ValueError("stake_amount cannot exceed starting_balance")
        if not (1.01 <= self.target_multiplier <= 1000):
            raise ValueError("target_multiplier must be between 1.01 and 1000")
        if self.max_loss is not None and not (0 < self.max_loss <= self.starting_balance):
            raise ValueError("max_loss must be > 0 and <= starting_balance (or empty to disable)")
        if self.max_profit is not None and not (self.max_profit > 0):
            raise ValueError("max_profit must be > 0 (or empty to disable)")
        if not (1 <= self.rounds <= 100_000):
            raise ValueError("rounds must be between 1 and 100000")

    def describe(self) -> str:
        stake = (f"{self.stake_percent:g}% of balance" if self.stake_mode == "percent"
                 else f"fixed {self.stake_amount:g}")
        return self.label or f"{stake} @ {self.target_multiplier:g}x"


# ------------------------------------------------------------------ sources
def model_multiplier(rng: random.Random, house_edge: float) -> float:
    """Theoretical crash multiplier: P(M >= x) = (1 - house_edge) / x for x >= 1,
    truncated down to 2 decimals and floored at 1.00x."""
    u = 1.0 - rng.random()  # (0, 1]
    m = (1.0 - house_edge) / u
    return max(1.0, math.floor(m * 100) / 100)


def make_source(mode: str, history: Sequence[float], house_edge: float) -> Callable[[random.Random], float]:
    if mode == "bootstrap":
        if len(history) < 2:
            raise ValueError("Bootstrap mode needs at least 2 historical rounds.")
        hist = list(history)
        return lambda rng: hist[int(rng.random() * len(hist))]
    if mode == "model":
        if not (0 <= house_edge < 0.5):
            raise ValueError("house_edge must be in [0, 0.5)")
        return lambda rng: model_multiplier(rng, house_edge)
    raise ValueError("source must be 'bootstrap' or 'model'")


def model_win_probability(target: float, house_edge: float) -> float:
    """P(M >= target) under the theoretical model (with 2-decimal truncation)."""
    return min(1.0, (1.0 - house_edge) / target)


# --------------------------------------------------------------- core path
def _checkpoints(rounds: int, max_points: int) -> list[int]:
    if rounds + 1 <= max_points:
        return list(range(rounds + 1))
    step = rounds / (max_points - 1)
    pts = sorted({round(i * step) for i in range(max_points)})
    if pts[-1] != rounds:
        pts.append(rounds)
    return pts


def run_path(cfg: StrategyConfig, multipliers: Iterable[float],
             checkpoints: Sequence[int] | None = None) -> dict[str, Any]:
    """Play one virtual path. ``multipliers`` must yield at least the rounds to play.

    Returns statistics and, if ``checkpoints`` given, the balance after each
    checkpoint round count (carrying the final balance forward after a stop).
    """
    start = cfg.starting_balance
    bal = start
    peak = start
    max_dd = 0.0
    max_dd_pct = 0.0
    wins = losses = played = 0
    cur_win = cur_loss = longest_win = longest_loss = 0
    total_staked = 0.0
    stop_reason = "rounds_complete"
    loss_floor = start - cfg.max_loss if cfg.max_loss else None
    profit_ceiling = start + cfg.max_profit if cfg.max_profit else None
    pct = cfg.stake_percent / 100.0
    t = cfg.target_multiplier
    fixed = cfg.stake_mode == "fixed"

    cps = list(checkpoints) if checkpoints is not None else None
    cp_values: list[float] = []
    cp_i = 0
    if cps is not None and cps and cps[0] == 0:
        cp_values.append(bal)
        cp_i = 1

    it = iter(multipliers)
    for _ in range(cfg.rounds):
        stake = cfg.stake_amount if fixed else bal * pct
        if fixed and stake > bal + 1e-9:
            stop_reason = "insufficient_balance"
            break
        if stake < MIN_STAKE:
            stop_reason = "bankrupt"
            break
        try:
            m = next(it)
        except StopIteration:
            stop_reason = "history_exhausted"
            break
        played += 1
        total_staked += stake
        if m >= t:
            bal += stake * (t - 1.0)
            wins += 1
            cur_win += 1
            cur_loss = 0
            if cur_win > longest_win:
                longest_win = cur_win
        else:
            bal -= stake
            losses += 1
            cur_loss += 1
            cur_win = 0
            if cur_loss > longest_loss:
                longest_loss = cur_loss
        if bal > peak:
            peak = bal
        dd = peak - bal
        if dd > max_dd:
            max_dd = dd
        if peak > 0 and dd / peak > max_dd_pct:
            max_dd_pct = dd / peak
        if cps is not None:
            while cp_i < len(cps) and cps[cp_i] == played:
                cp_values.append(bal)
                cp_i += 1
        if loss_floor is not None and bal <= loss_floor + 1e-9:
            stop_reason = "max_loss"
            break
        if profit_ceiling is not None and bal >= profit_ceiling - 1e-9:
            stop_reason = "max_profit"
            break
    if cps is not None:
        while cp_i < len(cps):
            cp_values.append(bal)
            cp_i += 1

    return {
        "final_balance": bal,
        "profit": bal - start,
        "return_pct": (bal - start) / start * 100.0,
        "peak_balance": peak,
        "max_drawdown": max_dd,
        "max_drawdown_pct": max_dd_pct * 100.0,
        "rounds_played": played,
        "wins": wins,
        "losses": losses,
        "win_rate": wins / played if played else 0.0,
        "longest_win_streak": longest_win,
        "longest_loss_streak": longest_loss,
        "total_staked": total_staked,
        "stop_reason": stop_reason,
        "checkpoints": cp_values if cps is not None else None,
    }


def kelly_fraction(p: float, target: float) -> float:
    """Kelly-optimal stake fraction for win prob p and net odds (target - 1). Negative => no edge."""
    b = target - 1.0
    return (p * b - (1.0 - p)) / b


# ----------------------------------------------------------------- backtest
def backtest(cfg: StrategyConfig, history: Sequence[float]) -> dict[str, Any]:
    """Replay the strategy over the stored history in order (one deterministic path)."""
    cfg.validate()
    if not history:
        raise ValueError("No historical rounds available for a backtest.")
    rounds = min(cfg.rounds, len(history))
    cps = _checkpoints(rounds, MAX_PATH_POINTS)
    res = run_path(cfg, history[:rounds], cps)
    res["equity_curve"] = {"round": cps, "balance": res.pop("checkpoints")}
    hits = sum(1 for v in history if v >= cfg.target_multiplier)
    p_hist = hits / len(history)
    return {
        "kind": "backtest",
        "config": asdict(cfg),
        "strategy": cfg.describe(),
        "rounds_available": len(history),
        "result": res,
        "historical_hit_rate": p_hist,
        "assumptions": [
            "Replays your stored historical rounds in the order they were entered; one path only.",
            f"Uses the first {rounds} stored rounds (requested {cfg.rounds}, available {len(history)}).",
            "A backtest shows how the rules WOULD HAVE performed on this specific sequence. A different "
            "sequence of the same statistical character could produce a very different outcome.",
            "Virtual money only. No bets are placed anywhere.",
        ],
    }


# -------------------------------------------------------------- Monte Carlo
def _aggregate(results: list[dict[str, Any]], cfg: StrategyConfig) -> dict[str, Any]:
    finals = sorted(r["final_balance"] for r in results)
    dds = [r["max_drawdown_pct"] for r in results]
    n = len(results)
    stops: dict[str, int] = {}
    for r in results:
        stops[r["stop_reason"]] = stops.get(r["stop_reason"], 0) + 1
    start = cfg.starting_balance
    total_played = sum(r["rounds_played"] for r in results)
    total_wins = sum(r["wins"] for r in results)
    return {
        "simulations": n,
        "mean_final_balance": statistics.fmean(finals),
        "median_final_balance": percentile(finals, 50),
        "p5_final_balance": percentile(finals, 5),
        "p25_final_balance": percentile(finals, 25),
        "p75_final_balance": percentile(finals, 75),
        "p95_final_balance": percentile(finals, 95),
        "min_final_balance": finals[0],
        "max_final_balance": finals[-1],
        "std_final_balance": statistics.stdev(finals) if n > 1 else 0.0,
        "mean_return_pct": (statistics.fmean(finals) - start) / start * 100.0,
        "prob_profit": sum(1 for f in finals if f > start + 1e-9) / n,
        "prob_loss": sum(1 for f in finals if f < start - 1e-9) / n,
        "prob_hit_max_loss": stops.get("max_loss", 0) / n,
        "prob_hit_max_profit": stops.get("max_profit", 0) / n,
        "prob_bankrupt": (stops.get("bankrupt", 0) + stops.get("insufficient_balance", 0)) / n,
        "mean_max_drawdown_pct": statistics.fmean(dds),
        "p95_max_drawdown_pct": percentile(sorted(dds), 95),
        "mean_rounds_played": total_played / n,
        "overall_win_rate": total_wins / total_played if total_played else 0.0,
        "mean_longest_loss_streak": statistics.fmean(r["longest_loss_streak"] for r in results),
        "max_longest_loss_streak": max(r["longest_loss_streak"] for r in results),
        "stop_reasons": stops,
    }


def _mc_assumptions(source: str, house_edge: float, history_len: int, cfg: StrategyConfig) -> list[str]:
    common = [
        "Each round is treated as independent of previous rounds.",
        "Virtual money only. No bets are placed anywhere; results are hypothetical.",
        "Monte Carlo results estimate the RANGE of outcomes under the stated assumptions; they are not forecasts "
        "and the real game may differ from the assumed distribution.",
    ]
    if source == "bootstrap":
        return [f"Rounds are drawn with replacement from your {history_len} stored historical multipliers "
                "(bootstrap). This assumes the future distribution equals the historical sample, which is "
                "uncertain, especially for rare high multipliers."] + common
    p = model_win_probability(cfg.target_multiplier, house_edge)
    return [f"Rounds are drawn from a theoretical crash model: P(multiplier >= x) = (1 - {house_edge:g}) / x, "
            f"truncated to 2 decimals. Under this model the win probability at {cfg.target_multiplier:g}x is "
            f"about {p:.2%} and the expected value of every bet is about {-house_edge:.2%} of the stake, "
            "whatever target is chosen.",
            "The house edge is YOUR assumption; the real game's edge is not verified by this tool."] + common


def monte_carlo(cfg: StrategyConfig, simulations: int, source: str, history: Sequence[float],
                house_edge: float = 0.03, seed: int | None = None, sample_paths: int = 20) -> dict[str, Any]:
    cfg.validate()
    if not (1 <= simulations <= 5000):
        raise ValueError("simulations must be between 1 and 5000")
    if simulations * cfg.rounds > MAX_TOTAL_STEPS:
        raise ValueError(f"simulations x rounds must be <= {MAX_TOTAL_STEPS:,} per request")
    draw = make_source(source, history, house_edge)
    base_seed = seed if seed is not None else random.SystemRandom().randrange(2**31)
    cps = _checkpoints(cfg.rounds, 101)
    results = []
    for i in range(simulations):
        rng = random.Random(base_seed + i)
        results.append(run_path(cfg, (draw(rng) for _ in range(cfg.rounds)), cps))

    bands = {"round": cps, "p5": [], "p25": [], "p50": [], "p75": [], "p95": [], "mean": []}
    for k in range(len(cps)):
        col = sorted(r["checkpoints"][k] for r in results)
        for q in (5, 25, 50, 75, 95):
            bands[f"p{q}"].append(percentile(col, q))
        bands["mean"].append(statistics.fmean(col))

    if source == "model":
        p = model_win_probability(cfg.target_multiplier, house_edge)
    else:
        p = sum(1 for v in history if v >= cfg.target_multiplier) / len(history)
    finals_hist = histogram_of_finals([r["final_balance"] for r in results])
    return {
        "kind": "monte_carlo",
        "config": asdict(cfg),
        "strategy": cfg.describe(),
        "source": source,
        "house_edge": house_edge if source == "model" else None,
        "seed": base_seed,
        "assumed_win_probability": p,
        "assumed_ev_per_unit": p * cfg.target_multiplier - 1.0,
        "kelly_fraction": kelly_fraction(p, cfg.target_multiplier),
        "summary": _aggregate(results, cfg),
        "bands": bands,
        "sample_paths": [r["checkpoints"] for r in results[:sample_paths]],
        "final_balance_histogram": finals_hist,
        "assumptions": _mc_assumptions(source, house_edge, len(history), cfg),
    }


def histogram_of_finals(finals: list[float], bins: int = 20) -> dict[str, list]:
    lo, hi = min(finals), max(finals)
    if hi - lo < 1e-9:
        return {"labels": [f"{lo:.2f}"], "counts": [len(finals)]}
    width = (hi - lo) / bins
    counts = [0] * bins
    for f in finals:
        counts[min(bins - 1, int((f - lo) / width))] += 1
    labels = [f"{lo + i * width:.0f}-{lo + (i + 1) * width:.0f}" for i in range(bins)]
    return {"labels": labels, "counts": counts}


def compare_strategies(configs: list[StrategyConfig], simulations: int, source: str, history: Sequence[float],
                       house_edge: float = 0.03, seed: int | None = None) -> dict[str, Any]:
    """Run each strategy over the SAME random round sequences (common random numbers)."""
    if not (2 <= len(configs) <= 6):
        raise ValueError("compare between 2 and 6 strategies")
    total = sum(c.rounds for c in configs) * simulations
    if total > MAX_TOTAL_STEPS:
        raise ValueError(f"total simulated rounds must be <= {MAX_TOTAL_STEPS:,} per request")
    base_seed = seed if seed is not None else random.SystemRandom().randrange(2**31)
    rows = []
    for c in configs:
        r = monte_carlo(c, simulations, source, history, house_edge, base_seed, sample_paths=0)
        rows.append({
            "strategy": r["strategy"],
            "config": r["config"],
            "assumed_win_probability": r["assumed_win_probability"],
            "assumed_ev_per_unit": r["assumed_ev_per_unit"],
            "kelly_fraction": r["kelly_fraction"],
            "summary": r["summary"],
            "median_band": r["bands"]["p50"],
            "band_rounds": r["bands"]["round"],
        })
    return {
        "kind": "compare",
        "source": source,
        "house_edge": house_edge if source == "model" else None,
        "seed": base_seed,
        "simulations": simulations,
        "strategies": rows,
        "assumptions": [
            "Every strategy is run over identical random round sequences (same seed), so differences come "
            "from the strategy rules, not from luck of the draw.",
        ] + _mc_assumptions(source, house_edge, len(history), configs[0])[:2] + [
            "Ranking strategies by simulated results does not make any of them profitable in reality; "
            "with a negative expected value per bet, no staking rule turns it positive.",
        ],
    }


def synthetic_rounds(count: int, house_edge: float, seed: int | None = None) -> list[float]:
    """Model-generated multipliers for demos. Callers must label them as synthetic."""
    if not (1 <= count <= 100_000):
        raise ValueError("count must be between 1 and 100000")
    if not (0 <= house_edge < 0.5):
        raise ValueError("house_edge must be in [0, 0.5)")
    rng = random.Random(seed)
    return [model_multiplier(rng, house_edge) for _ in range(count)]
