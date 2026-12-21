"""Prompt 4 batch 1: Testnet execution foundations (no order path).

Sections 2, 5, 7-16. Every test runs on PostgreSQL 16 with migration 0030.
"""

from __future__ import annotations

import json
import pickle
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.session import create_engine_from_settings
from app.execution import (
    accounts,
    clock_gate,
    credentials,
    environment,
    locks,
    nonce,
    orders,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
TABLES = (
    "execution_orders", "financial_worker_leases", "execution_locks",
    "execution_nonces", "testnet_agent_wallets", "testnet_accounts",
)


def _addr(n: int) -> str:
    return "0x" + f"{n:040x}"


@pytest.fixture
def engine(migrated_postgres):
    eng = create_engine_from_settings(migrated_postgres)
    with eng.begin() as db:
        db.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    yield eng
    eng.dispose()


# --- Sections 2, 5, 9: environment separation ------------------------------


def test_environments_seeded_with_mainnet_and_testnet_disabled(engine):
    with engine.connect() as db:
        rows = dict(db.execute(text(
            "SELECT environment, execution_enabled FROM execution_environments"
        )).all())
    assert rows == {"SHADOW": True, "TESTNET": False, "MAINNET": False}


def test_mainnet_execution_cannot_be_enabled_even_by_the_owner(engine):
    with pytest.raises(IntegrityError, match="mainnet_disabled"):
        with engine.begin() as db:
            db.execute(text(
                "UPDATE execution_environments SET execution_enabled = true "
                "WHERE environment = 'MAINNET'"
            ))


def test_testnet_execution_is_disabled_in_batch_1(engine):
    with engine.connect() as db:
        with pytest.raises(environment.ExecutionDisabled):
            environment.require_execution_enabled(db, "TESTNET")
        with pytest.raises(environment.EnvironmentViolation):
            environment.require_execution_enabled(db, "MAINNET")


@pytest.mark.parametrize("value", ["MAINNET", "SHADOW", "mainnet", "", "PROD"])
def test_only_testnet_is_an_execution_environment(value):
    with pytest.raises(environment.EnvironmentViolation):
        environment.require_testnet(value)


def test_endpoints_are_testnet_only():
    assert environment.testnet_endpoint("exchange") == (
        "https://api.hyperliquid-testnet.xyz/exchange"
    )
    for url in ("https://api.hyperliquid.xyz/exchange",
                "http://api.hyperliquid-testnet.xyz/exchange",
                "https://api.hyperliquid-testnet.xyz.evil.com/exchange"):
        with pytest.raises(environment.EnvironmentViolation):
            environment.assert_testnet_url(url)
    with pytest.raises(environment.EnvironmentViolation):
        environment.testnet_endpoint("mainnet")


def test_no_mainnet_route_and_a_confined_order_path_in_execution_package():
    """Static proof: no Mainnet host anywhere in app/execution. Batch 3 adds
    the only signer (testnet_signer.py) and the only exchange client
    (testnet_exchange.py); every other module stays without them."""
    package = Path(environment.__file__).parent
    forbidden = (
        "api.hyperliquid.xyz", "import httpx", "import requests",
        "import aiohttp", "sign_l1_action", "MAINNET_AGENT", "HL_MAINNET",
    )
    for source in package.glob("*.py"):
        body = source.read_text()
        for needle in forbidden:
            assert needle not in body, f"{needle!r} found in {source.name}"
        if source.name not in ("testnet_info.py", "testnet_exchange.py"):
            assert "urllib.request" not in body, source.name
        if source.name != "testnet_signer.py":
            assert "eth_account" not in body, source.name
        if source.name != "testnet_exchange.py":
            assert 'testnet_endpoint("exchange")' not in body, source.name
    info = (package / "testnet_info.py").read_text()
    assert 'testnet_endpoint("info")' in info
    assert 'testnet_endpoint("exchange")' in (
        package / "testnet_exchange.py").read_text()


@pytest.mark.parametrize("statement", [
    "INSERT INTO execution_nonces (environment, signer_address, last_nonce) "
    "VALUES ('MAINNET', '0x" + "1" * 40 + "', 1)",
    "INSERT INTO financial_worker_leases (environment, account_id, holder, "
    "acquired_at, heartbeat_at, expires_at) VALUES ('MAINNET', "
    "gen_random_uuid(), 'w', now(), now(), now())",
    "INSERT INTO execution_locks (lock_key, environment, execution_intent_id, "
    "account_id, asset, holder, acquired_at, expires_at) VALUES ('k', "
    "'MAINNET', gen_random_uuid(), gen_random_uuid(), 'BTC', 'w', now(), now())",
    "INSERT INTO testnet_accounts (environment, owner_id, testnet_master_address)"
    " VALUES ('MAINNET', 'o', '0x" + "2" * 40 + "')",
])
def test_database_refuses_mainnet_execution_state(engine, statement):
    with pytest.raises(IntegrityError):
        with engine.begin() as db:
            db.execute(text(statement))


# --- Sections 8, 9: credentials --------------------------------------------

KEY = "0x" + "ab" * 32


def test_testnet_key_never_shows_in_repr_logs_or_serialisation(caplog):
    key = credentials.load_testnet_agent_key({credentials.TESTNET_AGENT_KEY_ENV: KEY})
    assert KEY not in repr(key) and KEY not in str(key) and KEY not in f"{key}"
    import logging

    logging.getLogger("t").warning("key=%s", key)
    assert KEY not in caplog.text
    with pytest.raises(TypeError):
        json.dumps(key)
    with pytest.raises(TypeError):
        pickle.dumps(key)
    assert key.reveal_for_signing() == KEY


def test_testnet_key_absent_or_malformed():
    assert credentials.load_testnet_agent_key({}) is None
    with pytest.raises(credentials.CredentialError) as err:
        credentials.load_testnet_agent_key(
            {credentials.TESTNET_AGENT_KEY_ENV: "0xnot-a-key-secret"}
        )
    assert "secret" not in str(err.value)


def test_only_the_testnet_variable_is_read():
    env = {"HL_MAINNET_AGENT_PRIVATE_KEY": KEY, "PRIVATE_KEY": KEY}
    assert credentials.load_testnet_agent_key(env) is None


# --- Section 11: clock gate -------------------------------------------------


@pytest.mark.parametrize("event,status,allowed,safe_mode", [
    ("OPEN", "VERIFIED", True, False),
    ("INCREASE", "VERIFIED", True, False),
    ("OPEN", "WARNING", False, False),
    ("INCREASE", "CRITICAL", False, True),
    ("OPEN", "UNAVAILABLE", False, True),
    ("OPEN", None, False, True),
    ("REDUCE", "WARNING", True, False),
    ("FULL_CLOSE", "WARNING", True, False),
    ("RECOVERY_CLOSE", "VERIFIED", True, False),
    ("FULL_CLOSE", "CRITICAL", False, True),
    ("REDUCE", "UNAVAILABLE", False, True),
])
def test_clock_gate(event, status, allowed, safe_mode):
    decision = clock_gate.clock_gate(event, status)
    assert decision.allowed is allowed
    assert decision.safe_mode_required is safe_mode


def test_stale_clock_evidence_counts_as_unavailable(engine):
    with engine.begin() as db:
        db.execute(text("""
            INSERT INTO critical_evidence_checks
                (evidence_key, status, producer, checked_at, updated_at)
            VALUES ('clock', 'VERIFIED', 'test', :t, :t)
            ON CONFLICT (evidence_key) DO UPDATE SET
                status = 'VERIFIED', checked_at = :t, updated_at = :t
        """), {"t": NOW - timedelta(minutes=10)})
        assert clock_gate.current_clock_status(db, NOW) == "UNAVAILABLE"
        assert not clock_gate.clock_gate_now(db, "OPEN", NOW).allowed
        assert clock_gate.current_clock_status(
            db, NOW - timedelta(minutes=9)) == "VERIFIED"


# --- Section 12: nonce manager ----------------------------------------------


def test_nonce_is_unique_increasing_and_survives_clock_going_back(engine):
    signer = _addr(1)
    with engine.begin() as db:
        a = nonce.next_nonce(db, signer, 1_000)
        b = nonce.next_nonce(db, signer, 1_000)
        c = nonce.next_nonce(db, signer, 500)       # clock went backwards
        d = nonce.next_nonce(db, signer, 5_000)
    assert (a, b, c, d) == (1_000, 1_001, 1_002, 5_000)
    # Restart safety: a new connection continues from PostgreSQL state.
    with engine.begin() as db:
        assert nonce.next_nonce(db, signer, 10) == 5_001
    # Signer-specific state.
    with engine.begin() as db:
        assert nonce.next_nonce(db, _addr(2), 10) == 10


def test_nonce_concurrency_never_duplicates(engine):
    signer = _addr(3)
    results: list[int] = []
    lock = threading.Lock()

    def worker():
        for _ in range(25):
            with engine.begin() as db:
                value = nonce.next_nonce(db, signer, 42)
            with lock:
                results.append(value)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 200 and len(set(results)) == 200


def test_nonce_refuses_mainnet_and_bad_signer(engine):
    with engine.begin() as db:
        with pytest.raises(environment.EnvironmentViolation):
            nonce.next_nonce(db, _addr(1), 1, environment="MAINNET")
        with pytest.raises(ValueError):
            nonce.next_nonce(db, "0xabc", 1)


# --- Sections 13, 14: execution lock and single financial worker ------------


def test_execution_lock_prevents_two_workers_on_one_intent(engine):
    args = dict(execution_intent_id=uuid.uuid4(), account_id=uuid.uuid4(),
                asset="btc", copy_relationship_id=None)
    ttl = timedelta(seconds=30)
    with engine.begin() as db:
        assert locks.acquire_execution_lock(db, holder="w1", now=NOW, ttl=ttl, **args)
        assert not locks.acquire_execution_lock(db, holder="w2", now=NOW, ttl=ttl,
                                                **args)
        assert locks.acquire_execution_lock(db, holder="w1", now=NOW, ttl=ttl, **args)
        assert not locks.release_execution_lock(db, holder="w2", **args)
        # After expiry another worker may take it.
        later = NOW + timedelta(seconds=31)
        assert locks.acquire_execution_lock(db, holder="w2", now=later, ttl=ttl,
                                            **args)
        assert locks.release_execution_lock(db, holder="w2", **args)


def test_one_authoritative_financial_worker_per_account(engine):
    account = uuid.uuid4()
    ttl = timedelta(seconds=20)
    with engine.begin() as db:
        assert locks.acquire_worker_lease(db, account_id=account, holder="a",
                                          now=NOW, ttl=ttl)
        assert not locks.acquire_worker_lease(db, account_id=account, holder="b",
                                              now=NOW + timedelta(seconds=5), ttl=ttl)
        # Renewal keeps it.
        assert locks.acquire_worker_lease(db, account_id=account, holder="a",
                                          now=NOW + timedelta(seconds=15), ttl=ttl)
        assert not locks.acquire_worker_lease(db, account_id=account, holder="b",
                                              now=NOW + timedelta(seconds=30), ttl=ttl)
        assert locks.lease_holder(db, account, NOW + timedelta(seconds=30)) == "a"
        # Holder stopped renewing: takeover after expiry; passive watchdog sees it.
        takeover = NOW + timedelta(seconds=36)
        assert locks.lease_holder(db, account, takeover) is None
        assert locks.acquire_worker_lease(db, account_id=account, holder="b",
                                          now=takeover, ttl=ttl)
        assert locks.lease_holder(db, account, takeover) == "b"


def test_concurrent_lease_has_exactly_one_winner(engine):
    account = uuid.uuid4()
    wins: list[str] = []
    barrier = threading.Barrier(6)

    def contender(name):
        barrier.wait()
        with engine.begin() as db:
            if locks.acquire_worker_lease(db, account_id=account, holder=name,
                                          now=NOW, ttl=timedelta(seconds=20)):
                wins.append(name)

    threads = [threading.Thread(target=contender, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1


# --- Sections 15, 16: client order id and unknown order ---------------------


def _order(db, intent=None, event="OPEN"):
    return orders.register_order(
        db, execution_intent_id=intent or uuid.uuid4(), event_type=event,
        source_event_id=uuid.uuid4(), account_id=uuid.uuid4(), asset="eth",
        copy_relationship_id=uuid.uuid4())


def test_client_order_id_is_stable_and_well_formed():
    intent = uuid.uuid4()
    cloid = orders.client_order_id("TESTNET", intent)
    assert cloid == orders.client_order_id("TESTNET", intent)
    assert cloid != orders.client_order_id("TESTNET", uuid.uuid4())
    assert len(cloid) == 34 and cloid.startswith("0x")
    with pytest.raises(environment.EnvironmentViolation):
        orders.client_order_id("MAINNET", intent)


def test_register_order_is_idempotent_and_persists_identity(engine):
    intent = uuid.uuid4()
    with engine.begin() as db:
        first = _order(db, intent)
        again = _order(db, intent)
    assert first["order_id"] == again["order_id"]
    assert first["client_order_id"] == orders.client_order_id("TESTNET", intent)
    assert first["environment"] == "TESTNET" and first["status"] == "PREPARED"
    for key in ("execution_intent_id", "event_type", "source_event_id",
                "copy_relationship_id", "created_at"):
        assert first[key] is not None


def test_unknown_order_is_never_resent_blindly(engine):
    with engine.begin() as db:
        cloid = _order(db)["client_order_id"]
        orders.may_submit(db, cloid)
        orders.mark_unknown(db, cloid, "TIMEOUT", NOW)
        with pytest.raises(orders.OrderNotSubmittable):
            orders.may_submit(db, cloid)
        # Incomplete evidence: stays unknown, still not submittable.
        res = orders.resolve_unknown(
            db, cloid, orders.ExchangeEvidence("unknownOid", 0.0, None), NOW)
        assert res.status == orders.ORDER_STATUS_UNKNOWN and not res.retry_allowed
        with pytest.raises(orders.OrderNotSubmittable):
            orders.may_submit(db, cloid)
        # Contradictory evidence (no order but a fill): stays unknown.
        res = orders.resolve_unknown(
            db, cloid, orders.ExchangeEvidence("unknownOid", 0.5, True), NOW)
        assert res.status == orders.ORDER_STATUS_UNKNOWN
        # Non-execution confirmed: retry allowed with the same client order id.
        res = orders.resolve_unknown(
            db, cloid, orders.ExchangeEvidence("unknownOid", 0.0, False), NOW)
        assert res.status == orders.CONFIRMED_NOT_EXECUTED and res.retry_allowed
        orders.may_submit(db, cloid)
        audit = db.execute(text("""
            SELECT action, after_state FROM audit_events
            WHERE target = :c ORDER BY id
        """), {"c": cloid}).all()
    assert [a for a, _ in audit] == [
        "ORDER_STATUS_UNKNOWN"] + ["ORDER_STATUS_UNKNOWN_RESOLUTION"] * 3
    assert all(after["environment"] == "TESTNET" for _, after in audit)


@pytest.mark.parametrize("status,filled,expected", [
    ("filled", 1.0, "FILLED"),
    ("open", 0.4, "PARTIALLY_FILLED"),
    ("open", 0.0, "RESTING"),
    ("canceled", 0.0, "CANCELLED"),
    ("canceled", 0.2, "PARTIALLY_FILLED"),
    ("rejected", 0.0, "REJECTED"),
])
def test_executed_unknown_orders_are_never_retried(engine, status, filled, expected):
    with engine.begin() as db:
        cloid = _order(db)["client_order_id"]
        orders.mark_unknown(db, cloid, "LOST_RESPONSE", NOW)
        res = orders.resolve_unknown(
            db, cloid, orders.ExchangeEvidence(status, filled, filled > 0), NOW)
        assert res.status == expected and not res.retry_allowed
        with pytest.raises(orders.OrderNotSubmittable):
            orders.may_submit(db, cloid)


def test_unknown_requires_a_known_reason_and_timestamp(engine):
    with engine.begin() as db:
        cloid = _order(db)["client_order_id"]
        with pytest.raises(ValueError):
            orders.mark_unknown(db, cloid, "BECAUSE", NOW)
    with pytest.raises(IntegrityError):
        with engine.begin() as db:
            db.execute(text("UPDATE execution_orders SET status = "
                            "'ORDER_STATUS_UNKNOWN' WHERE client_order_id = :c"),
                       {"c": cloid})


# --- Sections 7, 8, 10: account identity and Agent Wallet lifecycle --------


def test_account_identity_is_separate_from_agent_wallet(engine):
    with engine.begin() as db:
        account = accounts.register_testnet_account(
            db, owner_id="owner-1", master_address="0x" + f"{10:040X}")
    with pytest.raises(DBAPIError, match="must not be an account address"):
        with engine.begin() as db:
            accounts.register_agent_wallet(db, account_id=account,
                                           agent_address=_addr(10))


def test_agent_wallet_is_never_reused_and_lifecycle_is_enforced(engine):
    with engine.begin() as db:
        account = accounts.register_testnet_account(
            db, owner_id="owner-2", master_address=_addr(20))
        agent = accounts.register_agent_wallet(db, account_id=account,
                                               agent_address=_addr(21))
        # One live agent per account.
    with pytest.raises(IntegrityError):
        with engine.begin() as db:
            accounts.register_agent_wallet(db, account_id=account,
                                           agent_address=_addr(22))
    with engine.begin() as db:
        accounts.set_agent_status(db, agent_wallet_id=agent, status="ACTIVE", now=NOW)
        accounts.set_agent_status(db, agent_wallet_id=agent, status="DEREGISTERED",
                                  now=NOW)
        with pytest.raises(accounts.AgentLifecycleError):
            accounts.set_agent_status(db, agent_wallet_id=agent, status="ACTIVE",
                                      now=NOW)
        with pytest.raises(accounts.AgentLifecycleError, match="new Agent Wallet"):
            accounts.register_agent_wallet(db, account_id=account,
                                           agent_address=_addr(21))
        # A new agent address is accepted once the old one is retired.
        accounts.register_agent_wallet(db, account_id=account,
                                       agent_address=_addr(22))
        audit = db.execute(text(
            "SELECT after_state FROM audit_events WHERE action LIKE 'TESTNET_%' "
            "ORDER BY id DESC LIMIT 5")).scalars().all()
    blob = json.dumps(audit)
    assert _addr(21) not in blob and _addr(20) not in blob  # suffixes only


@pytest.mark.parametrize("stored", [
    "ab" * 32,                 # wallet display without the 0x prefix
    "0X" + "ab" * 32,
    '"0x' + "ab" * 32 + '"',   # pasted with quotes
    "'" + "ab" * 32 + "'",
    "  0x" + "ab" * 32 + "\n",
])
def test_testnet_key_accepts_common_display_formats(stored):
    env = {credentials.TESTNET_AGENT_KEY_ENV: stored}
    key = credentials.load_testnet_agent_key(env)
    assert key.reveal_for_signing() == KEY


@pytest.mark.parametrize("stored,problem", [
    ("0x" + "ab" * 20, "looks_like_an_address"),
    ("0x" + "ab" * 31, "wrong_length"),
    ("0x" + "zz" * 32, "non_hex_characters"),
])
def test_malformed_key_error_names_the_problem_without_the_value(stored, problem):
    with pytest.raises(credentials.CredentialError) as err:
        credentials.load_testnet_agent_key({credentials.TESTNET_AGENT_KEY_ENV: stored})
    assert problem in str(err.value)
    assert stored not in str(err.value) and stored[2:12] not in str(err.value)
