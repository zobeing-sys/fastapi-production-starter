"""Prompt 4 batch 2: read-only Testnet Agent Wallet verification.

The Testnet ``/info`` transport is replaced by a fake: no test opens a
network connection, and no route or module can reach an exchange route.
"""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.execution import accounts, testnet_info
from app.execution.environment import TESTNET_INFO_URL
from app.main import create_app

MASTER = "0x" + "a1" * 20
AGENT = "0x" + "b2" * 20
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
FUTURE_MS = NOW_MS + 86_400_000
# The verify route reads the real clock, so its fake expiry must stay ahead.
FAR_FUTURE_MS = NOW_MS + 10 * 365 * 86_400_000


class FakeTestnet:
    """Answers userRole / extraAgents like Hyperliquid Testnet."""

    def __init__(self, role=None, agents=None, error=None):
        self.role = role if role is not None else {
            "role": "agent", "data": {"user": MASTER}}
        self.agents = agents if agents is not None else [
            {"name": "fomocopy", "address": AGENT, "validUntil": FUTURE_MS}]
        self.error = error
        self.calls = []

    def __call__(self, url, body):
        self.calls.append((url, body))
        if self.error:
            raise testnet_info.TestnetInfoError(self.error)
        return self.role if body["type"] == "userRole" else self.agents


def check(fake):
    return testnet_info.check_agent_approval(MASTER, AGENT, now_ms=NOW_MS,
                                             transport=fake)


# --- client and approval logic (no database) -------------------------------


def test_only_testnet_info_route_and_read_types_are_used():
    fake = FakeTestnet()
    assert check(fake).approved
    assert [url for url, _ in fake.calls] == [TESTNET_INFO_URL] * 2
    assert {b["type"] for _, b in fake.calls} == {"userRole", "extraAgents"}
    for forbidden in ("order", "cancel", "approveAgent", "withdraw3"):
        with pytest.raises(testnet_info.TestnetInfoError):
            testnet_info.post_testnet_info({"type": forbidden}, transport=fake)


@pytest.mark.parametrize("fake,expected", [
    (FakeTestnet(), "APPROVED"),
    (FakeTestnet(agents=[{"name": "x", "address": AGENT, "validUntil": None}]),
     "APPROVED"),
    (FakeTestnet(role={"role": "user"}), "NOT_AN_AGENT"),
    (FakeTestnet(role={"role": "missing"}), "NOT_AN_AGENT"),
    (FakeTestnet(role={"role": "agent", "data": {"user": "0x" + "c3" * 20}}),
     "WRONG_MASTER"),
    (FakeTestnet(agents=[]), "NOT_LISTED"),
    (FakeTestnet(agents=[{"name": "x", "address": AGENT,
                          "validUntil": NOW_MS - 1}]), "EXPIRED"),
    (FakeTestnet(error="URLError"), "UNVERIFIED"),
    (FakeTestnet(role=["not", "a", "dict"]), "UNVERIFIED"),
    (FakeTestnet(agents=[{"name": "x", "address": AGENT,
                          "validUntil": "soon"}]), "UNVERIFIED"),
])
def test_approval_needs_both_sources_to_agree(fake, expected):
    result = check(fake)
    assert result.verification == expected
    assert result.approved is (expected == "APPROVED")


def test_addresses_compare_case_insensitively():
    fake = FakeTestnet(
        role={"role": "agent", "data": {"user": MASTER.upper().replace("0X", "0x")}},
        agents=[{"name": "x", "address": AGENT.upper().replace("0X", "0x"),
                 "validUntil": FUTURE_MS}])
    assert check(fake).approved


def test_client_has_no_exchange_route_signer_or_key():
    tree = ast.parse(Path(testnet_info.__file__).read_text())
    tree.body = tree.body[1:]  # drop the module docstring
    code = ast.unparse(tree).lower()  # code only: comments are dropped
    for needle in ("exchange", "sign", "private", "api.hyperliquid.xyz",
                   "hl_testnet_agent_private_key", "credentials"):
        assert needle not in code, needle


# --- lifecycle on PostgreSQL ------------------------------------------------


@pytest.fixture
def engine(migrated_postgres):
    eng = create_engine_from_settings(migrated_postgres)
    with eng.begin() as db:
        db.execute(text("TRUNCATE testnet_agent_wallets, testnet_accounts CASCADE"))
    yield eng
    eng.dispose()


def _agent(engine):
    with engine.begin() as db:
        account = accounts.register_testnet_account(
            db, owner_id="owner", master_address=MASTER)
        return accounts.register_agent_wallet(db, account_id=account,
                                              agent_address=AGENT)


def _row(engine, agent):
    with engine.connect() as db:
        return db.execute(text(
            "SELECT status, last_verification, last_verified_at, "
            "exchange_valid_until FROM testnet_agent_wallets "
            "WHERE agent_wallet_id = :id"), {"id": agent}).one()


