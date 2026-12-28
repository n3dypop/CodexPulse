from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from codex_pulse.config import AnalyticsConfig
from codex_pulse.session_collector import (
    SessionCollector,
    _int,
    _timestamp,
    _tokens,
)
from codex_pulse.storage import Storage

NOW = 1_700_000_000


@pytest.fixture
def env(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    storage = Storage(tmp_path / "db.sqlite")
    config = AnalyticsConfig(sessions_dir=sessions, backfill_days=14)
    return sessions, storage, SessionCollector(config, storage)


def line(type_, payload, ts=None):
    event = {"type": type_, "payload": payload}
    if ts is not None:
        event["timestamp"] = ts
    return json.dumps(event)


def write(path: Path, lines, mtime=NOW):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_helpers():
    assert _int(3.9) == 3
    assert _int("3") is None
    assert _timestamp(5.7, 1) == 5
    assert _timestamp("1970-01-01T00:01:00Z", 9) == 60
    assert _timestamp("garbage", 9) == 9
    assert _timestamp(None, 9) == 9
    assert _tokens({"input_tokens": -4, "output_tokens": 7.5, "total_tokens": "x"}) == {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 7,
        "reasoning_output_tokens": 0,
        "total_tokens": 0,
    }
    assert _tokens("nope")["input_tokens"] == 0


def test_disabled_or_missing_dir(tmp_path):
    storage = Storage(tmp_path / "db.sqlite")
    disabled = AnalyticsConfig(enabled=False, sessions_dir=tmp_path)
    assert SessionCollector(disabled, storage).collect(NOW) == 0
    missing = AnalyticsConfig(sessions_dir=tmp_path / "nope")
    assert SessionCollector(missing, storage).collect(NOW) == 0
    assert storage.get_state("last_session_import_at") is None


def test_empty_directory(env):
    _, storage, collector = env
    assert collector.collect(NOW) == 0
    assert storage.get_state("last_session_import_at") == NOW
    assert storage.get_state("last_session_import_count") == 0


def test_full_session_import(env):
    sessions, storage, collector = env
    path = sessions / "rollout-a-b-c-d-e-thread9.jsonl"
    write(
        path,
        [
            line("session_meta", {"session_id": "sess1", "cwd": "/w/proj"}),
            line("turn_context", {"turn_id": "t1", "model": "gpt-x", "effort": "high",
                                  "root_turn_id": "root"}, "2023-11-14T00:00:00Z"),
            line("event_msg", {"type": "task_started", "turn_id": "t1",
                               "started_at": 1000, "model_context_window": 200000}),
            line("token_usage_record", {
                "turn_id": "t1",
                "thread_id": "sess1",
                "turn_token_usage": {"input_tokens": 100, "cached_input_tokens": 40,
                                     "output_tokens": 20, "total_tokens": 120},
                "usage": {"input_tokens": 70},
            }),
            line("event_msg", {"type": "task_complete", "turn_id": "t1",
                               "completed_at": 1060, "duration_ms": 60000}),
            line("other", {"x": 1}),
            line("event_msg", {"type": "task_started", "turn_id": 5}),
            json.dumps([1, 2]),
            json.dumps({"type": "event_msg", "payload": "str"}),
            line("turn_context", {"turn_id": 3}),
            line("token_usage_record", {"turn_id": 3}),
        ],
    )
    assert collector.collect(NOW) == 1
    turn = storage.get_turn("t1")
    assert turn.thread_id == "sess1"
    assert turn.root_turn_id == "root"
    assert turn.model == "gpt-x"
    assert turn.effort == "high"
    assert turn.cwd == "/w/proj"
    assert turn.project_name == "proj"
    assert turn.started_at == 1000
    assert turn.completed_at == 1060
    assert turn.duration_ms == 60000
    assert turn.context_window == 200000
    assert turn.status == "completed"
    assert turn.input_tokens == 100
    assert turn.cached_input_tokens == 40
    assert turn.output_tokens == 20
    assert turn.total_tokens == 120
    assert turn.max_request_input_tokens == 70
    assert turn.is_subagent is False
    # Second pass reads nothing new.
    assert collector.collect(NOW) == 0


def test_truncated_line_ignored_and_incremental(env):
    sessions, storage, collector = env
    path = sessions / "a-b-c-d-e-thr.jsonl"
    write(
        path,
        [
            line("token_usage_record", {
                "turn_id": "t1",
                "turn_token_usage": {"input_tokens": 5, "total_tokens": 8},
            }),
            '{"type": "token_usage_record", "payload": {"turn_id": "t2", "turn_tok',
        ],
    )
    assert collector.collect(NOW) == 1
    assert storage.get_turn("t2") is None
    turn = storage.get_turn("t1")
    assert turn.total_tokens == 8
    assert turn.thread_id == "thr"
    assert turn.project_name == "Unknown"
    assert turn.status == "running"

    with path.open("a", encoding="utf-8") as handle:
        handle.write(line("event_msg", {"type": "task_complete", "turn_id": "t1"},
                          1500) + "\n")
    assert collector.collect(NOW) == 1
    done = storage.get_turn("t1")
    assert done.status == "completed"
    assert done.completed_at == 1500
    assert done.total_tokens == 8


def test_offset_reset_when_file_shrinks(env):
    sessions, storage, collector = env
    path = sessions / "x.jsonl"
    write(path, [line("token_usage_record", {"turn_id": "t1",
                 "turn_token_usage": {"total_tokens": 1}})] * 3)
    collector.collect(NOW)
    inode = path.stat().st_ino
    storage.set_session_offset(str(path), inode, 10**9)
    assert collector.collect(NOW) == 1


def test_subagent_metadata(env):
    sessions, storage, collector = env
    (sessions / "sub").mkdir()
    write(
        sessions / "sub" / "y.jsonl",
        [
            line("session_meta", {"id": "child", "parent_thread_id": "p"}),
            line("event_msg", {"type": "task_started", "turn_id": "s1"}),
        ],
    )
    assert collector.collect(NOW) == 1
    turn = storage.get_turn("s1")
    assert turn.is_subagent is True
    assert turn.thread_id == "child"
    assert turn.started_at is None


def test_old_files_skipped(env):
    sessions, storage, collector = env
    write(
        sessions / "old.jsonl",
        [line("event_msg", {"type": "task_started", "turn_id": "o"})],
        mtime=NOW - 15 * 86400,
    )
    assert collector.collect(NOW) == 0
    assert storage.get_turn("o") is None


def test_unreadable_file_is_logged_not_raised(env, caplog):
    sessions, storage, collector = env
    path = sessions / "bad.jsonl"
    path.write_bytes(b"\xff\xfe\x00bad\n")
    os.utime(path, (NOW, NOW))
    assert collector.collect(NOW) == 0
    assert "Could not import Codex session" in caplog.text
    assert storage.get_state("last_session_import_count") == 0


def test_collect_defaults_to_clock(env, monkeypatch):
    _, storage, collector = env
    monkeypatch.setattr("codex_pulse.session_collector.time.time", lambda: 4242.0)
    collector.collect()
    assert storage.get_state("last_session_import_at") == 4242
