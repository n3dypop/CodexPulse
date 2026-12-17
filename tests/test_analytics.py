from __future__ import annotations

from types import SimpleNamespace

import pytest

from codex_pulse import analytics


class FakeStorage:
    def __init__(self, rows=None, predictions=None, samples=None, turns=None, recent=None):
        self.rows = rows or []
        self.predictions = predictions or []
        self.samples = samples or []
        self.turns = turns or []
        self.recent = recent or []
        self.replaced = {}

    def analytics_rows(self, since):
        return list(self.rows)

    def prediction_rows(self, since):
        return list(self.predictions)

    def recent_samples(self, since):
        return self.samples

    def turns_overlapping(self, start, end):
        return self.turns

    def replace_attributions(self, observed_at, values):
        self.replaced[observed_at] = values

    def recent_turns(self, since, limit=1):
        return self.recent[:limit]


def row(**kw):
    base = {
        "model": "m",
        "effort": "high",
        "project_name": "p",
        "total_tokens": 100,
        "completed_at": 10,
        "duration_ms": 60000,
        "attributed_percent": 1.0,
        "input_tokens": 100,
        "cached_input_tokens": 50,
        "output_tokens": 10,
        "reasoning_output_tokens": 5,
        "status": "completed",
        "attribution_confidence": "high",
    }
    base.update(kw)
    return base


def sample(at, used, reset=1000):
    return SimpleNamespace(
        observed_at=at, primary_used_percent=used, primary_resets_at=reset
    )


def turn(turn_id, weight):
    return SimpleNamespace(turn_id=turn_id, attribution_weight=weight)


def test_confidence_takes_lowest_available():
    assert analytics._confidence(["high", "low", "medium"]) == "low"
    assert analytics._confidence(["unavailable", "bogus"]) == "unavailable"
    assert analytics._confidence([]) == "unavailable"


def test_percentile():
    assert analytics._percentile([], 0.9) == 0.0
    assert analytics._percentile([5, 1, 3, 2, 4], 0.9) == 5
    assert analytics._percentile([5, 1, 3, 2, 4], 0.5) == 3
    assert analytics._percentile([7], 0.0) == 7


def test_rebuild_attributions_single_turn_high_confidence():
    s = FakeStorage(samples=[sample(0, 10.0), sample(600, 14.0)], turns=[turn("t1", 3)])
    assert analytics.rebuild_attributions(s, 0) == 1
    assert s.replaced[600] == [("t1", 4.0, "high")]


def test_rebuild_attributions_weighted_split_medium_and_low():
    s = FakeStorage(
        samples=[sample(0, 10.0), sample(1000, 20.0)],
        turns=[turn("a", 1), turn("b", 3)],
    )
    assert analytics.rebuild_attributions(s, 0) == 2
    assert s.replaced[1000] == [("a", 2.5, "medium"), ("b", 7.5, "medium")]

    s = FakeStorage(samples=[sample(0, 10.0), sample(5000, 20.0)], turns=[turn("a", 1)])
    analytics.rebuild_attributions(s, 0)
    assert s.replaced[5000] == [("a", 10.0, "low")]


def test_rebuild_attributions_clears_on_reset_no_delta_no_turns():
    s = FakeStorage(samples=[sample(0, 10.0, 1), sample(10, 20.0, 2)], turns=[turn("a", 1)])
    assert analytics.rebuild_attributions(s, 0) == 0
    assert s.replaced == {10: []}

    s = FakeStorage(samples=[sample(0, 10.0), sample(10, 10.0)], turns=[turn("a", 1)])
    assert analytics.rebuild_attributions(s, 0) == 0
    assert s.replaced == {10: []}

    s = FakeStorage(samples=[sample(0, 10.0), sample(10, 20.0)], turns=[])
    assert analytics.rebuild_attributions(s, 0) == 0
    assert s.replaced == {10: []}


def test_model_profiles_empty():
    assert analytics.model_profiles(FakeStorage(), 0) == []


def test_profile_sums_additive_fields():
    rows = [
        row(input_tokens=2, cached_input_tokens=1, attributed_percent=2.0, output_tokens=2),
        row(input_tokens=5, cached_input_tokens=1, attributed_percent=5.0, output_tokens=6),
    ]
    (p,) = analytics.model_profiles(FakeStorage(rows), 0)
    assert p["model"] == "m" and p["effort"] == "high"
    assert p["sample_count"] == 2
    assert p["input_tokens"] == 7
    assert p["cached_input_tokens"] == 2
    assert p["attributed_percent"] == 7.0
    assert p["active_minutes"] == 2.0
    assert p["percent_per_active_min"] == 3.5
    assert p["percent_per_turn"] == 3.5
    assert p["output_per_turn"] == 4.0
    assert p["cache_percent"] == pytest.approx(2 / 7 * 100)
    assert p["success_percent"] == 100.0
    assert p["confidence"] == "high"


