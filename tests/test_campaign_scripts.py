"""Prompt 2 runtime-campaign helpers: signed calls and read-only evidence capture.

FOLLOW != MONITORING != TRADING. The helpers never write to the database,
never sign a transaction and never place an order.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from scripts.campaign import capture_evidence, signed_watchlist_call

from app.core.watchlist_signature import verify_watchlist_owner_signature

WALLET = "0x" + "ab" * 20
OWNER = "owner-campaign-1"
SECRET = "s" * 48
TOKEN = "t" * 48


class _FakeRequest:
    """Minimal stand-in for starlette.Request, as the verifier reads it."""

    def __init__(self, request, body: bytes) -> None:
        split = request.full_url.split("://", 1)[1]
        path_and_query = "/" + split.split("/", 1)[1]
        path, _, query = path_and_query.partition("?")
        self.method = request.get_method()
        self.headers = {k.lower(): v for k, v in request.header_items()}
        if body:
            self.headers["content-length"] = str(len(body))
        self.scope = {"raw_path": path.encode(), "query_string": query.encode()}
        self.url = type("U", (), {"path": path, "query": query})()


class _Headers(dict):
    def get(self, key, default=None):  # case-insensitive like starlette
        return super().get(key.lower(), default)


@pytest.mark.parametrize("action", ["request", "activate", "release"])
def test_signed_call_passes_the_backend_verifier(action):
    request = signed_watchlist_call.build_request(
        api_url="https://backend.example",
        action=action,
        wallet=WALLET,
        owner_id=OWNER,
        token=TOKEN,
        secret=SECRET,
    )
    body = request.data or b""
    fake = _FakeRequest(request, body)
    fake.headers = _Headers(fake.headers)

    # The backend passes body=None on the bodyless DELETE route.
    verify_watchlist_owner_signature(
        fake, OWNER, SECRET, body=None if action == "release" else body
    )

    assert request.headers["X-owner-signature-version"] == "v2"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    if action == "release":
        assert request.get_method() == "DELETE"
        assert "explicitly_authorized=true" in request.full_url
    else:
        assert json.loads(body) == {"owner_id": OWNER, "explicitly_authorized": True}


def test_signed_call_with_a_wrong_secret_is_rejected():
    request = signed_watchlist_call.build_request(
        api_url="https://backend.example",
        action="request",
        wallet=WALLET,
        owner_id=OWNER,
        token=TOKEN,
        secret="x" * 48,
    )
    fake = _FakeRequest(request, request.data)
    fake.headers = _Headers(fake.headers)
    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(fake, OWNER, SECRET, body=request.data)
    assert exc.value.status_code == 401


def test_signed_call_rejects_an_unknown_action():
    with pytest.raises(ValueError):
        signed_watchlist_call.build_request(
            api_url="https://b",
            action="trade",
            wallet=WALLET,
            owner_id=OWNER,
            token=TOKEN,
            secret=SECRET,
            now=int(time.time()),
        )


def _args(tmp_path, step="01-baseline"):
    since = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    return capture_evidence.parse_args(
        [
            "--api-url",
            "http://127.0.0.1:9",
            "--wallet",
            WALLET,
            "--campaign-id",
            "test-run",
            "--since",
            since,
            "--step",
            step,
            "--out-dir",
            str(tmp_path),
        ]
    )


def test_capture_reads_the_database_and_records_an_unreachable_api(tmp_path):
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        pytest.skip("DATABASE_URL not set")
    snapshot = capture_evidence.build_snapshot(
        _args(tmp_path),
        {"EVIDENCE_DATABASE_URL": database_url, "BACKEND_SERVICE_TOKEN": TOKEN},
    )

    assert snapshot["trading"] == "disabled"
    assert snapshot["health_trading"]["ok"] is False
    assert snapshot["database"]["ok"] is True
    assert set(snapshot["database"]["tables"]) == {
        "trader_watchlist",
        "trader_position_monitor_states",
        "wallet_source_evidence",
        "trader_position_backfills",
        "worker_registry",
        "service_incidents",
        "audit_events",
    }
    dumped = json.dumps(snapshot, default=capture_evidence.json_default)
    assert TOKEN not in dumped


def test_capture_records_an_unavailable_database_without_leaking_the_url(tmp_path):
    url = "postgresql+psycopg://campaign:hunter2-secret@127.0.0.1:1/none"
    snapshot = capture_evidence.build_snapshot(
        _args(tmp_path), {"EVIDENCE_DATABASE_URL": url}
    )

    assert snapshot["database"]["ok"] is False
    assert snapshot["health_trading"] == {
        "ok": False,
        "error": "BACKEND_SERVICE_TOKEN is not set",
    }
    assert "hunter2-secret" not in json.dumps(snapshot)


def test_capture_writes_one_file_and_never_overwrites(tmp_path, monkeypatch):
    monkeypatch.delenv("EVIDENCE_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("BACKEND_SERVICE_TOKEN", raising=False)
    argv = [
        "--api-url",
        "http://127.0.0.1:9",
        "--wallet",
        WALLET,
        "--campaign-id",
        "test-run",
        "--since",
        "2026-12-20T00:00:00Z",
        "--step",
        "02-worker-killed",
        "--out-dir",
        str(tmp_path),
    ]
    assert capture_evidence.main(argv) == 0
    target = tmp_path / "test-run" / "02-worker-killed.json"
    assert json.loads(target.read_text())["step"] == "02-worker-killed"
    assert capture_evidence.main(argv) == 2


@pytest.mark.parametrize(
    "bad",
    [
        ["--wallet", "0x123"],
        ["--step", "postgres down"],
        ["--campaign-id", "../escape"],
    ],
)
def test_capture_rejects_bad_arguments(bad):
    argv = {
        "--api-url": "http://x",
        "--wallet": WALLET,
        "--campaign-id": "run",
        "--since": "2026-12-20T00:00:00Z",
        "--step": "01-baseline",
    }
    argv[bad[0]] = bad[1]
    with pytest.raises(SystemExit):
        capture_evidence.parse_args([item for pair in argv.items() for item in pair])


# ---- collector (continuous evidence service) ----

from scripts.campaign import collector  # noqa: E402


def test_collector_digest_drops_audit_payloads_only():
    database = {
        "ok": True,
        "tables": {
            "audit_events": {
                "rows": [
                    {
                        "id": 1,
                        "action": "x",
                        "before_state": {"a": 1},
                        "after_state": {"b": 2},
                        "occurred_at": "t",
                    }
                ],
                "truncated": False,
            },
            "trader_watchlist": {
                "rows": [{"status": "ACTIVE", "id": 3}],
                "truncated": False,
            },
        },
    }
    digest = collector.digest_database(database)
    assert "before_state" not in digest["tables"]["audit_events"]["rows"][0]
    assert digest["tables"]["audit_events"]["rows"][0]["action"] == "x"
    assert (
        digest["tables"]["trader_watchlist"] == database["tables"]["trader_watchlist"]
    )


def test_collector_digest_passes_database_errors_through():
    assert collector.digest_database({"ok": False, "error": "OperationalError"}) == {
        "ok": False,
        "error": "OperationalError",
    }


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"CAMPAIGN_WALLET": "0x123"}, "CAMPAIGN_WALLET"),
        ({"CAMPAIGN_WALLET": "0x" + "a" * 40}, "CAMPAIGN_SINCE is required"),
        ({"CAMPAIGN_SINCE": "2026-12-20T09:00:00"}, "timezone"),
        ({"CAMPAIGN_SINCE": "yesterday"}, "ISO"),
    ],
)
def test_collector_rejects_bad_configuration(environ, message):
    assert message in collector.validate(environ)


def test_collector_accepts_health_only_and_wallet_modes():
    assert collector.validate({}) is None
    assert (
        collector.validate(
            {
                "CAMPAIGN_WALLET": "0x" + "a" * 40,
                "CAMPAIGN_SINCE": "2026-12-20T09:00:00Z",
            }
        )
        is None
    )


def test_collector_interval_has_a_floor():
    assert collector.interval({"CAMPAIGN_INTERVAL_SECONDS": "1"}) == 5
    assert collector.interval({"CAMPAIGN_INTERVAL_SECONDS": "abc"}) == 30
    assert collector.interval({}) == 30


def test_collector_snapshot_without_wallet_is_health_only_and_leaks_nothing(capsys):
    environ = {
        "CAMPAIGN_API_URL": "http://127.0.0.1:9",
        "BACKEND_SERVICE_TOKEN": "s3cret-token",
    }
    snapshot = collector.take_snapshot(1, environ)
    assert "database" not in snapshot
    assert snapshot["health_trading"]["ok"] is False
    collector.emit("CAMPAIGN_SNAPSHOT", snapshot)
    out = capsys.readouterr().out
    assert out.startswith("CAMPAIGN_SNAPSHOT {")
    assert "s3cret-token" not in out
