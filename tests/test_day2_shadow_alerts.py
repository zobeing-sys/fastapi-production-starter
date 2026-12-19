"""B5b Day-2 alerts (Section 62) and audit journal coverage (Section 63).

Synthetic data on PostgreSQL. SHADOW ONLY.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.decision import alerts as A
from app.decision import pending_store as S
from app.decision import shadow_ledger as L
from app.decision.versions import MASTER_VERSION_KEYS
from app.services.service_incidents import global_health_evidence
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)

pytestmark = pytest.mark.integration
D = Decimal


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    # The seeded scoring history is persisted through persist_intent too and
    # raises its own warnings: each test reads only what it caused.
    world.floor = world.scalar(
        "SELECT COALESCE(MAX(sequence), 0) FROM shadow_alerts WHERE owner_id = :o",
        o=world.owner)
    yield world
    world.purge()


def executed(world, coin=None, **override):
    coin = coin or world.coin
    event_id = world.event(world.wallet, coin, "OPEN")
    world.run()
    if override:
        world.override(event_id, **override)
    else:
        world.expire_timer(event_id)
    world.pending()
    assert world.entry_status(event_id) == S.EXECUTED_SHADOW
    return event_id


def alerts(world):
    with world.engine.connect() as connection:
        return connection.execute(text("""
            SELECT alert_code, severity, dedup_key, subject, detail
            FROM shadow_alerts WHERE owner_id = :o AND sequence > :f
            ORDER BY sequence
        """), {"o": world.owner, "f": world.floor}).all()


def codes(world):
    return [row.alert_code for row in alerts(world)]


def audits(world, action):
    with world.engine.connect() as connection:
        return connection.execute(text("""
            SELECT target, after_state FROM audit_events
            WHERE action = :a AND (after_state ->> 'execution_mode' = 'SHADOW')
              AND (target LIKE 'pending_entry:%' OR target LIKE 'shadow_position:%'
                   OR target LIKE 'execution_intent:%')
              AND (target IN (SELECT 'pending_entry:' || pending_entry_id
                              FROM shadow_pending_entries WHERE owner_id = :o)
                   OR target IN (SELECT 'shadow_position:' || position_id
                                 FROM shadow_positions WHERE owner_id = :o)
                   OR target IN (SELECT 'execution_intent:' || i.execution_intent_id
                                 FROM execution_intents i
                                 JOIN capital_configurations c
                                   ON c.id = i.capital_configuration_id
                                 WHERE c.owner_id = :o))
            ORDER BY id
        """), {"a": action, "o": world.owner}).all()


def day2_incidents(world):
    with world.engine.connect() as connection:
        return connection.execute(text("""
            SELECT incident_type, severity, lifecycle_status FROM service_incidents
            WHERE service = 'backend' AND incident_type LIKE 'DAY2_%'
              AND evidence ->> 'owner_id' = :o
        """), {"o": world.owner}).all()


# --- Section 62: INFO ---------------------------------------------------------


def test_auto_fallback_open_raises_info_alerts(world):
    executed(world)
    assert codes(world) == [A.SHADOW_OPEN, A.AUTO_FALLBACK_SIMULATED]
    assert {row.severity for row in alerts(world)} == {A.INFO}


def test_user_override_and_lifecycle_info_alerts(world):
    executed(world, choice="BASE_UNIT")
    for kind in ("INCREASE", "REDUCE", "FULL_CLOSE"):
        world.event(world.wallet, world.coin, kind,
                    **({"after": D("1.5")} if kind == "INCREASE" else {}))
        world.run()
    assert codes(world) == [A.SHADOW_OPEN, A.USER_OVERRIDE_SIMULATED,
                            A.SHADOW_INCREASE, A.SHADOW_REDUCE, A.SHADOW_FULL_CLOSE]


# --- Section 62: WARNING ------------------------------------------------------


def test_too_late_is_a_warning(world):
    world.event(world.wallet, world.coin, "OPEN", age=120)
    world.run()
    [alert] = alerts(world)
    assert (alert.alert_code, alert.severity) == (A.TOO_LATE, A.WARNING)
    assert alert.detail["reject_reason_code"] == "TOO_LATE"
    assert alert.subject.startswith("execution_intent:")


def test_reserve_pressure_once_per_configuration_and_state(world, monkeypatch):
    monkeypatch.setattr(L, "reserve_usage", lambda *args: D("60"))  # of $100
    executed(world)
    executed(world, coin=world.asset())
    pressure = [row for row in alerts(world) if row.alert_code == A.RESERVE_PRESSURE]
    assert len(pressure) == 1  # deduplicated
    assert pressure[0].detail["reserve_status"] == "HIGH_USAGE"


# --- Section 62: HIGH -------------------------------------------------------


def test_signal_loss_during_pending_entry_is_high(world):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.health = {}  # Global Health lost while the timer runs
    world.expire_timer(event_id)
    world.pending()
    assert world.entry_status(event_id) == S.CANCELED_SIGNAL_UNRELIABLE
    [alert] = [row for row in alerts(world)
               if row.alert_code == A.SIGNAL_LOSS_DURING_PENDING_ENTRY]
    assert alert.severity == A.HIGH
    assert day2_incidents(world) == []  # HIGH never blocks by itself


def test_asset_risk_high_with_mapped_exposure(world):
    executed(world)
    world.execute("UPDATE asset_registry SET risk_state = 'RISK_HIGH' "
                  "WHERE asset_symbol = :c", c=world.coin)
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.2"))
    world.run()
    [alert] = [row for row in alerts(world)
               if row.alert_code == A.ASSET_RISK_HIGH_WITH_EXPOSURE]
    assert alert.severity == A.HIGH
    assert alert.detail["asset"] == world.coin


def test_safe_mode_is_raised_once_per_hour(world):
    world.health = {"state": "SAFE_MODE", "new_risk_gate": "BLOCKED"}
    for _ in range(2):
        world.event(world.wallet, world.asset(), "OPEN")
        world.run()
    safe = [row for row in alerts(world) if row.alert_code == A.SAFE_MODE]
    assert len(safe) == 1 and safe[0].severity == A.HIGH


# --- Section 62: CRITICAL ---------------------------------------------------


def test_lifecycle_mismatch_is_critical_and_holds_new_risk(world):
    executed(world)
    world.event(world.wallet, world.coin, "REDUCE", before=D("0"))  # size unknown
    world.run()
    found = {row.alert_code: row.severity for row in alerts(world)}
    assert found[A.DECISION_ENGINE_STATE_INCONSISTENCY] == A.CRITICAL
    assert found[A.RECONCILIATION_FAILURE] == A.HIGH
    [incident] = day2_incidents(world)
    assert (incident.incident_type, incident.severity, incident.lifecycle_status) == (
        "DAY2_DECISION_ENGINE_STATE_INCONSISTENCY", "CRITICAL", "OPEN")
    with world.engine.connect() as connection:
        health = global_health_evidence(connection, feed_status="VERIFIED")
    assert health["unresolved_critical_incidents"] >= 1
    assert health["new_risk_gate"] == "BLOCKED"  # Section 61: new risk stops


def test_requires_review_does_not_open_a_second_incident(world):
    world.health = {"state": "REQUIRES_REVIEW", "new_risk_gate": "BLOCKED"}
    world.event(world.wallet, world.coin, "OPEN")
    world.run()
    [alert] = alerts(world)
    assert (alert.alert_code, alert.severity) == (
        A.CRITICAL_SOURCE_STATE_MISMATCH, A.CRITICAL)
    assert day2_incidents(world) == []  # the Day-1 incident already exists


# --- deduplication ----------------------------------------------------------


def test_the_same_occurrence_is_stored_once(world):
    with world.engine.begin() as connection:
        first = A.raise_alert(connection, world.owner, A.TOO_LATE, "same")
        again = A.raise_alert(connection, world.owner, A.TOO_LATE, "same")
    assert (first, again) == (True, False)
    executed(world)
    world.run()
    world.pending()  # repeated passes change nothing
    assert codes(world).count(A.SHADOW_OPEN) == 1


def test_alert_summary_groups_by_code(world):
    executed(world)
    executed(world, coin=world.asset())
    with world.engine.connect() as connection:
        summary = A.alert_summary(connection, world.owner,
                                  datetime(2000, 1, 1, tzinfo=UTC))
    counts = summary["counts"]
    assert (counts["critical"], counts["high"], counts["info"]) == (0, 0, 4)
    grouped = {item["alert_code"]: item["occurrences"] for item in summary["items"]}
    assert (grouped[A.SHADOW_OPEN], grouped[A.AUTO_FALLBACK_SIMULATED]) == (2, 2)


def test_every_catalogued_code_has_a_severity():
    assert set(A.SEVERITY.values()) == set(A.SEVERITIES)
    assert set(A.MISMATCH_ALERT.values()) <= {
        code for code, severity in A.SEVERITY.items() if severity == A.CRITICAL}
    assert set(A.REJECT_ALERT.values()) <= {
        code for code, severity in A.SEVERITY.items() if severity == A.WARNING}


# --- Section 63: audit journal coverage ---------------------------------------


def test_audit_journal_covers_section_63(world):
    """Each Section 63 item is a durable, append-only record with its reason
    codes and policy versions: an audit event, or the execution intent the
    audited decision points to."""
    executed(world, coin=world.asset())  # Auto Fallback
    override_event = executed(world, choice="BASE_UNIT")
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.2"))
    world.run()
    world.event(world.wallet, world.coin, "REDUCE")
    world.run()
    world.event(world.wallet, world.coin, "REVERSAL")
    world.run()
    world.pause(world.wallet)
    world.event(world.wallet, world.asset(), "OPEN")  # a rejection
    world.run()

    # Decisions: every score, gate, profile, allocation, risk and order
    # normalization result is stored on the intent, audited with its versions.
    accepted = world.decision(override_event)
    for column in ("trader_score", "copyability", "asset_authorization_state",
                   "asset_risk_state", "asset_risk_coverage", "copy_quality",
                   "entry_quality", "opportunity_score", "capital_configuration_id",
                   "base_unit", "risk_result", "input_hash", "output_hash",
                   "sizing", "order_sizing_policy_version"):
        assert getattr(accepted, column) is not None, column
    assert "profile_misses" in accepted.opportunity_score  # AUTO Profile result
    intent_audits = audits(world, "EXECUTION_INTENT_RECORDED")
    assert intent_audits and all(
        all(audit.after_state.get(key) for key in MASTER_VERSION_KEYS)
        for audit in intent_audits)
    rejected = [a for a in intent_audits if a.after_state["decision_outcome"]
                == "REJECTED"]
    assert rejected and all(a.after_state["reject_reason_code"] for a in rejected)

    # Pending entry, timer lifecycle, user override and Auto Fallback.
    assert len(audits(world, S.SHADOW_PENDING_ENTRY_CREATED)) >= 2  # + reversal leg
    created = audits(world, S.SHADOW_PENDING_ENTRY_CREATED)[0].after_state
    assert created["timer_seconds"] == 60 and created["timer_started_at"]
    assert len(audits(world, "AUTO_FALLBACK_SIMULATED")) == 1
    assert len(audits(world, "USER_OVERRIDE_SIMULATED")) == 1

    # Shadow OPEN / INCREASE / REDUCE / FULL_CLOSE, reversal, mapping, ledger
    # mutation and reconciliation.
    for action in ("SHADOW_OPEN", "SHADOW_INCREASE", "SHADOW_REDUCE",
                   "SHADOW_FULL_CLOSE"):
        assert audits(world, action), action
    mutations = [a.after_state for action in L.LEDGER_MUTATION_AUDIT.values()
                 for a in audits(world, action)]
    assert all(m["mapping_id"] and m["reconciliation"] in ("MATCHED", "MISMATCH")
               and m["fill_model_version"] for m in mutations)
    assert any(m["reversal"] for m in mutations)
    assert any(m["attribution_before"] and m["attribution_after"] for m in mutations)
