import math

import pytest

from app import analysis
from app.csv_import import parse_multipliers


def test_percentile_interpolation():
    s = [1.0, 2.0, 3.0, 4.0]
    assert analysis.percentile(s, 0) == 1.0
    assert analysis.percentile(s, 100) == 4.0
    assert analysis.percentile(s, 50) == pytest.approx(2.5)
    with pytest.raises(ValueError):
        analysis.percentile([], 50)


def test_summary_stats_known_values():
    vals = [1.0, 2.0, 4.0]
    s = analysis.summary_stats(vals)
    assert s["count"] == 3
    assert s["mean"] == pytest.approx(7 / 3)
    assert s["median"] == 2.0
    assert s["geometric_mean"] == pytest.approx(2.0)
    assert s["min"] == 1.0 and s["max"] == 4.0
    assert s["std_dev"] == pytest.approx(math.sqrt(((1 - 7/3) ** 2 + (2 - 7/3) ** 2 + (4 - 7/3) ** 2) / 2))


def test_wilson_interval_contains_estimate():
    lo, hi = analysis.wilson_interval(50, 100)
    assert lo < 0.5 < hi
    assert lo == pytest.approx(0.4038, abs=1e-3)
    assert analysis.wilson_interval(0, 0) == (0.0, 1.0)


def test_target_hit_rates():
    vals = [1.0, 1.5, 2.0, 3.0]
    rows = {r["target"]: r for r in analysis.target_hit_rates(vals, [2.0, 10.0])}
    assert rows[2.0]["hits"] == 2
    assert rows[2.0]["historical_hit_rate"] == 0.5
    assert rows[2.0]["historical_ev_per_unit"] == pytest.approx(0.0)
    assert rows[10.0]["hits"] == 0
    assert rows[10.0]["historical_ev_per_unit"] == -1.0


def test_histogram_counts_sum():
    vals = [1.0, 1.1, 1.3, 2.5, 7.0, 150.0]
    h = analysis.histogram(vals)
    assert sum(b["count"] for b in h) == len(vals)
    assert h[-1]["count"] == 1 and h[-1]["high"] is None


def test_streaks_and_runs_test():
    vals = [3, 3, 1, 1, 1, 3, 1, 3, 3, 3]
    st = analysis.streak_analysis(vals, 2.0)
    assert st["winning_streaks"]["longest"] == 3
    assert st["losing_streaks"]["longest"] == 3
    assert st["winning_streaks"]["count"] == 3
    assert st["current_streak"] == {"above": True, "length": 3}
    assert st["runs_test"]["applicable"] is True
    assert st["runs_test"]["observed_runs"] == 5
    with pytest.raises(ValueError):
        analysis.streak_analysis(vals, 1.0)


def test_runs_test_detects_alternation():
    vals = [1.0, 3.0] * 100
    rt = analysis.streak_analysis(vals, 2.0)["runs_test"]
    assert rt["p_value"] < 0.001


def test_full_analysis_and_report():
    vals = [1.0 + (i % 7) * 0.5 for i in range(200)]
    a = analysis.full_analysis(vals, threshold=2.0, window=10)
    assert len(a["rolling"]["rolling_mean"]) == 200
    assert a["assumptions"]
    md = analysis.markdown_report(vals, 2.0, "test", synthetic_count=5)
    assert "SYNTHETIC" in md and "not a prediction" in md
    with pytest.raises(ValueError):
        analysis.full_analysis([])


@pytest.mark.parametrize("text,expected", [
    ("1.5\n2.0x\n10", [1.5, 2.0, 10.0]),
    ("multiplier\n1.5\n3", [1.5, 3.0]),
    ("id,crash,time\n1,2.5,2026-01-01T10:00:00\n2,1.01,2026-01-01T10:01:00", [2.5, 1.01]),
    ("id,crash,time\n2,1.01,2026-01-01T10:01:00\n1,2.5,2026-01-01T10:00:00", [2.5, 1.01]),  # sorted by time
    ("round;multiplier\n1;2,35\n2;1,10", [2.35, 1.10]),
])
def test_csv_parsing(text, expected):
    assert parse_multipliers(text) == expected


def test_csv_records_with_ids_and_timestamps():
    from app.csv_import import parse_records
    rows = parse_records("round_id;multiplier;timestamp\nA1;2,5;1767261600\nA2;1,00;2026-01-01T10:01:00Z")
    assert rows[0] == {"multiplier": 2.5, "round_id": "A1", "played_at": "2026-01-01T10:00:00+00:00"}
    assert rows[1]["played_at"] == "2026-01-01T10:01:00+00:00"


@pytest.mark.parametrize("text", ["", "abc\nfoo", "1.5\n0.5", "1.5\nnope", "id,multiplier,time\n1,2.0,yesterday",
                                  "id,multiplier\nbad id!,2.0"])
def test_csv_parsing_rejects_bad_input(text):
    with pytest.raises(ValueError):
        parse_multipliers(text)
