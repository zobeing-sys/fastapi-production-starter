"""Readiness payload tests using synthetic, non-production evidence."""

from app.api.routes.health import trading_health_payload


def healthy_evidence():
    return {
        "state": "HEALTHY",
        "database_status": "CONNECTED",
        "position_worker_state": "ACTIVE",
        "watchdog_status": "CONNECTED",
        "authoritative_lock_held": True,
        "unresolved_critical_incidents": 0,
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
