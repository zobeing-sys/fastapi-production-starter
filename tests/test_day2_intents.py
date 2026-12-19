"""Day-2 B1 execution intents in PostgreSQL (T25). SHADOW ONLY."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.session import create_engine_from_settings
from app.decision import reasons as R
from app.decision.capital_store import insert_capital_configuration
from app.decision.intents import EXECUTION_INTENT_RECORDED, persist_intent
from app.decision.order_sizing import normalize
from app.decision.risk_engine import evaluate
from app.decision.versions import MASTER_VERSION_KEYS, current_versions
from tests.day2_helpers import (
    SOURCE_NORMALIZATION_VERSION,
    constraints,
    insert_source_event,
    intent_fields,
    new_owner_id,
    purge_day2_rows,
    risk_input,
    setup_config,
)

pytestmark = pytest.mark.integration

# Prompt 3 Section 6 / Master Section 7 execution intent fields.
MASTER_INTENT_COLUMNS = {
    "execution_intent_id",
    "source_event_id",
    "source_wallet",
    "source_position_id",
    "copy_relationship_id",
    "asset",
    "direction",
    "normalized_event_type",
    "requested_notional",
    "base_unit",
    "fallback_maximum",
    "user_override_amount",
    "maximum_allowed_notional",
    "trader_authorization_state",
    "trader_score",
    "copyability",
    "asset_authorization_state",
    "asset_risk_state",
    "asset_risk_categories",
    "asset_risk_coverage",
    "asset_risk_evaluated_at",
    "copy_quality",
    "entry_quality",
    "opportunity_score",
    "auto_profile",
    "risk_result",
    "risk_reasons",
    "signal_status",
    "source_state_version",
    "decision_timestamp",
    "execution_mode",
    "decision_engine_version",
    "risk_policy_version",
    "asset_risk_policy_version",
    "capital_policy_version",
    "source_normalization_version",
}


@pytest.fixture(scope="module")
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def setup(engine):
    owner = new_owner_id()
    with engine.begin() as connection:
        config_id, capital = insert_capital_configuration(
            connection, owner, setup_config("100-CUSTOM-8"), actor="test"
        )
        event_id, wallet = insert_source_event(connection)
    yield {
        "config_id": config_id,
        "capital": capital,
        "event_id": event_id,
        "wallet": wallet,
        "owner": owner,
    }
    purge_day2_rows(engine, owner_ids=[owner], event_ids=[event_id])


def _fields(setup, **overrides):
    return intent_fields(
        source_event_id=setup["event_id"],
        source_wallet=setup["wallet"],
        capital_configuration_id=setup["config_id"],
        capital=setup["capital"],
        **overrides,
    )


def _persist(engine, setup, risk=None, sized=None, **overrides):
    risk = risk or evaluate(
        risk_input("100-CUSTOM-8", target_notional=Decimal("12.50"))
    )
    with engine.begin() as connection:
        return persist_intent(connection, _fields(setup, **overrides), risk, sized)


def _row(engine, intent_id):
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT * FROM execution_intents WHERE execution_intent_id = :id"),
            {"id": intent_id},
        ).one()


def test_persist_intent_stores_all_five_versions(engine, setup) -> None:
    sized = normalize(Decimal("12.50"), "97000", constraints("BTC_T"))
    row = _row(engine, _persist(engine, setup, sized=sized))
    expected = current_versions(SOURCE_NORMALIZATION_VERSION)
    assert {key: getattr(row, key) for key in MASTER_VERSION_KEYS} == expected
    assert row.order_sizing_policy_version == "order-sizing-v1.0.0"
    assert row.execution_mode == "SHADOW"
    assert row.decision_outcome == "ACCEPTED" and row.reject_reason_code is None
    assert row.live_eligible is False
    assert row.live_ineligible_reasons == [R.LIVE_NOT_AUTHORIZED_DAY2]
    assert row.sizing["size"] == "0.00012" and row.sizing["szDecimals"] == 5


def test_unit_too_small_is_rejected_intent(engine, setup) -> None:
    sized = normalize(Decimal("10.00"), "97000", constraints("BTC_T"))
    row = _row(engine, _persist(engine, setup, sized=sized))
    assert row.decision_outcome == "REJECTED"
    assert row.reject_reason_code == R.UNIT_TOO_SMALL_FOR_ASSET


def test_blocked_risk_is_rejected_intent(engine, setup) -> None:
    risk = evaluate(risk_input("100-CUSTOM-8", asset_risk_state="RISK_UNKNOWN"))
    row = _row(
        engine, _persist(engine, setup, risk=risk, asset_risk_state="RISK_UNKNOWN")
    )
    assert row.decision_outcome == "REJECTED"
    assert row.reject_reason_code == R.ASSET_RISK_UNKNOWN
    assert row.risk_result == "BLOCK" and row.risk_reasons == [R.ASSET_RISK_UNKNOWN]


def test_intent_has_every_master_field(engine) -> None:
    with engine.connect() as connection:
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'execution_intents'"
                )
            ).scalars()
        )
    assert MASTER_INTENT_COLUMNS <= columns


def _raw_insert(connection, setup, **overrides):
    versions = current_versions(SOURCE_NORMALIZATION_VERSION)
    now = datetime.now(UTC)
    values = {
        "source_event_id": setup["event_id"],
        "source_wallet": setup["wallet"],
        "capital_configuration_id": setup["config_id"],
        "asset": "BTC",
        "direction": "LONG",
        "normalized_event_type": "OPEN",
        "requested_notional": 12.5,
        "base_unit": 12.5,
        "fallback_maximum": 25,
        "maximum_allowed_notional": 12.5,
        "calculated_notional": 12.5,
        "min_executable_notional": 10,
        "asset_risk_state": "RISK_NORMAL",
        "signal_status": "LIVE",
        "risk_result": "PASS",
        "decision_outcome": "ACCEPTED",
        "reject_reason_code": None,
        "input_hash": "a" * 64,
        "output_hash": "b" * 64,
        "execution_mode": "SHADOW",
        "order_sizing_policy_version": "order-sizing-v1.0.0",
        "t1_detected_at": now,
        "t2_decided_at": now,
        **versions,
    }
    values.update(overrides)
    columns = sorted(values)
    connection.execute(
        text(
            f"INSERT INTO execution_intents ({', '.join(columns)}) "
            f"VALUES ({', '.join(':' + c for c in columns)})"
        ),
        values,
    )


def test_raw_insert_baseline_is_accepted(engine, setup) -> None:
    with engine.begin() as connection:
        _raw_insert(connection, setup)


@pytest.mark.parametrize("mode", ["TESTNET", "MAINNET", "LIVE"])
def test_execution_mode_check_rejects_testnet_and_mainnet(engine, setup, mode) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, execution_mode=mode)


def test_live_eligible_cannot_be_true_in_day2(engine, setup) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, live_eligible=True)


def test_rejected_intent_requires_reason_code(engine, setup) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, decision_outcome="REJECTED")
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, reject_reason_code=R.EVENT_TOO_OLD)


@pytest.mark.parametrize("column", list(MASTER_VERSION_KEYS))
def test_missing_version_column_refused(engine, setup, column) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, **{column: None})


def test_unregistered_policy_version_refused(engine, setup) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, risk_policy_version="risk-v9.9.9")


def test_intent_update_delete_truncate_rejected(engine, setup) -> None:
    intent_id = _persist(engine, setup)
    for statement in (
        "UPDATE execution_intents SET asset = 'ETH' WHERE execution_intent_id = :id",
        "DELETE FROM execution_intents WHERE execution_intent_id = :id",
        # CASCADE: B3 tables reference execution_intents; the trigger must still refuse.
        "TRUNCATE execution_intents CASCADE",
    ):
        with (
            engine.begin() as connection,
            pytest.raises(DBAPIError, match="append-only"),
        ):
            connection.execute(text(statement), {"id": intent_id})


def test_persist_intent_writes_audit_event(engine, setup) -> None:
    intent_id = _persist(engine, setup)
    with engine.connect() as connection:
        audit = connection.execute(
            text("SELECT action, after_state FROM audit_events WHERE target = :t"),
            {"t": f"execution_intent:{intent_id}"},
        ).one()
    assert audit.action == EXECUTION_INTENT_RECORDED
    assert audit.after_state["execution_intent_id"] == str(intent_id)
    assert audit.after_state["execution_mode"] == "SHADOW"
    for key, value in current_versions(SOURCE_NORMALIZATION_VERSION).items():
        assert audit.after_state[key] == value


def test_intent_hashes_persisted(engine, setup) -> None:
    risk = evaluate(risk_input("100-CUSTOM-8", target_notional=Decimal("12.50")))
    row = _row(engine, _persist(engine, setup, risk=risk))
    again = evaluate(risk_input("100-CUSTOM-8", target_notional=Decimal("12.50")))
    assert (row.input_hash, row.output_hash) == (again.input_hash, again.output_hash)
    assert len(row.input_hash) == 64 and len(row.output_hash) == 64


def test_persist_intent_refuses_missing_or_unknown_fields(engine, setup) -> None:
    risk = evaluate(risk_input())
    with engine.begin() as connection, pytest.raises(ValueError):
        persist_intent(connection, _fields(setup, asset=None), risk)
    with engine.begin() as connection, pytest.raises(ValueError):
        persist_intent(connection, _fields(setup, execution_mode="MAINNET"), risk)


def test_t10_blocked_reduction_persists_calculated_amount(engine, setup) -> None:
    """T10: BLOCK with UNIT_TOO_SMALL_FOR_ASSET, the calculated $5.00 kept for audit."""
    risk = evaluate(
        risk_input(
            "100-CUSTOM-8",
            asset_gross_notional=Decimal("20"),
            target_notional=Decimal("12.50"),
        )
    )
    row = _row(engine, _persist(engine, setup, risk=risk))
    assert row.decision_outcome == "REJECTED"
    assert row.reject_reason_code == R.UNIT_TOO_SMALL_FOR_ASSET
    assert row.risk_result == "BLOCK"
    assert row.maximum_allowed_notional == 0
    assert row.calculated_notional == Decimal("5.00")
    assert row.min_executable_notional == Decimal("10")
    assert row.execution_mode == "SHADOW"


def test_maximum_cannot_exceed_calculated_amount(engine, setup) -> None:
    with engine.begin() as connection, pytest.raises(IntegrityError):
        _raw_insert(connection, setup, maximum_allowed_notional=20)
