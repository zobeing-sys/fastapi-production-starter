"""Shadow API v1, B2 foundations: auth, envelope, capital, traders, idempotency.

Contract: docs/architecture/shadow-api-contract-v1.md (1, 2, 3.1, 3.2, 3.10).
All rows are synthetic and live in the disposable TEST_DATABASE_URL only.
SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.api.routes.shadow import router as shadow_router
from app.main import create_app
from tests.evidence_helpers import random_wallet
from tests.helpers import make_settings

pytestmark = pytest.mark.integration

SECRET = "shadow-api-test-signing-secret-not-for-production-1234"
TOKEN = "shadow-api-test-service-token-not-for-production"
CAPITAL = "/shadow/capital-configuration"
TRADERS = "/shadow/traders"
VALID_CAPITAL = {
    "authorized_trading_capital": "100.00",
    "allocation_mode": "CUSTOM",
    "allocation_units": 8,
    "auto_profile": "BEST_OPPORTUNITIES_ONLY",
}


def sign(owner, method, path, body=b"", *, version="v2", timestamp=None, secret=SECRET):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    parts = [version, method, path, owner, timestamp]
    if version == "v2":
        parts.append(hashlib.sha256(body).hexdigest())
    return {
        "Authorization": f"Bearer {TOKEN}",
        "X-Owner-Id": owner,
        "X-Owner-Timestamp": timestamp,
        "X-Owner-Signature-Version": version,
        "X-Owner-Signature": hmac.new(
            secret.encode(), "\n".join(parts).encode(), hashlib.sha256
        ).hexdigest(),
    }


class Api:
    def __init__(self, client, engine, owner):
        self.client, self.engine, self.owner = client, engine, owner

    def get(self, path, owner=None, **headers):
        signed = sign(owner or self.owner, "GET", path)
        return self.client.get(path, headers={**signed, **headers})

    def post(self, path, body, owner=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.client.post(
            path, content=raw, headers=sign(owner or self.owner, "POST", path, raw)
        )

    def configure(self, owner=None, request_id=None, **overrides):
        body = {"client_request_id": request_id or str(uuid4()), **VALID_CAPITAL}
        return self.post(CAPITAL, {**body, **overrides}, owner)

    def scalar(self, sql, **params):
        with self.engine.connect() as connection:
            return connection.execute(text(sql), params).scalar_one()


@pytest.fixture
def api(migrated_postgres):
    owner = f"b44-{uuid4().hex}"
    other = f"b44-{uuid4().hex}"
    application = create_app(
        migrated_postgres.model_copy(
            update={
                "backend_service_token": TOKEN,
                "watchlist_signing_secret": SECRET,
                "shadow_api_enabled": True,
                "shadow_primary_owner_id": owner,
            }
        )
    )
    engine = application.state.engine
    with TestClient(application) as client:
        api = Api(client, engine, owner)
        api.other = other
        yield api
    # TEST-ONLY cleanup of append-only rows (superuser test database).
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for table, column in (
            ("shadow_trader_pause_events", "owner_id"),
            ("shadow_api_requests", "owner_id"),
            ("capital_configurations", "owner_id"),
            ("audit_events", "actor_id"),
        ):
            connection.execute(
                text(f"DELETE FROM {table} WHERE {column} = ANY(:o)"),
                {"o": [owner, other]},
            )
    engine.dispose()


@pytest.fixture
def followed(api):
    """One followed and one merely discovered trader."""
    wallets = [random_wallet(), random_wallet()]
    with api.engine.begin() as connection:
        for wallet in wallets:
            connection.execute(
                text("""
                    INSERT INTO trader_candidates
                        (id, wallet_address, source, display_label)
                    VALUES (gen_random_uuid(), :w, 'shadow_api_test', 'Synthetic')
                """),
                {"w": wallet},
            )
        connection.execute(
            text("""
                INSERT INTO trader_follows (id, owner_id, trader_candidate_id, status)
                SELECT gen_random_uuid(), 'primary', id, 'FOLLOWED'
                FROM trader_candidates WHERE wallet_address = :w
            """),
            {"w": wallets[0]},
        )
    yield wallets
    with api.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("trader_watchlist", "trader_follows"):
            connection.execute(
                text(f"""
                    DELETE FROM {table} WHERE trader_candidate_id IN (
                        SELECT id FROM trader_candidates WHERE wallet_address = ANY(:w))
                """),
                {"w": wallets},
            )
        connection.execute(
            text("DELETE FROM trader_candidates WHERE wallet_address = ANY(:w)"),
            {"w": wallets},
        )


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"mode", "error"} and body["mode"] == "SHADOW"
    assert body["error"]["code"] == code
    assert SECRET not in response.text and TOKEN not in response.text


# --- activation boundary ---------------------------------------------------


def test_shadow_routes_do_not_exist_by_default(migrated_postgres):
    with TestClient(create_app(migrated_postgres)) as client:
        assert client.get(CAPITAL, headers=sign("o", "GET", CAPITAL)).status_code == 404
        assert client.get(TRADERS).json() == {"detail": "Not Found"}


def test_production_refuses_the_shadow_api():
    production = {
        "environment": "production",
        "database_ssl_mode": "require",
        "jwt_secret": "x" * 40,
        "backend_service_token": "y" * 40,
    }
    assert make_settings(**production).shadow_api_enabled is False
    with pytest.raises(ValidationError, match="not approved for production"):
        make_settings(**production, shadow_api_enabled=True)


def test_owner_approval_allows_shadow_in_production():
    production = {
        "environment": "production",
        "database_ssl_mode": "require",
        "jwt_secret": "x" * 40,
        "backend_service_token": "y" * 40,
        "shadow_production_approved": True,
    }
    settings = make_settings(**production, shadow_api_enabled=True,
                             shadow_decision_engine_enabled=True)
    assert settings.shadow_api_enabled and settings.shadow_decision_engine_enabled


def test_the_shadow_routes_are_exactly_the_contract_routes(api):
    routes = {
        (method, route.path)
        for route in shadow_router.routes
        for method in route.methods
    }
    assert routes == {
        ("GET", CAPITAL),
        ("POST", CAPITAL),
        ("GET", "/shadow/opportunities"),
        ("GET", TRADERS),
        ("POST", TRADERS + "/{wallet}/pause"),
        ("POST", TRADERS + "/{wallet}/resume"),
        ("GET", "/shadow/pending-entries"),
        ("GET", "/shadow/pending-entries/{pending_entry_id}"),
        ("POST", "/shadow/pending-entries/{pending_entry_id}/override"),
        ("GET", "/shadow/positions"),
        ("GET", "/shadow/positions/{position_id}"),
        ("GET", "/shadow/lab/summary"),
        ("GET", "/shadow/performance"),
    }


# --- authentication --------------------------------------------------------


@pytest.mark.parametrize("value", [None, "Bearer wrong", "Basic abc", "Bearer é"])
def test_bearer_token_is_required(api, value):
    headers = sign(api.owner, "GET", CAPITAL)
    headers.pop("Authorization")
    if value is not None:
        headers["Authorization"] = value.encode("latin-1")
    assert_error(api.client.get(CAPITAL, headers=headers), 401, "UNAUTHORIZED")


def test_v1_signature_is_refused_even_on_get(api):
    headers = sign(api.owner, "GET", CAPITAL, version="v1")
    assert_error(
        api.client.get(CAPITAL, headers=headers), 403, "INVALID_OWNER_SIGNATURE"
    )
    headers.pop("X-Owner-Signature-Version")  # absent means v1
    assert_error(
        api.client.get(CAPITAL, headers=headers), 403, "INVALID_OWNER_SIGNATURE"
    )


@pytest.mark.parametrize("offset", [-61, 120])
def test_stale_or_future_signature_is_refused(api, offset):
    headers = sign(api.owner, "GET", CAPITAL, timestamp=int(time.time()) + offset)
    assert_error(
        api.client.get(CAPITAL, headers=headers), 403, "INVALID_OWNER_SIGNATURE"
    )


def test_signature_binds_owner_path_method_query_body_and_secret(api):
    good = sign(api.owner, "GET", CAPITAL)
    attempts = [
        api.client.get(CAPITAL, headers={**good, "X-Owner-Id": api.other}),
        api.client.get(TRADERS, headers=good),
        api.client.get(CAPITAL + "?x=1", headers=good),
        api.client.post(CAPITAL, headers=good),
        api.client.request("GET", CAPITAL, headers=good, content=b"{}"),
        api.client.get(
            CAPITAL, headers=sign(api.owner, "GET", CAPITAL, secret="z" * 40)
        ),
    ]
    body = {"client_request_id": str(uuid4()), **VALID_CAPITAL}
    signed = sign(api.owner, "POST", CAPITAL, json.dumps(body).encode())
    tampered = json.dumps({**body, "allocation_units": 10}).encode()
    attempts.append(api.client.post(CAPITAL, headers=signed, content=tampered))
    for response in attempts:
        assert_error(response, 403, "INVALID_OWNER_SIGNATURE")
    assert api.get(CAPITAL).json()["data"] is None


@pytest.mark.parametrize("owner", ["", "   ", "x" * 51])
def test_owner_id_must_fit_the_contract(api, owner):
    headers = sign(owner, "GET", CAPITAL)
    assert_error(
        api.client.get(CAPITAL, headers=headers), 403, "INVALID_OWNER_SIGNATURE"
    )


def test_missing_signing_secret_fails_closed(api):
    settings = api.client.app.state.settings
    api.client.app.state.settings = settings.model_copy(
        update={"watchlist_signing_secret": ""}
    )
    headers = sign(api.owner, "GET", CAPITAL, secret="")
    assert_error(
        api.client.get(CAPITAL, headers=headers), 403, "INVALID_OWNER_SIGNATURE"
    )


def test_contract_version_header(api):
    assert api.get(CAPITAL, **{"X-Shadow-Contract": "1"}).status_code == 200
    assert_error(
        api.get(CAPITAL, **{"X-Shadow-Contract": "2"}), 400, "UNSUPPORTED_CONTRACT"
    )


def test_database_failure_fails_closed(api, monkeypatch):
    from sqlalchemy.exc import OperationalError

    def down(*_args, **_kwargs):
        raise OperationalError("SELECT secret_detail", {}, Exception("host=db"))

    monkeypatch.setattr("app.api.routes.shadow.capital_data", down)
    response = api.get(CAPITAL)
    assert_error(response, 503, "DATABASE_UNAVAILABLE")
    assert "secret_detail" not in response.text and "host=db" not in response.text


# --- capital ---------------------------------------------------------------


def test_capital_setup_round_trip(api):
    empty = api.get(CAPITAL)
    assert empty.status_code == 200
    body = empty.json()
    assert body.pop("server_time").endswith("Z")
    assert body == {
        "mode": "SHADOW",
        "simulated": True,
        "trading": "disabled",
        "contract": 1,
        "data": None,
    }

    created = api.configure()
    assert created.status_code == 201
    data = created.json()["data"]
    assert data == api.get(CAPITAL).json()["data"]
    assert data.pop("configuration_id") and data.pop("effective_from").endswith("Z")
    assert data == {
        "authorized_trading_capital": "100.00",
        "allocation_mode": "CUSTOM",
        "allocation_units": 8,
        "base_unit": "12.50",
        "management_reserve": "12.50",
        "normal_capacity": "87.50",
        "auto_fallback_maximum": "25.00",
        "max_simultaneous_positions": 3,
        "auto_profile": "BEST_OPPORTUNITIES_ONLY",
        "reserve_auto_use": False,
        "capital_policy_version": "capital-v1.0.0",
        "risk_policy_version": "risk-v1.0.0",
        "allowed_allocation_options": [
            {"allocation_mode": "STANDARD_10", "allocation_units": 10, "default": True},
            {"allocation_mode": "CUSTOM", "allocation_units": 8, "default": False},
        ],
    }


@pytest.mark.parametrize(
    "overrides, code",
    [
        ({"authorized_trading_capital": "250.00"}, "UNAPPROVED_CAPITAL_AMOUNT"),
        ({"authorized_trading_capital": "100"}, "UNAPPROVED_CAPITAL_AMOUNT"),
        ({"authorized_trading_capital": "1e2"}, "UNAPPROVED_CAPITAL_AMOUNT"),
        ({"authorized_trading_capital": 100.0}, "VALIDATION_ERROR"),
        ({"allocation_units": 9}, "UNAPPROVED_ALLOCATION_UNITS"),
        ({"allocation_units": 10}, "UNAPPROVED_ALLOCATION_UNITS"),
        ({"authorized_trading_capital": "500.00"}, "UNAPPROVED_ALLOCATION_UNITS"),
        ({"allocation_units": "8"}, "VALIDATION_ERROR"),
        ({"allocation_units": True}, "VALIDATION_ERROR"),
        ({"auto_profile": "YOLO"}, "VALIDATION_ERROR"),
        ({"client_request_id": "not-a-uuid"}, "VALIDATION_ERROR"),
        # Policy values are never accepted from the client.
        ({"max_simultaneous_positions": 10}, "VALIDATION_ERROR"),
        ({"fallback_max_pct": 100}, "VALIDATION_ERROR"),
        ({"owner_id": "primary"}, "VALIDATION_ERROR"),
        ({"execution_mode": "MAINNET"}, "VALIDATION_ERROR"),
    ],
)
def test_unapproved_capital_is_refused_and_not_stored(api, overrides, code):
    assert_error(api.configure(**overrides), 422, code)
    for table in ("capital_configurations", "shadow_api_requests"):
        assert (
            api.scalar(f"SELECT count(*) FROM {table} WHERE owner_id = :o", o=api.owner)
            == 0
        )


@pytest.mark.parametrize(
    "raw", [b"", b"{", b"\xff", b'{"a":1,"a":2}', b"[" * 100_000]
)
def test_invalid_json(api, raw):
    assert_error(api.post(CAPITAL, raw), 400, "INVALID_JSON")


def test_capital_is_owner_scoped_versioned_and_audited(api):
    first = api.configure().json()["data"]
    second = api.configure(
        authorized_trading_capital="500.00",
        allocation_mode="STANDARD_10",
        allocation_units=10,
    ).json()["data"]
    assert api.get(CAPITAL).json()["data"] == second
    assert first["configuration_id"] != second["configuration_id"]
    assert api.get(CAPITAL, owner=api.other).json()["data"] is None
    assert (
        api.scalar(
            "SELECT count(*) FROM audit_events WHERE actor_id = :o "
            "AND actor_type = 'user' AND action = 'SHADOW_CAPITAL_CONFIGURED'",
            o=api.owner,
        )
        == 2
    )


# --- idempotency -----------------------------------------------------------


def test_retry_returns_the_original_result_once(api):
    request_id = str(uuid4())
    first = api.configure(request_id=request_id)
    api.configure(authorized_trading_capital="100.00")  # a newer configuration
    retry = api.configure(request_id=request_id)
    assert retry.status_code == first.status_code == 201
    assert retry.json()["data"] == first.json()["data"]
    assert (
        api.scalar(
            "SELECT count(*) FROM capital_configurations WHERE owner_id = :o",
            o=api.owner,
        )
        == 2
    )
    assert_error(
        api.configure(request_id=request_id, auto_profile="STANDARD"),
        409,
        "DUPLICATE_REQUEST_CONFLICT",
    )
    # Another owner may use the same id without seeing this owner's result.
    other = api.configure(owner=api.other, request_id=request_id)
    assert other.status_code == 201
    assert other.json()["data"] != first.json()["data"]


def test_refused_request_id_can_be_corrected(api):
    request_id = str(uuid4())
    assert_error(
        api.configure(request_id=request_id, allocation_units=9),
        422,
        "UNAPPROVED_ALLOCATION_UNITS",
    )
    assert api.configure(request_id=request_id).status_code == 201


def test_concurrent_retries_act_once(api):
    request_id = str(uuid4())
    with ThreadPoolExecutor(6) as pool:
        results = list(
            pool.map(lambda _: api.configure(request_id=request_id), range(6))
        )
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["data"]["configuration_id"] for r in results}) == 1
    assert (
        api.scalar(
            "SELECT count(*) FROM capital_configurations WHERE owner_id = :o",
            o=api.owner,
        )
        == 1
    )


def test_crash_before_commit_leaves_nothing_and_retry_works(api, monkeypatch):
    request_id = str(uuid4())
    with monkeypatch.context() as patch:

        def crash(*_args, **_kwargs):
            raise DBAPIError("audit", {}, Exception("connection lost"))

        patch.setattr("app.api.routes.shadow.record_audit", crash)
        assert_error(
            api.configure(request_id=request_id), 503, "DATABASE_UNAVAILABLE"
        )
    assert api.get(CAPITAL).json()["data"] is None
    assert api.configure(request_id=request_id).status_code == 201


# --- traders ---------------------------------------------------------------


def _traders(api, owner=None):
    response = api.get(TRADERS, owner=owner)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["next_cursor"] is None
    return {t["trader"]["wallet"]: t for t in response.json()["data"]["items"]}


def _act(api, wallet, action, owner=None, request_id=None):
    return api.post(
        f"{TRADERS}/{wallet}/{action}",
        {"client_request_id": request_id or str(uuid4())},
        owner,
    )


def test_mapped_owner_sees_followed_traders_only(api, followed):
    traders = _traders(api)
    assert followed[1] not in traders
    trader = traders[followed[0]]
    assert trader.pop("followed_at").endswith("Z")
    assert trader == {
        "trader": {"wallet": followed[0], "display_name": "Synthetic"},
        "trader_state": "FOLLOWED",
        "shadow_active": False,
        "new_risk_paused": False,
        "live_authorized": False,
    }


def test_unmapped_owner_sees_and_changes_nothing(api, followed):
    for owner in (api.other, "primary"):
        assert _traders(api, owner) == {}
        assert_error(_act(api, followed[0], "pause", owner), 404, "NOT_FOUND")
    assert _traders(api)[followed[0]]["new_risk_paused"] is False


def test_missing_owner_mapping_fails_closed(api, followed):
    state = api.client.app.state
    state.settings = state.settings.model_copy(update={"shadow_primary_owner_id": ""})
    assert_error(api.get(TRADERS), 503, "OWNER_MAPPING_NOT_CONFIGURED")
    assert_error(
        _act(api, followed[0], "pause"), 503, "OWNER_MAPPING_NOT_CONFIGURED"
    )


def test_pause_and_resume(api, followed):
    wallet = followed[0]
    paused = _act(api, wallet.upper().replace("0X", "0x"), "pause")
    assert paused.status_code == 200
    data = paused.json()["data"]
    assert data["new_risk_paused"] is True
    assert data["trader_state"] == "NEW_RISK_PAUSED"
    assert _traders(api)[wallet] == data
    # Already paused: accepted, no second event.
    assert _act(api, wallet, "pause").status_code == 200
    count = "SELECT count(*) FROM shadow_trader_pause_events WHERE owner_id = :o"
    assert api.scalar(count, o=api.owner) == 1
    resumed = _act(api, wallet, "resume").json()["data"]
    assert (resumed["new_risk_paused"], resumed["trader_state"]) == (False, "FOLLOWED")
    assert api.scalar(count, o=api.owner) == 2
    with api.engine.connect() as connection:
        actions = connection.execute(
            text("SELECT action FROM audit_events WHERE actor_id = :o ORDER BY id"),
            {"o": api.owner},
        ).scalars().all()
    assert sorted(actions) == [
        "SHADOW_TRADER_NEW_RISK_PAUSED",
        "SHADOW_TRADER_NEW_RISK_RESUMED",
    ]


def test_late_pause_retry_does_not_undo_a_resume(api, followed):
    wallet, request_id = followed[0], str(uuid4())
    first = _act(api, wallet, "pause", request_id=request_id)
    _act(api, wallet, "resume")
    retry = _act(api, wallet, "pause", request_id=request_id)
    assert retry.json()["data"] == first.json()["data"]
    assert _traders(api)[wallet]["new_risk_paused"] is False
    # The same id cannot be reused for the opposite action.
    assert_error(
        _act(api, wallet, "resume", request_id=request_id),
        409,
        "DUPLICATE_REQUEST_CONFLICT",
    )


def test_pause_survives_unfollow_and_refollow(api, followed):
    wallet = followed[0]
    _act(api, wallet, "pause")

    def follow(status, unfollowed):
        with api.engine.begin() as connection:
            connection.execute(
                text(f"""
                    UPDATE trader_follows SET status = :s, unfollowed_at = {unfollowed}
                    WHERE trader_candidate_id = (
                        SELECT id FROM trader_candidates WHERE wallet_address = :w)
                """),
                {"s": status, "w": wallet},
            )

    follow("UNFOLLOWED", "now()")
    assert wallet not in _traders(api)
    assert_error(_act(api, wallet, "resume"), 404, "NOT_FOUND")
    follow("FOLLOWED", "NULL")
    assert _traders(api)[wallet]["new_risk_paused"] is True


def test_unfollowed_unknown_and_malformed_wallets(api, followed):
    assert_error(_act(api, followed[1], "pause"), 404, "NOT_FOUND")
    assert_error(_act(api, random_wallet(), "pause"), 404, "NOT_FOUND")
    assert_error(_act(api, "0x123", "pause"), 422, "VALIDATION_ERROR")
    assert_error(
        api.post(f"{TRADERS}/{followed[0]}/pause", {}), 422, "VALIDATION_ERROR"
    )


def test_shadow_active_needs_consent_and_a_fresh_heartbeat(api, followed):
    wallet = followed[0]
    with api.engine.begin() as connection:
        connection.execute(
            text("""
                INSERT INTO trader_watchlist
                    (id, owner_id, trader_candidate_id, wallet_address, status,
                     monitoring_authorized, consent_granted_at, last_heartbeat_at)
                SELECT gen_random_uuid(), :o, id, wallet_address, 'ACTIVE', true,
                       now(), now()
                FROM trader_candidates WHERE wallet_address = :w
            """),
            {"o": api.owner, "w": wallet},
        )
    trader = _traders(api)[wallet]
    assert (trader["shadow_active"], trader["trader_state"]) == (True, "SHADOW_ACTIVE")
    for change in (
        "last_heartbeat_at = now() - interval '31 seconds'",
        "last_heartbeat_at = now(), monitoring_authorized = false, "
        "consent_revoked_at = now()",
    ):
        with api.engine.begin() as connection:
            connection.execute(
                text(f"UPDATE trader_watchlist SET {change} WHERE owner_id = :o"),
                {"o": api.owner},
            )
        assert _traders(api)[wallet]["shadow_active"] is False


def test_new_tables_are_append_only(api, followed):
    _act(api, followed[0], "pause")
    for table in ("shadow_api_requests", "shadow_trader_pause_events"):
        for statement in (
            f"UPDATE {table} SET owner_id = 'x'",
            f"DELETE FROM {table}",
            f"TRUNCATE {table}",
        ):
            with (
                api.engine.begin() as connection,
                pytest.raises(DBAPIError, match="append-only"),
            ):
                connection.execute(text(statement))
