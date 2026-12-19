"""Database evidence for the Shadow decision pipeline. Read-only.

Every function reads through the caller's connection, so one decision sees one
consistent state. Missing evidence is returned as None and never replaced with
a favourable default. No network access: market data is passed in.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import text

from app.decision.order_sizing import AssetExecutionConstraints, constraints_from_meta
from app.decision.scoring import CompletedPosition, MetricsSnapshot, ObservedOpen
from app.decision.scoring import seconds as to_seconds
from app.decision.scoring_policy import ScoringPolicy

ZERO = Decimal(0)
OPPOSITE = {"LONG": "SHORT", "SHORT": "LONG"}


# --------------------------------------------------------------------------
# Source events
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceEvent:
    id: UUID
    candidate_id: UUID
    wallet: str
    asset: str
    event_type: str
    previous_side: str | None
    current_side: str | None
    previous_size: Decimal | None
    current_size: Decimal | None
    previous_entry_price: Decimal | None
    current_entry_price: Decimal | None
    detected_price: Decimal | None
    source_event_at: datetime | None
    detected_at: datetime
    processing_status: str
    normalization_version: str | None


@dataclass(frozen=True)
class Part:
    """One primary decision to make. A REVERSAL has two: FULL_CLOSE, OPEN."""

    event: SourceEvent
    action: str

    @property
    def chain(self) -> tuple[str, str]:
        return self.event.wallet, self.event.asset

    @property
    def key(self) -> tuple[UUID, str]:
        return self.event.id, self.action

    @property
    def direction(self) -> str | None:
        event = self.event
        if self.action == "FULL_CLOSE":
            return event.previous_side or event.current_side
        return event.current_side or event.previous_side


def decision_start(connection, owner_id: str) -> datetime | None:
    """Events recorded before the owner's first capital setup are not decided."""
    return connection.execute(
        text(
            "SELECT min(effective_from) FROM capital_configurations "
            "WHERE owner_id = :owner"
        ),
        {"owner": owner_id},
    ).scalar_one()


_EVENT_COLUMNS = """
    e.id, e.trader_candidate_id AS candidate_id,
    lower(e.wallet_address) AS wallet, e.asset, e.event_type,
    e.previous_side, e.current_side, e.previous_size, e.current_size,
    e.previous_entry_price, e.current_entry_price, e.detected_price,
    e.source_event_at,
    GREATEST(e.observed_at, e.created_at) AS detected_at,
    e.processing_status,
    e.source_normalization_version AS normalization_version
"""


def source_event(connection, event_id: UUID) -> SourceEvent:
    """One stored source event (a Pending Entry revalidates its own event)."""
    row = connection.execute(
        text(f"SELECT {_EVENT_COLUMNS} FROM trader_position_events e WHERE e.id = :id"),
        {"id": event_id},
    ).mappings().one()
    return SourceEvent(**row)


def pending_parts(connection, owner_id: str, since: datetime) -> list[Part]:
    """Every source event without all its primary decisions, oldest first.

    There is no checkpoint to lose: the stored decisions are the checkpoint.
    A wallet that left the Watchlist stays included once it has a decision, so
    the exits of a projected position are still recorded.
    """
    rows = connection.execute(
        text(f"""
            SELECT {_EVENT_COLUMNS},
                   ARRAY(
                       SELECT i.normalized_event_type FROM execution_intents i
                       WHERE i.source_event_id = e.id AND i.parent_intent_id IS NULL
                   ) AS decided
            FROM trader_position_events e
            WHERE e.created_at >= :since
              AND (
                  EXISTS (
                      SELECT 1 FROM trader_watchlist w
                      WHERE w.owner_id = :owner
                        AND w.trader_candidate_id = e.trader_candidate_id
                  )
                  OR EXISTS (
                      SELECT 1 FROM execution_intents p
                      JOIN capital_configurations c
                        ON c.id = p.capital_configuration_id
                      WHERE c.owner_id = :owner
                        AND p.source_wallet = lower(e.wallet_address)
                  )
              )
              AND NOT EXISTS (
                  SELECT 1 FROM execution_intents d
                  WHERE d.source_event_id = e.id AND d.parent_intent_id IS NULL
                    AND d.normalized_event_type = CASE e.event_type
                        WHEN 'REVERSAL' THEN 'OPEN' ELSE e.event_type END
              )
            ORDER BY COALESCE(e.source_event_at, e.observed_at), e.created_at, e.id
        """),
        {"owner": owner_id, "since": since},
    ).mappings()
    parts = []
    for row in rows:
        values = dict(row)
        decided = set(values.pop("decided"))
        event = SourceEvent(**values)
        actions = (
            ("FULL_CLOSE", "OPEN")
            if event.event_type == "REVERSAL"
            else (event.event_type,)
        )
        parts.extend(Part(event, a) for a in actions if a not in decided)
    return parts


