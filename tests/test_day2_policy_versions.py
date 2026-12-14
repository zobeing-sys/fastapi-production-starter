"""Day-2 B1 policy versions (OD-4, T24). SHADOW ONLY."""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.session import create_engine_from_settings
from app.decision.capital_store import insert_capital_configuration
from app.decision.intents import persist_intent
from app.decision.policy import (
    CURRENT_POLICIES,
    CapitalPolicy,
    DecisionEnginePolicy,
    OrderSizingPolicy,
    PolicyIntegrityError,
    RiskPolicy,
    canonical_json,
    register_policies,
    sha256_hex,
)
from app.decision.risk_engine import evaluate
from app.decision.versions import current_versions
from tests.day2_helpers import (
    insert_source_event,
    intent_fields,
    new_owner_id,
    purge_day2_rows,
    risk_input,
    setup_config,
)

DECISION_DIR = Path(__file__).resolve().parents[1] / "app" / "decision"


def test_policy_constants_match_approved_d1_d2_od_values() -> None:
    capital = CapitalPolicy()
    assert dict(capital.allocation_units) == {"STANDARD_10": 10, "CUSTOM": 8}
    assert capital.reserve_units == 1
    assert capital.fallback_max_pct == Decimal("25")
    assert capital.max_positions == 3
    assert capital.reserve_auto_use is False
    assert capital.default_auto_profile == "BEST_OPPORTUNITIES_ONLY"
    assert capital.approved_capital_amounts == (
        Decimal("100.00"),
        Decimal("500.00"),
        Decimal("1000.00"),
    )
    risk = RiskPolicy()
    assert risk.daily_loss_pct == Decimal("10")
    assert risk.portfolio_gross_pct == Decimal("90")
    assert risk.asset_gross_pct == Decimal("25")
    assert risk.max_traders_per_asset == 2
    assert risk.max_leverage == 3
    assert risk.margin_mode == "ISOLATED"
    assert risk.new_risk_max_event_age_s == Decimal("15")
    assert set(risk.event_age_actions) == {"OPEN", "INCREASE"}
    assert risk.entry_good_max_bps == Decimal("30")
    assert risk.entry_moved_max_bps == Decimal("100")
    assert risk.block_unknown_and_caution is True
    sizing = OrderSizingPolicy()
    assert dict(sizing.venue_min_notional) == {"HYPERLIQUID_PERP": Decimal("10")}
    assert sizing.asset_min_notional_overrides == ()
    assert sizing.round_down is True and sizing.round_up is False
    for policy in CURRENT_POLICIES:
        assert policy.approved_scope == "SHADOW"


def test_policies_are_frozen_and_refuse_unapproved_values() -> None:
    with pytest.raises(FrozenInstanceError):
        RiskPolicy().daily_loss_pct = Decimal("50")  # type: ignore[misc]
    with pytest.raises(ValueError):
        CapitalPolicy(reserve_auto_use=True)
    with pytest.raises(ValueError):
        OrderSizingPolicy(round_up=True)
    with pytest.raises(ValueError):
        RiskPolicy(block_unknown_and_caution=False)
    with pytest.raises(ValueError):
        RiskPolicy(approved_scope="MAINNET")
    with pytest.raises(ValueError):
        DecisionEnginePolicy(execution_modes=("SHADOW", "TESTNET"))


def test_params_hash_is_canonical_and_stable() -> None:
    a = {"b": Decimal("1.50"), "a": [1, 2], "c": {"y": 1, "x": 2}}
    b = {"c": {"x": 2, "y": 1}, "a": [1, 2], "b": Decimal("1.50")}
    assert canonical_json(a) == canonical_json(b)
    assert sha256_hex(a) == sha256_hex(b)
    digest = RiskPolicy().params_hash()
    assert len(digest) == 64 and int(digest, 16) >= 0
    assert digest == RiskPolicy().params_hash()
    assert RiskPolicy(daily_loss_pct=Decimal("11")).params_hash() != digest
    assert RiskPolicy(max_traders_per_asset=3).params_hash() != digest


def test_no_policy_value_is_read_from_environment(monkeypatch) -> None:
    forbidden_names = {"environ", "getenv", "Settings", "get_settings"}
    for path in DECISION_DIR.glob("*.py"):
        source = path.read_text()
        assert "FOMOCOPY_" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Attribute):
                assert node.attr not in forbidden_names, (path, node.attr)
            if isinstance(node, ast.Name):
                assert node.id not in forbidden_names, (path, node.id)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", None) or ""
                names = {alias.name for alias in node.names}
                assert module != "os" and "os" not in names, path
                assert "app.core.config" not in module, path
    monkeypatch.setenv("FOMOCOPY_DAY2_DAILY_LOSS_PCT", "50")
    assert RiskPolicy().daily_loss_pct == Decimal("10")


