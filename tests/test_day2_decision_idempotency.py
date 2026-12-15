"""Restart-safe decision identity (migration 0025). SHADOW ONLY."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.session import create_engine_from_settings
from app.decision.capital_store import insert_capital_configuration
from app.decision.intents import persist_decision_once, persist_intent
from app.decision.risk_engine import evaluate
from tests.day2_helpers import (
    insert_source_event,
    intent_fields,
    new_owner_id,
    purge_day2_rows,
    risk_input,
    setup_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def case(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    owner = new_owner_id()
    with engine.begin() as connection:
        config_id, capital = insert_capital_configuration(
            connection, owner, setup_config("100-STANDARD_10-10"), actor="test"
        )
        event_id, wallet = insert_source_event(connection, event_type="REVERSAL")

    def fields(**overrides):
        return {
            **intent_fields(
                source_event_id=event_id,
                source_wallet=wallet,
                capital_configuration_id=config_id,
                capital=capital,
            ),
            **overrides,
        }

    yield engine, owner, event_id, fields
    purge_day2_rows(engine, owner_ids=[owner], event_ids=[event_id])
    engine.dispose()


def _count(engine, event_id) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT count(*) FROM execution_intents WHERE source_event_id = :e"),
            {"e": event_id},
        ).scalar_one()


def test_restart_returns_the_first_decision_even_if_inputs_changed(case):
    engine, owner, event_id, fields = case
    with engine.begin() as connection:
        first, created = persist_decision_once(
            connection, fields(), evaluate(risk_input())
        )
    assert created
    with engine.begin() as connection:
        new_config, _ = insert_capital_configuration(
            connection, owner, setup_config("500-STANDARD_10-10"), actor="test"
        )
        again, created = persist_decision_once(
            connection,
            fields(capital_configuration_id=new_config, asset_risk_state="RISK_HIGH"),
            evaluate(risk_input(asset_risk_state="RISK_HIGH")),
        )
    assert (again, created) == (first, False)
    assert _count(engine, event_id) == 1


def test_reversal_is_one_close_and_one_open(case):
    engine, _, event_id, fields = case
    for _ in range(2):  # the second pass is a restart
        for kind in ("FULL_CLOSE", "OPEN"):
            with engine.begin() as connection:
                persist_decision_once(
                    connection,
                    fields(normalized_event_type=kind),
                    evaluate(risk_input(action=kind)),
                )
    assert _count(engine, event_id) == 2


def test_rolled_back_decision_can_be_retried(case):
    engine, _, event_id, fields = case
    with pytest.raises(RuntimeError), engine.begin() as connection:
        persist_decision_once(connection, fields(), evaluate(risk_input()))
        raise RuntimeError("crash before commit")
    assert _count(engine, event_id) == 0
    with engine.begin() as connection:
        assert persist_decision_once(connection, fields(), evaluate(risk_input()))[1]


def test_concurrent_consumers_decide_once(case):
    engine, _, event_id, fields = case

    def decide(_):
        with engine.begin() as connection:
            return persist_decision_once(connection, fields(), evaluate(risk_input()))

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(decide, range(5)))
    assert len({intent for intent, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    assert _count(engine, event_id) == 1


def test_database_refuses_a_second_primary_but_allows_a_child(case):
    engine, _, event_id, fields = case
    with engine.begin() as connection:
        primary = persist_intent(connection, fields(), evaluate(risk_input()))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        persist_intent(connection, fields(), evaluate(risk_input()))
    child = fields(parent_intent_id=primary)
    with engine.begin() as connection:
        persist_intent(connection, child, evaluate(risk_input()))
        with pytest.raises(ValueError):
            persist_decision_once(connection, child, evaluate(risk_input()))
    assert _count(engine, event_id) == 2
