"""Prompt 5 foundation: Mainnet stays MAINNET_DISABLED and cannot trade."""

from __future__ import annotations

import ast
import pathlib
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.session import create_engine_from_settings
from app.main import create_app
from app.mainnet import capital, readiness
from app.mainnet import states as S
from app.mainnet.authorization import new_open_refusal

OWNER = "mainnet-test-owner"
HEALTHY = {"state": "HEALTHY", "new_risk_gate": "OPEN_EVIDENCE_ONLY"}
TABLES = ("mainnet_activation", "mainnet_activation_events",
          "jurisdiction_assessments", "mainnet_trader_authorizations")
WALLET = "0x" + "ab" * 20


def now():
    return datetime.now(UTC)


# --- pure rules -----------------------------------------------------------------


def test_states_never_skip_the_three_separate_steps():
    S.check_transition(S.DISABLED, S.INFRASTRUCTURE_READY)
    for skip in (S.FUNDED, S.AWAITING_LIVE, S.LIVE_AUTHORIZED):
        with pytest.raises(S.InvalidMainnetTransition):
            S.check_transition(S.DISABLED, skip)
    with pytest.raises(S.InvalidMainnetTransition):
        S.check_transition(S.AWAITING_FUNDING, S.LIVE_AUTHORIZED)
    with pytest.raises(S.InvalidMainnetTransition):
        S.check_transition(S.FUNDED, S.LIVE_AUTHORIZED)


def test_every_state_can_stop():
    for state in S.ALL:
        if state != S.STOPPED:
            S.check_transition(state, S.STOPPED)


def test_only_live_authorized_allows_new_risk():
    assert S.NO_NEW_RISK == frozenset(S.ALL) - {S.LIVE_AUTHORIZED}


def test_capital_profile_is_the_100_dollar_validation_profile():
    p = capital.profile()
    assert p["authorized_trading_capital_usd"] == "100"
    assert (p["allocation_units"], p["base_unit_usd"]) == (10, "10")
    assert p["management_reserve_usd"] == "10"
    assert p["auto_fallback_max_usd"] == "25"
    assert p["max_simultaneous_positions"] == 3
    assert p["auto_scale"] is False
    assert capital.BASE_UNIT * capital.ALLOCATION_UNITS == \
        capital.AUTHORIZED_TRADING_CAPITAL


@pytest.mark.parametrize("kwargs,reason", [
    ({"notional_usd": D("10"), "open_positions": 3, "committed_usd": D("30"),
      "fallback": False}, "max_positions_reached"),
    ({"notional_usd": D("26"), "open_positions": 0, "committed_usd": D("0"),
      "fallback": True}, "above_auto_fallback_max"),
    ({"notional_usd": D("20"), "open_positions": 2, "committed_usd": D("80"),
      "fallback": False}, "above_authorized_capital"),
    ({"notional_usd": D("0"), "open_positions": 0, "committed_usd": D("0"),
      "fallback": False}, "notional_not_positive"),
    ({"notional_usd": D("10"), "open_positions": 1, "committed_usd": D("10"),
      "fallback": False}, None),
])
def test_entry_must_fit_the_capital_profile(kwargs, reason):
    assert capital.entry_refusal(**kwargs) == reason


def test_new_open_needs_trader_asset_and_normal_risk():
    ok = {"trader_status": "LIVE_AUTHORIZED", "asset_status": "LIVE_AUTHORIZED",
          "asset_risk": "RISK_NORMAL"}
    assert new_open_refusal(**ok) is None
    assert new_open_refusal(**{**ok, "trader_status": "LIVE_ELIGIBLE"}) == \
        "trader_not_live_authorized"
    assert new_open_refusal(**{**ok, "trader_status": None}) == \
        "trader_not_live_authorized"
    # Section 27: a live trader on another coin is still Shadow only.
    assert new_open_refusal(**{**ok, "asset_status": "SHADOW_ONLY"}) == \
        "asset_shadow_only"
    assert new_open_refusal(**{**ok, "asset_status": None}) == \
        "asset_shadow_only"
    assert new_open_refusal(**{**ok, "asset_risk": "RISK_ELEVATED"}) == \
        "asset_risk_not_normal"


def test_mainnet_package_has_no_endpoint_signer_or_order_code():
    root = pathlib.Path(__file__).resolve().parents[1] / "app" / "mainnet"
    banned_imports = {"app.execution.testnet_signer",
                      "app.execution.testnet_exchange", "app.execution.orders",
                      "app.execution.manual_orders", "eth_account", "httpx",
                      "requests", "urllib"}
    for path in root.rglob("*.py"):
        source = path.read_text()
        assert "hyperliquid.xyz" not in source, path
        assert "/exchange" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom):
                assert node.module not in banned_imports, (path, node.module)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in banned_imports, path


# --- database -----------------------------------------------------------------


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ", ".join(TABLES) + " CASCADE"))
        c.execute(text("UPDATE mainnet_prerequisites SET prompt4_verdict = "
                       "'NO_GO' WHERE id = 1"))
        c.execute(text("UPDATE mainnet_asset_authorizations "
                       "SET status = 'SHADOW_ONLY'"))
    yield engine
    engine.dispose()


