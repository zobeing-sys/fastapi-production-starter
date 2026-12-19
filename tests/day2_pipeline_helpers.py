"""A synthetic Shadow world for decision-pipeline tests. TEST DATABASE ONLY.

Every wallet, price and score input is invented. Source events are inserted as
the position worker would write them; nothing reaches a network or exchange.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text

from app.decision.capital_store import insert_capital_configuration
from app.decision.evidence import MarketSnapshot
from app.decision.intents import EngineVerdict, persist_decision_once
from app.decision.pending import process_pending
from app.decision.pipeline import run_pass
from app.decision.risk_engine import RiskInput, evaluate
from app.decision.scoring_policy import ScoringPolicy
from app.services.asset_risk_market_evidence import parse_meta_and_asset_ctxs
from tests.asset_risk_review_helpers import fixture_meta
from tests.day2_helpers import capital_config, intent_fields
from tests.evidence_helpers import random_wallet, set_feed, set_wallet_evidence

D = Decimal
MARK = D("100000")
HEALTHY = {"state": "HEALTHY", "new_risk_gate": "OPEN_EVIDENCE_ONLY"}
OTHER_SIDE = {"LONG": "SHORT", "SHORT": "LONG"}


def utcnow() -> datetime:
    return datetime.now(UTC)


class World:
    """One owner with capital, followed traders and their synthetic history."""

    def __init__(self, engine, make_asset):
        self.engine, self.make_asset = engine, make_asset
        self.owner = f"pipe-{uuid4().hex[:20]}"
        self.prices: dict[str, Decimal] = {}
        self.traders: dict[str, object] = {}
        self.health = HEALTHY
        self.market_age = 0
        self.market_calls = 0
        self.slot = 0
        with engine.begin() as connection:
            set_feed(connection, utcnow(), message_age=0, published_age=0)

    # -- setup -----------------------------------------------------------

    def capital(self, atc="1000.00", mode="STANDARD_10", units=10, profile="STANDARD"):
        with self.engine.begin() as connection:
            self.capital_id, self.snapshot = insert_capital_configuration(
                connection,
                self.owner,
                capital_config(atc, mode, units, profile),
                actor="test",
            )

    def asset(self, state="RISK_NORMAL") -> str:
        asset_id = self.make_asset(state)
        coin = self.scalar("SELECT asset_symbol FROM asset_registry WHERE id = :i",
                           i=asset_id)
        self.prices[coin] = MARK
        return coin

    def trader(self, *, history=True, days=14, roi="0.40", opens=30) -> str:
        wallet = random_wallet()
        self.slot += 1
        now = utcnow()
        since = now - timedelta(days=40)
        with self.engine.begin() as connection:
            candidate = connection.execute(text("""
                INSERT INTO trader_candidates
                    (id, wallet_address, source, display_label)
                VALUES (gen_random_uuid(), :w, 'pipeline_test', 'Synthetic')
                RETURNING id
            """), {"w": wallet}).scalar_one()
            params = {"c": candidate, "w": wallet, "o": self.owner, "s": self.slot,
                      "since": since}
            connection.execute(text("""
                INSERT INTO trader_watchlist
                    (id, owner_id, trader_candidate_id, wallet_address, status,
                     slot_number, monitoring_authorized, consent_granted_at,
                     activated_at)
                VALUES (gen_random_uuid(), :o, :c, :w, 'ACTIVE', :s, true, :since,
                        :since)
            """), params)
            connection.execute(text("""
                INSERT INTO trader_follows (id, owner_id, trader_candidate_id, status)
                VALUES (gen_random_uuid(), 'primary', :c, 'FOLLOWED')
            """), params)
            connection.execute(text("""
                INSERT INTO trader_position_monitor_states
                    (id, trader_candidate_id, wallet_address, baseline_initialized,
                     created_at)
                VALUES (gen_random_uuid(), :c, :w, true, :since)
            """), params)
            self.signal(wallet, connection=connection)
            self.traders[wallet] = candidate
            if history:
                self._metrics(connection, candidate, now, days, D(roi))
                self._history(connection, wallet, now, opens)
        return wallet

    def signal(self, wallet, *, age=0, connection=None):
        if connection is None:
            with self.engine.begin() as own:
                return self.signal(wallet, age=age, connection=own)
        set_wallet_evidence(connection, wallet, utcnow(), success_age=age,
                            reconciliation_age=age)

    def _metrics(self, connection, candidate, now, days, roi):
        for age in range(days):
            connection.execute(text("""
                INSERT INTO trader_metrics_snapshots
                    (id, trader_candidate_id, source, total_pnl_usd,
                     realized_pnl_usd, unrealized_pnl_usd, roi, volume_usd,
                     total_trades, account_value_usd, observed_at)
                VALUES (gen_random_uuid(), :c, 'nansen', 80000, 60000, 20000, :roi,
                        200000, 150, 250000, :at)
            """), {"c": candidate, "roi": roi, "at": now - timedelta(days=age)})

    def _history(self, connection, wallet, now, count):
        """Decided OPENs with completed positions from before the capital setup."""
        for index in range(count):
            at = now - timedelta(days=20, minutes=index)
            event_id = self._event(connection, wallet, "OLD", "OPEN", at=at,
                                   created_at=at + timedelta(seconds=2))
            self._event(connection, wallet, "OLD", "FULL_CLOSE",
                        at=at + timedelta(seconds=30), side="LONG",
                        created_at=at + timedelta(seconds=32))
            risk = evaluate(RiskInput(
                capital=self.snapshot, action="OPEN",
                target_notional=self.snapshot.base_unit,
                min_executable_notional=D("10")))
            persist_decision_once(
                connection,
                intent_fields(
                    source_event_id=event_id, source_wallet=wallet,
                    capital_configuration_id=self.capital_id, capital=self.snapshot,
                    asset="OLD", t0_source_event_at=at,
                    t1_detected_at=at + timedelta(seconds=2),
                    t2_decided_at=at + timedelta(seconds=3),
                    decision_detail={"base_unit_executable": True},
                ),
                risk, None, EngineVerdict(ScoringPolicy(), "COPY_QUALITY_REJECT"),
            )

    # -- source events ---------------------------------------------------

    def _event(self, connection, wallet, asset, kind, *, at, side="LONG", before=None,
               after=None, entry=MARK, entry_before=MARK, status="APPLIED",
               created_at=None, detected=None):
        defaults = {"OPEN": (None, 1), "INCREASE": (1, 2), "REDUCE": (1, D("0.5")),
                    "FULL_CLOSE": (1, None), "REVERSAL": (1, 1)}[kind]
        before = defaults[0] if before is None else before
        after = defaults[1] if after is None else after
        event_id = connection.execute(text("""
            INSERT INTO trader_position_events
                (id, trader_candidate_id, wallet_address, asset, event_type,
                 previous_side, current_side, previous_size, current_size,
                 previous_entry_price, current_entry_price, detected_price, source,
                 source_event_at,
                 observed_at, deduplication_key, raw_evidence, processing_status,
                 source_normalization_version, created_at)
            VALUES (gen_random_uuid(), :c, :w, :asset, :kind, :pside, :cside, :before,
                    :after, :pentry, :centry, :detected, 'pipeline_test', :at,
                    COALESCE(CAST(:at AS timestamptz), clock_timestamp()), :key,
                    CAST('{}' AS jsonb), :status, 'test-normalization-v1',
                    COALESCE(CAST(:created AS timestamptz), clock_timestamp()))
            RETURNING id
        """), {
            "c": self.traders[wallet], "w": wallet, "asset": asset, "kind": kind,
            "pside": None if before is None
            else OTHER_SIDE[side] if kind == "REVERSAL" else side,
            "cside": None if after is None else side,
            "before": before, "after": after,
            "pentry": None if before is None else entry_before,
            "centry": None if after is None else entry,
            "at": at, "key": uuid4().hex, "status": status, "created": created_at,
            "detected": detected,
        }).scalar_one()
        return event_id

    def event(self, wallet, asset, kind, *, age=1, side="LONG", held=True, **values):
        """One new source event; ``held`` keeps the current position in step."""
        at = None if age is None else utcnow() - timedelta(seconds=age)
        with self.engine.begin() as connection:
            event_id = self._event(connection, wallet, asset, kind, at=at, side=side,
                                   **values)
            connection.execute(text(
                "DELETE FROM trader_position_snapshots "
                "WHERE trader_candidate_id = :c AND asset = :a"),
                {"c": self.traders[wallet], "a": asset})
            if held and kind != "FULL_CLOSE":
                connection.execute(text("""
                    INSERT INTO trader_position_snapshots
                        (id, trader_candidate_id, wallet_address, asset, side, size,
                         entry_price, source, observed_at)
                    VALUES (gen_random_uuid(), :c, :w, :a, :side, 1, 100000,
                            'pipeline_test', now())
                """), {"c": self.traders[wallet], "w": wallet, "a": asset,
                       "side": side})
        return event_id

    # -- run and read ----------------------------------------------------

    def market(self):
        self.market_calls += 1
        entries = {}
        for coin, price in self.prices.items():
            entries.update(parse_meta_and_asset_ctxs(
                fixture_meta(coin, mark=str(price))))
        return MarketSnapshot(utcnow() - timedelta(seconds=self.market_age), entries)

    def run(self, **overrides):
        options = {
            "owner_id": self.owner, "follow_owner": "primary",
            "market_provider": self.market,
            "health_provider": lambda connection, now: self.health, **overrides,
        }
        return run_pass(self.engine, **options)

    def pending(self, **overrides):
        """One pass of the Pending Entry timer (watch, revalidate, expire)."""
        options = {
            "owner_id": self.owner, "follow_owner": "primary",
            "market_provider": self.market,
            "health_provider": lambda connection, now: self.health, **overrides,
        }
        return process_pending(self.engine, **options)

    def entry(self, event_id):
        """The Pending Entry created by the primary OPEN decision of an event."""
        with self.engine.connect() as connection:
            return connection.execute(text("""
                SELECT p.* FROM shadow_pending_entries p
                WHERE p.source_event_id = :e AND p.owner_id = :o
            """), {"e": event_id, "o": self.owner}).one_or_none()

    def entry_events(self, entry_id):
        with self.engine.connect() as connection:
            return connection.execute(text("""
                SELECT * FROM shadow_pending_entry_events
                WHERE pending_entry_id = :p ORDER BY sequence
            """), {"p": entry_id}).all()

    def entry_status(self, event_id):
        entry = self.entry(event_id)
        terminal = [e for e in self.entry_events(entry.pending_entry_id)
                    if e.status != "USER_OVERRIDE_RECEIVED"]
        return terminal[0].status if terminal else None

    def override(self, event_id, *, choice="BASE_UNIT", preset=None, amount=None,
                 execute_now=True, request_id=None):
        from app.services.shadow_pending_entries import (
            OverrideRequest,
            record_user_override,
        )
        entry = self.entry(event_id)
        with self.engine.begin() as connection:
            return record_user_override(
                connection, owner_id=self.owner,
                pending_entry_id=entry.pending_entry_id,
                request=OverrideRequest(
                    request_id or uuid4(), choice, preset,
                    None if amount is None else D(amount), execute_now))

    def expire_timer(self, event_id, seconds=61):
        """TEST ONLY: move the timer into the past (bypasses append-only)."""
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(text("""
                UPDATE shadow_pending_entries
                SET timer_started_at = timer_started_at - make_interval(secs => :s),
                    timer_expires_at = timer_expires_at - make_interval(secs => :s)
                WHERE source_event_id = :e AND owner_id = :o
            """), {"s": seconds, "e": event_id, "o": self.owner})

    def revalidation(self, event_id):
        """The child execution intent written at T+60, if any."""
        with self.engine.connect() as connection:
            return connection.execute(text("""
                SELECT c.* FROM execution_intents c
                JOIN execution_intents p
                  ON p.execution_intent_id = c.parent_intent_id
                WHERE p.source_event_id = :e
            """), {"e": event_id}).one_or_none()

    def scalar(self, sql, **params):
        with self.engine.connect() as connection:
            return connection.execute(text(sql), params).scalar_one()

    def decisions(self, event_id=None):
        with self.engine.connect() as connection:
            return connection.execute(text("""
                SELECT i.* FROM execution_intents i
                JOIN capital_configurations c ON c.id = i.capital_configuration_id
                WHERE c.owner_id = :o AND i.asset <> 'OLD'
                  AND i.parent_intent_id IS NULL
                  AND (CAST(:e AS uuid) IS NULL OR i.source_event_id = :e)
                ORDER BY i.decision_sequence
            """), {"o": self.owner, "e": event_id}).all()

    def decision(self, event_id):
        rows = self.decisions(event_id)
        assert len(rows) == 1, rows
        return rows[0]

    def open_position(self, wallet, asset, side="LONG"):
        """An accepted OPEN executed at one Base Unit (owner: execute now)."""
        event_id = self.event(wallet, asset, "OPEN", side=side)
        self.run()
        row = self.decision(event_id)
        assert row.decision_outcome == "ACCEPTED", row.decision_detail
        self.override(event_id)
        self.pending()
        assert self.entry_status(event_id) == "EXECUTED_SHADOW", (
            self.entry_events(self.entry(event_id).pending_entry_id))
        return row

    def pause(self, wallet, paused=True):
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO shadow_trader_pause_events
                    (owner_id, trader_candidate_id, new_risk_paused, client_request_id)
                VALUES (:o, :c, :p, gen_random_uuid())
            """), {"o": self.owner, "c": self.traders[wallet], "p": paused})

    def execute(self, sql, **params):
        with self.engine.begin() as connection:
            connection.execute(text(sql), params)

    def purge(self):
        wallets = list(self.traders)
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(text("""
                DELETE FROM audit_events WHERE target IN (
                    SELECT 'execution_intent:' || i.execution_intent_id
                    FROM execution_intents i
                    JOIN capital_configurations c ON c.id = i.capital_configuration_id
                    WHERE c.owner_id = :o)
            """), {"o": self.owner})
            connection.execute(text("""
                DELETE FROM audit_events WHERE target IN (
                    SELECT 'pending_entry:' || pending_entry_id
                    FROM shadow_pending_entries WHERE owner_id = :o)
            """), {"o": self.owner})
            connection.execute(text("""
                DELETE FROM audit_events WHERE target IN (
                    SELECT 'shadow_position:' || position_id
                    FROM shadow_positions WHERE owner_id = :o)
            """), {"o": self.owner})
            connection.execute(text("""
                DELETE FROM audit_events WHERE target IN (
                    SELECT CAST(incident_id AS text) FROM service_incidents
                    WHERE service = 'backend' AND incident_type LIKE 'DAY2_%'
                      AND evidence ->> 'owner_id' = :o)
            """), {"o": self.owner})
            connection.execute(text("""
                DELETE FROM service_incidents WHERE service = 'backend'
                  AND incident_type LIKE 'DAY2_%' AND evidence ->> 'owner_id' = :o
            """), {"o": self.owner})
            for table in ("shadow_alerts", "shadow_reconciliations",
                          "shadow_mapping_events",
                          "shadow_fills", "shadow_position_mappings",
                          "shadow_position_events", "shadow_positions",
                          "shadow_pending_entry_events", "shadow_pending_entries"):
                connection.execute(text(
                    f"DELETE FROM {table} WHERE owner_id = :o"), {"o": self.owner})
            connection.execute(text("""
                DELETE FROM execution_intents WHERE capital_configuration_id IN (
                    SELECT id FROM capital_configurations WHERE owner_id = :o)
            """), {"o": self.owner})
            for table in ("capital_configurations", "shadow_trader_pause_events"):
                connection.execute(text(
                    f"DELETE FROM {table} WHERE owner_id = :o"), {"o": self.owner})
            for table in ("trader_position_events", "trader_position_snapshots",
                          "trader_position_monitor_states", "trader_watchlist",
                          "wallet_source_evidence", "trader_candidates"):
                connection.execute(text(
                    f"DELETE FROM {table} WHERE wallet_address = ANY(:w)"),
                    {"w": wallets})
            for table in ("trader_metrics_snapshots", "trader_follows"):
                connection.execute(text(
                    f"DELETE FROM {table} WHERE trader_candidate_id = ANY(:c)"),
                    {"c": list(self.traders.values())})
            connection.execute(text(
                "DELETE FROM market_feed_freshness WHERE producer = 'test'"))


def detail_json(row) -> str:
    return json.dumps(row.decision_detail)