# --------------------------------------------------------------------------
# Market data
# --------------------------------------------------------------------------


def positive(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number > 0 else None


@dataclass(frozen=True)
class MarketSnapshot:
    """Parsed ``metaAndAssetCtxs``; ``fetched_at`` is taken before the request."""

    fetched_at: datetime
    entries: dict[str, list[dict]]

    def _entry(self, asset: str) -> dict | None:
        found = self.entries.get(asset) or []
        if len(found) != 1 or found[0]["meta"].get("isDelisted"):
            return None  # unknown, ambiguous or delisted
        return found[0]

    def price(self, asset: str) -> Decimal | None:
        entry = self._entry(asset)
        return None if entry is None else positive(entry["ctx"].get("markPx"))

    def mid(self, asset: str) -> Decimal | None:
        entry = self._entry(asset)
        return None if entry is None else positive(entry["ctx"].get("midPx"))

    def impact(self, asset: str) -> tuple[Decimal, Decimal] | None:
        """Impact bid and ask (``impactPxs``), when both are valid."""
        entry = self._entry(asset)
        values = None if entry is None else entry["ctx"].get("impactPxs")
        if not isinstance(values, list) or len(values) != 2:
            return None
        bid, ask = positive(values[0]), positive(values[1])
        return None if bid is None or ask is None or bid > ask else (bid, ask)

    def constraints(self, asset: str) -> AssetExecutionConstraints | None:
        entry = self._entry(asset)
        if entry is None:
            return None
        try:
            return constraints_from_meta(entry)
        except ValueError:
            return None


# --------------------------------------------------------------------------
# Projected Shadow exposure
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Attribution:
    """Projected Shadow position of one trader on one asset, at entry value.

    ``deferred`` is the part of ``notional`` the trader already reduced but
    that is still below the executable minimum (D1).
    """

    direction: str
    size: Decimal
    notional: Decimal
    entry_price: Decimal
    deferred: Decimal = ZERO

    def record(self) -> dict[str, str]:
        return {k: str(v) for k, v in asdict(self).items()}

    @classmethod
    def load(cls, data: dict | None) -> Attribution | None:
        if not data:
            return None
        numbers = {k: Decimal(v) for k, v in data.items() if k != "direction"}
        return cls(direction=data["direction"], **numbers)

    def added(self, size: Decimal, notional: Decimal) -> Attribution:
        total_size, total = self.size + size, self.notional + notional
        return replace(
            self, size=total_size, notional=total, entry_price=total / total_size
        )

    def reduced(self, amount: Decimal, deferred: Decimal) -> Attribution | None:
        if amount >= self.notional:
            return None
        kept = self.notional - amount
        return replace(
            self,
            size=self.size * kept / self.notional,
            notional=kept,
            deferred=deferred,
        )

    def pnl(self, price: Decimal, amount: Decimal | None = None) -> Decimal:
        """Gross P&L of ``amount`` (entry value) at ``price``; no fees."""
        amount = self.notional if amount is None else amount
        move = (price - self.entry_price) / self.entry_price * amount
        return move if self.direction == "LONG" else -move


@dataclass(frozen=True)
class PendingHold:
    """An active Pending Entry (B3). It holds capacity and a position slot
    until it is executed or canceled, but it is not a position: it has no
    P&L and nothing to exit."""

    pending_entry_id: UUID | None
    direction: str
    notional: Decimal


@dataclass
class Exposure:
    """Mutable during one pass, so each acceptance counts for the next one."""

    positions: dict[tuple[str, str], Attribution] = field(default_factory=dict)
    realized_today: Decimal | None = ZERO  # None: an exit had no known price
    pending: dict[tuple[str, str], PendingHold] = field(default_factory=dict)

    def gross(self, asset: str | None = None) -> Decimal:
        return sum(
            (p.notional for (_, a), p in self.positions.items() if asset in (None, a)),
            ZERO,
        )

    def reserved(self, asset: str | None = None) -> Decimal:
        return sum(
            (p.notional for (_, a), p in self.pending.items() if asset in (None, a)),
            ZERO,
        )

    def slots(self) -> int:
        """Positions plus active pending entries (max simultaneous positions)."""
        return len(self.positions) + len(self.pending)

    def others_on(
        self, wallet: str, asset: str
    ) -> list[Attribution | PendingHold]:
        return [
            p
            for (w, a), p in (*self.positions.items(), *self.pending.items())
            if a == asset and w != wallet
        ]

    def without_pending(self, key: tuple[str, str]) -> Exposure:
        """A copy without one pending entry: what it is revalidated against."""
        pending = {k: v for k, v in self.pending.items() if k != key}
        return replace(self, positions=dict(self.positions), pending=pending)

    def daily_loss(self, market: MarketSnapshot | None) -> Decimal | None:
        """Loss of the UTC day, or None when any part of it is unknown.

        Open losses count in full; open gains never offset anything.
        """
        if self.realized_today is None:
            return None
        total = self.realized_today
        for (_, asset), position in self.positions.items():
            price = market.price(asset) if market else None
            if price is None:
                return None
            total += min(ZERO, position.pnl(price))
        return max(ZERO, -total)

    def apply(self, key: tuple[str, str], after: Attribution | None) -> None:
        if after is None:
            self.positions.pop(key, None)
        else:
            self.positions[key] = after


def load_exposure(connection, owner_id: str, now: datetime) -> Exposure:
    rows = connection.execute(
        text("""
            SELECT DISTINCT ON (i.source_wallet, i.asset)
                   i.source_wallet, i.asset,
                   i.decision_detail -> 'attribution' -> 'after' AS state
            FROM execution_intents i
            JOIN capital_configurations c ON c.id = i.capital_configuration_id
            WHERE c.owner_id = :owner
              AND i.decision_detail -> 'attribution' IS NOT NULL
            ORDER BY i.source_wallet, i.asset, i.decision_sequence DESC
        """),
        {"owner": owner_id},
    )
    positions = {}
    for wallet, asset, state in rows:
        position = Attribution.load(state)
        if position is not None:
            positions[(wallet, asset)] = position
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    realized, unknown = connection.execute(
        text("""
            SELECT COALESCE(sum(CAST(i.decision_detail ->> 'realized_pnl' AS numeric)),
                            0),
                   count(*) FILTER (
                       WHERE i.decision_detail ->> 'realized_pnl_status' = 'UNKNOWN')
            FROM execution_intents i
            JOIN capital_configurations c ON c.id = i.capital_configuration_id
            WHERE c.owner_id = :owner AND i.t2_decided_at >= :day
        """),
        {"owner": owner_id, "day": day},
    ).one()
    # Simulated fees and slippage of the day are losses too (B4 executor).
    costs = connection.execute(
        text("""
            SELECT COALESCE(sum(fee_usd + slippage_usd), 0) FROM shadow_fills
            WHERE owner_id = :owner AND price_status = 'KNOWN'
              AND simulated_execution_at >= :day
        """),
        {"owner": owner_id, "day": day},
    ).scalar_one()
    realized -= costs
    pending = {
        (row.source_wallet, row.asset): PendingHold(
            row.pending_entry_id, row.direction, row.reserved_notional
        )
        for row in connection.execute(
            text("""
                SELECT p.pending_entry_id, p.source_wallet, p.asset, p.direction,
                       p.reserved_notional
                FROM shadow_pending_entries p
                WHERE p.owner_id = :owner
                  AND NOT EXISTS (
                      SELECT 1 FROM shadow_pending_entry_events t
                      WHERE t.pending_entry_id = p.pending_entry_id
                        AND t.status <> 'USER_OVERRIDE_RECEIVED'
                  )
            """),
            {"owner": owner_id},
        )
    }
    return Exposure(positions, None if unknown else realized, pending)


# --------------------------------------------------------------------------
# Trader state and scores
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TraderState:
    followed: bool
    authorized: bool
    paused: bool
    watchlist_status: str | None
    monitored_since: datetime | None


def trader_state(
    connection, *, owner_id: str, follow_owner: str, candidate_id: UUID
) -> TraderState:
    row = connection.execute(
        text("""
            SELECT EXISTS (
                       SELECT 1 FROM trader_follows f
                       WHERE f.owner_id = :follow_owner
                         AND f.trader_candidate_id = :candidate
                         AND f.status = 'FOLLOWED'
                   ) AS followed,
                   COALESCE((
                       SELECT p.new_risk_paused FROM shadow_trader_pause_events p
                       WHERE p.owner_id = :owner AND p.trader_candidate_id = :candidate
                       ORDER BY p.sequence DESC LIMIT 1
                   ), false) AS paused,
                   w.status AS watchlist_status,
                   COALESCE(w.status = 'ACTIVE' AND w.monitoring_authorized
                       AND w.consent_granted_at IS NOT NULL
                       AND w.consent_revoked_at IS NULL, false) AS authorized,
                   CASE WHEN w.activated_at IS NOT NULL AND m.created_at IS NOT NULL
                       THEN GREATEST(w.activated_at, m.created_at)
                   END AS monitored_since
            FROM (SELECT 1) one
            LEFT JOIN LATERAL (
                SELECT * FROM trader_watchlist
                WHERE owner_id = :owner AND trader_candidate_id = :candidate
                ORDER BY (status = 'ACTIVE') DESC, created_at DESC LIMIT 1
            ) w ON true
            LEFT JOIN trader_position_monitor_states m
                ON m.trader_candidate_id = :candidate
        """),
        {"owner": owner_id, "follow_owner": follow_owner, "candidate": candidate_id},
    ).mappings().one()
    return TraderState(**row)


def metrics_snapshots(
    connection, candidate_id: UUID, now: datetime, policy: ScoringPolicy
) -> list[MetricsSnapshot]:
    rows = connection.execute(
        text("""
            SELECT observed_at, total_pnl_usd AS total_pnl,
                   realized_pnl_usd AS realized_pnl,
                   unrealized_pnl_usd AS unrealized_pnl, roi, volume_usd AS volume,
                   total_trades AS trades, account_value_usd AS account_value
            FROM trader_metrics_snapshots
            WHERE trader_candidate_id = :candidate AND source = 'nansen'
              AND observed_at BETWEEN :since AND :now
            ORDER BY observed_at, id
        """),
        {
            "candidate": candidate_id,
            "since": now - timedelta(days=policy.trader_lookback_days),
            "now": now,
        },
    ).mappings()
    return [MetricsSnapshot(**row) for row in rows]


def observed_opens(
    connection, owner_id: str, wallet: str, now: datetime, policy: ScoringPolicy
) -> list[ObservedOpen]:
    """Every OPEN already decided for this wallet, accepted or not."""
    rows = connection.execute(
        text("""
            SELECT i.t0_source_event_at AS t0, i.t1_detected_at AS t1,
                   i.t2_decided_at AS t2, i.entry_quality,
                   CAST(i.decision_detail ->> 'base_unit_executable' AS boolean) AS fits
            FROM execution_intents i
            JOIN capital_configurations c ON c.id = i.capital_configuration_id
            WHERE c.owner_id = :owner AND i.source_wallet = :wallet
              AND i.normalized_event_type = 'OPEN' AND i.parent_intent_id IS NULL
              AND i.t2_decided_at >= :since AND i.t2_decided_at < :now
            ORDER BY i.decision_sequence
        """),
        {
            "owner": owner_id,
            "wallet": wallet,
            "since": now - timedelta(days=policy.copyability_window_days),
            "now": now,
        },
    )
    return [
        ObservedOpen(
            detection_delay=None if r.t0 is None else to_seconds(r.t1 - r.t0),
            decision_delay=None if r.t0 is None else to_seconds(r.t2 - r.t0),
            entry_quality=r.entry_quality,
            base_unit_executable=r.fits,
        )
        for r in rows
    ]


def completed_positions(
    connection, candidate_id: UUID, now: datetime, policy: ScoringPolicy
) -> list[CompletedPosition]:
    """Source positions whose start and end were both observed."""
    rows = connection.execute(
        text("""
            SELECT asset, event_type, COALESCE(source_event_at, observed_at) AS at
            FROM trader_position_events
            WHERE trader_candidate_id = :candidate
              AND COALESCE(source_event_at, observed_at) BETWEEN :since AND :now
            ORDER BY COALESCE(source_event_at, observed_at), created_at, id
        """),
        {
            "candidate": candidate_id,
            "since": now - timedelta(days=policy.copyability_window_days),
            "now": now,
        },
    )
    running: dict[str, tuple[datetime, int]] = {}
    completed = []
    for asset, event_type, at in rows:
        if event_type in ("INCREASE", "REDUCE"):
            if asset in running:
                started, changes = running[asset]
                running[asset] = (started, changes + 1)
            continue
        if event_type in ("FULL_CLOSE", "REVERSAL") and asset in running:
            started, changes = running.pop(asset)
            completed.append(
                CompletedPosition(
                    duration=to_seconds(at - started),
                    size_changes=changes,
                    reversed=event_type == "REVERSAL",
                )
            )
        if event_type in ("OPEN", "REVERSAL"):
            running[asset] = (at, 0)
    return completed


def source_side(connection, candidate_id: UUID, asset: str) -> str | None:
    """Side the trader holds now; None when flat."""
    return connection.execute(
        text(
            "SELECT side FROM trader_position_snapshots "
            "WHERE trader_candidate_id = :candidate AND asset = :asset"
        ),
        {"candidate": candidate_id, "asset": asset},
    ).scalar_one_or_none()


def caution_position_count(connection, exposure: Exposure, prefix: str) -> int:
    markets = [
        prefix + asset for _, asset in (*exposure.positions, *exposure.pending)
    ]
    caution = set(
        connection.execute(
            text(
                "SELECT market_identifier FROM asset_registry "
                "WHERE risk_state = 'RISK_CAUTION' AND market_identifier = ANY(:m)"
            ),
            {"m": markets},
        ).scalars()
    )
    return sum(market in caution for market in markets)


def source_price(part: Part) -> Decimal | None:
    """The price the trader got for this OPEN or INCREASE, if it is known."""
    event = part.event
    if part.action == "OPEN":
        return positive(event.current_entry_price) or positive(event.detected_price)
    fill = positive(event.detected_price)
    if fill is not None:
        return fill
    before, after = positive(event.previous_size), positive(event.current_size)
    entry_before = positive(event.previous_entry_price)
    entry_after = positive(event.current_entry_price)
    if None in (before, after, entry_before, entry_after) or after <= before:
        return None
    return positive((after * entry_after - before * entry_before) / (after - before))


def changed_share(part: Part) -> Decimal | None:
    """Size change of an INCREASE or REDUCE as a share of the previous size."""
    before, after = positive(part.event.previous_size), part.event.current_size
    if before is None or after is None:
        return None
    return abs(Decimal(after) - before) / before
