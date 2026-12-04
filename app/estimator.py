"""Next-round estimation engine (research tool, not a prediction service).

What it produces
----------------
For the round after the latest stored one, a *probability distribution* over
multiplier ranges, its median and uncertainty intervals. It never outputs a
"next multiplier will be X" claim: in a fairly generated crash game every round
is independent, so the best possible estimate is the long-run distribution.

Models (all forecast a full distribution on the same grid)
----------------------------------------------------------
historical_all          baseline - frequencies over all past rounds
theoretical             baseline - assumed model P(M >= x) = (1 - edge) / x (uses no data)
recent_window           frequencies over the last N rounds
streak_conditional      rounds that followed the same streak state, shrunk to the baseline
volatility_conditional  rounds that followed the same recent-volatility regime, shrunk to the baseline

No leakage
----------
``walk_forward`` processes rounds strictly in order. The forecast for round t
is computed from the model state after rounds 0..t-1 only; round t is added to
the state *after* it has been scored. Conditional models record each round
under the state that existed *before* it. Volatility regime cut-offs are fixed
constants (not fitted), and uncertainty calibration at step t only uses PIT
values from steps < t.

Uncertainty calibration
-----------------------
Intervals are recalibrated with the model's out-of-sample PIT values (probability
integral transform): if past outcomes fell inside the nominal 80% interval only
70% of the time, the calibrated interval widens until it would have covered 80%.
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right, insort
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Sequence

from . import analysis

# Lower bin edges of the forecast grid. Bin 0 ([1.00, 1.01)) is treated as an atom at 1.00x
# (instant crash, since multipliers are truncated to 2 decimals). The last bin is open-ended
# with a Pareto (1/x) tail.
GRID: tuple[float, ...] = (1.0, 1.01, 1.05, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 2.0, 2.25, 2.5, 3.0, 3.5, 4.0,
                           5.0, 6.0, 8.0, 10.0, 12.5, 15.0, 20.0, 30.0, 50.0, 75.0, 100.0, 200.0, 500.0, 1000.0)
K = len(GRID)
DISPLAY_EDGES = analysis.HISTOGRAM_EDGES
assert all(e in GRID for e in DISPLAY_EDGES)

MODEL_INFO = {
    "historical_all": "Baseline. Share of all past rounds in each multiplier range (expanding window).",
    "theoretical": "Baseline. Assumed crash model P(multiplier >= x) = (1 - house edge) / x. Uses no data.",
    "recent_window": "Share of the most recent N rounds in each range.",
    "streak_conditional": "Rounds that historically followed the same streak state (last round above/below the "
                          "threshold and run length), shrunk toward the baseline.",
    "volatility_conditional": "Rounds that historically followed the same recent-volatility regime (std of "
                              "log multipliers over the last 20 rounds), shrunk toward the baseline.",
}
MODELS = tuple(MODEL_INFO)
BASELINE = "historical_all"
BASELINES = ("historical_all", "theoretical")
LEVELS = (0.5, 0.8, 0.9)
P_TARGETS = (1.2, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0, 100.0)
VOL_WINDOW = 20
VOL_CUTS = (0.8, 1.2)          # pre-registered constants: calm < 0.8 <= normal < 1.2 <= volatile
VOL_NAMES = ("calm", "normal", "volatile")
MAX_RUN_STATE = 5
SHRINK_K = 50.0                # pseudo-rounds pulling conditional models toward the baseline
PRIOR_K = {"historical_all": 1.0, "recent_window": 5.0}
MIN_CALIBRATION = 50           # PIT values needed before intervals are recalibrated
MIN_SELECTION = 200            # evaluated rounds needed before a non-baseline model can be primary
SELECTION_Z = -2.5             # paired z-score (log loss vs baseline) needed; strict for multiple comparisons
SERIES_POINTS = 200
MIN_ROUNDS = 10
EPS = 1e-12


@dataclass(frozen=True)
class EngineConfig:
    house_edge: float = 0.03
    recent_window: int = 100
    streak_threshold: float = 2.0
    max_eval_steps: int = 2000
    min_train: int = 50
    include_synthetic: bool = True

    def validate(self) -> None:
        if not (0 <= self.house_edge < 0.5):
            raise ValueError("house_edge must be in [0, 0.5)")
        if not (10 <= self.recent_window <= 10_000):
            raise ValueError("recent_window must be between 10 and 10000")
        if not (1.01 <= self.streak_threshold <= 1000):
            raise ValueError("streak_threshold must be between 1.01 and 1000")
        if not (100 <= self.max_eval_steps <= 20_000):
            raise ValueError("max_eval_steps must be between 100 and 20000")
        if not (10 <= self.min_train <= 10_000):
            raise ValueError("min_train must be between 10 and 10000")


# ---------------------------------------------------------- distributions
def bin_index(x: float) -> int:
    return max(0, bisect_right(GRID, x) - 1)


def theoretical_probs(house_edge: float) -> list[float]:
    def surv(x: float) -> float:
        return 1.0 if x <= 1.0 else min(1.0, (1.0 - house_edge) / x)
    p = [surv(GRID[i]) - surv(GRID[i + 1]) for i in range(K - 1)]
    p.append(surv(GRID[-1]))
    return p


def _interp_x(i: int, frac: float) -> float:
    if i == 0:
        return 1.0
    lo = GRID[i]
    if i == K - 1:
        return min(1e6, lo / max(1e-9, 1.0 - frac))
    hi = GRID[i + 1]
    return math.exp(math.log(lo) + frac * (math.log(hi) - math.log(lo)))


def _frac_in_bin(i: int, x: float) -> float:
    if i == 0:
        return 1.0
    lo = GRID[i]
    if i == K - 1:
        return max(0.0, 1.0 - lo / x)
    hi = GRID[i + 1]
    return min(1.0, max(0.0, (math.log(x) - math.log(lo)) / (math.log(hi) - math.log(lo))))


def cdf(p: Sequence[float], x: float) -> float:
    """P(M <= x) under the binned distribution (log-linear within bins, atom at 1.00x)."""
    if x < 1.0:
        return 0.0
    i = bin_index(x)
    return min(1.0, sum(p[:i]) + p[i] * _frac_in_bin(i, x))


def pit(p: Sequence[float], x: float) -> float:
    """Probability integral transform of an outcome; mid-point for the 1.00x atom."""
    if bin_index(x) == 0:
        return p[0] / 2.0
    return cdf(p, x)


def quantile(p: Sequence[float], q: float) -> float:
    q = min(max(q, 0.0), 1.0 - 1e-9)
    c = 0.0
    for i, pi in enumerate(p):
        if pi > 0 and c + pi >= q:
            return _interp_x(i, (q - c) / pi)
        c += pi
    return _interp_x(K - 1, 1.0 - 1e-9)


def p_at_least(p: Sequence[float], x: float) -> float:
    """P(M >= x). For a grid edge this is the mass of bins at or above it."""
    if x <= 1.0:
        return 1.0
    i = bin_index(x)
    if GRID[i] == x:
        return sum(p[i:])
    return max(0.0, 1.0 - cdf(p, x))


_BIN_TO_DISPLAY = [max(0, bisect_right(DISPLAY_EDGES, g) - 1) for g in GRID]


def display_probs(p: Sequence[float]) -> list[float]:
    out = [0.0] * len(DISPLAY_EDGES)
    for i, v in enumerate(p):
        out[_BIN_TO_DISPLAY[i]] += v
    return out


def display_buckets(p: Sequence[float]) -> list[dict[str, Any]]:
    out = []
    probs = display_probs(p)
    for j, lo in enumerate(DISPLAY_EDGES):
        hi = DISPLAY_EDGES[j + 1] if j + 1 < len(DISPLAY_EDGES) else math.inf
        prob = probs[j]
        label = f"{lo:g}x - {hi:g}x" if hi != math.inf else f"{lo:g}x +"
        out.append({"label": label, "low": lo, "high": None if hi == math.inf else hi, "prob": prob})
    return out


def display_index(x: float) -> int:
    return max(0, bisect_right(DISPLAY_EDGES, x) - 1)


def rps(p: Sequence[float], x: float) -> float:
    """Ranked probability score over the ordered grid (0 = perfect)."""
    b = bin_index(x)
    c = 0.0
    total = 0.0
    for k in range(K - 1):
        c += p[k]
        o = 1.0 if b <= k else 0.0
        total += (c - o) ** 2
    return total / (K - 1)


def _smoothed(counts: Sequence[float], n: float, prior: Sequence[float], k: float) -> list[float]:
    return [(c + k * pr) / (n + k) for c, pr in zip(counts, prior)]


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    return analysis.percentile(sorted_vals, q)


def calibration_levels(sorted_pits: Sequence[float], level: float) -> tuple[float, float]:
    """PIT-quantile levels giving `level` empirical coverage (raw levels if too few PITs)."""
    lo, hi = (1 - level) / 2, (1 + level) / 2
    if len(sorted_pits) < MIN_CALIBRATION:
        return lo, hi
    return _percentile(sorted_pits, lo * 100), _percentile(sorted_pits, hi * 100)


# ---------------------------------------------------------------- state
class _State:
    """Incremental model state. ``forecast`` only ever sees rounds already passed to ``update``."""

    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.theory = theoretical_probs(cfg.house_edge)
        self.n = 0
        self.counts = [0] * K
        self.recent: deque[int] = deque()
        self.recent_counts = [0] * K
        self.cond_counts: dict[tuple, list[int]] = {}
        self.cond_n: dict[tuple, int] = {}
        self.logs: deque[float] = deque(maxlen=VOL_WINDOW)
        self.last_above: bool | None = None
        self.run_len = 0

    def streak_state(self) -> tuple | None:
        if self.last_above is None:
            return None
        return ("streak", self.last_above, min(self.run_len, MAX_RUN_STATE))

    def recent_vol(self) -> float | None:
        if len(self.logs) < VOL_WINDOW:
            return None
        m = sum(self.logs) / VOL_WINDOW
        return math.sqrt(sum((v - m) ** 2 for v in self.logs) / (VOL_WINDOW - 1))

    def vol_state(self) -> tuple | None:
        v = self.recent_vol()
        if v is None:
            return None
        return ("vol", 0 if v < VOL_CUTS[0] else 1 if v < VOL_CUTS[1] else 2)

    def _conditional(self, key: tuple | None, base: list[float]) -> list[float]:
        if key is None or key not in self.cond_n:
            return base
        return _smoothed(self.cond_counts[key], self.cond_n[key], base, SHRINK_K)

    def forecast(self) -> dict[str, list[float]]:
        p_all = _smoothed(self.counts, self.n, self.theory, PRIOR_K["historical_all"])
        return {
            "historical_all": p_all,
            "theoretical": self.theory,
            "recent_window": _smoothed(self.recent_counts, len(self.recent), self.theory, PRIOR_K["recent_window"]),
            "streak_conditional": self._conditional(self.streak_state(), p_all),
            "volatility_conditional": self._conditional(self.vol_state(), p_all),
        }

    def update(self, x: float) -> None:
        b = bin_index(x)
        for key in (self.streak_state(), self.vol_state()):  # state BEFORE this round
            if key is not None:
                if key not in self.cond_n:
                    self.cond_counts[key] = [0] * K
                    self.cond_n[key] = 0
                self.cond_counts[key][b] += 1
                self.cond_n[key] += 1
        self.counts[b] += 1
        self.n += 1
        self.recent.append(b)
        self.recent_counts[b] += 1
        if len(self.recent) > self.cfg.recent_window:
            self.recent_counts[self.recent.popleft()] -= 1
        self.logs.append(math.log(x))
        above = x >= self.cfg.streak_threshold
        if above == self.last_above:
            self.run_len += 1
        else:
            self.last_above = above
            self.run_len = 1

    def describe(self) -> dict[str, Any]:
        s = self.streak_state()
        v = self.recent_vol()
        vs = self.vol_state()
        return {
            "rounds": self.n,
            "streak": None if s is None else {
                "side": "at/above" if s[1] else "below", "threshold": self.cfg.streak_threshold,
                "length": self.run_len, "state_rounds_seen": self.cond_n.get(s, 0)},
            "recent_volatility": v,
            "volatility_regime": None if vs is None else VOL_NAMES[vs[1]],
            "volatility_regime_rounds_seen": None if vs is None else self.cond_n.get(vs, 0),
        }


# ------------------------------------------------------------- scoring
def score(p: Sequence[float], x: float) -> dict[str, float]:
    u = pit(p, x)
    med = quantile(p, 0.5)
    bucket_probs = display_probs(p)
    top = max(range(len(bucket_probs)), key=bucket_probs.__getitem__)
    return {
        "log_loss": -math.log(max(p[bin_index(x)], EPS)),
        "rps": rps(p, x),
        "pit": u,
        "brier_2x": (p_at_least(p, 2.0) - (1.0 if x >= 2.0 else 0.0)) ** 2,
        "top_bucket_hit": 1.0 if top == display_index(x) else 0.0,
        "abs_log_error_median": abs(math.log(x) - math.log(med)),
        "median": med,
    }


def _mean(xs: Sequence[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def aggregate(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {"n": 0}
    out: dict[str, Any] = {"n": n}
    for k in ("log_loss", "rps", "brier_2x", "top_bucket_hit", "abs_log_error_median"):
        out[k] = _mean([r[k] for r in records])
    for lvl in LEVELS:
        lo, hi = (1 - lvl) / 2, (1 + lvl) / 2
        key = f"{int(lvl * 100)}"
        out[f"coverage_raw_{key}"] = _mean([1.0 if lo <= r["pit"] <= hi else 0.0 for r in records])
        cal = [r[f"covered_cal_{key}"] for r in records if f"covered_cal_{key}" in r]
        out[f"coverage_calibrated_{key}"] = _mean(cal)
    hist = [0] * 10
    for r in records:
        hist[min(9, int(r["pit"] * 10))] += 1
    out["pit_histogram"] = [h / n for h in hist]
    return out


def paired(records_a: Sequence[dict], records_b: Sequence[dict], key: str = "log_loss") -> dict[str, Any]:
    """Paired comparison of a model (a) against a baseline (b). Negative mean diff = a better."""
    d = [ra[key] - rb[key] for ra, rb in zip(records_a, records_b)]
    if len(d) < 2:
        return {"n": len(d), "mean_diff": _mean(d), "se": None, "z": None}
    sd = statistics.stdev(d)
    se = sd / math.sqrt(len(d))
    return {"n": len(d), "mean_diff": statistics.fmean(d), "se": se, "z": statistics.fmean(d) / se if se > 0 else 0.0}


# --------------------------------------------------------- walk-forward
def walk_forward(values: Sequence[float], cfg: EngineConfig) -> dict[str, Any]:
    """Expanding-window, one-step-ahead evaluation over the last ``max_eval_steps`` rounds."""
    cfg.validate()
    n = len(values)
    state = _State(cfg)
    eval_start = max(cfg.min_train, n - cfg.max_eval_steps)
    records: dict[str, list[dict[str, Any]]] = {m: [] for m in MODELS}
    pits: dict[str, list[float]] = {m: [] for m in MODELS}
    series: list[dict[str, Any]] = []
    series_start = max(eval_start, n - SERIES_POINTS)
    for t, x in enumerate(values):
        if t >= eval_start:
            fc = state.forecast()                       # built from values[:t] only
            for m in MODELS:
                r = score(fc[m], x)
                for lvl in LEVELS:                      # calibration from PITs of steps < t
                    a, b = calibration_levels(pits[m], lvl)
                    r[f"covered_cal_{int(lvl * 100)}"] = 1.0 if a <= r["pit"] <= b else 0.0
                    if lvl == 0.8:
                        r["cal80"] = (a, b)
                records[m].append(r)
            if t >= series_start:
                series.append({"index": t, "actual": x, "forecasts": fc,
                               "cal80": {m: records[m][-1]["cal80"] for m in MODELS}})
            for m in MODELS:
                insort(pits[m], records[m][-1]["pit"])
        state.update(x)                                 # round t joins the state only after scoring
    return {"state": state, "records": records, "pits": pits, "series": series,
            "eval_start": eval_start, "n": n}


def select_primary(records: dict[str, list[dict]]) -> tuple[str, str, dict[str, dict]]:
    comps = {m: paired(records[m], records[BASELINE]) for m in MODELS if m != BASELINE}
    n_eval = len(records[BASELINE])
    if n_eval < MIN_SELECTION:
        return BASELINE, (f"Only {n_eval} out-of-sample rounds evaluated (need {MIN_SELECTION}) - using the "
                          "historical-frequency baseline."), comps
    best = min(comps, key=lambda m: comps[m]["mean_diff"])
    z = comps[best]["z"]
    if z is not None and z <= SELECTION_Z:
        note = (" It uses no previous rounds, so this only means the assumed distribution fits better than raw "
                "frequencies; it is not evidence that past rounds predict the next one." if best == "theoretical" else
                " Several models were compared, so this may still be chance.")
        return best, (f"'{best}' had lower out-of-sample log loss than the baseline over {n_eval} rounds "
                      f"(z = {z:.2f}).{note}"), comps
    return BASELINE, ("No model beat the historical-frequency baseline by a statistically reliable margin "
                      f"(best: '{best}', z = {z:.2f}; required z <= {SELECTION_Z}). Using the baseline."), comps


def independence_verdict(values: Sequence[float], cfg: EngineConfig, primary: str,
                         comps: dict[str, dict], n_eval: int) -> dict[str, Any]:
    rt = analysis.streak_analysis(values, cfg.streak_threshold)["runs_test"] if len(values) > 2 else {"applicable": False}
    ac = analysis.lag1_autocorrelation(values)
    history_models = ("recent_window", "streak_conditional", "volatility_conditional")
    any_better = any((comps.get(m, {}).get("z") or 0) <= SELECTION_Z for m in history_models)
    runs_ok = (not rt.get("applicable")) or rt["p_value"] >= 0.05
    if n_eval < MIN_SELECTION:
        status = "insufficient_data"
        text = (f"Only {n_eval} rounds could be evaluated out-of-sample. That is too few to judge whether previous "
                "rounds carry any information. Treat the estimate as the historical distribution.")
    elif not any_better and runs_ok:
        status = "consistent_with_independence"
        text = ("The data is consistent with independent random rounds. Models that use previous rounds (streaks, "
                "volatility, recent window) did not forecast better than the plain historical distribution in "
                "walk-forward testing, and the runs test finds no dependence. Previous rounds cannot reliably "
                "predict the next result: the estimate below is effectively the long-run distribution.")
    else:
        status = "possible_structure"
        text = ("Some evidence of structure was found "
                + ("(a history-based model scored better out-of-sample) " if any_better else "")
                + ("(runs test p < 0.05) " if not runs_ok else "")
                + ". With several tests this can easily be chance; confirm it on new live rounds before relying on "
                  "it. A fair crash game is designed so that previous rounds carry no information.")
    return {"status": status, "text": text, "runs_test": rt, "lag1_autocorrelation_log": ac, "primary": primary}


# ------------------------------------------------------------- estimate
def _round(x: float | None, d: int = 6) -> float | None:
    return None if x is None else round(x, d)


def build(values: Sequence[float], cfg: EngineConfig) -> dict[str, Any]:
    """Run the walk-forward backtest and build the estimate for the round after ``values[-1]``."""
    if len(values) < MIN_ROUNDS:
        raise ValueError(f"At least {MIN_ROUNDS} historical rounds are needed for an estimate "
                         f"({len(values)} available).")
    wf = walk_forward(values, cfg)
    records, pits, state = wf["records"], wf["pits"], wf["state"]
    primary, reason, comps = select_primary(records)
    final = state.forecast()                            # uses ALL stored rounds, nothing after them
    models = {}
    for m in MODELS:
        p = final[m]
        cal = {str(int(lvl * 100)): calibration_levels(pits[m], lvl) for lvl in LEVELS}
        models[m] = {
            "description": MODEL_INFO[m],
            "probs": [_round(v, 8) for v in p],
            "median": quantile(p, 0.5),
            "quantiles": {f"q{int(q * 100):02d}": quantile(p, q) for q in (0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95)},
            "p_at_least": {f"{t:g}": p_at_least(p, t) for t in P_TARGETS},
            "buckets": display_buckets(p),
            "calibration_levels": {k: [_round(a), _round(b)] for k, (a, b) in cal.items()},
            "intervals": {k: [quantile(p, a), quantile(p, b)] for k, (a, b) in cal.items()},
            "intervals_raw": {str(int(lvl * 100)): [quantile(p, (1 - lvl) / 2), quantile(p, (1 + lvl) / 2)]
                              for lvl in LEVELS},
        }
    prim = models[primary]
    n_eval = len(records[BASELINE])
    verdict = independence_verdict(values, cfg, primary, comps, n_eval)
    entropy = -sum(v * math.log(v) for v in final[primary] if v > 0)
    return {
        "label": "Statistical estimate - not a prediction. Not financial or betting advice.",
        "n_history": len(values),
        "config": asdict(cfg),
        "primary_model": primary,
        "primary_reason": reason,
        "median": prim["median"],
        "intervals": prim["intervals"],
        "intervals_raw": prim["intervals_raw"],
        "calibrated": len(pits[primary]) >= MIN_CALIBRATION,
        "calibration_rounds": len(pits[primary]),
        "p_at_least": prim["p_at_least"],
        "buckets": prim["buckets"],
        "uncertainty": {
            "entropy_nats": entropy,
            "max_entropy_nats": math.log(K),
            "interval_90_ratio": prim["intervals"]["90"][1] / prim["intervals"]["90"][0],
            "out_of_sample_log_loss": aggregate(records[primary]).get("log_loss"),
        },
        "state": state.describe(),
        "models": models,
        "verdict": verdict,
        "backtest_summary": {m: {k: v for k, v in aggregate(records[m]).items() if k != "pit_histogram"}
                             for m in MODELS},
        "explanation": [
            "The estimate is a probability distribution for the next round, built only from rounds already "
            "stored. Nothing about the next round is known in advance.",
            f"Primary model: {primary}. {reason}",
            "Uncertainty intervals are calibrated on the model's own out-of-sample (walk-forward) errors"
            + ("." if len(pits[primary]) >= MIN_CALIBRATION else
               f"; fewer than {MIN_CALIBRATION} evaluated rounds exist, so nominal (uncalibrated) intervals are shown."),
            "If rounds are generated independently (as provably-fair crash games are designed to be), previous "
            "rounds cannot reliably predict the next result, and no model can beat the long-run distribution.",
        ],
    }


def backtest_report(values: Sequence[float], cfg: EngineConfig) -> dict[str, Any]:
    """Full walk-forward report for the dashboard."""
    if len(values) < MIN_ROUNDS:
        raise ValueError(f"At least {MIN_ROUNDS} historical rounds are needed ({len(values)} available).")
    wf = walk_forward(values, cfg)
    records = wf["records"]
    primary, reason, comps = select_primary(records)
    n_eval = len(records[BASELINE])
    metrics = {m: aggregate(records[m]) for m in MODELS}
    rps_comps = {m: paired(records[m], records[BASELINE], "rps") for m in MODELS if m != BASELINE}
    series = []
    for s in wf["series"]:
        p = s["forecasts"][primary]
        a, b = s["cal80"][primary]
        series.append({"index": s["index"] + 1, "actual": s["actual"], "median": quantile(p, 0.5),
                       "lo80": quantile(p, a), "hi80": quantile(p, b)})
    return {
        "n_history": len(values),
        "n_evaluated": n_eval,
        "eval_start_round": wf["eval_start"] + 1,
        "min_train": cfg.min_train,
        "config": asdict(cfg),
        "primary_model": primary,
        "primary_reason": reason,
        "models": {m: {"description": MODEL_INFO[m], "baseline": m in BASELINES, **metrics[m],
                       "vs_baseline_log_loss": comps.get(m), "vs_baseline_rps": rps_comps.get(m)} for m in MODELS},
        "series": series,
        "verdict": independence_verdict(values, cfg, primary, comps, n_eval),
        "method": [
            "Walk-forward (expanding window): the forecast for each evaluated round uses only the rounds before it; "
            "the round is added to the model after it has been scored.",
            f"The first {cfg.min_train} rounds are used only for training; at most the last {cfg.max_eval_steps} "
            "rounds are evaluated.",
            "Log loss (lower is better) scores the probability given to the range the round landed in. RPS scores "
            "the whole distribution. Brier (2x) scores the probability of reaching 2x.",
            "Calibrated coverage: the interval at each step is recalibrated from PIT values of earlier steps only.",
            f"A non-baseline model becomes primary only if its paired log-loss z-score vs the baseline is <= "
            f"{SELECTION_Z} over at least {MIN_SELECTION} rounds. Choosing among models on the same data adds "
            "optimism; the live record (estimates made before each result was known) is the clean test.",
        ],
    }


# --------------------------------------------------------- live scoring
def evaluate_estimate(payload: dict[str, Any], actual: float) -> dict[str, Any]:
    """Score a stored estimate against the round that followed it."""
    out: dict[str, Any] = {"actual": actual, "models": {}}
    for m, info in payload["models"].items():
        p = info["probs"]
        r = score(p, actual)
        for key, (a, b) in info["calibration_levels"].items():
            r[f"covered_cal_{key}"] = 1.0 if a <= r["pit"] <= b else 0.0
        out["models"][m] = {k: v for k, v in r.items()}
    prim = payload["primary_model"]
    pr = out["models"][prim]
    out["primary_model"] = prim
    out["primary"] = {**pr, "inside_80": bool(pr["covered_cal_80"]), "inside_50": bool(pr["covered_cal_50"]),
                      "inside_90": bool(pr["covered_cal_90"]),
                      "log_loss_vs_baseline": pr["log_loss"] - out["models"][BASELINE]["log_loss"]}
    return out


def live_summary(evaluations: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate the real-time (estimate made before the result) record."""
    n = len(evaluations)
    if n == 0:
        return {"n": 0}
    per_model = {m: [e["models"][m] for e in evaluations if m in e["models"]] for m in MODELS}
    prim = [e["primary"] for e in evaluations]
    out = {
        "n": n,
        "primary": aggregate(prim),
        "models": {m: aggregate(rs) for m, rs in per_model.items()},
        "primary_vs_baseline_log_loss": paired(prim, per_model[BASELINE]),
        "models_vs_baseline_log_loss": {m: paired(per_model[m], per_model[BASELINE])
                                        for m in MODELS if m != BASELINE},
    }
    return out
