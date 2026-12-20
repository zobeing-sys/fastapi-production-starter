"""
FomoCopy V1 - PostgreSQL role separation (owner / migrator / runtime).

Runs against throw-away databases and throw-away roles created in the
isolated test cluster (TEST_DATABASE_URL, superuser in CI). Every role and
database created here is dropped afterwards. Production is never touched.

Simulates the production change on a database that was migrated the old
way (one superuser for everything, with data in it): roles are created,
ownership is transferred, runtime grants are applied, then migrations run
up and down as the migration role and the application runs with the
runtime role only.

NO TRADING. NO ORDERS.
"""

from __future__ import annotations

import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings, get_settings
from app.db.privileges import (
    APPEND_ONLY_TABLES,
    PROTECTED_TABLES,
    apply_runtime_grants,
    inspect_runtime_privileges,
    ownership_transfer_statements,
)
from app.db.session import (
    create_engine_from_settings,
    create_migration_engine,
    create_session_factory,
)
from app.main import create_app
from tests.helpers import alembic_config, require_isolated_test_database_url

pytestmark = pytest.mark.integration

HEAD = "0031_testnet_agent_verification"


def _url(base, *, user=None, password=None, database=None) -> str:
    url = base
    if user is not None:
        url = url.set(username=user, password=password)
    if database is not None:
        url = url.set(database=database)
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def _psycopg_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


@pytest.fixture
def cluster():
    """Superuser access to the isolated test cluster plus unique names."""
    base = make_url(require_isolated_test_database_url())
    suffix = uuid4().hex[:8]
    names = {
        "owner": f"fc_test_owner_{suffix}",
        "migrator": f"fc_test_migrator_{suffix}",
        "app": f"fc_test_app_{suffix}",
        "db": f"fc_roles_test_{suffix}",
    }
    passwords = {"migrator": secrets.token_urlsafe(18),
                 "app": secrets.token_urlsafe(18)}
    admin_url = _psycopg_url(_url(base))
    created: dict = {"roles": [], "dbs": []}

    def admin(sql: str, *, database: str | None = None) -> None:
        url = _psycopg_url(_url(base, database=database)) if database else admin_url
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql)

    yield {"base": base, "names": names, "passwords": passwords,
           "admin": admin, "created": created}

    for db in created["dbs"]:
        admin(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
    for role in reversed(created["roles"]):
        # Default privileges/grants live in the dropped databases.
        admin(f'DROP ROLE IF EXISTS "{role}"')


def create_database(cluster, name: str) -> None:
    cluster["admin"](f'CREATE DATABASE "{name}"')
    cluster["created"]["dbs"].append(name)


def create_roles(cluster, database: str) -> None:
    """What the operator runs once (docs/operations/postgres-role-separation.md)."""
    n, p, admin = cluster["names"], cluster["passwords"], cluster["admin"]
    admin(f'CREATE ROLE "{n["owner"]}" NOLOGIN NOSUPERUSER NOCREATEDB '
          f'NOCREATEROLE NOREPLICATION NOBYPASSRLS')
    cluster["created"]["roles"].append(n["owner"])
    admin(f'CREATE ROLE "{n["migrator"]}" LOGIN NOINHERIT NOSUPERUSER NOCREATEDB '
          f"NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{p['migrator']}'")
    cluster["created"]["roles"].append(n["migrator"])
    admin(f'CREATE ROLE "{n["app"]}" LOGIN NOINHERIT NOSUPERUSER NOCREATEDB '
          f"NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{p['app']}'")
    cluster["created"]["roles"].append(n["app"])
    admin(f'GRANT "{n["owner"]}" TO "{n["migrator"]}"')
    admin(f'GRANT CONNECT ON DATABASE "{database}" TO "{n["migrator"]}", "{n["app"]}"')
    admin('REVOKE CREATE ON SCHEMA public FROM PUBLIC', database=database)
    admin(f'GRANT USAGE, CREATE ON SCHEMA public TO "{n["owner"]}"', database=database)
    admin(f'GRANT USAGE ON SCHEMA public TO "{n["app"]}"', database=database)


def role_urls(cluster, database: str) -> dict:
    n, p, base = cluster["names"], cluster["passwords"], cluster["base"]
    return {
        "admin": _url(base, database=database),
        "migrator": _url(base, user=n["migrator"], password=p["migrator"],
                         database=database),
        "app": _url(base, user=n["app"], password=p["app"], database=database),
    }


@contextmanager
def settings_env(monkeypatch, **env):
    """Point get_settings() (Alembic, CLI) at the given URLs for one block."""
    with monkeypatch.context() as patch:
        for key, value in env.items():
            if value is None:
                patch.delenv(key, raising=False)
            else:
                patch.setenv(key, value)
        get_settings.cache_clear()
        try:
            yield get_settings()
        finally:
            get_settings.cache_clear()
    get_settings.cache_clear()


def separated_env(cluster, urls) -> dict:
    n = cluster["names"]
    return {"DATABASE_URL": urls["app"], "MIGRATION_DATABASE_URL": urls["migrator"],
            "DB_OWNER_ROLE": n["owner"], "DB_RUNTIME_ROLE": n["app"]}


def run_alembic(monkeypatch, env: dict, action: str, target: str) -> None:
    with settings_env(monkeypatch, **env):
        getattr(command, action)(alembic_config(), target)


def owners(url: str) -> dict:
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT c.relname, pg_get_userbyid(c.relowner) FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'S', 'v')
                UNION ALL
                SELECT p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public'
            """)).all()
            return dict(rows)
    finally:
        engine.dispose()


def runtime_settings(urls) -> Settings:
    base = get_settings()
    return Settings(**{**base.model_dump(), "database_url": urls["app"],
                       "migration_database_url": "", "db_owner_role": "",
                       "db_runtime_role": ""})


def prepare_legacy_database(cluster, monkeypatch) -> dict:
    """Old world: one superuser ran migrations and the app; data exists."""
    db = cluster["names"]["db"]
    create_database(cluster, db)
    urls = role_urls(cluster, db)
    run_alembic(monkeypatch, {"DATABASE_URL": urls["admin"],
                              "MIGRATION_DATABASE_URL": None,
                              "DB_OWNER_ROLE": None, "DB_RUNTIME_ROLE": None},
                "upgrade", HEAD)
    engine = create_engine(urls["admin"].replace(
        "postgresql://", "postgresql+psycopg://", 1))
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO audit_events (actor_type, actor_id, action, target,
                                      before_state, after_state)
            VALUES ('system', 'legacy', 'legacy_marker', 'legacy:row',
                    NULL, CAST('{"kept": true}' AS jsonb))
        """))
    engine.dispose()
    return urls


