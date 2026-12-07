"""Tests for the passive position worker watchdog classification."""

from datetime import datetime, timedelta, timezone

from app.workers.position_worker_watchdog import classify_worker


def test_missing_worker_is_failed_not_trader_inactive():
    state, reason = classify_worker(None, False)
    assert state == "FAILED"
    assert "heartbeat" in reason
    assert "trader" not in reason.lower()


def test_stopped_worker_is_failed():
    now = datetime.now(timezone.utc)
    row = {"state": "STOPPED", "heartbeat_at": now}
    assert classify_worker(row, False, now)[0] == "FAILED"


def test_fresh_heartbeat_without_lock_is_degraded():
    now = datetime.now(timezone.utc)
    row = {"state": "ACTIVE", "heartbeat_at": now}
    state, reason = classify_worker(row, False, now)
    assert state == "DEGRADED"
    assert "lock" in reason


def test_fresh_heartbeat_and_lock_is_connected():
    now = datetime.now(timezone.utc)
    row = {"state": "ACTIVE", "heartbeat_at": now}
    assert classify_worker(row, True, now)[0] == "CONNECTED"


def test_old_heartbeat_is_stale():
    now = datetime.now(timezone.utc)
    row = {"state": "ACTIVE", "heartbeat_at": now - timedelta(seconds=30)}
    state, reason = classify_worker(row, True, now)
    assert state == "DEGRADED"
    assert "stale" in reason
