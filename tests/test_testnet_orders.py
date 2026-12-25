"""Prompt 4 batch 3: Testnet signer and order path, simulated.

The exchange transport is always a fake: no test opens a network connection.
Signatures are checked against vectors produced by the official Hyperliquid
Python SDK (hyperliquid-python-sdk 0.24.1, ``sign_l1_action`` with
``is_mainnet=False``) for a public test key.
"""

from __future__ import annotations

import ast
import pickle
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.session import create_engine_from_settings
from app.execution import (
    environment,
    locks,
    order_wire,
    orders,
    testnet_exchange,
)

# Aliased so pytest does not collect them as tests (their names start with
# "test"/"Test").
from app.execution.credentials import TestnetAgentKey as AgentKey
from app.execution.order_wire import AssetSpec
from app.execution.testnet_signer import TestnetSigner as Signer
from app.execution.testnet_signer import recover_testnet_signer as recover
from app.execution.testnet_signer import testnet_action_hash as action_hash_of

# Public test key from the Hyperliquid SDK test suite; never a real wallet.
TEST_KEY = "0x0123456789012345678901234567890123456789012345678901234567890123"
TEST_SIGNER = "0x14791697260e4c9a71f18484c9f997b308e59325"
CLOID = "0x1234567890abcdef1234567890abcdef"
ETH = AssetSpec(index=4, name="ETH", sz_decimals=4)
BTC = AssetSpec(index=0, name="BTC", sz_decimals=5)

SDK_VECTORS = [
    (
        {"type": "order", "orders": [{
            "a": 4, "b": True, "p": "1670.1", "s": "0.0147", "r": False,
            "t": {"limit": {"tif": "Ioc"}}, "c": CLOID}], "grouping": "na"},
        1700000000000,
        "0x511a3f13c0a71f90b55661c0ad22f0834507e70fbc74ce2872352fa48f48cdd2",
        {"r": "0xb7ba9b7596a1e10d0731329f340c8632fb9823ee1dd76cf1dc495f23e381e6db",
         "s": "0xe5e4344799a6e709184cee000afeacd09346865cac9479480925fec0984a8f9",
         "v": 28},
        "0x3f3b7c2b227e95ac3e692089c290cecd5dfd3fd3d6683afb055e4e62d73bdb41",
    ),
    (
        {"type": "order", "orders": [{
            "a": 0, "b": False, "p": "100000", "s": "0.001", "r": True,
            "t": {"limit": {"tif": "Gtc"}}}], "grouping": "na"},
        1700000000123,
        "0xc3d1932177c418f9a2cc20d4b20f8fe402f963856a9e73de4fa378e32e1077f6",
        {"r": "0xfdeeb43e116f7e2f4970df4e63c594d1003bc7fec38d2e2cb65eafc60630f96",
         "s": "0x59aa83aa5cfec288ac6c7d12f6b1cbd11b386d015ef7d5512815246393a42d0e",
         "v": 28},
        "0x5cadeac8a4a7c9cbc4511ee20c8354b13ef9a8f2b72b6d5c2928cc7974743663",
    ),
]

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
TABLES = (
    "execution_orders", "financial_worker_leases", "execution_locks",
    "execution_nonces", "testnet_agent_wallets", "testnet_accounts",
)
FLAG_ON = {testnet_exchange.SUBMISSION_FLAG_ENV: "true"}
HOLDER = "worker-a"
EXECUTION = Path(environment.__file__).parent


@pytest.fixture
def signer():
    return Signer(AgentKey(TEST_KEY))


# --- signing (no database) ---------------------------------------------------


@pytest.mark.parametrize("action,nonce,digest,signature,mainnet_r", SDK_VECTORS)
def test_signatures_match_the_official_sdk_for_testnet(
        signer, action, nonce, digest, signature, mainnet_r):
    assert signer.address == TEST_SIGNER
    produced, action_hash = signer.sign_testnet_action(action, nonce)
    assert action_hash == digest
    assert "0x" + action_hash_of(action, nonce).hex() == digest
    assert produced == signature
    # The Mainnet signature of the same action is a different one; this
    # signer can never produce it.
    assert produced["r"] != mainnet_r
    assert recover(action, nonce, produced) == TEST_SIGNER


def test_signer_never_shows_or_serialises_the_key(signer):
    for shown in (repr(signer), str(signer), f"{signer}"):
        assert TEST_KEY[2:] not in shown and "0123456789" not in shown
    with pytest.raises(TypeError):
        pickle.dumps(signer)
    with pytest.raises(AttributeError):
        signer.address = "0x" + "00" * 20
    with pytest.raises(TypeError):
        Signer(TEST_KEY)


