"""Statistical analysis engine for historical rocket multipliers.

Everything here describes the PAST data the user supplied. Historical
frequencies are estimates with sampling error (reported as Wilson 95%
intervals); they are not guaranteed future probabilities. Streak statistics
are descriptive only and include an independence test so the user can see
whether past streaks carry any evidence of predictive structure (in a fair
random-number game they should not).
"""

from __future__ import annotations

import math
import statistics
from typing import Any, Sequence

DEFAULT_TARGETS = (1.2, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0, 50.0, 100.0)

HISTOGRAM_EDGES = (1.0, 1.2, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0, 50.0, 100.0)


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile of an already sorted sequence, q in [0, 100]."""
    if not sorted_values:
        raise ValueError("percentile of empty data")
    if not 0 <= q <= 100:
        raise ValueError("q must be within [0, 100]")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    pos = (len(sorted_values) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return float(sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac)


def wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score confidence interval for a binomial proportion."""
    if n <= 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def summary_stats(values: Sequence[float]) -> dict[str, Any]:
    n = len(values)
    if n == 0:
        raise ValueError("no data")
    s = sorted(values)
    mean = statistics.fmean(values)
    std = statistics.stdev(values) if n > 1 else 0.0
    geo = math.exp(statistics.fmean(math.log(v) for v in values))
    return {
        "count": n,
        "mean": mean,
        "median": percentile(s, 50),
        "std_dev": std,
        "coefficient_of_variation": std / mean if mean else 0.0,
        "geometric_mean": geo,
        "min": s[0],
        "max": s[-1],
        "percentiles": {f"p{q}": percentile(s, q) for q in (5, 10, 25, 50, 75, 90, 95, 99)},
        "log_volatility": statistics.stdev([math.log(v) for v in values]) if n > 1 else 0.0,
    }


def histogram(values: Sequence[float], edges: Sequence[float] = HISTOGRAM_EDGES) -> list[dict[str, Any]]:
    """Counts per bucket [edge_i, edge_i+1); last bucket is open-ended."""
    n = len(values)
    buckets = []
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else math.inf
        cnt = sum(1 for v in values if lo <= v < hi)
        label = f"{lo:g}x - {hi:g}x" if hi != math.inf else f"{lo:g}x +"
        buckets.append({"label": label, "low": lo, "high": None if hi == math.inf else hi,
                        "count": cnt, "share": cnt / n if n else 0.0})
    return buckets


def target_hit_rates(values: Sequence[float], targets: Sequence[float] = DEFAULT_TARGETS) -> list[dict[str, Any]]:
    """Historical share of rounds that reached each target (multiplier >= target).

    ``historical_ev_per_unit`` is the average result of a 1-unit stake cashed
    out at the target over THIS history: hit_rate * target - 1. It describes
    the past sample only.
    """
    n = len(values)
    out = []
    for t in targets:
        hits = sum(1 for v in values if v >= t)
        rate = hits / n if n else 0.0
        lo, hi = wilson_interval(hits, n)
        out.append({
            "target": t,
            "hits": hits,
            "rounds": n,
            "historical_hit_rate": rate,
            "ci95_low": lo,
            "ci95_high": hi,
            "break_even_rate": 1.0 / t,
            "historical_ev_per_unit": rate * t - 1.0,
        })
    return out


def streak_analysis(values: Sequence[float], threshold: float) -> dict[str, Any]:
    """Runs of rounds at/above vs. below ``threshold``, plus a Wald-Wolfowitz runs test."""
    if threshold <= 1.0:
        raise ValueError("threshold must be greater than 1.0")
    flags = [v >= threshold for v in values]
    runs: list[tuple[bool, int]] = []
    for f in flags:
        if runs and runs[-1][0] == f:
            runs[-1] = (f, runs[-1][1] + 1)
        else:
            runs.append((f, 1))

    def describe(kind: bool) -> dict[str, Any]:
        lengths = [length for k, length in runs if k == kind]
        dist: dict[int, int] = {}
        for length in lengths:
            dist[length] = dist.get(length, 0) + 1
        return {
            "count": len(lengths),
            "longest": max(lengths) if lengths else 0,
            "average": statistics.fmean(lengths) if lengths else 0.0,
            "distribution": {str(k): dist[k] for k in sorted(dist)},
        }

    current = {"above": runs[-1][0], "length": runs[-1][1]} if runs else None

    n1 = sum(flags)
    n2 = len(flags) - n1
    n = n1 + n2
    runs_test: dict[str, Any] = {"applicable": False}
    if n1 > 0 and n2 > 0 and n > 2:
        r = len(runs)
        expected = 2 * n1 * n2 / n + 1
        var = 2 * n1 * n2 * (2 * n1 * n2 - n) / (n * n * (n - 1))
        if var > 0:
            z = (r - expected) / math.sqrt(var)
            p = math.erfc(abs(z) / math.sqrt(2))
            runs_test = {
                "applicable": True,
                "observed_runs": r,
                "expected_runs": expected,
                "z_score": z,
                "p_value": p,
                "interpretation": (
                    "Run count differs from what independent rounds would produce (p < 0.05). "
                    "This can happen by chance; it is not a reliable prediction signal."
                    if p < 0.05 else
                    "No significant evidence that rounds depend on previous rounds; "
                    "past streaks are consistent with independent random outcomes."
                ),
            }
    return {
        "threshold": threshold,
        "rounds_at_or_above": n1,
        "rounds_below": n2,
        "winning_streaks": describe(True),
        "losing_streaks": describe(False),
        "current_streak": current,
        "runs_test": runs_test,
    }


