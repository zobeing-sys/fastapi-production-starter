"""Mainnet gates (Prompt 5 Sections 0, 17, 21, 24). Read-only, except for
``request_transition``, which records every request and applies one only
when every gate passes and the database accepts the target state.

A check is PASS only with evidence read here. A Mainnet component that is
not built yet (adapter, nonce manager, watchdog, reconciliation, emergency
controls) is NOT_BUILT, never PASS: funding readiness and live
authorization stay blocked until it exists and is proven.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import text

from app.execution.clock_gate import current_clock_status
from app.mainnet import states as S
from app.mainnet.authorization import live_authorized_count
from app.services.audit_journal import record_audit

PASS, FAIL, NOT_BUILT = "PASS", "FAIL", "NOT_BUILT"
JURISDICTION_GATE_UNRESOLVED = "JURISDICTION_GATE_UNRESOLVED"

# Mainnet components Prompt 5 needs and this foundation does not contain.
NOT_BUILT_COMPONENTS = (
    "hyperliquid_mainnet_adapter",
    "mainnet_agent_wallet",
    "mainnet_nonce_manager",
    "mainnet_watchdog",
    "mainnet_asset_risk_wiring",
    "mainnet_reconciliation",
    "mainnet_emergency_controls",
)


def _check(name: str, status: str, detail: str | None = None) -> dict:
    return {"check": name, "status": status, "detail": detail}


def current_state(connection, owner_id: str) -> str:
    state = connection.execute(text(
        "SELECT state FROM mainnet_activation WHERE owner_id = :o"),
        {"o": owner_id}).scalar_one_or_none()
    return state or S.DISABLED


def prompt4_verdict(connection) -> str:
    return connection.execute(text(
        "SELECT prompt4_verdict FROM mainnet_prerequisites WHERE id = 1"
    )).scalar_one_or_none() or "NO_GO"


def jurisdiction(connection, owner_id: str) -> dict:
    """Section 17: the latest recorded assessment; none means UNRESOLVED.

    Eligibility is never inferred from the backend's location, a VPN or a
    proxy: only an assessment recorded for the owner counts.
    """
    row = connection.execute(text("""
        SELECT status, basis, assessed_at FROM jurisdiction_assessments
        WHERE owner_id = :o ORDER BY assessed_at DESC, assessment_id DESC
        LIMIT 1
    """), {"o": owner_id}).mappings().first()
    if row is None:
        return {"status": "UNRESOLVED", "gate": JURISDICTION_GATE_UNRESOLVED,
                "basis": None, "assessed_at": None}
    return {"status": row["status"],
            "gate": None if row["status"] == "ELIGIBLE"
            else JURISDICTION_GATE_UNRESOLVED,
            "basis": row["basis"], "assessed_at": row["assessed_at"]}


def _mainnet_execution_enabled(connection) -> bool:
    return bool(connection.execute(text(
        "SELECT execution_enabled FROM execution_environments "
        "WHERE environment = 'MAINNET'")).scalar_one_or_none())


def _critical_incidents(connection) -> int:
    return connection.execute(text("""
        SELECT count(*) FROM service_incidents WHERE severity = 'CRITICAL'
          AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
    """)).scalar_one()


def funding_checks(connection, owner_id: str, now: datetime, *,
                   health: dict) -> list[dict]:
    """Section 21: what must pass before the owner moves any money."""
    verdict = prompt4_verdict(connection)
    juris = jurisdiction(connection, owner_id)
    clock = current_clock_status(connection, now)
    incidents = _critical_incidents(connection)
    mainnet_on = _mainnet_execution_enabled(connection)
    checks = [
        _check("prompt4_audit", PASS if verdict == "GO" else FAIL,
               f"verdict {verdict}"),
        _check("mainnet_environment", PASS if mainnet_on else FAIL,
               None if mainnet_on else "mainnet_execution_locked"),
        _check("jurisdiction_gate",
               PASS if juris["status"] == "ELIGIBLE" else FAIL,
               juris["gate"] or "eligible"),
        _check("backend", PASS),
        _check("database", PASS),
        _check("global_health",
               PASS if health.get("state") == "HEALTHY" else FAIL,
               health.get("state") or "unknown"),
        _check("clock_health", PASS if clock == "VERIFIED" else FAIL, clock),
        _check("critical_incidents", PASS if incidents == 0 else FAIL,
               f"{incidents} open"),
    ]
    checks += [_check(name, NOT_BUILT) for name in NOT_BUILT_COMPONENTS]
    return checks


def live_blockers(connection, owner_id: str, now: datetime, *,
                  health: dict) -> list[str]:
    """Section 24: why Live Auto cannot be authorized now. Empty = may."""
    blockers = [c["check"] if c["status"] == FAIL else f"{c['check']}_not_built"
                for c in funding_checks(connection, owner_id, now,
                                        health=health)
                if c["status"] != PASS]
    if health.get("state") in ("SAFE_MODE", "REQUIRES_REVIEW"):
        blockers.append(health["state"].lower())
    if current_state(connection, owner_id) not in (S.FUNDED, S.AWAITING_LIVE):
        blockers.append("account_not_funded_and_verified")
    traders, assets = live_authorized_count(connection, owner_id)
    if traders == 0:
        blockers.append("no_live_authorized_trader")
    if assets == 0:
        blockers.append("no_live_authorized_asset")
    return blockers


def transition_blockers(connection, owner_id: str, target: str, now: datetime,
                        *, health: dict) -> list[str]:
    """Gates a move to ``target`` must pass; stopping is never blocked."""
    if target in (S.STOPPED, S.DISABLED, S.SAFE_MODE, S.NEW_RISK_PAUSED):
        blockers = []
    elif target == S.LIVE_AUTHORIZED:
        blockers = live_blockers(connection, owner_id, now, health=health)
    else:
        blockers = [c["check"] if c["status"] == FAIL
                    else f"{c['check']}_not_built"
                    for c in funding_checks(connection, owner_id, now,
                                            health=health)
                    if c["status"] != PASS]
        if target == S.FUNDED:
            # Section 22: set only after the actual account is verified.
            blockers.append("funding_verification_not_built")
    if target not in S.DB_ALLOWED:
        blockers.append("state_locked_by_database")
    return blockers


def request_transition(connection, owner_id: str, target: str, now: datetime,
                       *, actor: str, health: dict) -> dict:
    """Record a request; apply it only if valid and unblocked."""
    current = current_state(connection, owner_id)
    S.check_transition(current, target)
    blockers = transition_blockers(connection, owner_id, target, now,
                                   health=health)
    applied = not blockers
    connection.execute(text("""
        INSERT INTO mainnet_activation_events
            (owner_id, from_state, to_state, applied, blockers, actor)
        VALUES (:o, :f, :t, :a, CAST(:b AS jsonb), :actor)
    """), {"o": owner_id, "f": current, "t": target, "a": applied,
           "b": json.dumps(blockers), "actor": actor})
    if applied:
        connection.execute(text("""
            INSERT INTO mainnet_activation (owner_id, state, reason, updated_at)
            VALUES (:o, :s, :r, now())
            ON CONFLICT (owner_id) DO UPDATE SET state = EXCLUDED.state,
                reason = EXCLUDED.reason, updated_at = now()
        """), {"o": owner_id, "s": target, "r": f"requested by {actor}"})
    record_audit(connection, action="MAINNET_TRANSITION_REQUESTED",
                 target=f"mainnet_owner:{owner_id}", actor_id=actor,
                 before={"state": current},
                 after={"target": target, "applied": applied,
                        "blockers": blockers})
    return {"from": current, "to": target, "applied": applied,
            "blockers": blockers}
