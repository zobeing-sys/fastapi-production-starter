"""The owner's withdrawal wallet: registered, verified from a test deposit
receipt on Arbitrum, never changed silently, and nothing moves money."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.api.routes.withdrawal_wallet import router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings
from app.withdrawal import arbitrum_rpc
from app.withdrawal import beneficiaries as wallets
from app.withdrawal.health import withdrawal_health
from tests.test_watchlist_api_bridge import (
    TEST_SIGNING_SECRET,
    encode_body,
    signed_headers,
)

OWNER = "wallet-owner-1"
ADDRESS = "0x" + "ab12" * 10
CHECKSUMMED = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"
TX = "0x" + "c3" * 32
TX2 = "0x" + "d4" * 32
TABLES = ("provider_webhook_events", "withdrawal_events",
          "withdrawal_capital_holds", "withdrawals", "withdrawal_quotes",
          "beneficiaries", "provider_routes", "offramp_providers")


def usdc_log(to: str, micro_usdc: int, token=wallets.ARBITRUM_USDC) -> dict:
    return {"address": token,
            "topics": [wallets.TRANSFER_TOPIC, "0x" + "0" * 24 + "11" * 20,
                       "0x" + "0" * 24 + to[2:]],
            "data": hex(micro_usdc)}


class FakeArbitrum:
    def __init__(self, receipts=None, chain=arbitrum_rpc.CHAIN_ID, fail=False):
        self.receipts = receipts or {}
        self.chain = chain
        self.fail = fail
        self.calls = []

    def __call__(self, method, params):
        self.calls.append(method)
        if self.fail:
            raise arbitrum_rpc.ArbitrumRpcError("URLError")
        if method == "eth_chainId":
            return hex(self.chain)
        return self.receipts.get(params[0])


def ok_receipt(to=ADDRESS, micro=2_000_000, **kw):
    return {"status": "0x1", "logs": [usdc_log(to, micro, **kw)]}


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ", ".join(TABLES) + " CASCADE"))
    yield engine
    engine.dispose()


def reg(**kw):
    base = dict(owner_id=OWNER, address=ADDRESS, custody="EXCHANGE_ACCOUNT",
                label="Binance", confirm_last4=ADDRESS[-4:])
    return wallets.Registration(**{**base, **kw})


# --- address rules -----------------------------------------------------------


def test_address_is_normalized_and_typos_are_caught():
    assert wallets.normalize_address(ADDRESS.upper().replace("0X", "0x")) \
        == ADDRESS
    assert wallets.normalize_address(CHECKSUMMED) == CHECKSUMMED.lower()
    typo = CHECKSUMMED[:3] + CHECKSUMMED[3].swapcase() + CHECKSUMMED[4:]
    for bad, reason in [(typo, "address_checksum_mismatch"),
                        ("0x123", "not_a_public_address"),
                        ("0x" + "0" * 40, "not_a_public_address"),
                        ("ab" * 21, "not_a_public_address")]:
        with pytest.raises(wallets.DestinationRefused) as exc:
            wallets.normalize_address(bad)
        assert exc.value.reason == reason
    assert wallets.mask(ADDRESS) == "0xab12…ab12"


def test_receipt_must_be_native_usdc_to_this_exact_wallet():
    assert wallets.usdc_received(ok_receipt(), ADDRESS) == 2
    cases = [
        (None, "transaction_not_found"),
        ({"status": "0x0", "logs": [usdc_log(ADDRESS, 1)]},
         "transaction_failed"),
        (ok_receipt(to="0x" + "99" * 20), "no_usdc_sent_to_this_wallet"),
        (ok_receipt(token="0x" + "77" * 20), "no_usdc_sent_to_this_wallet"),
    ]
    for receipt, reason in cases:
        with pytest.raises(wallets.DestinationRefused) as exc:
            wallets.usdc_received(receipt, ADDRESS)
        assert exc.value.reason == reason


def test_arbitrum_client_sends_a_named_agent(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"jsonrpc":"2.0","id":1,"result":"0xa4b1"}'

    def fake_urlopen(request, timeout):
        seen["agent"] = request.get_header("User-agent")
        return Response()

    monkeypatch.setattr(arbitrum_rpc, "urlopen", fake_urlopen)
    rpc = arbitrum_rpc.http_transport({})
    assert arbitrum_rpc.chain_id(rpc) == arbitrum_rpc.CHAIN_ID
    assert seen["agent"] and "urllib" not in seen["agent"].lower()


def test_arbitrum_client_only_reads():
    rpc = arbitrum_rpc.http_transport({"ARBITRUM_RPC_URL": "http://127.0.0.1:9"})
    with pytest.raises(arbitrum_rpc.ArbitrumRpcError, match="not allowed"):
        rpc("eth_sendRawTransaction", ["0x00"])
    assert arbitrum_rpc.READ_METHODS == {"eth_chainId",
                                         "eth_getTransactionReceipt"}


# --- registration and verification -------------------------------------------


def test_register_is_unverified_masked_audited_and_idempotent(db):
    with db.begin() as c:
        wallet, created = wallets.register(c, reg())
        again, created_again = wallets.register(c, reg())
    assert created and not created_again
    assert again["beneficiary_id"] == wallet["beneficiary_id"]
    assert wallet["state"] == "UNVERIFIED"
    assert wallet["masked_destination"] == "0xab12…ab12"
    assert wallet["custody"] == "EXCHANGE_ACCOUNT"
    assert ADDRESS not in str(wallet)
    with db.connect() as c:
        actions = [r.action for r in c.execute(text(
            "SELECT action FROM audit_events WHERE target = :t ORDER BY id"),
            {"t": f"owner:{OWNER}"})]
    assert actions[-1] == "OWNER_WALLET_REGISTERED"


def test_wrong_confirmation_is_refused(db):
    with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
        wallets.register(c, reg(confirm_last4="0000"))
    assert exc.value.reason == "confirmation_does_not_match_address"


def test_a_wallet_is_never_replaced_silently(db):
    other = "0x" + "cd34" * 10
    with db.begin() as c:
        first, _ = wallets.register(c, reg())
    with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
        wallets.register(c, reg(address=other, confirm_last4=other[-4:]))
    assert exc.value.conflict
    with db.begin() as c:
        second, created = wallets.register(
            c, reg(address=other, confirm_last4=other[-4:],
                   replace_existing=True))
        states = dict(c.execute(text(
            "SELECT destination_reference, state FROM beneficiaries "
            "WHERE owner_id = :o"), {"o": OWNER}).all())
    assert created and second["state"] == "UNVERIFIED"
    assert states == {ADDRESS: "DISABLED", other: "UNVERIFIED"}


def test_database_allows_one_live_wallet_per_owner_and_network(db):
    with db.begin() as c:
        wallets.register(c, reg())
    with pytest.raises(IntegrityError), db.begin() as c:
        c.execute(text("""
            INSERT INTO beneficiaries (owner_id, destination_type, network,
                destination_reference, masked_destination)
            VALUES (:o, 'OWNER_WALLET', 'arbitrum', :a, 'x')
        """), {"o": OWNER, "a": "0x" + "ef" * 20})


def test_verify_needs_the_receipt_and_the_owner_confirmation(db):
    with db.begin() as c:
        wallet, _ = wallets.register(c, reg())
    bid = wallet["beneficiary_id"]
    rpc = FakeArbitrum({TX: ok_receipt()})
    with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
        wallets.verify(c, OWNER, bid, tx_hash=TX, received_confirmed=False,
                       rpc=rpc)
    assert exc.value.reason == "owner_must_confirm_receipt"
    with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
        wallets.verify(c, OWNER, bid, tx_hash=TX2, received_confirmed=True,
                       rpc=rpc)
    assert exc.value.reason == "transaction_not_found"
    with db.begin() as c:
        verified = wallets.verify(c, OWNER, bid, tx_hash=TX,
                                  received_confirmed=True, rpc=rpc)
        evidence = c.execute(text(
            "SELECT verification_evidence FROM beneficiaries "
            "WHERE beneficiary_id = :b"), {"b": bid}).scalar_one()
    assert verified["state"] == "VERIFIED" and verified["verified_at"]
    assert evidence["amount"] == "2" and evidence["tx_hash"] == TX
    assert evidence["owner_confirmed_credit"] is True


def test_verify_refuses_other_chains_unreachable_rpc_and_reused_receipts(db):
    with db.begin() as c:
        wallet, _ = wallets.register(c, reg())
        other, _ = wallets.register(c, reg(owner_id="owner-2"))
    bid = wallet["beneficiary_id"]
    for rpc, reason in [(FakeArbitrum({TX: ok_receipt()}, chain=1),
                         "rpc_is_not_arbitrum_one"),
                        (FakeArbitrum(fail=True), "arbitrum_unreachable")]:
        with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
            wallets.verify(c, OWNER, bid, tx_hash=TX, received_confirmed=True,
                           rpc=rpc)
        assert exc.value.reason == reason
    with db.begin() as c:
        wallets.verify(c, OWNER, bid, tx_hash=TX, received_confirmed=True,
                       rpc=FakeArbitrum({TX: ok_receipt()}))
    with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
        wallets.verify(c, "owner-2", other["beneficiary_id"], tx_hash=TX,
                       received_confirmed=True,
                       rpc=FakeArbitrum({TX: ok_receipt()}))
    assert exc.value.reason == "transaction_already_used"


def test_someone_elses_wallet_cannot_be_verified_or_disabled(db):
    with db.begin() as c:
        wallet, _ = wallets.register(c, reg())
    for call in (lambda c: wallets.disable(c, "intruder", wallet["beneficiary_id"]),
                 lambda c: wallets.verify(c, "intruder", wallet["beneficiary_id"],
                                          tx_hash=TX, received_confirmed=True,
                                          rpc=FakeArbitrum())):
        with pytest.raises(wallets.DestinationRefused) as exc, db.begin() as c:
            call(c)
        assert exc.value.reason == "wallet_not_found"


def test_health_reports_the_wallet_and_still_moves_nothing(db):
    with db.begin() as c:
        wallets.register(c, reg())
    with db.connect() as c:
        health = withdrawal_health(c)
    assert health["can_move_funds"] is False
    assert health["owner_wallets"] == {"UNVERIFIED": 1}
    assert "no_verified_owner_wallet" in health["reasons"]


def test_no_send_or_sign_code_in_wallet_modules():
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    banned = {"sign_transaction", "send_raw_transaction", "eth_sendTransaction",
              "eth_sendRawTransaction", "Account", "private_key"}
    for rel in ("app/withdrawal/beneficiaries.py",
                "app/withdrawal/arbitrum_rpc.py",
                "app/api/routes/withdrawal_wallet.py"):
        tree = ast.parse((root / rel).read_text())
        for node in ast.walk(tree):
            name = getattr(node, "attr", None) or getattr(node, "id", None)
            assert name not in banned, f"{rel}: {name}"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in banned, f"{rel}: {node.value}"


# --- API ---------------------------------------------------------------------


@pytest.fixture
def api(db):
    token = "withdrawal-wallet-test-token-123456"
    app = FastAPI()
    app.state.engine = db
    app.state.arbitrum_rpc = FakeArbitrum({TX: ok_receipt()})
    app.state.settings = get_settings().model_copy(update={
        "backend_service_token": token,
        "watchlist_signing_secret": TEST_SIGNING_SECRET})
    app.include_router(router)
    with TestClient(app) as client:
        yield client, token


def post(client, token, path, body):
    raw = encode_body(body)
    headers = signed_headers(token, body["owner_id"], "POST", path,
                             body_bytes=raw)
    headers["Content-Type"] = "application/json"
    return client.post(path, content=raw, headers=headers)


def test_api_registers_verifies_and_lists_with_signatures(api):
    client, token = api
    base = "/service/withdrawal/wallet"
    body = {"owner_id": OWNER, "address": ADDRESS, "custody": "EXCHANGE_ACCOUNT",
            "label": "Binance", "confirm_last4": ADDRESS[-4:],
            "explicitly_authorized": True}
    created = post(client, token, base, body)
    assert created.status_code == 201 and created.json()["can_move_funds"] is False
    assert post(client, token, base, body).status_code == 200
    bid = created.json()["wallet"]["beneficiary_id"]
    verified = post(client, token, f"{base}/{bid}/verify", {
        "owner_id": OWNER, "tx_hash": TX,
        "received_in_destination_account": True,
        "explicitly_authorized": True})
    assert verified.status_code == 200
    assert verified.json()["wallet"]["state"] == "VERIFIED"
    listed = client.get(base, params={"owner_id": OWNER}, headers=signed_headers(
        token, OWNER, "GET", base, {"owner_id": OWNER})).json()
    assert [w["state"] for w in listed["wallets"]] == ["VERIFIED"]
    assert ADDRESS not in str(listed)


def test_api_refuses_unsigned_unauthorized_and_conflicting_requests(api):
    client, token = api
    base = "/service/withdrawal/wallet"
    body = {"owner_id": OWNER, "address": ADDRESS, "custody": "EXCHANGE_ACCOUNT",
            "confirm_last4": ADDRESS[-4:], "explicitly_authorized": True}
    unsigned = client.post(base, json=body,
                           headers={"Authorization": f"Bearer {token}"})
    assert unsigned.status_code == 401
    assert post(client, token, base, {**body, "explicitly_authorized": False}
                ).status_code == 403
    assert post(client, token, base, body).status_code == 201
    other = "0x" + "cd34" * 10
    conflict = post(client, token, base, {**body, "address": other,
                                          "confirm_last4": other[-4:]})
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "another_wallet_is_registered"
    missing = post(client, token, f"{base}/{uuid4()}/disable",
                   {"owner_id": OWNER, "explicitly_authorized": True})
    assert missing.status_code == 404