def test_defaults_are_disabled_no_go_unresolved_shadow_only(db):
    with db.connect() as c:
        assert readiness.current_state(c, OWNER) == S.DISABLED
        assert readiness.prompt4_verdict(c) == "NO_GO"
        j = readiness.jurisdiction(c, OWNER)
        assert (j["status"], j["gate"]) == ("UNRESOLVED",
                                            "JURISDICTION_GATE_UNRESOLVED")
        assets = c.execute(text(
            "SELECT asset, status, initial_candidate FROM "
            "mainnet_asset_authorizations ORDER BY asset")).all()
    assert [tuple(a) for a in assets] == [
        ("BTC", "SHADOW_ONLY", True), ("ETH", "SHADOW_ONLY", True),
        ("SOL", "SHADOW_ONLY", True)]


@pytest.mark.parametrize("state", sorted(set(S.ALL) - S.DB_ALLOWED))
def test_database_refuses_every_unlocked_state(db, state):
    with pytest.raises(IntegrityError), db.begin() as c:
        c.execute(text("INSERT INTO mainnet_activation (owner_id, state) "
                       "VALUES (:o, :s)"), {"o": OWNER, "s": state})


def test_funding_readiness_is_not_ready_and_says_why(db):
    with db.connect() as c:
        checks = {x["check"]: x for x in readiness.funding_checks(
            c, OWNER, now(), health=HEALTHY)}
    assert checks["prompt4_audit"]["status"] == "FAIL"
    assert checks["mainnet_environment"]["status"] == "FAIL"
    assert checks["jurisdiction_gate"]["detail"] == \
        "JURISDICTION_GATE_UNRESOLVED"
    for name in readiness.NOT_BUILT_COMPONENTS:
        assert checks[name]["status"] == "NOT_BUILT"


def test_even_a_go_verdict_and_eligibility_cannot_unlock_mainnet(db):
    with db.begin() as c:
        c.execute(text("UPDATE mainnet_prerequisites SET prompt4_verdict = "
                       "'GO' WHERE id = 1"))
        c.execute(text("""INSERT INTO jurisdiction_assessments
            (owner_id, status, basis, actor) VALUES (:o, 'ELIGIBLE', 'test', 't')
        """), {"o": OWNER})
        result = readiness.request_transition(
            c, OWNER, S.INFRASTRUCTURE_READY, now(), actor="test",
            health=HEALTHY)
    assert result["applied"] is False
    assert "mainnet_environment" in result["blockers"]
    assert "state_locked_by_database" in result["blockers"]
    assert "hyperliquid_mainnet_adapter_not_built" in result["blockers"]
    with db.connect() as c:
        assert readiness.current_state(c, OWNER) == S.DISABLED
        event = c.execute(text(
            "SELECT applied, to_state FROM mainnet_activation_events")).one()
    assert tuple(event) == (False, S.INFRASTRUCTURE_READY)


def test_skipping_a_state_is_refused_before_any_record(db):
    with pytest.raises(S.InvalidMainnetTransition), db.begin() as c:
        readiness.request_transition(c, OWNER, S.LIVE_AUTHORIZED, now(),
                                     actor="test", health=HEALTHY)


def test_stop_is_never_blocked(db):
    with db.begin() as c:
        result = readiness.request_transition(c, OWNER, S.STOPPED, now(),
                                              actor="test", health=HEALTHY)
    assert result == {"from": S.DISABLED, "to": S.STOPPED, "applied": True,
                      "blockers": []}
    with db.connect() as c:
        assert readiness.current_state(c, OWNER) == S.STOPPED


def test_live_blockers_include_health_funding_and_authorizations(db):
    with db.connect() as c:
        blockers = readiness.live_blockers(
            c, OWNER, now(), health={"state": "SAFE_MODE"})
    for expected in ("global_health", "safe_mode", "jurisdiction_gate",
                     "account_not_funded_and_verified",
                     "no_live_authorized_trader", "no_live_authorized_asset",
                     "mainnet_emergency_controls_not_built"):
        assert expected in blockers


def test_status_route(migrated_postgres, db):
    app = create_app(migrated_postgres)
    token = {"X-Service-Token": migrated_postgres.backend_service_token}
    with TestClient(app) as client:
        url = f"/service/mainnet/status?owner_id={OWNER}"
        assert client.get(url).status_code == 401
        body = client.get(url, headers=token).json()
    assert body["notice"] == "MAINNET - REAL MONEY - DISABLED"
    assert body["state"] == "MAINNET_DISABLED"
    assert body["can_trade"] is False
    assert body["funding_readiness"]["status"] == "NOT_READY"
    assert body["capital_profile"]["authorized_trading_capital_usd"] == "100"
    assert body["mainnet_orders"] == 0
    assert "no_live_authorized_trader" in body["live_authorization_blockers"]