def _apply(engine, agent, fake, now=NOW):
    approval = testnet_info.check_agent_approval(
        MASTER, AGENT, now_ms=int(now.timestamp() * 1000), transport=fake)
    with engine.begin() as db:
        return accounts.apply_agent_verification(
            db, agent_wallet_id=agent, approval=approval, now=now)


def test_unverified_never_activates_and_approval_does(engine):
    agent = _agent(engine)
    assert _apply(engine, agent, FakeTestnet(error="TimeoutError")) == "PENDING"
    assert _row(engine, agent).last_verification == "UNVERIFIED"
    assert _apply(engine, agent, FakeTestnet(agents=[])) == "PENDING"
    assert _apply(engine, agent, FakeTestnet()) == "ACTIVE"
    row = _row(engine, agent)
    assert row.last_verification == "APPROVED" and row.last_verified_at == NOW
    assert row.exchange_valid_until == datetime.fromtimestamp(
        FUTURE_MS / 1000, tz=UTC)


def test_active_agent_is_retired_when_exchange_removes_or_expires_it(engine):
    agent = _agent(engine)
    _apply(engine, agent, FakeTestnet())
    # A lost response leaves an ACTIVE agent alone.
    assert _apply(engine, agent, FakeTestnet(error="URLError")) == "ACTIVE"
    later = NOW + timedelta(days=2)
    assert _apply(engine, agent, FakeTestnet(), now=later) == "EXPIRED"
    # Retired for ever: re-verification cannot revive it, and the address
    # can never be registered again.
    assert _apply(engine, agent, FakeTestnet()) == "EXPIRED"
    with engine.begin() as db:
        account = db.execute(text("SELECT account_id FROM testnet_accounts")
                             ).scalar_one()
        with pytest.raises(accounts.AgentLifecycleError):
            accounts.register_agent_wallet(db, account_id=account,
                                           agent_address=AGENT)


def test_deregistered_on_the_exchange(engine):
    agent = _agent(engine)
    _apply(engine, agent, FakeTestnet())
    assert _apply(engine, agent, FakeTestnet(agents=[])) == "DEREGISTERED"


def test_verification_is_audited_without_addresses(engine):
    agent = _agent(engine)
    _apply(engine, agent, FakeTestnet())
    with engine.connect() as db:
        audit = db.execute(text(
            "SELECT action, after_state::text FROM audit_events "
            "WHERE target = :t ORDER BY id"), {"t": str(agent)}).all()
    assert [a for a, _ in audit] == [
        "TESTNET_AGENT_WALLET_REGISTERED", "TESTNET_AGENT_WALLET_VERIFIED",
        "TESTNET_AGENT_WALLET_STATUS"]
    assert all(MASTER not in body and AGENT not in body for _, body in audit)


# --- routes -----------------------------------------------------------------


@pytest.fixture
def api(migrated_postgres, engine):
    app = create_app(migrated_postgres)
    with TestClient(app) as client:
        client.headers["X-Service-Token"] = migrated_postgres.backend_service_token
        yield app, client


def test_routes_require_the_service_token(api):
    _, client = api
    assert client.get("/service/testnet/accounts",
                      headers={"X-Service-Token": "wrong"}).status_code in (401, 403)


def test_register_verify_and_list(api):
    app, client = api
    created = client.post("/service/testnet/accounts", json={
        "owner_id": "owner", "master_address": MASTER, "agent_address": AGENT})
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "PENDING" and body["environment"] == "TESTNET"

    app.state.testnet_info_transport = FakeTestnet(agents=[
        {"name": "fomocopy", "address": AGENT, "validUntil": FAR_FUTURE_MS}])
    verified = client.post(
        f"/service/testnet/agents/{body['agent_wallet_id']}/verify").json()
    assert verified["verification"] == "APPROVED"
    assert verified["status"] == "ACTIVE"
    assert verified["notice"] == "TESTNET - NO REAL MAINNET FUNDS"

    listing = client.get("/service/testnet/accounts").json()
    assert listing["testnet_execution_enabled"] is False
    assert listing["accounts"][0]["status"] == "ACTIVE"
    assert listing["accounts"][0]["testnet_master_address"] == MASTER


def test_register_refuses_same_address_and_reuse(api):
    _, client = api
    same = client.post("/service/testnet/accounts", json={
        "owner_id": "o", "master_address": MASTER, "agent_address": MASTER})
    assert same.status_code == 409
    ok = client.post("/service/testnet/accounts", json={
        "owner_id": "o", "master_address": MASTER, "agent_address": AGENT})
    assert ok.status_code == 201
    again = client.post("/service/testnet/accounts", json={
        "owner_id": "o", "master_address": "0x" + "d4" * 20,
        "agent_address": AGENT})
    assert again.status_code == 409


def test_routes_never_accept_private_material(api):
    _, client = api
    response = client.post("/service/testnet/accounts", json={
        "owner_id": "o", "master_address": MASTER,
        "agent_address": "0x" + "ab" * 32})  # a 32-byte key, not an address
    assert response.status_code == 422


def test_unknown_agent_is_404(api):
    _, client = api
    assert client.post(
        f"/service/testnet/agents/{uuid.uuid4()}/verify").status_code == 404