def test_signer_has_no_mainnet_source_or_vault():
    source = (EXECUTION / "testnet_signer.py").read_text()
    tree = ast.parse(source)
    strings = {node.value for node in ast.walk(tree)
               if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert "b" in strings and "a" not in strings
    assert "is_mainnet" not in source and "vault" not in source.split('"""')[2]


@pytest.mark.parametrize("nonce", [0, -1, 1.5])
def test_action_hash_refuses_bad_nonce(nonce):
    with pytest.raises(ValueError):
        action_hash_of({"type": "order"}, nonce)


# --- order wire (no database) ----------------------------------------------


def test_built_order_matches_the_sdk_wire_and_is_always_ioc():
    order = order_wire.build_order("OPEN", asset=ETH, is_buy=True,
                                   size=D("0.01479"), limit_price=D("1670.1"),
                                   cloid=CLOID)
    assert order.size == D("0.0147")            # rounded down to szDecimals
    assert order_wire.order_action(order) == SDK_VECTORS[0][0]


@pytest.mark.parametrize("event,reduce_only", [
    ("OPEN", False), ("INCREASE", False), ("REDUCE", True),
    ("FULL_CLOSE", True), ("RECOVERY_CLOSE", True),
])
def test_reduce_only_follows_the_event_type(event, reduce_only):
    order = order_wire.build_order(event, asset=BTC, is_buy=False,
                                   size=D("0.001"), limit_price=D("100000"),
                                   cloid=CLOID)
    assert order.reduce_only is reduce_only


@pytest.mark.parametrize("kwargs", [
    {"event_type": "REVERSAL"},
    {"event_type": "TRANSFER"},
    {"cloid": "0x1234"},
    {"size": D("0.000001")},                   # rounds to zero
    {"limit_price": D("1670.12")},              # 6 significant figures
])
def test_build_order_refuses_what_it_cannot_send_exactly(kwargs):
    args = {"event_type": "OPEN", "asset": ETH, "is_buy": True,
            "size": D("0.01"), "limit_price": D("1670.1"), "cloid": CLOID}
    args.update(kwargs)
    event = args.pop("event_type")
    with pytest.raises(order_wire.OrderWireError):
        order_wire.build_order(event, **args)


@pytest.mark.parametrize("value,wire", [
    (D("1670.10"), "1670.1"), (D("100000"), "100000"), (D("0.00000001"),
                                                         "0.00000001"),
    (D("-0"), "0"), (D("95E3"), "95000"),
])
def test_decimal_to_wire(value, wire):
    assert order_wire.decimal_to_wire(value) == wire


@pytest.mark.parametrize("value", [D("0.000000001"), D("NaN"), D("Infinity"),
                                   1.5])
def test_decimal_to_wire_refuses_rounding_and_non_decimals(value):
    with pytest.raises(order_wire.OrderWireError):
        order_wire.decimal_to_wire(value)


def test_price_rounding_and_aggressive_ioc_price():
    assert order_wire.round_price(D("1670.123"), 4) == D("1670.1")
    assert order_wire.round_price(D("0.000123456"), 0) == D("0.000123")
    assert order_wire.aggressive_limit_price(
        D("100000"), is_buy=False, slippage=D("0.05"), sz_decimals=5) == D("95000")
    assert order_wire.aggressive_limit_price(
        D("1670.1"), is_buy=True, slippage=D("0.01"), sz_decimals=4) == D("1686.8")
    for slippage in (D("0"), D("0.5"), D("-0.1")):
        with pytest.raises(order_wire.OrderWireError):
            order_wire.aggressive_limit_price(D("1"), is_buy=True,
                                              slippage=slippage, sz_decimals=0)


# --- exchange answers (no database) ---------------------------------------


def _ok(entry):
    return {"status": "ok", "response": {"type": "order",
                                         "data": {"statuses": [entry]}}}


@pytest.mark.parametrize("answer,status", [
    (_ok({"filled": {"totalSz": "0.0147", "avgPx": "1670.0", "oid": 7}}),
     "FILLED"),
    (_ok({"filled": {"totalSz": "0.01", "avgPx": "1670.0", "oid": 7}}),
     "PARTIALLY_FILLED"),
    (_ok({"resting": {"oid": 8}}), "RESTING"),
    (_ok({"error": "Order could not immediately match against any resting "
                   "orders."}), "REJECTED"),
    ({"status": "err", "response": "User or API Wallet does not exist."},
     "REJECTED"),
    (_ok({"filled": {"totalSz": "x", "oid": 7}}), "ORDER_STATUS_UNKNOWN"),
    (_ok({"filled": {"totalSz": "0.0147", "oid": "7"}}), "ORDER_STATUS_UNKNOWN"),
    (_ok({"waiting": {}}), "ORDER_STATUS_UNKNOWN"),
    ({"status": "ok", "response": {"type": "cancel"}}, "ORDER_STATUS_UNKNOWN"),
    ({"status": "ok"}, "ORDER_STATUS_UNKNOWN"),
    ("<html>bad gateway</html>", "ORDER_STATUS_UNKNOWN"),
    (None, "ORDER_STATUS_UNKNOWN"),
])
def test_exchange_answers_are_classified_conservatively(answer, status):
    result, detail = testnet_exchange.classify_exchange_answer(answer,
                                                               D("0.0147"))
    assert result == status
    assert "signature" not in detail


def test_submission_flag_must_be_exactly_true():
    assert not testnet_exchange.submission_flag_enabled({})
    for value in ("1", "yes", "TRUE", "True", " false"):
        assert not testnet_exchange.submission_flag_enabled(
            {testnet_exchange.SUBMISSION_FLAG_ENV: value})
    assert testnet_exchange.submission_flag_enabled(FLAG_ON)


# --- full path on PostgreSQL with a fake exchange --------------------------


class FakeExchange:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def __call__(self, url, body):
        self.calls.append((url, body))
        if self.error:
            raise testnet_exchange.ExchangeTransportError(self.error)
        return self.answer


class World:
    def __init__(self, engine):
        self.engine = engine
        self.intent = uuid.uuid4()
        with engine.begin() as db:
            self.account = db.execute(text("""
                INSERT INTO testnet_accounts (owner_id, testnet_master_address)
                VALUES ('owner-1', :m) RETURNING account_id
            """), {"m": "0x" + "a1" * 20}).scalar_one()
            db.execute(text("""
                INSERT INTO testnet_agent_wallets
                    (account_id, testnet_agent_address, status,
                     last_verification, last_verified_at)
                VALUES (:a, :agent, 'ACTIVE', 'APPROVED', :now)
            """), {"a": self.account, "agent": TEST_SIGNER, "now": NOW})
            db.execute(text("""
                INSERT INTO critical_evidence_checks
                    (evidence_key, status, producer, checked_at, updated_at)
                VALUES ('clock', 'VERIFIED', 'test', :t, :t)
                ON CONFLICT (evidence_key) DO UPDATE SET
                    status = 'VERIFIED', checked_at = :t, updated_at = :t
            """), {"t": NOW})
            db.execute(text(
                "UPDATE execution_environments SET execution_enabled = true "
                "WHERE environment = 'TESTNET'"))
            row = orders.register_order(
                db, execution_intent_id=self.intent, event_type="OPEN",
                source_event_id=uuid.uuid4(), account_id=self.account,
                asset="ETH", copy_relationship_id=None)
            self.cloid = row["client_order_id"]
            assert locks.acquire_worker_lease(db, account_id=self.account,
                                              holder=HOLDER, now=NOW,
                                              ttl=timedelta(minutes=5))

    def order(self, event="OPEN", **kwargs):
        args = {"asset": ETH, "is_buy": True, "size": D("0.0147"),
                "limit_price": D("1670.1"), "cloid": self.cloid}
        args.update(kwargs)
        return order_wire.build_order(event, **args)

    def submit(self, signer, transport, *, environ=FLAG_ON, order=None,
               holder=HOLDER):
        return testnet_exchange.submit_testnet_order(
            self.engine, order=order or self.order(), signer=signer,
            holder=holder, clock=lambda: NOW, transport=transport,
            environ=environ)

    def row(self):
        with self.engine.connect() as db:
            return db.execute(text(
                "SELECT * FROM execution_orders WHERE client_order_id = :c"),
                {"c": self.cloid}).mappings().one()

    def audits(self):
        with self.engine.connect() as db:
            return db.execute(text(
                "SELECT action, after_state FROM audit_events WHERE target = :c "
                "ORDER BY id"), {"c": self.cloid}).all()


@pytest.fixture
def world(migrated_postgres):
    eng = create_engine_from_settings(migrated_postgres)
    with eng.begin() as db:
        db.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    yield World(eng)
    with eng.begin() as db:
        db.execute(text(
            "UPDATE execution_environments SET execution_enabled = false "
            "WHERE environment = 'TESTNET'"))
    eng.dispose()


def test_filled_order_goes_to_the_testnet_exchange_route_only(world, signer):
    fake = FakeExchange(_ok({"filled": {"totalSz": "0.0147", "avgPx": "1670.0",
                                        "oid": 77}}))
    assert world.submit(signer, fake) == "FILLED"
    [(url, body)] = fake.calls
    assert url == "https://api.hyperliquid-testnet.xyz/exchange"
    assert body["action"] == order_wire.order_action(world.order())
    assert body["vaultAddress"] is None and "expiresAfter" not in body
    assert recover(body["action"], body["nonce"],
                                  body["signature"]) == TEST_SIGNER
    row = world.row()
    assert row["status"] == "FILLED" and row["exchange_oid"] == 77
    assert row["nonce"] == body["nonce"] == int(NOW.timestamp() * 1000)
    assert row["signer_address"] == TEST_SIGNER
    assert row["action_hash"] == "0x" + action_hash_of(
        body["action"], body["nonce"]).hex()
    assert row["exchange_detail"]["total_size"] == "0.0147"
    actions = [a for a, _ in world.audits()]
    assert actions == ["TESTNET_ORDER_SUBMITTED", "TESTNET_ORDER_RESULT"]
    with world.engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM execution_locks")
                          ).scalar_one() == 0


