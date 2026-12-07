"""Safety coverage for durable read-only fill recovery."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db.session import create_engine_from_settings, create_session_factory
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_backfill import TraderPositionBackfill
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.services.hyperliquid_account_state import AccountSnapshot, PublicPosition
from app.services.position_backfill_recovery import _position_hash, recover_positions
from app.services.position_event_detector import PositionState


@pytest.mark.integration
def test_fill_backfill_reconstructs_and_persists_checkpoint(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
    checkpoint = datetime(2026, 12, 1, tzinfo=timezone.utc)
    current_at = checkpoint + timedelta(minutes=5)
    try:
        with factory.begin() as session:
            candidate = TraderCandidate(
                wallet_address=wallet,
                source="recovery_test",
                display_label="Recovery test",
            )
            session.add(candidate)
            session.flush()
            session.add(
                TraderPositionSnapshot(
                    trader_candidate_id=candidate.id,
                    wallet_address=wallet,
                    asset="BTC",
                    side="LONG",
                    size=Decimal("1"),
                    entry_price=Decimal("100"),
                    source="hyperliquid",
                    observed_at=checkpoint,
                )
            )
            session.add(
                TraderPositionMonitorState(
                    trader_candidate_id=candidate.id,
                    wallet_address=wallet,
                    baseline_initialized=True,
                    last_observed_at=checkpoint,
                    last_snapshot_at=checkpoint,
                    state_version=1,
                    state_hash="old",
                    processing_status="OBSERVED",
                )
            )
        current = AccountSnapshot(
            wallet=wallet,
            positions=(
                PublicPosition(
                    "BTC", "LONG", Decimal("2"), Decimal("105")
                ),
            ),
            source_time_ms=int(current_at.timestamp() * 1000),
            observed_at=current_at,
        )

        def fills_reader(_wallet, start_ms, end_ms):
            assert start_ms < end_ms
            return [
                {
                    "identity": "fill-1",
                    "asset": "BTC",
                    "side": "B",
                    "size": Decimal("1"),
                    "price": Decimal("110"),
                    "timestamp": checkpoint + timedelta(minutes=2),
                    "raw": {"tid": 1},
                }
            ]

        with factory.begin() as session:
            result = recover_positions(
                session, wallet, current, fills_reader=fills_reader
            )
            assert result["completion_status"] == "RECOVERED"
            assert result["recovered_count"] == 1
        with factory() as session:
            monitor = session.execute(
                select(TraderPositionMonitorState).where(
                    TraderPositionMonitorState.wallet_address == wallet
                )
            ).scalar_one()
            run = session.execute(
                select(TraderPositionBackfill).where(
                    TraderPositionBackfill.source_wallet == wallet
                )
            ).scalar_one()
            assert monitor.processing_status == "RECOVERED"
            assert monitor.last_confirmed_event_identity == "fill-1"
            assert run.completion_status == "RECOVERED"
            assert run.reconciliation_result["matches_source"] is True
    finally:
        with factory.begin() as session:
            candidate_ids = select(TraderCandidate.id).where(
                TraderCandidate.wallet_address == wallet
            )
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address == wallet
                )
            )
            session.execute(
                delete(TraderPositionBackfill).where(
                    TraderPositionBackfill.trader_candidate_id.in_(candidate_ids)
                )
            )
        engine.dispose()


@pytest.mark.integration
def test_mismatch_never_marks_recovered(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
    checkpoint = datetime(2026, 12, 2, tzinfo=timezone.utc)
    try:
        with factory.begin() as session:
            candidate = TraderCandidate(
                wallet_address=wallet,
                source="recovery_test",
                display_label="Recovery test",
            )
            session.add(candidate)
            session.flush()
            session.add(
                TraderPositionSnapshot(
                    trader_candidate_id=candidate.id,
                    wallet_address=wallet,
                    asset="BTC",
                    side="LONG",
                    size=Decimal("1"),
                    entry_price=Decimal("100"),
                    source="hyperliquid",
                    observed_at=checkpoint,
                )
            )
            session.add(
                TraderPositionMonitorState(
                    trader_candidate_id=candidate.id,
                    wallet_address=wallet,
                    baseline_initialized=True,
                    last_observed_at=checkpoint,
                    last_snapshot_at=checkpoint,
                    state_version=1,
                    state_hash="old",
                    processing_status="OBSERVED",
                )
            )
        current = AccountSnapshot(
            wallet, (), None, checkpoint + timedelta(minutes=3)
        )
        with factory.begin() as session:
            result = recover_positions(
                session, wallet, current, fills_reader=lambda *_args: []
            )
            assert result["completion_status"] == "RECONCILIATION_FAILED"
        with factory() as session:
            run = session.execute(
                select(TraderPositionBackfill).where(
                    TraderPositionBackfill.source_wallet == wallet
                )
            ).scalar_one()
            assert run.completion_status == "RECONCILIATION_FAILED"
    finally:
        with factory.begin() as session:
            session.execute(
                delete(TraderCandidate).where(
                    TraderCandidate.wallet_address == wallet
                )
            )
        engine.dispose()


def test_position_hash_normalizes_decimal_scale_and_retains_value():
    base = {"BTC": PositionState("LONG", Decimal("2"), Decimal("105"))}
    same_value = {
        "BTC": PositionState(
            "LONG", Decimal("2.000000000000000000"),
            Decimal("105.000000000000000000"),
        )
    }
    different_entry = {
        "BTC": PositionState("LONG", Decimal("2"), Decimal("110"))
    }

    assert _position_hash(base) == _position_hash(same_value)
    assert _position_hash(base) != _position_hash(different_entry)
