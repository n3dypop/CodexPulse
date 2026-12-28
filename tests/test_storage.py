from __future__ import annotations

import sqlite3
import stat

import pytest

from codex_pulse.models import ResumeTarget, TurnUsage, UsageSample
from codex_pulse.storage import Storage


def make_sample(observed_at: int = 1000, **overrides) -> UsageSample:
    values = dict(
        observed_at=observed_at,
        primary_used_percent=12.5,
        primary_window_minutes=300,
        primary_resets_at=5000,
        secondary_used_percent=40.0,
        secondary_window_minutes=10080,
        secondary_resets_at=9000,
        credits_balance=3.5,
        credits_has_credits=True,
        credits_unlimited=False,
        ordinary_usage_allowed=True,
        plan_type="pro",
    )
    values.update(overrides)
    return UsageSample(**values)


def make_turn(turn_id: str = "t1", **overrides) -> TurnUsage:
    values = dict(
        turn_id=turn_id,
        thread_id="th1",
        root_turn_id=None,
        session_file="/x/s.jsonl",
        started_at=100,
        completed_at=200,
        duration_ms=100000,
        model="m",
        effort="high",
        cwd="/work/proj",
        project_name="proj",
        is_subagent=False,
        status="completed",
        input_tokens=10,
        total_tokens=15,
        updated_at=200,
    )
    values.update(overrides)
    return TurnUsage(**values)


@pytest.fixture
def storage(tmp_path):
    return Storage(tmp_path / "nested" / "db.sqlite")


def test_fresh_storage_is_empty_and_private(tmp_path):
    path = tmp_path / "a" / "b" / "db.sqlite"
    s = Storage(path)
    assert s.latest_sample() is None
    assert s.recent_samples(0) == []
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_sample_roundtrip_and_persistence(tmp_path):
    path = tmp_path / "db.sqlite"
    s = Storage(path)
    first = make_sample(1000)
    second = make_sample(
        2000,
        primary_used_percent=60.0,
        secondary_used_percent=None,
        secondary_window_minutes=None,
        secondary_resets_at=None,
        ordinary_usage_allowed=None,
        credits_has_credits=False,
        primary_limit_available=False,
    )
    s.add_sample(first)
    s.add_sample(second)
    reopened = Storage(path)
    assert reopened.recent_samples(0) == [first, second]
    assert reopened.latest_sample() == second
    assert reopened.recent_samples(1500) == [second]


def test_recent_samples_reset_filter(storage):
    a = make_sample(1000, primary_resets_at=1)
    b = make_sample(1100, primary_resets_at=2)
    storage.add_sample(a)
    storage.add_sample(b)
    assert storage.recent_samples(0, reset_at=2) == [b]
    assert storage.recent_samples(0, reset_at=3) == []


def test_prune_returns_deleted_count(storage):
    storage.add_sample(make_sample(100))
    storage.add_sample(make_sample(200))
    storage.add_sample(make_sample(300))
    assert storage.prune(250) == 2
    assert [x.observed_at for x in storage.recent_samples(0)] == [300]


