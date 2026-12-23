"""Prompt 6 foundation: withdrawal records, rules and health, no money movement."""

from __future__ import annotations

import ast
import pathlib
from decimal import Decimal as D
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.session import create_engine_from_settings
from app.main import create_app
from app.withdrawal import intents, states
from app.withdrawal.safe_amount import (
    READY,
    REQUIRES_REVIEW,
    AccountState,
    SafeWithdrawable,
    above_safe_options,
    capital_impact,
    safe_withdrawable,
)

OWNER = "owner-1"
WALLET = "0x" + "ab" * 20
TABLES = ("provider_webhook_events", "withdrawal_events",
          "withdrawal_capital_holds", "withdrawals", "withdrawal_quotes",
          "beneficiaries", "provider_routes", "offramp_providers")


# --- pure rules ---------------------------------------------------------------


def _state(**kw):
    base = dict(account_equity=D("200"), exchange_withdrawable=D("150"),
                used_margin=D("20"))
    return AccountState(**{**base, **kw})


def test_safe_amount_keeps_margin_buffer_reserve_holds_and_fees():
    safe = safe_withdrawable(_state(), management_reserve=D("10"),
                             active_holds=D("5"), known_fees=D("1"))
    # 200 - 20*1.5 - 10 = 160, capped by the exchange's 150, minus 5 and 1.
    assert safe == SafeWithdrawable(READY, D("144.00"), (), safe.breakdown)


def test_account_balance_is_never_the_safe_amount():
    safe = safe_withdrawable(_state(exchange_withdrawable=D("200")),
                             management_reserve=D("10"), active_holds=D("0"),
                             known_fees=D("0"))
    assert safe.amount == D("160.00") < D("200")


def test_safe_amount_never_negative():
    safe = safe_withdrawable(_state(account_equity=D("20")),
                             management_reserve=D("10"), active_holds=D("0"),
                             known_fees=D("0"))
    assert safe.amount == D("0")


@pytest.mark.parametrize("state", [
    _state(fresh=False),
    _state(unresolved=("ORDER_STATUS_UNKNOWN",)),
    _state(unresolved=("ledger_mismatch",)),
])
def test_unresolved_state_gives_zero_and_review(state):
    safe = safe_withdrawable(state, management_reserve=D("10"),
                             active_holds=D("0"), known_fees=D("0"))
    assert safe.status == REQUIRES_REVIEW and safe.amount == 0


def test_request_above_safe_amount_offers_the_safe_amount_never_a_close():
    safe = SafeWithdrawable(READY, D("50"))
    options = above_safe_options(D("80"), safe)
    assert options["status"] == "REQUEST_EXCEEDS_SAFE_WITHDRAWABLE_AMOUNT"
    assert options["options"] == ["WITHDRAW_SAFE_AMOUNT", "CHANGE_AMOUNT",
                                  "CANCEL"]


def test_withdrawal_keeping_equity_above_capital_changes_nothing():
    impact = capital_impact(account_equity=D("700"), authorized_capital=D("500"),
                            allocation_units=10, requested=D("150"))
    assert not impact.adjustment_required
    assert impact.proposed_authorized_capital == D("500")


def test_withdrawal_below_capital_proposes_the_largest_supported_amount():
    impact = capital_impact(account_equity=D("600"), authorized_capital=D("500"),
                            allocation_units=10, requested=D("300"))
    assert impact.adjustment_required
    assert impact.proposed_authorized_capital == D("100.00")
    assert impact.projected_base_unit == D("10.00")


def test_state_machine_terminal_states_never_move():
    for terminal in states.TERMINAL:
        for other in states.ALL:
            assert not states.can_transition(terminal, other)


def test_state_machine_refuses_skipping_confirmation():
    assert not states.can_transition("QUOTED", "AUTHORIZED")
    assert not states.can_transition("REQUESTED", "CAPITAL_HELD")
    with pytest.raises(states.TransitionRefused):
        states.check_transition("COMPLETED", "OFFRAMP_PROCESSING")


def test_money_in_flight_cannot_be_canceled():
    for state in states.IN_FLIGHT:
        assert not states.can_transition(state, "CANCELED")


def test_no_code_path_can_move_money():
    """Section 1/2: the foundation has no transfer, withdrawal or payout call."""
    banned = {"withdraw3", "usdSend", "usdClassTransfer", "spotSend",
              "sendAsset", "withdraw_from_bridge", "create_payout",
              "submit_payout", "send_transfer"}
    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value in banned:
                pytest.fail(f"{path}: {node.value}")
            if isinstance(node, ast.Attribute | ast.Name):
                name = getattr(node, "attr", None) or getattr(node, "id", "")
                assert name not in banned, f"{path}: {name}"


# --- database -----------------------------------------------------------------


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ", ".join(TABLES) + " CASCADE"))
    yield engine
    engine.dispose()


