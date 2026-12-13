"""Day-2 B1 capital configurations in PostgreSQL (T1-T6). SHADOW ONLY."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.session import create_engine_from_settings
from app.decision.capital_store import (
    current_capital_configuration,
    insert_capital_configuration,
)
from app.decision.policy import register_policies
from tests.day2_helpers import (
    EXPECTED_DERIVATION,
    SETUPS,
    new_owner_id,
    purge_day2_rows,
    setup_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def owner(engine):
    owner_id = new_owner_id()
    yield owner_id
    purge_day2_rows(engine, owner_ids=[owner_id])


@pytest.mark.parametrize("setup_id", list(SETUPS))
def test_capital_fixture_rows_round_trip(engine, owner, setup_id: str) -> None:
    with engine.begin() as connection:
        config_id, snap = insert_capital_configuration(
            connection, owner, setup_config(setup_id), actor="test"
        )
    with engine.connect() as connection:
        current_id, current = current_capital_configuration(connection, owner)
        row = connection.execute(
            text(
                "SELECT execution_mode, capital_policy_version, "
                "max_simultaneous_positions "
                "FROM capital_configurations WHERE id = :id"
            ),
            {"id": config_id},
        ).one()
    assert current_id == config_id
    assert current == snap
    base, reserve, normal, fallback, max_positions = EXPECTED_DERIVATION[setup_id]
    assert (
        current.base_unit,
        current.management_reserve,
        current.normal_capacity,
        current.fallback_maximum,
    ) == tuple(Decimal(v) for v in (base, reserve, normal, fallback))
    assert row.execution_mode == "SHADOW"
    assert row.capital_policy_version == "capital-v1.0.0"
    assert row.max_simultaneous_positions == max_positions


INSERT = text("""
    INSERT INTO capital_configurations
        (owner_id, authorized_trading_capital, allocation_mode, allocation_units,
         reserve_units, fallback_max_pct, max_simultaneous_positions, auto_profile,
         capital_policy_version, execution_mode, created_by_actor)
    VALUES (:owner, :atc, :mode, :units, :reserve, :fallback, :max_positions,
            'BEST_OPPORTUNITIES_ONLY', 'capital-v1.0.0', :exec_mode, 'test')
""")
VALID = {
    "atc": "100.00",
    "mode": "STANDARD_10",
    "units": 10,
    "reserve": 1,
    "fallback": 25,
    "max_positions": 3,
    "exec_mode": "SHADOW",
}


@pytest.mark.parametrize(
    "override",
    [
        {"mode": "CUSTOM", "units": 7},
        {"mode": "STANDARD_10", "units": 8},
        {"mode": "CUSTOM", "units": 10},
        {"mode": "CUSTOM", "units": 9},
        {"mode": "CUSTOM", "units": 12},
        {"atc": "500.00", "mode": "CUSTOM", "units": 8},
        {"reserve": 2},
        {"fallback": 30},
        {"max_positions": 4},
        {"atc": "250.00"},
        {"exec_mode": "TESTNET"},
        {"exec_mode": "MAINNET"},
    ],
)
def test_db_check_rejects_unapproved_setups(engine, owner, override) -> None:
    with engine.begin() as connection:
        register_policies(connection)
        connection.execute(INSERT, {"owner": owner, **VALID})  # baseline accepted
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.execute(INSERT, {"owner": owner, **VALID, **override})


def test_db_accepts_custom_eight_for_100(engine, owner) -> None:
    with engine.begin() as connection:
        register_policies(connection)
        connection.execute(
            INSERT, {"owner": owner, **VALID, "mode": "CUSTOM", "units": 8}
        )


def test_capital_change_appends_new_version(engine, owner) -> None:
    with engine.begin() as connection:
        first_id, _ = insert_capital_configuration(
            connection, owner, setup_config("100-STANDARD_10-10"), actor="test"
        )
    with engine.connect() as connection:
        before = connection.execute(
            text("SELECT * FROM capital_configurations WHERE id = :id"),
            {"id": first_id},
        ).one()
    with engine.begin() as connection:
        second_id, _ = insert_capital_configuration(
            connection, owner, setup_config("100-CUSTOM-8"), actor="test"
        )
    with engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM capital_configurations WHERE owner_id = :o"),
            {"o": owner},
        ).scalar_one()
        after = connection.execute(
            text("SELECT * FROM capital_configurations WHERE id = :id"),
            {"id": first_id},
        ).one()
        current_id, current = current_capital_configuration(connection, owner)
    assert count == 2
    assert after == before
    assert current_id == second_id and current.allocation_units == 8


def test_capital_configuration_is_append_only(engine, owner) -> None:
    with engine.begin() as connection:
        config_id, _ = insert_capital_configuration(
            connection, owner, setup_config("100-STANDARD_10-10"), actor="test"
        )
    for statement in (
        "UPDATE capital_configurations SET auto_profile = 'STANDARD' WHERE id = :id",
        "DELETE FROM capital_configurations WHERE id = :id",
        "TRUNCATE capital_configurations CASCADE",
    ):
        with (
            engine.begin() as connection,
            pytest.raises(DBAPIError, match="append-only"),
        ):
            connection.execute(text(statement), {"id": config_id})