def test_legacy_schema_gets_column_added(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE usage_samples (id INTEGER PRIMARY KEY, observed_at INTEGER NOT NULL,"
        " primary_used_percent REAL NOT NULL, primary_window_minutes INTEGER NOT NULL,"
        " primary_resets_at INTEGER NOT NULL, secondary_used_percent REAL,"
        " secondary_window_minutes INTEGER, secondary_resets_at INTEGER,"
        " credits_balance REAL, credits_has_credits INTEGER NOT NULL,"
        " credits_unlimited INTEGER NOT NULL, ordinary_usage_allowed INTEGER,"
        " plan_type TEXT, limit_id TEXT NOT NULL, limit_reached_type TEXT, model_slug TEXT)"
    )
    conn.commit()
    conn.close()
    s = Storage(path)
    sample = make_sample(10)
    s.add_sample(sample)
    assert s.latest_sample() == sample


def test_state_roundtrip_and_default(storage):
    assert storage.get_state("k") is None
    assert storage.get_state("k", "d") == "d"
    storage.set_state("k", {"a": [1, "é"]})
    assert storage.get_state("k") == {"a": [1, "é"]}
    storage.set_state("k", 7)
    assert storage.get_state("k") == 7


def test_events(storage):
    assert not storage.has_event("e")
    storage.mark_event("e", {"x": 1})
    storage.mark_event("e", {"x": 2})
    storage.mark_event("n")
    assert storage.has_event("e")
    assert storage.has_event("n")


def test_discord_cleanup_flow(storage):
    storage.schedule_discord_cleanup(1, 10, 500)
    storage.schedule_discord_cleanup(2, 20, 100)
    storage.schedule_discord_cleanup(3, 30, 900)
    storage.schedule_discord_cleanup(1, 11, 400)
    assert storage.due_discord_cleanups(500) == [
        {"message_id": 2, "channel_id": 20, "delete_at": 100},
        {"message_id": 1, "channel_id": 11, "delete_at": 400},
    ]
    assert len(storage.due_discord_cleanups(500, limit=1)) == 1
    storage.complete_discord_cleanup(2)
    assert [r["message_id"] for r in storage.due_discord_cleanups(500)] == [1]
    assert storage.due_discord_cleanups(50) == []


def test_due_cleanups_default_now_uses_clock(storage, monkeypatch):
    monkeypatch.setattr("codex_pulse.storage.time.time", lambda: 1000.0)
    storage.schedule_discord_cleanup(1, 1, 999)
    storage.schedule_discord_cleanup(2, 1, 1001)
    assert [r["message_id"] for r in storage.due_discord_cleanups()] == [1]


def test_turn_upsert_and_queries(storage):
    t = make_turn("t1")
    storage.upsert_turn(t)
    assert storage.get_turn("t1") == t
    assert storage.get_turn("missing") is None
    updated = make_turn("t1", status="running", completed_at=None, total_tokens=99)
    storage.upsert_turn(updated)
    assert storage.get_turn("t1") == updated
    storage.upsert_turn(make_turn("t2", completed_at=300, started_at=250))
    assert [x.turn_id for x in storage.recent_turns(0)] == ["t2", "t1"]
    assert [x.turn_id for x in storage.recent_turns(0, completed_only=True)] == ["t2"]
    assert [x.turn_id for x in storage.recent_turns(0, limit=1)] == ["t2"]
    assert storage.recent_turns(10_000) == []


def test_turns_overlapping(storage):
    storage.upsert_turn(make_turn("in", started_at=100, completed_at=200, total_tokens=5))
    storage.upsert_turn(make_turn("zero", started_at=100, completed_at=200, total_tokens=0))
    storage.upsert_turn(make_turn("nostart", started_at=None, completed_at=200, total_tokens=5))
    storage.upsert_turn(make_turn("late", started_at=500, completed_at=600, total_tokens=5))
    assert [t.turn_id for t in storage.turns_overlapping(150, 180)] == ["in"]


def test_session_offsets(storage):
    assert storage.get_session_offset("p", 1) == 0
    storage.set_session_offset("p", 1, 42)
    assert storage.get_session_offset("p", 1) == 42
    assert storage.get_session_offset("p", 2) == 0
    storage.set_session_offset("p", 2, 7)
    assert storage.get_session_offset("p", 2) == 7


def test_attributions_and_analytics_rows(storage):
    storage.upsert_turn(make_turn("a", completed_at=300))
    storage.upsert_turn(make_turn("b", completed_at=200))
    storage.upsert_turn(make_turn("c", completed_at=100))
    storage.upsert_turn(make_turn("d", completed_at=50))
    storage.replace_attributions(1, [("a", 1.5, "high"), ("b", 2.0, "medium")])
    storage.replace_attributions(2, [("b", 1.0, "high"), ("c", 0.5, "low")])
    storage.replace_attributions(2, [("b", 1.0, "high"), ("c", 0.5, "low")])
    rows = {r["turn_id"]: r for r in storage.analytics_rows(0)}
    assert rows["a"]["attributed_percent"] == 1.5
    assert rows["a"]["attribution_confidence"] == "high"
    assert rows["b"]["attributed_percent"] == 3.0
    assert rows["b"]["attribution_confidence"] == "medium"
    assert rows["c"]["attribution_confidence"] == "low"
    assert rows["d"]["attribution_confidence"] == "unavailable"
    assert [r["turn_id"] for r in storage.analytics_rows(100)] == ["a", "b", "c"]


def test_predictions(storage):
    storage.add_prediction(10, 100, 90, 5.0, "high")
    storage.add_prediction(10, 100, 95, 6.0, "low")  # ignored duplicate
    storage.add_prediction(20, 200, 190, 7.0, "medium")
    assert storage.prediction_rows(0) == []
    storage.resolve_predictions(100, actual_exhaustion_at=88, outcome="hit")
    rows = storage.prediction_rows(0)
    assert len(rows) == 1
    assert rows[0]["estimated_exhaustion_at"] == 90
    assert rows[0]["actual_exhaustion_at"] == 88
    assert rows[0]["outcome"] == "hit"
    storage.resolve_predictions(200, actual_exhaustion_at=None, outcome="reset")
    assert [r["predicted_at"] for r in storage.prediction_rows(0)] == [20, 10]
    assert storage.prediction_rows(15)[0]["outcome"] == "reset"


def test_resume_queue(storage, monkeypatch):
    monkeypatch.setattr("codex_pulse.storage.time.time", lambda: 1000.0)
    a = ResumeTarget("a", "A", "p1", "P1", 10)
    b = ResumeTarget("b", None, None, None, 20)
    storage.enqueue_resume_targets([a, b])
    assert storage.pending_resume_targets() == [b, a]
    assert storage.pending_resume_targets(limit=1) == [b]
    storage.mark_resume_target_resumed("a")
    assert storage.pending_resume_targets() == [b]
    # re-enqueueing a resumed target keeps it resumed but updates metadata
    storage.enqueue_resume_targets([ResumeTarget("a", "A2", "p1", "P1", 30)])
    assert storage.pending_resume_targets() == [b]


def test_maintain_prunes_old_rows(storage):
    storage.add_sample(make_sample(100))
    storage.add_sample(make_sample(900))
    storage.upsert_turn(make_turn("old", completed_at=100, started_at=90))
    storage.upsert_turn(make_turn("kept", completed_at=100, started_at=90))
    storage.upsert_turn(make_turn("new", completed_at=900, started_at=890))
    storage.replace_attributions(100, [("kept", 1.0, "high")])
    storage.mark_event("e")
    storage.add_prediction(100, 200, 150, 1.0, "high")
    storage.set_session_offset("p", 1, 5)
    storage.set_state("session_meta:p", {"a": 1})
    storage.enqueue_resume_targets(
        [ResumeTarget("r", None, None, None, 10)]
    )
    storage.mark_resume_target_resumed("r")

    # time.time is real here; set cutoffs far in the future so rows are old
    result = storage.maintain(history_before=500, resumed_before=2**40)
    deleted = result["deleted"]
    assert deleted["usage_samples"] == 1
    assert deleted["usage_attributions"] == 1
    # attributions are pruned first, so both old turns become unreferenced
    assert deleted["turn_usage"] == 2
    assert deleted["resume_queue"] == 1
    assert deleted["forecast_predictions"] == 1
    assert result["compacted"] is False
    assert result["database_bytes"] == storage.database_size_bytes() > 0
    assert [t.turn_id for t in storage.recent_turns(0)] == ["new"]


def test_maintain_keeps_attributed_turns(storage):
    storage.upsert_turn(make_turn("kept", completed_at=100, started_at=90))
    storage.replace_attributions(900, [("kept", 1.0, "high")])
    result = storage.maintain(history_before=500, resumed_before=0)
    assert result["deleted"]["turn_usage"] == 0
    assert storage.get_turn("kept") is not None


def test_compact_if_needed_thresholds(storage):
    assert storage.compact_if_needed() is False
    assert storage.compact_if_needed(minimum_free_pages=0, minimum_free_ratio=0.0) is True
    storage.checkpoint()


def test_database_size_ignores_missing_files(storage):
    assert storage.database_size_bytes() >= storage.path.stat().st_size