def test_nothing_in_the_database_or_audit_holds_the_signature(world, signer):
    fake = FakeExchange(_ok({"resting": {"oid": 5}}))
    world.submit(signer, fake)
    signature = fake.calls[0][1]["signature"]
    stored = str(dict(world.row())) + str(world.audits())
    for part in (signature["r"], signature["s"], TEST_KEY[2:]):
        assert part[2:] not in stored


@pytest.mark.parametrize("change,reason", [
    ("flag_off", "submission_flag_off"),
    ("agent_unverified", "agent_not_approved"),
    ("agent_other", "agent_not_approved"),
    ("lease_other", "worker_lease_not_held"),
    ("clock_critical", "clock_clock_unsafe"),
    ("asset", "asset_mismatch"),
    ("reduce_only", "reduce_only_mismatch"),
])
def test_every_gate_blocks_before_anything_is_signed_or_sent(
        world, signer, change, reason):
    environ, order, holder = FLAG_ON, None, HOLDER
    with world.engine.begin() as db:
        if change == "flag_off":
            environ = {}
        elif change == "agent_unverified":
            db.execute(text("UPDATE testnet_agent_wallets "
                            "SET last_verification = 'UNVERIFIED'"))
        elif change == "agent_other":
            db.execute(text("UPDATE testnet_agent_wallets "
                            "SET testnet_agent_address = :a"),
                       {"a": "0x" + "c3" * 20})
        elif change == "lease_other":
            holder = "worker-b"
        elif change == "clock_critical":
            db.execute(text("UPDATE critical_evidence_checks SET status = "
                            "'CRITICAL' WHERE evidence_key = 'clock'"))
        elif change == "asset":
            order = world.order(asset=AssetSpec(index=0, name="BTC",
                                                sz_decimals=4))
        elif change == "reduce_only":
            order = world.order("REDUCE")
    fake = FakeExchange(_ok({"resting": {"oid": 1}}))
    with pytest.raises(testnet_exchange.SubmissionBlocked) as blocked:
        world.submit(signer, fake, environ=environ, order=order, holder=holder)
    assert blocked.value.reason == reason
    assert fake.calls == []
    row = world.row()
    assert row["status"] == "PREPARED" and row["nonce"] is None
    with world.engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM execution_nonces")
                          ).scalar_one() == 0