def test_profile_filters_and_edge_cases():
    rows = [
        row(total_tokens=0),
        row(model=None, effort=None, completed_at=None),  # no completed rows -> dropped
        row(model="x", status="failed", duration_ms=0, input_tokens=0,
            attribution_confidence="low"),
        row(model="x", status="completed", duration_ms=None, input_tokens=0),
    ]
    (p,) = analytics.model_profiles(FakeStorage(rows), 0)
    assert p["model"] == "x"
    assert p["success_percent"] == 50.0
    assert p["percent_per_active_min"] is None
    assert p["cache_percent"] is None
    assert p["confidence"] == "low"


def test_profile_sorted_by_attribution_and_project_profiles():
    rows = [
        row(project_name="a", attributed_percent=1.0),
        row(project_name=None, attributed_percent=9.0),
    ]
    result = analytics.project_profiles(FakeStorage(rows), 0)
    assert [r["project_name"] for r in result] == ["Unknown", "a"]


def test_recent_consumers_orders_and_limits():
    rows = [
        row(id=1, attributed_percent=1.0),
        row(id=2, attributed_percent=5.0),
        row(id=3, attributed_percent=5.0, total_tokens=500),
        row(id=4, completed_at=None, attributed_percent=99.0),
    ]
    result = analytics.recent_consumers(FakeStorage(rows), 0, limit=2)
    assert [r["id"] for r in result] == [3, 2]


def test_efficiency_findings_flags_outlier_and_needs_three_rows():
    base = dict(reasoning_output_tokens=10, max_request_input_tokens=100,
                input_tokens=1000, cached_input_tokens=1000)
    rows = [row(id=i, **base) for i in range(3)]
    rows.append(row(id=9, **{**base, "reasoning_output_tokens": 100,
                             "max_request_input_tokens": 1000}))
    rows.append(row(id=10, **{**base, "input_tokens": 60000, "cached_input_tokens": 0}))
    findings = analytics.efficiency_findings(FakeStorage(rows), 0)
    ids = [f["id"] for f in findings]
    assert 9 in ids and 10 in ids
    top = findings[0]
    assert top["id"] == 9
    assert top["score"] == pytest.approx(100 / 10 + 1000 / 100)
    assert any(r.startswith("reasoning") for r in top["reasons"])
    assert any(r.startswith("context") for r in top["reasons"])
    cache = next(f for f in findings if f["id"] == 10)
    assert cache["reasons"] == ["cache 0%"]
    assert analytics.efficiency_findings(FakeStorage(rows), 0, limit=1) == [top]

    assert analytics.efficiency_findings(FakeStorage(rows[:2]), 0) == []


def test_forecast_accuracy_empty():
    r = analytics.forecast_accuracy(FakeStorage(), 0)
    assert r["prediction_count"] == 0
    assert r["median_bias_minutes"] is None
    assert r["within_15_minutes_percent"] is None
    assert r["median_absolute_error_minutes"] is None


def test_forecast_accuracy_values():
    preds = [
        {"outcome": "exhausted", "estimated_exhaustion_at": 1600, "actual_exhaustion_at": 1000},
        {"outcome": "exhausted", "estimated_exhaustion_at": 1000, "actual_exhaustion_at": 1120},
        {"outcome": "exhausted", "estimated_exhaustion_at": 10, "actual_exhaustion_at": None},
        {"outcome": "reset_first"},
    ]
    r = analytics.forecast_accuracy(FakeStorage(predictions=preds), 0)
    assert r["prediction_count"] == 4
    assert r["exhaustion_count"] == 2
    assert r["reset_first_count"] == 1
    # errors: +10 min, -2 min
    assert r["median_bias_minutes"] == 4.0
    assert r["median_absolute_error_minutes"] == 6.0
    assert r["within_15_minutes_percent"] == 100.0


def _advisor_rows():
    fast = [row(model="fast", effort="low", attributed_percent=1.0) for _ in range(2)]
    slow = [row(model="slow", effort="high", attributed_percent=4.0) for _ in range(2)]
    review = [row(model="codex-auto-review", attributed_percent=9.0) for _ in range(2)]
    few = [row(model="few", attributed_percent=1.0)]
    return fast + slow + review + few


def test_advisor_alternatives_and_current():
    latest = SimpleNamespace(model="slow", effort="high")
    s = FakeStorage(_advisor_rows(), recent=[latest])
    r = analytics.advisor(s, 0, 60.0, 2)
    assert r["insufficient_data"] is False
    assert [a["model"] for a in r["alternatives"]] == ["fast", "slow"]
    assert r["alternatives"][0]["estimated_minutes"] == 60.0
    assert r["alternatives"][1]["estimated_minutes"] == 15.0
    assert r["current"]["model"] == "slow"


def test_advisor_insufficient_data():
    r = analytics.advisor(FakeStorage(_advisor_rows()), 0, 50.0, 99)
    assert r == {"current": None, "alternatives": [], "insufficient_data": True}


def test_simulate():
    s = FakeStorage(_advisor_rows())
    r = analytics.simulate(s, 0, "SLOW", "High", 40.0)
    assert r["estimated_minutes"] == 10.0
    assert analytics.simulate(s, 0, "nope", "high", 40.0) is None
    zero = FakeStorage([row(model="z", attributed_percent=0.0)])
    assert analytics.simulate(zero, 0, "z", "high", 40.0) is None