def _beneficiary(c, *, verified=True, owner=OWNER):
    return c.execute(text("""
        INSERT INTO beneficiaries (owner_id, destination_type, network,
            destination_reference, masked_destination, state, verified_at)
        VALUES (:o, 'OWNER_WALLET', 'arbitrum', :w, '0xabab…abab', :s,
                CASE WHEN :v THEN now() END)
        RETURNING beneficiary_id
    """), {"o": owner, "w": WALLET, "s": "VERIFIED" if verified else "UNVERIFIED",
           "v": verified}).scalar_one()


def _route(c, state="PRODUCTION_VALIDATED"):
    return c.execute(text("""
        INSERT INTO provider_routes (settlement_asset, source_network,
            destination_network, destination_type, state, last_validated_at)
        VALUES ('USDC', 'hyperliquid', 'arbitrum', 'OWNER_WALLET', :s,
                CASE WHEN :s = 'PRODUCTION_VALIDATED' THEN now() END)
        RETURNING route_id
    """), {"s": state}).scalar_one()


def _prepare(c, beneficiary, route, amount="40", safe=D("100")):
    return intents.prepare(c, intents.Preparation(
        user_id=OWNER, source_account="hl-main", beneficiary_id=beneficiary,
        route_id=route, amount=D(amount), settlement_asset="USDC",
        source_network="hyperliquid", estimated_fees=D("1")),
        SafeWithdrawable(READY, safe), actor="owner")


def test_withdrawal_health_is_unavailable_with_reasons(db):
    with db.connect() as c:
        from app.withdrawal.health import withdrawal_health
        health = withdrawal_health(c)
    assert health["state"] == "UNAVAILABLE" and health["can_move_funds"] is False
    assert "no_route_registered" in health["reasons"]
    assert "no_approved_offramp_provider" in health["reasons"]


