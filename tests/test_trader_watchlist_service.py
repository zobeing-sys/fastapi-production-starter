"""
FomoCopy Day-1 Watchlist Service Tests.

No database writes.
No exchange orders.
No trading.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import trader_watchlist_service as svc

GRANTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def make_entry(
    slot,
    status="ACTIVE",
    *,
    consent=True,
    revoked=False,
    trader_candidate_id=None,
):
    return SimpleNamespace(
        id=uuid4(),
        owner_id="primary",
        trader_candidate_id=trader_candidate_id or uuid4(),
        wallet_address="0x" + "a" * 40,
        status=status,
        slot_number=slot,
        monitoring_authorized=consent and not revoked,
        consent_granted_at=GRANTED_AT if consent else None,
        consent_revoked_at=GRANTED_AT if revoked else None,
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


class FakeSession:
    def __init__(self):
        self.added = []
        self.flushes = 0
        self.audits = []

    def add(self, entry):
        self.added.append(entry)

    def flush(self):
        self.flushes += 1


def patch_storage(monkeypatch, entries, trader_id, other_holders=None):
    # No database: capture audit journal writes on the fake session instead.
    monkeypatch.setattr(
        svc,
        "record_audit",
        lambda session, **record: session.audits.append(record),
    )
    monkeypatch.setattr(
        svc,
        "lock_owner",
        lambda session, owner: None,
    )
    monkeypatch.setattr(
        svc,
        "lock_global_capacity",
        lambda session: None,
    )

    def holders(session):
        result = {}
        for entry in entries:
            if entry.slot_number is not None:
                result.setdefault(
                    entry.wallet_address.lower(), set()
                ).add(entry.owner_id)
        for wallet, owners in (other_holders or {}).items():
            result.setdefault(wallet, set()).update(owners)
        return result

    monkeypatch.setattr(svc, "slot_holders", holders)
    monkeypatch.setattr(
        svc,
        "get_trader",
        lambda session, wallet: SimpleNamespace(id=trader_id),
    )
    monkeypatch.setattr(
        svc,
        "get_owner_entries",
        lambda session, owner: entries,
    )
    monkeypatch.setattr(
        svc,
        "get_entry",
        lambda session, owner, candidate_id: next(
            (
                entry
                for entry in entries
                if entry.trader_candidate_id == candidate_id
            ),
            None,
        ),
    )


def test_ten_reserved_slots(monkeypatch):
    trader_id = uuid4()
    entries = [
        make_entry(slot)
        for slot in range(1, 11)
    ]
    # The eleventh wallet has explicit consent but no slot.
    entries.append(
        make_entry(
            None,
            "AVAILABLE",
            trader_candidate_id=trader_id,
        )
    )
    patch_storage(monkeypatch, entries, trader_id)

    with pytest.raises(svc.WatchlistLimitReached):
        svc.request_monitoring(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )


# --- Explicit monitoring consent -------------------------------------------


def test_consent_requires_flag_grant_and_no_revocation():
    assert svc.has_monitoring_consent(make_entry(1)) is True
    assert svc.has_monitoring_consent(make_entry(1, consent=False)) is False
    assert svc.has_monitoring_consent(make_entry(1, revoked=True)) is False

    flag_without_grant = make_entry(1)
    flag_without_grant.consent_granted_at = None
    assert svc.has_monitoring_consent(flag_without_grant) is False

    # A stale TRUE flag never overrides a recorded revocation.
    flag_after_revocation = make_entry(1)
    flag_after_revocation.consent_revoked_at = GRANTED_AT
    assert svc.has_monitoring_consent(flag_after_revocation) is False


def test_active_status_never_implies_consent():
    entry = make_entry(1, "ACTIVE", consent=False)

    assert svc.has_monitoring_consent(entry) is False
    assert svc.serialize_entry(entry)["monitoring_authorized"] is False


def test_request_without_any_entry_requires_consent(monkeypatch):
    session = FakeSession()
    patch_storage(monkeypatch, [], uuid4())

    with pytest.raises(svc.WatchlistConsentRequired):
        svc.request_monitoring(
            session,
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )

    assert session.added == []


@pytest.mark.parametrize(
    ("consent", "revoked"),
    [(False, False), (True, True)],
    ids=["missing-consent", "revoked-consent"],
)
def test_request_rejected_without_valid_consent(
    monkeypatch,
    consent,
    revoked,
):
    trader_id = uuid4()
    entry = make_entry(
        None,
        "RELEASED",
        consent=consent,
        revoked=revoked,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    with pytest.raises(svc.WatchlistConsentRequired):
        svc.request_monitoring(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )

    assert entry.status == "RELEASED"
    assert entry.slot_number is None


def test_request_with_explicit_consent_reserves_slot(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(
        None,
        "AVAILABLE",
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    session = FakeSession()
    result = svc.request_monitoring(
        session,
        owner_id="primary",
        wallet="0x" + "b" * 40,
    )

    assert result["changed"] is True
    assert entry.status == "REQUESTED"
    assert entry.slot_number == 1
    assert result["entry"]["trading_enabled"] is False
    assert [a["action"] for a in session.audits] == ["WATCHLIST_SLOT_REQUESTED"]
    assert session.audits[0]["after"]["slot_number"] == 1


@pytest.mark.parametrize(
    "target",
    ["REQUESTED", "SUBSCRIBING", "ACTIVE", "DEGRADED"],
)
def test_monitoring_transitions_require_consent(monkeypatch, target):
    trader_id = uuid4()
    entry = make_entry(
        1,
        "DEGRADED",
        consent=False,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    with pytest.raises(svc.WatchlistConsentRequired):
        svc.transition_monitoring(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "b" * 40,
            new_status=target,
        )

    assert entry.status == "DEGRADED"


def test_stop_transitions_do_not_require_consent(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(
        1,
        "RELEASING",
        revoked=True,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    result = svc.confirm_release(
        FakeSession(),
        owner_id="primary",
        wallet="0x" + "b" * 40,
    )

    assert result["entry"]["status"] == "RELEASED"
    assert entry.slot_number is None


def test_heartbeat_requires_consent(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(
        1,
        "ACTIVE",
        revoked=True,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    with pytest.raises(svc.WatchlistConsentRequired):
        svc.record_monitoring_heartbeat(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )


def test_grant_creates_unreserved_consented_entry(monkeypatch):
    session = FakeSession()
    patch_storage(monkeypatch, [], uuid4())

    result = svc.grant_monitoring_consent(
        session,
        owner_id="primary",
        wallet="0x" + "B" * 40,
    )

    assert result["changed"] is True
    (entry,) = session.added
    assert entry.status == "AVAILABLE"
    assert entry.slot_number is None
    assert entry.monitoring_authorized is True
    assert entry.consent_granted_at is not None
    assert entry.consent_revoked_at is None
    assert entry.wallet_address == "0x" + "b" * 40
    assert result["entry"]["monitoring_requested"] is False
    assert result["entry"]["trading_enabled"] is False


def test_grant_is_idempotent_for_existing_consent(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(1, trader_candidate_id=trader_id)
    granted_at = entry.consent_granted_at
    patch_storage(monkeypatch, [entry], trader_id)

    result = svc.grant_monitoring_consent(
        FakeSession(),
        owner_id="primary",
        wallet="0x" + "b" * 40,
    )

    assert result["changed"] is False
    assert entry.consent_granted_at == granted_at


def test_revoked_consent_cannot_be_regranted_while_releasing(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(
        3,
        "RELEASING",
        revoked=True,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    with pytest.raises(svc.WatchlistStateConflict):
        svc.grant_monitoring_consent(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "b" * 40,
        )

    assert entry.monitoring_authorized is False
    assert entry.consent_revoked_at is not None


def test_regrant_after_confirmed_release_is_new_explicit_consent(
    monkeypatch,
):
    trader_id = uuid4()
    entry = make_entry(
        None,
        "RELEASED",
        revoked=True,
        trader_candidate_id=trader_id,
    )
    patch_storage(monkeypatch, [entry], trader_id)

    result = svc.grant_monitoring_consent(
        FakeSession(),
        owner_id="primary",
        wallet="0x" + "b" * 40,
    )

    assert result["changed"] is True
    assert entry.monitoring_authorized is True
    assert entry.consent_revoked_at is None
    assert entry.consent_granted_at > GRANTED_AT
    # Consent alone never reserves a slot or resumes monitoring.
    assert entry.status == "RELEASED"
    assert entry.slot_number is None


def test_release_revokes_consent_and_keeps_slot(monkeypatch):
    trader_id = uuid4()
    entry = make_entry(4, "ACTIVE", trader_candidate_id=trader_id)
    patch_storage(monkeypatch, [entry], trader_id)

    session = FakeSession()
    result = svc.release_monitoring(
        session,
        owner_id="primary",
        wallet="0x" + "b" * 40,
    )

    assert result["previous_status"] == "ACTIVE"
    assert entry.status == "RELEASING"
    assert entry.slot_number == 4
    assert [a["action"] for a in session.audits] == ["MONITORING_CONSENT_REVOKED"]
    assert entry.monitoring_authorized is False
    assert entry.consent_revoked_at is not None
    assert result["entry"]["monitoring_authorized"] is False


def test_service_exposes_no_trading_operations():
    import inspect

    forbidden = {
        "order",
        "orders",
        "sign",
        "execute",
        "withdraw",
        "transfer",
        "trade",
        "buy",
        "sell",
    }
    functions = [
        name
        for name, value in inspect.getmembers(svc, inspect.isfunction)
        if value.__module__ == svc.__name__
    ]

    assert functions
    assert not [
        name
        for name in functions
        if forbidden & set(name.lower().split("_"))
    ]


# --- Global capacity and wallet exclusivity --------------------------------


def _unique_wallet(index):
    return "0x" + f"{index:040x}"


def test_global_capacity_counts_distinct_wallets_across_owners(monkeypatch):
    trader_id = uuid4()
    entries = [make_entry(None, "AVAILABLE", trader_candidate_id=trader_id)]
    others = {
        _unique_wallet(i): {f"other-owner-{i}"} for i in range(1, 11)
    }
    patch_storage(monkeypatch, entries, trader_id, others)

    with pytest.raises(svc.WatchlistGlobalCapacityReached):
        svc.request_monitoring(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "a" * 40,
        )

    # Nothing was reserved and nothing was evicted.
    assert entries[0].slot_number is None
    assert entries[0].status == "AVAILABLE"
    assert len(others) == 10


def test_global_capacity_reached_is_a_limit_error():
    assert issubclass(
        svc.WatchlistGlobalCapacityReached, svc.WatchlistLimitReached
    )


def test_request_below_global_capacity_reserves(monkeypatch):
    trader_id = uuid4()
    entries = [make_entry(None, "AVAILABLE", trader_candidate_id=trader_id)]
    others = {
        _unique_wallet(i): {f"other-owner-{i}"} for i in range(1, 10)
    }
    patch_storage(monkeypatch, entries, trader_id, others)

    result = svc.request_monitoring(
        FakeSession(),
        owner_id="primary",
        wallet="0x" + "a" * 40,
    )

    assert result["changed"] is True
    assert entries[0].status == "REQUESTED"
    assert entries[0].slot_number == 1


def test_wallet_held_by_another_owner_is_rejected(monkeypatch):
    trader_id = uuid4()
    entries = [make_entry(None, "AVAILABLE", trader_candidate_id=trader_id)]
    others = {"0x" + "a" * 40: {"someone-else"}}
    patch_storage(monkeypatch, entries, trader_id, others)

    with pytest.raises(svc.WatchlistWalletUnavailable):
        svc.request_monitoring(
            FakeSession(),
            owner_id="primary",
            wallet="0x" + "a" * 40,
        )

    assert entries[0].slot_number is None