def transfer_to_owner(cluster, urls) -> None:
    """Operator step: ownership + grants, as the current owner (superuser here)."""
    n = cluster["names"]
    engine = create_engine(urls["admin"].replace(
        "postgresql://", "postgresql+psycopg://", 1))
    with engine.begin() as connection:
        for statement in ownership_transfer_statements(connection, n["owner"]):
            connection.execute(text(statement))
        apply_runtime_grants(connection, n["app"], n["owner"])
    engine.dispose()


@pytest.fixture
def separated(cluster, monkeypatch):
    urls = prepare_legacy_database(cluster, monkeypatch)
    create_roles(cluster, cluster["names"]["db"])
    transfer_to_owner(cluster, urls)
    return urls


def expect_denied(url: str, statement: str, params=None) -> str:
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                with pytest.raises(DBAPIError) as caught:
                    connection.execute(text(statement), params or {})
            finally:
                transaction.rollback()
        return str(caught.value.orig)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Configuration rules
# ---------------------------------------------------------------------------


def test_migration_url_rules():
    base = get_settings().model_dump()
    dev = Settings(**{**base, "environment": "development",
                      "migration_database_url": ""})
    assert dev.migration_url == dev.database_url          # local fallback only
    prod = {**base, "environment": "production",
            "jwt_secret": "x" * 48, "cors_origins": "", "database_ssl_mode": "require"}
    with pytest.raises(ValueError, match="MIGRATION_DATABASE_URL is required"):
        _ = Settings(**{**prod, "migration_database_url": ""}).migration_url
    same_user = make_url(base["database_url"]).set(database="other")
    with pytest.raises(ValueError, match="different database roles"):
        _ = Settings(**{**prod, "migration_database_url": same_user.render_as_string(
            hide_password=False)}).migration_url
    separate = make_url(base["database_url"]).set(username="fomocopy_migrator")
    assert Settings(**{**prod, "migration_database_url": separate.render_as_string(
        hide_password=False)}).migration_url.startswith("postgresql")
    with pytest.raises(ValueError, match="role names"):
        Settings(**{**base, "db_runtime_role": 'app"; DROP TABLE x; --'})


# ---------------------------------------------------------------------------
# Ownership transfer preserves data; migrations as the migration role
# ---------------------------------------------------------------------------


def test_existing_database_is_transferred_without_data_loss(
    cluster, separated, monkeypatch
):
    n = cluster["names"]
    objects = owners(separated["admin"])
    assert objects and set(objects.values()) == {n["owner"]}
    env = separated_env(cluster, separated)

    # Down and up again as the migration role (SET ROLE owner).
    run_alembic(monkeypatch, env, "downgrade", "0022_asset_risk_evidence")
    run_alembic(monkeypatch, env, "upgrade", "head")
    assert set(owners(separated["admin"]).values()) == {n["owner"]}

    engine = create_engine(separated["admin"].replace(
        "postgresql://", "postgresql+psycopg://", 1))
    with engine.connect() as connection:
        assert connection.execute(text(
            "SELECT version_num FROM alembic_version")).scalar_one() == HEAD
        assert connection.execute(text(
            "SELECT after_state FROM audit_events WHERE action = 'legacy_marker'"
        )).scalar_one() == {"kept": True}
    engine.dispose()

    with create_engine_from_settings(runtime_settings(separated)).connect() as conn:
        report = inspect_runtime_privileges(conn)
    assert report["status"] == "PASS", report["violations"]


def test_fresh_database_migrates_up_and_down_as_migration_role(
    cluster, monkeypatch
):
    n = cluster["names"]
    db = n["db"]
    create_database(cluster, db)
    create_roles(cluster, db)
    urls = role_urls(cluster, db)
    env = separated_env(cluster, urls)
    run_alembic(monkeypatch, env, "upgrade", "head")
    assert set(owners(urls["admin"]).values()) == {n["owner"]}
    run_alembic(monkeypatch, env, "downgrade", "base")
    assert set(owners(urls["admin"])) <= {"alembic_version"}
    run_alembic(monkeypatch, env, "upgrade", "head")
    assert set(owners(urls["admin"]).values()) == {n["owner"]}
    with create_engine_from_settings(runtime_settings(urls)).connect() as conn:
        assert inspect_runtime_privileges(conn)["status"] == "PASS"


def test_migrations_refuse_to_run_without_the_owner_role(cluster, separated,
                                                          monkeypatch):
    env = {**separated_env(cluster, separated),
           "DB_OWNER_ROLE": cluster["names"]["app"]}   # migrator is not a member
    with pytest.raises(DBAPIError):
        run_alembic(monkeypatch, env, "upgrade", "head")
    # The runtime role cannot run migrations at all.
    runtime_only = {**separated_env(cluster, separated),
                    "MIGRATION_DATABASE_URL": separated["app"],
                    "DB_OWNER_ROLE": cluster["names"]["owner"]}
    with pytest.raises(DBAPIError):
        run_alembic(monkeypatch, runtime_only, "downgrade", "0022_asset_risk_evidence")


# ---------------------------------------------------------------------------
# The runtime role cannot escalate or rewrite history
# ---------------------------------------------------------------------------


def test_runtime_role_cannot_alter_disable_rewrite_or_escalate(cluster, separated):
    n = cluster["names"]
    app = separated["app"]
    denied = {
        # ALTER protected tables / disable audit triggers (owner only).
        "ALTER TABLE audit_events DISABLE TRIGGER ALL": "owner",
        "ALTER TABLE asset_risk_certifications DISABLE TRIGGER "
        "asset_risk_certifications_append_only": "owner",
        "ALTER TABLE audit_events ADD COLUMN evil int": "owner",
        "DROP TRIGGER audit_events_append_only ON audit_events": "owner",
        "DROP TABLE asset_risk_review_nonces": "owner",
        "CREATE OR REPLACE FUNCTION fomocopy_reject_mutation() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$": "permission denied",
        "SET session_replication_role = replica": "permission denied",
        # Modify protected history (privilege denied before any trigger).
        "UPDATE audit_events SET action = action": "permission denied",
        "DELETE FROM asset_risk_certifications": "permission denied",
        "DELETE FROM asset_risk_evidence_snapshots": "permission denied",
        "UPDATE asset_risk_review_nonces SET payload_sha256 = payload_sha256":
            "permission denied",
        "TRUNCATE audit_events": "permission denied",
        "UPDATE risk_reviewers SET status = 'ACTIVE'": "permission denied",
        "INSERT INTO risk_reviewers (reviewer_id) VALUES ('evil-reviewer')":
            "permission denied",
        "UPDATE alembic_version SET version_num = version_num": "permission denied",
        # Prompt 4: the runtime can never switch execution on.
        "UPDATE execution_environments SET execution_enabled = true "
        "WHERE environment = 'TESTNET'": "permission denied",
        "INSERT INTO execution_environments (environment) VALUES ('X')":
            "permission denied",
        # Grant itself elevated privileges.
        f'GRANT ALL ON audit_events TO "{n["app"]}"': "",
        f'ALTER ROLE "{n["app"]}" SUPERUSER': "permission denied",
        f'ALTER ROLE "{n["app"]}" CREATEROLE': "permission denied",
        f'GRANT "{n["owner"]}" TO "{n["app"]}"': "permission denied",
        f'SET ROLE "{n["owner"]}"': "permission denied",
        "CREATE TABLE evil (id int)": "permission denied",
        "CREATE SCHEMA evil": "permission denied",
    }
    for statement, needle in denied.items():
        if statement.startswith("GRANT ALL ON audit_events"):
            # A non-owner GRANT is a no-op with a warning; prove nothing changed.
            continue
        message = expect_denied(app, statement)
        assert needle in message, (statement, message)

    engine = create_engine_from_settings(runtime_settings(separated))
    with engine.begin() as connection:
        connection.execute(text(f'GRANT ALL ON audit_events TO "{n["app"]}"'))
    with engine.connect() as connection:
        report = inspect_runtime_privileges(connection)
        assert report["status"] == "PASS", report["violations"]
        rights = report["protected_table_rights"]
        assert set(rights) == set(PROTECTED_TABLES)
        for table in APPEND_ONLY_TABLES:
            assert not any(rights[table].values()), table
    engine.dispose()