def test_testnet_disabled_by_operator_blocks(world, signer):
    with world.engine.begin() as db:
        db.execute(text("UPDATE execution_environments SET execution_enabled "
                        "= false WHERE environment = 'TESTNET'"))
    fake = FakeExchange(_ok({"resting": {"oid": 1}}))
    with pytest.raises(environment.ExecutionDisabled):
        world.submit(signer, fake)
    assert fake.calls == [] and world.row()["status"] == "PREPARED"


def test_a_busy_execution_lock_blocks(world, signer):
    with world.engine.begin() as db:
        assert locks.acquire_execution_lock(
            db, execution_intent_id=world.intent, account_id=world.account,
            asset="ETH", copy_relationship_id=None, holder="someone-else",
            now=NOW, ttl=timedelta(minutes=1))
    fake = FakeExchange(_ok({"resting": {"oid": 1}}))
    with pytest.raises(testnet_exchange.SubmissionBlocked, match="lock_busy"):
        world.submit(signer, fake)
    assert fake.calls == []


@pytest.mark.parametrize("error", ["TIMEOUT", "CONNECTION_RESET",
                                   "LOST_RESPONSE", "UNCERTAIN_RESPONSE"])
def test_transport_failure_makes_the_order_unknown_and_never_resent(
        world, signer, error):
    fake = FakeExchange(error=error)
    assert world.submit(signer, fake) == orders.ORDER_STATUS_UNKNOWN
    row = world.row()
    assert row["status"] == "ORDER_STATUS_UNKNOWN"
    assert row["unknown_reason"] == error and row["nonce"] is not None
    again = FakeExchange(_ok({"resting": {"oid": 1}}))
    with pytest.raises(orders.OrderNotSubmittable):
        world.submit(signer, again)
    assert again.calls == []


