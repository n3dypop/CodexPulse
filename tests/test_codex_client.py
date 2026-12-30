from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from codex_pulse import codex_client
from codex_pulse.codex_client import (
    CodexClient,
    CodexError,
    _usage_limit_turn,
    parse_usage,
)
from codex_pulse.config import CodexConfig


def window(used, minutes, resets):
    return {"usedPercent": used, "windowDurationMins": minutes, "resetsAt": resets}


def test_parse_usage_known_values():
    result = {
        "rateLimits": {
            "limitId": "codex",
            "planType": "plus",
            "primary": window(25.5, 300, 5000),
            "secondary": window(60, 10080, 90000),
        },
        "ordinaryUsageAllowed": True,
        "credits": {"balance": "12.5", "unlimited": False},
        "modelSlug": "gpt-x",
    }
    sample = parse_usage(result, 1234)
    assert sample.observed_at == 1234
    assert sample.primary_used_percent == 25.5
    assert sample.primary_window_minutes == 300
    assert sample.primary_resets_at == 5000
    assert sample.secondary_used_percent == 60.0
    assert sample.secondary_window_minutes == 10080
    assert sample.secondary_resets_at == 90000
    assert sample.credits_balance == 12.5
    assert sample.credits_has_credits is True
    assert sample.credits_unlimited is False
    assert sample.ordinary_usage_allowed is True
    assert sample.plan_type == "plus"
    assert sample.limit_id == "codex"
    assert sample.model_slug == "gpt-x"
    assert sample.primary_limit_available is True


def test_parse_usage_preserves_zero_percent():
    sample = parse_usage({"rateLimits": {"primary": window(0, 300, 10)}}, 1)
    assert sample.primary_used_percent == 0.0
    assert sample.primary_limit_available is True
    assert sample.primary_resets_at == 10


def test_parse_usage_clamps_percent():
    sample = parse_usage(
        {
            "rateLimits": {
                "primary": window(150, 300, 10),
                "secondary": window(-5, 10080, 20),
            }
        },
        1,
    )
    assert sample.primary_used_percent == 100.0
    assert sample.secondary_used_percent == 0.0


def test_parse_usage_unrecognized_raises():
    with pytest.raises(CodexError):
        parse_usage({"garbage": 1}, 1)


def test_parse_usage_no_five_hour_window_marks_unavailable():
    sample = parse_usage({"rateLimits": {"primary": window(10, 10080, 20)}}, 1)
    assert sample.primary_limit_available is False
    assert sample.primary_window_minutes == 0
    assert sample.secondary_window_minutes == 10080
    assert sample.secondary_used_percent == 10.0


def test_parse_usage_by_limit_id_prefers_codex():
    result = {
        "rateLimitsByLimitId": {
            "other": {"primary": window(90, 300, 1)},
            "codex": {"primary": window(10, 300, 2)},
            "bad": "nope",
        }
    }
    sample = parse_usage(result, 1)
    assert sample.limit_id == "codex"
    assert sample.primary_used_percent == 10.0


def test_parse_usage_recognized_without_windows():
    sample = parse_usage({"planType": "pro", "credits": {"balance": 3}}, 7)
    assert sample.primary_limit_available is False
    assert sample.secondary_used_percent is None
    assert sample.plan_type == "pro"
    assert sample.credits_balance == 3.0
    assert sample.credits_has_credits is True
    assert sample.limit_id == "codex"


def test_parse_usage_bad_credit_balance_and_reached_type():
    sample = parse_usage(
        {
            "rateLimits": {
                "primary": window(1, 300, 2),
                "rateLimitReachedType": "primary",
                "credits": {"balance": "abc", "hasCredits": True, "unlimited": True},
            }
        },
        1,
    )
    assert sample.credits_balance is None
    assert sample.credits_has_credits is True
    assert sample.credits_unlimited is True
    assert sample.limit_reached_type == "primary"


def test_usage_limit_turn():
    assert not _usage_limit_turn({"status": "completed"})
    assert not _usage_limit_turn({"status": "failed", "error": "x"})
    assert _usage_limit_turn(
        {"status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"}}
    )
    assert _usage_limit_turn(
        {"status": "interrupted", "error": {"message": "You reached the usage limit"}}
    )
    assert not _usage_limit_turn(
        {"status": "failed", "error": {"message": "usage limit info"}}
    )


def test_init_missing_binary(tmp_path):
    with pytest.raises(CodexError):
        CodexClient(CodexConfig(binary=str(tmp_path / "missing")))


def make_client(tmp_path, **kw):
    binary = tmp_path / "codex"
    binary.write_text("")
    return CodexClient(CodexConfig(binary=str(binary), **kw))


def test_resume_thread_not_configured(tmp_path):
    client = make_client(tmp_path)
    assert client.resume_thread() == (False, "codex.thread is not configured")


def test_resume_thread_success_and_failure(tmp_path, monkeypatch):
    client = make_client(tmp_path, thread="t1", resume_message="go")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(codex_client.subprocess, "run", fake_run)
    assert client.resume_thread() == (True, "Resume message queued")
    assert calls[0][1:] == ["queue", "--thread", "t1", "--message", "go"]

    monkeypatch.setattr(
        codex_client.subprocess,
        "run",
        lambda c, **k: SimpleNamespace(returncode=3, stdout="", stderr=""),
    )
    assert client.resume_thread() == (False, "codex queue exited with 3")

    monkeypatch.setattr(
        codex_client.subprocess,
        "run",
        lambda c, **k: SimpleNamespace(returncode=1, stdout="o", stderr="e"),
    )
    assert client.resume_thread() == (False, "o\ne")


def test_resume_thread_timeout(tmp_path, monkeypatch):
    client = make_client(tmp_path, thread="t1")

    def boom(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 1)

    monkeypatch.setattr(codex_client.subprocess, "run", boom)
    ok, detail = client.resume_thread()
    assert ok is False and detail


def test_collect_uses_read_rate_limits(tmp_path, monkeypatch):
    client = make_client(tmp_path)
    monkeypatch.setattr(
        client,
        "read_rate_limits",
        lambda: {"rateLimits": {"primary": window(5, 300, 9)}},
    )
    sample = client.collect(observed_at=42)
    assert sample.observed_at == 42
    assert sample.primary_used_percent == 5.0


def test_app_server_popen_failure(tmp_path, monkeypatch):
    client = make_client(tmp_path)

    def boom(*a, **k):
        raise OSError("nope")

    monkeypatch.setattr(codex_client.subprocess, "Popen", boom)
    with pytest.raises(CodexError, match="nope"):
        client.read_rate_limits()