def test_current_versions_returns_all_five_master_versions() -> None:
    versions = current_versions("src-v9")
    assert versions == {
        "decision_engine_version": "decision-engine-v1.0.0",
        "risk_policy_version": "risk-v1.0.0",
        "asset_risk_policy_version": "asset-risk-v1.0.0",
        "capital_policy_version": "capital-v1.0.0",
        "source_normalization_version": "src-v9",
    }
    with pytest.raises(ValueError):
        current_versions("")


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.mark.integration
def test_register_policies_inserts_four_rows_once(engine) -> None:
    with engine.begin() as connection:
        register_policies(connection)
        assert register_policies(connection) == 0
        rows = connection.execute(
            text(
                "SELECT policy_kind, policy_version, params_hash FROM policy_versions "
                "WHERE policy_version = ANY(:v)"
            ),
            {"v": [p.version for p in CURRENT_POLICIES]},
        ).all()
    assert {r.policy_kind for r in rows} == {
        "decision_engine",
        "capital",
        "risk",
        "order_sizing",
    }
    assert {r.policy_version: r.params_hash for r in rows} == {
        p.version: p.params_hash() for p in CURRENT_POLICIES
    }


@pytest.mark.integration
def test_register_policies_refuses_hash_mismatch(engine) -> None:
    version = f"risk-test-{uuid4().hex[:8]}"
    try:
        with engine.begin() as connection:
            assert register_policies(connection, (RiskPolicy(version=version),)) == 1
        with engine.begin() as connection, pytest.raises(PolicyIntegrityError):
            register_policies(
                connection, (RiskPolicy(version=version, daily_loss_pct=Decimal("20")),)
            )
    finally:
        purge_day2_rows(engine, policy_versions=[version])


@pytest.mark.integration
def test_persist_intent_refuses_tampered_policy_row(engine) -> None:
    """A stored current-version row with other params makes every write fail."""
    owner = new_owner_id()
    with engine.begin() as connection:
        config_id, capital = insert_capital_configuration(
            connection, owner, setup_config("100-STANDARD_10-10"), actor="test"
        )
        event_id, wallet = insert_source_event(connection)
    try:
        connection = engine.connect()
        transaction = connection.begin()
        try:
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(
                text(
                    "UPDATE policy_versions "
                    'SET params = params || \'{"daily_loss_pct":"50"}\' '
                    "WHERE policy_version = 'risk-v1.0.0'"
                )
            )
            connection.execute(text("SET LOCAL session_replication_role = origin"))
            fields = intent_fields(
                source_event_id=event_id,
                source_wallet=wallet,
                capital_configuration_id=config_id,
                capital=capital,
            )
            with pytest.raises(PolicyIntegrityError):
                persist_intent(connection, fields, evaluate(risk_input()))
        finally:
            transaction.rollback()  # the real row is restored untouched
            connection.close()
        with engine.begin() as check:
            register_policies(check)  # unchanged after rollback
    finally:
        purge_day2_rows(engine, owner_ids=[owner], event_ids=[event_id])


@pytest.mark.integration
def test_policy_versions_row_is_append_only(engine) -> None:
    with engine.begin() as connection:
        register_policies(connection)
    for statement in (
        "UPDATE policy_versions SET approved_by = 'x' "
        "WHERE policy_version = 'risk-v1.0.0'",
        "DELETE FROM policy_versions WHERE policy_version = 'risk-v1.0.0'",
        "TRUNCATE policy_versions CASCADE",
    ):
        with (
            engine.begin() as connection,
            pytest.raises(DBAPIError, match="append-only"),
        ):
            connection.execute(text(statement))


@pytest.mark.integration
def test_policy_versions_scope_check_rejects_live(engine) -> None:
    for scope in ("TESTNET", "MAINNET"):
        with engine.begin() as connection, pytest.raises(DBAPIError):
            connection.execute(
                text("""
                INSERT INTO policy_versions
                    (policy_kind, policy_version, approved_scope,
                    params, params_hash, approved_by, approved_on)
                VALUES ('risk', :v, :scope, '{}', repeat('a', 64), 'test', current_date)
            """),
                {"v": f"risk-live-{uuid4().hex[:8]}", "scope": scope},
            )