def test_unreadable_answer_makes_the_order_unknown(world, signer):
    fake = FakeExchange("<html>502</html>")
    assert world.submit(signer, fake) == orders.ORDER_STATUS_UNKNOWN
    assert world.row()["unknown_reason"] == "UNCERTAIN_RESPONSE"


def test_rejected_order_is_final_and_cannot_be_resent(world, signer):
    fake = FakeExchange(_ok({"error": "Insufficient margin to place order."}))
    assert world.submit(signer, fake) == "REJECTED"
    assert world.row()["exchange_detail"]["error"].startswith("Insufficient")
    with pytest.raises(orders.OrderNotSubmittable):
        world.submit(signer, FakeExchange(_ok({"resting": {"oid": 1}})))


def test_confirmed_non_execution_allows_one_new_signed_attempt(world, signer):
    world.submit(signer, FakeExchange(error="TIMEOUT"))
    first_nonce = world.row()["nonce"]
    with world.engine.begin() as db:
        orders.resolve_unknown(db, world.cloid, orders.ExchangeEvidence(
            order_status="unknownOid", filled_size=0, position_changed=False),
            NOW)
    fake = FakeExchange(_ok({"filled": {"totalSz": "0.0147", "avgPx": "1670",
                                        "oid": 9}}))
    assert world.submit(signer, fake) == "FILLED"
    body = fake.calls[0][1]
    assert body["action"]["orders"][0]["c"] == world.cloid   # same client id
    assert body["nonce"] > first_nonce                        # new nonce


def test_submission_evidence_is_enforced_by_the_database(world):
    with pytest.raises(IntegrityError, match="submission_evidence"):
        with world.engine.begin() as db:
            db.execute(text("UPDATE execution_orders SET status = 'SUBMITTED' "
                            "WHERE client_order_id = :c"), {"c": world.cloid})


# --- static guarantees -----------------------------------------------------


def test_order_path_is_confined_to_the_testnet_modules():
    app = EXECUTION.parent
    for path in app.rglob("*.py"):
        source = path.read_text()
        if path.parent == app / "trend_trial":
            # The owner's real-money trend trial: its own signer, never the
            # Testnet order path.
            for needle in ("testnet_exchange", "testnet_signer",
                           "submit_testnet_order"):
                assert needle not in source, (path, needle)
            if path.name != "signer.py":
                assert "eth_account" not in source, path.name
            continue
        if path.parent != EXECUTION:
            for needle in ("testnet_exchange", "testnet_signer",
                           "submit_testnet_order", "eth_account"):
                assert needle not in source, (path, needle)
            continue
        if path.name not in ("testnet_signer.py",):
            assert "eth_account" not in source, path.name
        if path.name not in ("testnet_exchange.py",):
            assert 'testnet_endpoint("exchange")' not in source, path.name
        if path.name not in ("testnet_exchange.py", "testnet_info.py"):
            assert "urllib.request" not in source, path.name
        assert "api.hyperliquid.xyz" not in source, path.name


def test_only_the_manual_order_module_can_submit_testnet_orders():
    # Batch 4: one deliberate caller, the manual single-order module. No
    # worker, pipeline or other route may call the order path.
    app = EXECUTION.parent
    callers = [p.relative_to(app).as_posix() for p in app.rglob("*.py")
               if "submit_testnet_order" in p.read_text()
               and p.name != "testnet_exchange.py"]
    assert callers == ["execution/manual_orders.py"]
