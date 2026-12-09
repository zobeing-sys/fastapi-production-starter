"""Readiness payload tests using synthetic, non-production evidence."""

import pytest

from app.api.routes.health import feed_status, trading_health_payload

ALL_VERIFIED = {
    "position_worker": "VERIFIED",
    "watchdog": "VERIFIED",
    "market_feed": "VERIFIED",
    "source_state": "VERIFIED",
    "reconciliation": "VERIFIED",
    "clock": "VERIFIED",
    "asset_risk": "VERIFIED",
}


def healthy_evidence():
    """Synthetic evidence where every critical item is VERIFIED."""
    return {
        "state": "HEALTHY",
        "database_status": "CONNECTED",
        "position_worker_state": "ACTIVE",
        "watchdog_status": "CONNECTED",
        "authoritative_lock_held": True,
        "unresolved_critical_incidents": 0,
        "critical_evidence": dict(ALL_VERIFIED),
    }


def connected_websocket():
    return {"connected": True, "feed_age_seconds": 2, "last_message_at": "now"}


def test_healthy_foundation_exposes_evidence_but_execution_disabled():
    payload = trading_health_payload(healthy_evidence(), connected_websocket())
    assert payload["status"] == "healthy"
    assert payload["trading"] == "disabled"
    assert payload["execution_readiness"] == "DISABLED"
    assert payload["watchdog_status"] == "CONNECTED"
    assert payload["feed_freshness"] == "FRESH (2s)"


def test_database_unavailable_is_never_healthy():
    evidence = healthy_evidence() | {"database_status": "UNAVAILABLE"}
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"
    assert payload["database_status"] == "UNAVAILABLE"


def test_worker_stale_is_never_healthy():
    evidence = healthy_evidence() | {"position_worker_state": "DEGRADED"}
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"


def test_watchdog_stale_is_never_healthy():
    evidence = healthy_evidence() | {"watchdog_status": "STALE"}
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"


def test_missing_lock_is_never_healthy():
    evidence = healthy_evidence() | {"authoritative_lock_held": False}
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"


def test_critical_incident_is_never_healthy():
    evidence = healthy_evidence() | {"unresolved_critical_incidents": 1}
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"


def test_unavailable_evidence_is_never_promoted_to_healthy():
    payload = trading_health_payload({}, {})
    assert payload["status"] == "degraded"
    assert payload["trading"] == "disabled"
    assert payload["source_state_status"] == "UNVERIFIED"
    assert payload["reconciliation_status"] == "UNVERIFIED"
    assert payload["asset_risk_service_status"] == "NOT_AVAILABLE"
    assert payload["clock_health"] == "UNVERIFIED"
    assert payload["last_good_sync_at"] == "NOT_AVAILABLE"


# --- False-green remediation -------------------------------------------------


@pytest.mark.parametrize(
    ("item", "value"),
    [
        ("reconciliation", "UNVERIFIED"),
        ("clock", "UNVERIFIED"),
        ("source_state", "UNVERIFIED"),
        ("asset_risk", "NOT_AVAILABLE"),
        ("market_feed", "STALE"),
    ],
)
def test_unverified_critical_evidence_is_never_healthy(item, value):
    evidence = healthy_evidence()
    evidence["critical_evidence"][item] = value
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"
    assert item in payload["unverified_critical_evidence"]


def test_legacy_healthy_state_without_critical_evidence_is_not_healthy():
    """A HEALTHY label alone (old foundation-only evidence) is not enough."""
    evidence = healthy_evidence()
    del evidence["critical_evidence"]
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"
    assert payload["unverified_critical_evidence"] == ["all"]


def test_unproduced_evidence_is_reported_not_fabricated():
    evidence = healthy_evidence() | {
        "state": "WATCH",
        "critical_evidence": ALL_VERIFIED
        | {
            "reconciliation": "UNVERIFIED",
            "clock": "UNVERIFIED",
            "source_state": "UNVERIFIED",
            "asset_risk": "NOT_AVAILABLE",
        },
    }
    payload = trading_health_payload(evidence, connected_websocket())
    assert payload["status"] == "degraded"
    assert payload["global_health_state"] == "WATCH"
    assert payload["reconciliation_status"] == "UNVERIFIED"
    assert payload["clock_health"] == "UNVERIFIED"
    assert payload["asset_risk_service_status"] == "NOT_AVAILABLE"


@pytest.mark.parametrize(
    "state", ["WATCH", "DEGRADED", "SAFE_MODE", "REQUIRES_REVIEW"]
)
def test_non_healthy_global_states_are_degraded(state):
    payload = trading_health_payload(
        healthy_evidence() | {"state": state}, connected_websocket()
    )
    assert payload["status"] == "degraded"
    assert payload["backend_status"] == state


def test_feed_status_is_verified_only_when_connected():
    assert feed_status({"connected": True}) == "VERIFIED"
    assert feed_status({"connected": False, "last_message_at": "x"}) == "STALE"
    assert feed_status({}) == "UNVERIFIED"
