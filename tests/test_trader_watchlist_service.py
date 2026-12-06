"""
FomoCopy Day-1 Watchlist Service Tests.

No database writes.
No exchange orders.
No trading.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import trader_watchlist_service as svc


def make_entry(slot, status="ACTIVE"):
    return SimpleNamespace(
        id=uuid4(),
        owner_id="primary",
        trader_candidate_id=uuid4(),
        wallet_address="0x" + "a" * 40,
        status=status,
        slot_number=slot,
        requested_at=None,
        activated_at=None,
        last_heartbeat_at=None,
        last_state_change_at=None,
        released_at=None,
        failure_reason=None,
    )


def test_watchlist_has_eight_states():
    assert len(svc.WATCHLIST_STATES) == 8


def test_maximum_ten_wallets():
    assert svc.MAX_ACTIVE_WALLETS == 10


def test_invalid_wallet_rejected():
    with pytest.raises(svc.WatchlistInvalidInput):
        svc.normalize_wallet("invalid-wallet")


def test_valid_wallet_normalized():
    wallet = "0x" + "A" * 40

    assert svc.normalize_wallet(wallet) == wallet.lower()


def test_invalid_owner_rejected():
    with pytest.raises(svc.WatchlistInvalidInput):
        svc.normalize_owner("")


def test_active_to_released_not_direct():
    assert "RELEASED" not in svc.TRANSITIONS["ACTIVE"]


def test_release_requires_releasing_state():
    assert "RELEASED" in svc.TRANSITIONS["RELEASING"]


def test_follow_does_not_activate_monitoring():
    assert "FOLLOWED" not in svc.RESERVED_STATES


def test_watchlist_is_read_only_for_trading():
    entry = make_entry(1)

    data = svc.serialize_entry(entry)

    assert data["trading_enabled"] is False
    assert data["copy_trading_enabled"] is False


def test_ten_reserved_slots(monkeypatch):
    entries = [
        make_entry(slot)
        for slot in range(1, 11)
    ]

    monkeypatch.setattr(
        svc,
        "lock_owner",
        lambda session, owner: None,
    )

    monkeypatch.setattr(
        svc,
        "get_trader",
        lambda session, wallet: SimpleNamespace(
            id=uuid4()
        ),
    )

    monkeypatch.setattr(
        svc,
        "get_owner_entries",
        lambda session, owner: entries,
    )

    with pytest.raises(svc.WatchlistLimitReached):
        svc.request_monitoring(
            None,
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )
