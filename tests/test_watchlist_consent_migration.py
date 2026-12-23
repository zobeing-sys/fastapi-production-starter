"""Migration 0016 consistency tests for explicit monitoring consent.

PostgreSQL tests use only the guarded, disposable TEST_DATABASE_URL.
FOLLOW != MONITORING != TRADING. No trading, signing, or funds movement.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.db.base import Base
from app.db.session import create_engine_from_settings
from app.models.trader_watchlist import TraderWatchlist
from tests.helpers import alembic_config

CONSENT_REVISION = "0016_watchlist_consent"
PREVIOUS_REVISION = "0015_service_incidents"


def test_revision_ids_fit_alembic_version_column():
    """alembic_version.version_num is VARCHAR(32)."""
    script = ScriptDirectory.from_config(alembic_config())
    too_long = [
        revision.revision
        for revision in script.walk_revisions()
        if len(revision.revision) > 32
    ]
    assert too_long == []


def test_consent_migration_is_single_head_after_service_incidents():
    script = ScriptDirectory.from_config(alembic_config())
    # 0017 (critical evidence) is the next linear revision, followed by
    # 0018 (Day-1 final compliance), 0019 (discovery/lifecycle audit) and
    # 0020 (Day-1 reliability), 0021 (recovery gap), 0022 (asset risk
    # evidence), 0023 (signed asset risk certification) 0024 (Day-2 B1
    # foundations), 0025 (Shadow API foundations), 0026 (Shadow decision
    # pipeline), 0027 (Shadow pending entries) and 0028 (Shadow executor
    # and ledger), 0029 (Shadow alerts), 0030 (Testnet foundations) and
    # 0031 (Testnet agent verification) and 0032 (Testnet order
    # submission), 0033 (Testnet mirror) and 0034 (automatic trader
    # selection), 0035 (Testnet reconciliation and emergency controls),
    # 0036 (withdrawal foundation), 0037 (Mainnet foundation), 0038
    # (memecoin Shadow), 0039 (owner withdrawal wallet), 0040 (memecoin
    # paper copy); one head only.
    assert script.get_heads() == ["0040_memecoin_paper_copy"]
    assert script.get_revision("0040_memecoin_paper_copy").down_revision == (
        "0039_owner_wallet_registration"
    )
    assert script.get_revision("0039_owner_wallet_registration").down_revision == (
        "0038_memecoin_shadow"
    )
    assert script.get_revision("0038_memecoin_shadow").down_revision == (
        "0037_mainnet_foundation"
    )
    assert script.get_revision("0037_mainnet_foundation").down_revision == (
        "0036_withdrawal_foundation"
    )
    assert script.get_revision("0036_withdrawal_foundation").down_revision == (
        "0035_testnet_safety"
    )
    assert script.get_revision("0035_testnet_safety").down_revision == (
        "0034_auto_trader_selection"
    )
    assert script.get_revision("0034_auto_trader_selection").down_revision == (
        "0033_testnet_mirror"
    )
    assert script.get_revision("0033_testnet_mirror").down_revision == (
        "0032_testnet_order_submission"
    )
    assert script.get_revision("0032_testnet_order_submission").down_revision == (
        "0031_testnet_agent_verification"
    )
    assert script.get_revision("0031_testnet_agent_verification").down_revision == (
        "0030_testnet_foundations"
    )
    assert script.get_revision("0030_testnet_foundations").down_revision == (
        "0029_shadow_alerts"
    )
    assert script.get_revision("0029_shadow_alerts").down_revision == (
        "0028_shadow_executor_ledger"
    )
    assert script.get_revision("0028_shadow_executor_ledger").down_revision == (
        "0027_shadow_pending_entries"
    )
    assert script.get_revision("0027_shadow_pending_entries").down_revision == (
        "0026_shadow_decision_pipeline"
    )
    assert script.get_revision("0026_shadow_decision_pipeline").down_revision == (
        "0025_shadow_api_foundations"
    )
    assert script.get_revision("0025_shadow_api_foundations").down_revision == (
        "0024_day2_foundations"
    )
    assert script.get_revision("0024_day2_foundations").down_revision == (
        "0023_asset_risk_signed_cert"
    )
    assert script.get_revision("0023_asset_risk_signed_cert").down_revision == (
        "0022_asset_risk_evidence"
    )
    assert script.get_revision("0022_asset_risk_evidence").down_revision == (
        "0021_day1_recovery_gap"
    )
    assert script.get_revision("0021_day1_recovery_gap").down_revision == (
        "0020_day1_reliability"
    )
    assert script.get_revision("0020_day1_reliability").down_revision == (
        "0019_discovery_lifecycle_audit"
    )
    assert script.get_revision("0019_discovery_lifecycle_audit").down_revision == (
        "0018_day1_final_compliance"
    )
    assert script.get_revision("0018_day1_final_compliance").down_revision == (
        "0017_critical_evidence"
    )
    assert script.get_revision("0017_critical_evidence").down_revision == (
        CONSENT_REVISION
    )
    assert script.get_revision(CONSENT_REVISION).down_revision == (
        PREVIOUS_REVISION
    )


@pytest.mark.integration
def test_trader_watchlist_model_matches_migrated_schema(migrated_postgres):
    assert TraderWatchlist.__table__ is Base.metadata.tables["trader_watchlist"]
    engine = create_engine_from_settings(migrated_postgres)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "compare_type": True,
                    "include_name": lambda name, type_, parent: (
                        type_ != "table" or name == "trader_watchlist"
                    ),
                    "include_object": lambda obj, name, type_, *_: (
                        type_ != "table" or name == "trader_watchlist"
                    ),
                },
            )
            diffs = compare_metadata(context, Base.metadata)
        assert diffs == []

        inspector = inspect(engine)
        columns = {
            column["name"]: column
            for column in inspector.get_columns("trader_watchlist")
        }
        assert columns["monitoring_authorized"]["nullable"] is False
        assert "false" in str(columns["monitoring_authorized"]["default"])
        assert columns["consent_granted_at"]["nullable"] is True
        assert columns["consent_revoked_at"]["nullable"] is True

        model_checks = {
            constraint.name
            for constraint in TraderWatchlist.__table__.constraints
            if constraint.__class__.__name__ == "CheckConstraint"
        }
        database_checks = {
            constraint["name"]
            for constraint in inspector.get_check_constraints(
                "trader_watchlist"
            )
        }
        assert "ck_watchlist_monitoring_consent" in model_checks
        assert model_checks == database_checks
    finally:
        engine.dispose()


@pytest.mark.integration
def test_upgrade_does_not_grant_consent_or_delete_existing_rows(
    migrated_postgres,
):
    config = alembic_config()
    engine = create_engine_from_settings(migrated_postgres)
    owner = f"migration-consent-{uuid4().hex}"
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
    candidate_id = uuid4()
    entry_id = uuid4()

    try:
        command.downgrade(config, PREVIOUS_REVISION)

        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO trader_candidates "
                    "(id, wallet_address, source, display_label) "
                    "VALUES (:id, :wallet, 'migration_test', 'Migration')"
                ),
                {"id": candidate_id, "wallet": wallet},
            )
            connection.execute(
                text(
                    "INSERT INTO trader_watchlist "
                    "(id, owner_id, trader_candidate_id, wallet_address, "
                    " status, slot_number) "
                    "VALUES (:id, :owner, :candidate, :wallet, 'ACTIVE', 1)"
                ),
                {
                    "id": entry_id,
                    "owner": owner,
                    "candidate": candidate_id,
                    "wallet": wallet,
                },
            )

        command.upgrade(config, CONSENT_REVISION)

        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT status, slot_number, monitoring_authorized, "
                    "consent_granted_at, consent_revoked_at "
                    "FROM trader_watchlist WHERE id = :id"
                ),
                {"id": entry_id},
            ).one()

        # The legacy ACTIVE row survives but is NOT authorized.
        assert row.status == "ACTIVE"
        assert row.slot_number == 1
        assert row.monitoring_authorized is False
        assert row.consent_granted_at is None
        assert row.consent_revoked_at is None

        # Downgrade drops only the consent columns, never the row.
        command.downgrade(config, PREVIOUS_REVISION)
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT count(*) FROM trader_watchlist WHERE id = :id"),
                {"id": entry_id},
            ).scalar_one() == 1
    finally:
        try:
            command.upgrade(config, "head")
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM trader_candidates WHERE id = :id"),
                    {"id": candidate_id},
                )
        finally:
            engine.dispose()