def test_shadow_api_writes_work_with_runtime_privileges_only(cluster, separated):
    """Migration 0025 tables: the runtime role may append, never change."""
    from app.services.shadow_api_requests import run_idempotent
    from app.services.shadow_traders import set_new_risk_paused

    owner, wallet, request_id = "role-test-owner", "0x" + "ab" * 20, uuid4()
    engine = create_engine_from_settings(runtime_settings(separated))
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO trader_candidates (id, wallet_address, source)
            VALUES (gen_random_uuid(), :w, 'role_test')
        """), {"w": wallet})
        connection.execute(text("""
            INSERT INTO trader_follows (id, owner_id, trader_candidate_id, status)
            SELECT gen_random_uuid(), 'primary', id, 'FOLLOWED'
            FROM trader_candidates WHERE wallet_address = :w
        """), {"w": wallet})
        status, data = run_idempotent(
            connection, owner_id=owner, client_request_id=request_id,
            operation="test", payload={}, status=200,
            action=lambda: set_new_risk_paused(
                connection, owner_id=owner, follow_owner="primary", wallet=wallet,
                paused=True, client_request_id=request_id))
    engine.dispose()
    assert (status, data["new_risk_paused"]) == (200, True)
    for table in ("shadow_api_requests", "shadow_trader_pause_events"):
        for statement in (f"DELETE FROM {table}", f"TRUNCATE {table}",
                          f"UPDATE {table} SET owner_id = 'x'"):
            assert "permission denied" in expect_denied(separated["app"], statement)


def test_inspection_flags_an_owner_or_superuser_runtime(cluster, separated):
    engine = create_engine(separated["admin"].replace(
        "postgresql://", "postgresql+psycopg://", 1))
    with engine.connect() as connection:
        report = inspect_runtime_privileges(connection)
    engine.dispose()
    assert report["status"] == "FAIL"
    assert "role:rolsuper" in report["violations"]
    assert "can_set_session_replication_role" in report["violations"]


# ---------------------------------------------------------------------------
# The application works with runtime privileges only
# ---------------------------------------------------------------------------


def test_application_runs_with_runtime_privileges_only(
    cluster, separated, monkeypatch
):
    from app.services import asset_risk_market_evidence as market
    from app.services import hyperliquid_account_state as client
    from app.services.asset_registry_service import register_asset
    from app.services.asset_risk_coverage import ensure_category_rows
    from app.services.asset_risk_gate import evaluate_asset_risk_gate
    from app.services.asset_risk_reviewers import (
        register_reviewer,
        revoke_reviewer,
        verify_certification_chain,
    )
    from app.services.asset_risk_service import record_risk_warning
    from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX
    from app.services.rate_limit_priority import configure_rate_limit_store
    from app.services.service_incidents import (
        global_health_evidence,
        open_or_observe_incident,
    )
    from tests.asset_risk_review_helpers import (
        TestReviewer,
        fixture_book,
        fixture_meta,
        new_test_key,
        submit,
    )

    settings = runtime_settings(separated)
    engine = create_engine_from_settings(settings)
    factory = create_session_factory(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT current_user")).scalar_one() == (
            cluster["names"]["app"])

    # API process.
    with TestClient(create_app(settings)) as http:
        assert http.get("/health").status_code == 200

    # Asset registry, collector evidence through the durable rate limiter.
    coin = f"R{uuid4().hex[:6].upper()}"
    with factory.begin() as session:
        asset = register_asset(session, asset_symbol=coin,
                               market_identifier=MARKET_IDENTIFIER_PREFIX + coin)
        session.flush()
        ensure_category_rows(session, asset)
        asset_id = asset.id
    monkeypatch.setenv("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE", "600")
    configure_rate_limit_store(engine, producer="role-separation-test")

    def fake_send(body):
        return fixture_meta(coin) if body["type"] == "metaAndAssetCtxs" else (
            fixture_book(coin))

    monkeypatch.setattr(client, "_send_info_request", fake_send)
    try:
        summary = market.run_asset_market_evidence(
            factory, policy=market.load_policy(), only_asset_ids=[asset_id])
    finally:
        configure_rate_limit_store(None, producer="tests")
    assert summary["status"] == "AVAILABLE"

    # Reviewer administration is an operator action (migration connection).
    reviewer = TestReviewer(f"role-test-{uuid4().hex[:8]}", new_test_key())
    with settings_env(monkeypatch, **separated_env(cluster, separated)) as op:
        operator = create_session_factory(create_migration_engine(op))
        with operator.begin() as session:
            register_reviewer(session, reviewer_id=reviewer.reviewer_id,
                              display_name="Role test", created_by="pytest",
                              public_key_b64=reviewer.public_key_b64,
                              permissions=["CERTIFY", "REVIEW"])

    # Signed certification, chain verification, gate and Global Health.
    result = submit(factory, reviewer, asset_id)
    assert result["risk_state"] == "RISK_NORMAL"
    with engine.connect() as connection:
        assert verify_certification_chain(connection)["status"] == "VERIFIED"
        gate = evaluate_asset_risk_gate(connection, asset_id=asset_id,
                                        action="NEW_OPEN_LIVE")
        assert gate["decision"] == "BLOCKED"
        assert gate["execution"] == "DISABLED"
        health = global_health_evidence(connection, feed_status="VERIFIED")
        assert health["execution"] == "DISABLED"
        assert "asset_risk_certification_integrity" not in health["reasons"]
    with engine.begin() as connection:
        open_or_observe_incident(connection, service="backend",
                                 incident_type="ROLE_TEST", severity="HIGH",
                                 evidence={"test": True})
    with factory.begin() as session:
        record_risk_warning(
            session, asset=session.get(type(asset), asset_id),
            category="SPREAD_RISK", severity="HIGH", source="role-test",
            evidence_summary="Spread", observed_at=datetime.now(UTC),
            source_reference="role-test-1")

    # Revocation by the operator still lapses the asset (already HIGH here).
    with settings_env(monkeypatch, **separated_env(cluster, separated)) as op:
        operator = create_session_factory(create_migration_engine(op))
        with operator.begin() as session:
            revoke_reviewer(session, reviewer_id=reviewer.reviewer_id,
                            revoked_by="pytest", reason="role test")

    # Every non-protected table keeps full runtime DML; sequences usable.
    with engine.connect() as connection:
        missing = connection.execute(text("""
            SELECT c.relname FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'r'
              AND NOT (c.relname = ANY(:protected))
              AND NOT (has_table_privilege(c.oid, 'SELECT')
                       AND has_table_privilege(c.oid, 'INSERT')
                       AND has_table_privilege(c.oid, 'UPDATE')
                       AND has_table_privilege(c.oid, 'DELETE'))
        """), {"protected": list(PROTECTED_TABLES)}).scalars().all()
        assert missing == []
        assert connection.execute(text("""
            SELECT bool_and(has_sequence_privilege(c.oid, 'USAGE'))
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind = 'S'
        """)).scalar_one() in (True, None)
    engine.dispose()


def test_clock_reference_paths_run_with_runtime_privileges_only(
    cluster, separated, monkeypatch
):
    """PR #26 clock reference under the PR #24 runtime role (fomocopy_app):
    heartbeat, watchdog, reference clock check, local-drift incident (in a
    savepoint) and Global Health, with every worker clock 3 s ahead."""
    import time as _time

    from app.core import reference_clock
    from app.services import clock_health
    from app.services.service_incidents import global_health_evidence
    from app.workers import position_monitor_worker as worker
    from app.workers import position_worker_watchdog as watchdog

    settings = runtime_settings(separated)
    engine = create_engine_from_settings(settings)
    skewed = reference_clock.ReferenceClock(wall_clock=lambda: _time.time() + 3.0)
    monkeypatch.setattr(reference_clock, "REFERENCE_CLOCK", skewed)
    holder = engine.connect()
    try:
        assert holder.execute(text("SELECT current_user")).scalar_one() == (
            cluster["names"]["app"])
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert holder.execute(text("SELECT pg_try_advisory_lock(:key)"),
                              {"key": worker.LOCK_KEY}).scalar_one() is True
        holder.commit()

        assert worker.publish_heartbeat(
            engine, instance_id="role-clock-test",
            started_at=datetime.now(UTC), backend_pid=pid) is True
        result = watchdog.inspect_worker(engine)
        assert result["state"] == "CONNECTED", result
        watchdog.record_watchdog_result(engine, result, latency_ms=1)
        check = clock_health.run_clock_check(
            engine, measure=lambda **_: {"offset_ms": -3000.0,
                                         "uncertainty_ms": 20.0,
                                         "source": "test"})
        assert check["status"] == "VERIFIED", check

        with engine.connect() as connection:
            evidence = global_health_evidence(connection, feed_status="VERIFIED")
            assert evidence["heartbeat_age_seconds"] >= 0
            assert evidence["watchdog_status"] == "CONNECTED"
            assert evidence["position_worker_state"] == "ACTIVE"
            assert evidence["critical_evidence"]["clock"] == "VERIFIED"
            drift = connection.execute(text(
                "SELECT severity, lifecycle_status FROM service_incidents "
                "WHERE incident_key = "
                "'backend:LOCAL_CLOCK_DRIFT_POSITION_MONITOR_PRIMARY'"
            )).one()
            assert tuple(drift) == ("WARNING", "OPEN")
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:key)"),
                       {"key": worker.LOCK_KEY})
        holder.commit()
        holder.close()
        engine.dispose()