def test_prepare_stores_an_intent_awaiting_confirmation(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        events = c.execute(text(
            "SELECT to_status FROM withdrawal_events "
            "WHERE fomocopy_withdrawal_id = :w ORDER BY created_at, to_status"),
            {"w": row["fomocopy_withdrawal_id"]}).scalars().all()
        holds = c.execute(text("SELECT count(*) FROM withdrawal_capital_holds"
                               )).scalar_one()
    assert row["status"] == "AWAITING_USER_CONFIRMATION"
    assert set(events) == {"REQUESTED", "AWAITING_USER_CONFIRMATION"}
    assert holds == 0  # nothing held before the user confirms


def test_prepare_refuses_more_than_safe_and_other_assets(db):
    with db.begin() as c:
        b, r = _beneficiary(c), _route(c)
        with pytest.raises(intents.WithdrawalRefused) as refused:
            _prepare(c, b, r, amount="100")
        assert refused.value.reason == "request_exceeds_safe_withdrawable_amount"
        with pytest.raises(intents.WithdrawalRefused) as refused:
            intents.prepare(c, intents.Preparation(
                OWNER, "hl-main", b, r, D("1"), "USDT", "hyperliquid", D("0")),
                SafeWithdrawable(READY, D("100")), actor="owner")
        assert refused.value.reason == "settlement_asset_not_allowed"


def test_prepare_refuses_someone_elses_destination(db):
    with db.begin() as c:
        other = _beneficiary(c, owner="someone-else")
        with pytest.raises(intents.WithdrawalRefused) as refused:
            _prepare(c, other, _route(c))
    assert refused.value.reason == "beneficiary_not_owned"


def test_confirm_holds_capital_once_and_is_idempotent(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        w = row["fomocopy_withdrawal_id"]
        again = lambda: SafeWithdrawable(READY, D("100"))  # noqa: E731
        first = intents.confirm(c, w, revalidate=again, actor="owner")
        second = intents.confirm(c, w, revalidate=again, actor="owner")
        holds = c.execute(text(
            "SELECT state, amount, estimated_fees FROM withdrawal_capital_holds"
        )).all()
        assert intents.active_hold_total(c, OWNER) == D("41")
    assert first["status"] == second["status"] == "CAPITAL_HELD"
    assert holds == [("ACTIVE", D("40"), D("1"))]


def test_confirm_refuses_unvalidated_route_and_unverified_destination(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c, state="UNVERIFIED"))
        with pytest.raises(intents.WithdrawalRefused) as refused:
            intents.confirm(c, row["fomocopy_withdrawal_id"],
                            revalidate=lambda: SafeWithdrawable(READY, D("100")),
                            actor="owner")
        assert refused.value.reason == "route_not_validated"
        # one live wallet per owner and network (0039): retire the first
        c.execute(text("UPDATE beneficiaries SET state = 'DISABLED', "
                       "verified_at = NULL"))
        row = _prepare(c, _beneficiary(c, verified=False), _route(c))
        with pytest.raises(intents.WithdrawalRefused) as refused:
            intents.confirm(c, row["fomocopy_withdrawal_id"],
                            revalidate=lambda: SafeWithdrawable(READY, D("100")),
                            actor="owner")
        assert refused.value.reason == "beneficiary_not_verified"


def test_confirm_revalidates_and_expires_a_changed_preview(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        w = row["fomocopy_withdrawal_id"]
        with pytest.raises(intents.WithdrawalRefused) as refused:
            intents.confirm(c, w, revalidate=lambda: SafeWithdrawable(
                READY, D("90")), actor="owner")
        assert refused.value.reason == "preview_expired_review_again"
        # Reviewed again at 90: still enough, now it holds.
        held = intents.confirm(c, w, revalidate=lambda: SafeWithdrawable(
            READY, D("90")), actor="owner")
        assert held["status"] == "CAPITAL_HELD"


def test_confirm_with_too_little_left_requires_review(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        out = intents.confirm(c, row["fomocopy_withdrawal_id"],
                              revalidate=lambda: SafeWithdrawable(READY, D("20")),
                              actor="owner")
        holds = c.execute(text("SELECT count(*) FROM withdrawal_capital_holds"
                               )).scalar_one()
    assert out["status"] == "REQUIRES_REVIEW" and holds == 0


def test_cancel_releases_the_hold(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        w = row["fomocopy_withdrawal_id"]
        intents.confirm(c, w, revalidate=lambda: SafeWithdrawable(READY, D("100")),
                        actor="owner")
        assert intents.cancel(c, w, actor="owner")["status"] == "CANCELED"
        assert intents.active_hold_total(c, OWNER) == 0
        assert intents.cancel(c, w, actor="owner")["status"] == "CANCELED"


def test_one_live_hold_per_intent_in_the_database(db):
    with db.begin() as c:
        row = _prepare(c, _beneficiary(c), _route(c))
        w = row["fomocopy_withdrawal_id"]
        intents.confirm(c, w, revalidate=lambda: SafeWithdrawable(READY, D("100")),
                        actor="owner")
    with pytest.raises(IntegrityError), db.begin() as c:
        c.execute(text("""
            INSERT INTO withdrawal_capital_holds
                (fomocopy_withdrawal_id, amount, estimated_fees, state)
            VALUES (:w, 1, 0, 'ACTIVE')
        """), {"w": w})


def test_owner_wallet_destination_must_be_a_public_address(db):
    with pytest.raises(IntegrityError), db.begin() as c:
        c.execute(text("""
            INSERT INTO beneficiaries (owner_id, destination_type,
                destination_reference, masked_destination)
            VALUES ('o', 'OWNER_WALLET', 'not-an-address', 'x')
        """))


def _held_withdrawal(c):
    row = _prepare(c, _beneficiary(c), _route(c))
    w = row["fomocopy_withdrawal_id"]
    intents.confirm(c, w, revalidate=lambda: SafeWithdrawable(READY, D("100")),
                    actor="owner")
    c.execute(text("INSERT INTO offramp_providers (provider) VALUES ('sandbox')"))
    return w


def test_provider_event_applies_once_and_never_reopens_a_terminal_state(db):
    with db.begin() as c:
        w = _held_withdrawal(c)
        c.execute(text("UPDATE withdrawals SET status = 'FIAT_PAYOUT_PENDING' "
                       "WHERE fomocopy_withdrawal_id = :w"), {"w": w})
        kw = dict(provider="sandbox", withdrawal_id=w, provider_status="paid",
                  authenticated=True, payload_hash="h")
        assert intents.record_provider_event(
            c, provider_event_id="e1", mapped_status="COMPLETED", **kw) == "applied"
        assert intents.record_provider_event(
            c, provider_event_id="e1", mapped_status="COMPLETED", **kw) == "duplicate"
        assert intents.record_provider_event(
            c, provider_event_id="e2", mapped_status="OFFRAMP_PROCESSING",
            **kw) == "ignored"
        status = c.execute(text("SELECT status FROM withdrawals WHERE "
                                "fomocopy_withdrawal_id = :w"), {"w": w}
                           ).scalar_one()
    assert status == "COMPLETED"


def test_unauthenticated_provider_event_is_stored_never_applied(db):
    with db.begin() as c:
        w = _held_withdrawal(c)
        effect = intents.record_provider_event(
            c, provider="sandbox", provider_event_id=str(uuid4()),
            withdrawal_id=w, provider_status="paid", mapped_status="COMPLETED",
            authenticated=False, payload_hash="h")
        status = c.execute(text("SELECT status FROM withdrawals WHERE "
                                "fomocopy_withdrawal_id = :w"), {"w": w}
                           ).scalar_one()
    assert effect == "unauthenticated" and status == "CAPITAL_HELD"


def test_withdrawal_routes_need_the_service_token(migrated_postgres, db):
    app = create_app(migrated_postgres)
    token = {"X-Service-Token": migrated_postgres.backend_service_token}
    with TestClient(app) as client:
        assert client.get("/service/withdrawal/health").status_code == 401
        body = client.get("/service/withdrawal/health", headers=token).json()
        assert body["state"] == "UNAVAILABLE" and body["can_move_funds"] is False
        assert client.get("/service/withdrawal/history",
                          headers=token).json() == {"withdrawals": []}