def lag1_autocorrelation(values: Sequence[float]) -> float | None:
    """Lag-1 autocorrelation of log-multipliers (None if not computable)."""
    if len(values) < 3:
        return None
    logs = [math.log(v) for v in values]
    mean = statistics.fmean(logs)
    num = sum((logs[i] - mean) * (logs[i + 1] - mean) for i in range(len(logs) - 1))
    den = sum((x - mean) ** 2 for x in logs)
    return num / den if den else None


def rolling_series(values: Sequence[float], window: int, max_points: int = 500) -> dict[str, list]:
    """Rolling mean / median / std over the most recent ``max_points`` rounds."""
    if window < 2:
        raise ValueError("window must be at least 2")
    start = max(0, len(values) - max_points)
    idx, means, medians, stds = [], [], [], []
    for i in range(start, len(values)):
        lo = max(0, i - window + 1)
        w = values[lo:i + 1]
        idx.append(i + 1)
        means.append(statistics.fmean(w))
        medians.append(statistics.median(w))
        stds.append(statistics.stdev(w) if len(w) > 1 else 0.0)
    return {"index": idx, "values": list(values[start:]), "rolling_mean": means,
            "rolling_median": medians, "rolling_std": stds}


ASSUMPTIONS = [
    "All figures describe the historical rounds stored in this dashboard, which were entered or imported by you. "
    "EPIC ROCKET AI has no live connection to @epic_gift_bot and does not fetch its results.",
    "A round 'reaches' a target when its final multiplier is greater than or equal to the target.",
    "Hit rates are sample frequencies. The 95% intervals (Wilson score) show how far the true rate could plausibly "
    "be from the observed one given the sample size.",
    "Historical EV assumes a 1-unit stake cashed out exactly at the target. A positive historical EV in a small "
    "sample is usually sampling noise and does not imply future profit.",
    "Streak statistics describe the past. If rounds are independent (as provably-fair crash games are designed to be), "
    "a streak gives no information about the next round.",
]


def full_analysis(values: Sequence[float], threshold: float = 2.0, window: int = 50,
                  targets: Sequence[float] = DEFAULT_TARGETS) -> dict[str, Any]:
    if not values:
        raise ValueError("No historical rounds available. Add or import multipliers first.")
    return {
        "summary": summary_stats(values),
        "histogram": histogram(values),
        "targets": target_hit_rates(values, targets),
        "streaks": streak_analysis(values, threshold),
        "lag1_autocorrelation_log": lag1_autocorrelation(values),
        "rolling": rolling_series(values, window),
        "assumptions": ASSUMPTIONS,
    }


def markdown_report(values: Sequence[float], threshold: float = 2.0, source_label: str = "all sources",
                    synthetic_count: int = 0) -> str:
    a = full_analysis(values, threshold=threshold)
    s = a["summary"]
    lines = [
        "# EPIC ROCKET AI - Statistical Report",
        "",
        f"Data: {s['count']} historical rounds ({source_label}).",
    ]
    if synthetic_count:
        lines.append(f"**Warning:** {synthetic_count} of these rounds are SYNTHETIC (model-generated), not real game results.")
    lines += [
        "",
        "## Summary statistics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Mean | {s['mean']:.4f}x |",
        f"| Median | {s['median']:.4f}x |",
        f"| Geometric mean | {s['geometric_mean']:.4f}x |",
        f"| Std deviation | {s['std_dev']:.4f} |",
        f"| Log volatility | {s['log_volatility']:.4f} |",
        f"| Min / Max | {s['min']:.2f}x / {s['max']:.2f}x |",
    ]
    for k, v in s["percentiles"].items():
        lines.append(f"| {k.upper()} | {v:.4f}x |")
    lines += ["", "## Historical target hit rates", "",
              "| Target | Hits | Hit rate | 95% CI | Break-even | Historical EV / unit |",
              "|---|---|---|---|---|---|"]
    for t in a["targets"]:
        lines.append(
            f"| {t['target']:g}x | {t['hits']} | {t['historical_hit_rate']:.2%} | "
            f"{t['ci95_low']:.2%} - {t['ci95_high']:.2%} | {t['break_even_rate']:.2%} | "
            f"{t['historical_ev_per_unit']:+.4f} |"
        )
    st = a["streaks"]
    rt = st["runs_test"]
    lines += ["", f"## Streaks (threshold {threshold:g}x)", "",
              f"- Longest run at/above: {st['winning_streaks']['longest']} rounds",
              f"- Longest run below: {st['losing_streaks']['longest']} rounds",
              f"- Average run at/above: {st['winning_streaks']['average']:.2f}",
              f"- Average run below: {st['losing_streaks']['average']:.2f}"]
    if rt.get("applicable"):
        lines += [f"- Runs test: z = {rt['z_score']:.3f}, p = {rt['p_value']:.4f}. {rt['interpretation']}"]
    ac = a["lag1_autocorrelation_log"]
    if ac is not None:
        lines.append(f"- Lag-1 autocorrelation (log multipliers): {ac:+.4f}")
    lines += ["", "## Assumptions and limitations", ""] + [f"- {x}" for x in a["assumptions"]]
    lines += ["", "_This report is statistical analysis of past data. It is not a prediction and does not "
              "guarantee any future result or profit._", ""]
    return "\n".join(lines)
