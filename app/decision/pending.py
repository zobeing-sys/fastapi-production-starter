"""Pending Entry timer and T+60 revalidation (Prompt 3 Sections 32-40).

SHADOW ONLY. NO TRADING. NO ORDERS.

``process_pending`` runs on the server after every decision pass. The timer is
the two timestamps stored with the entry (database clock), so closing Base44,
a browser or the worker changes nothing: whatever is due is handled on the next
pass.

For every active entry, in its own transaction:

- While the timer runs, the entry is checked again on current evidence at its
  reserved size. Any failure cancels it at once (Sections 36-38): signal,
  Asset Authorization, Asset Risk, source closed or changed, entry too late,
  or a Risk Engine block. A canceled entry never comes back (Section 40).
- When it is due (T+60, or the owner asked to execute now), it is revalidated
  on fresh evidence, never on the initial decision (Sections 34-35). The size
  is the owner's override if any, else the Auto Fallback (Section 34: the
  Fallback Maximum, reduced by every Risk Engine allowance). The result is a
  child execution intent (``parent_intent_id``) and, if accepted, the Shadow
  position, filled by the Shadow executor (B4, ``app.decision.shadow_ledger``).
- If it cannot be revalidated within ``REVALIDATION_GRACE`` of being due (for
  example the worker was down, or no market data), it EXPIRES: an old timer
  never executes late.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.core.reference_clock import db_now
from app.decision import alerts as A
from app.decision import evidence as E
from app.decision import pending_store as S
from app.decision import reasons as R
from app.decision.capital_store import current_capital_configuration
from app.decision.evidence import MarketSnapshot, Part
from app.decision.intents import EngineVerdict, persist_intent
from app.decision.pipeline import (
    MARKET_MAX_AGE,
    Evaluation,
    _gather,
    default_health,
    evaluate_candidate,
    new_risk_fields,
    opened,
)
from app.decision.scoring_policy import ScoringPolicy
from app.decision.shadow_ledger import Mutation, record_mutation
from app.services.audit_journal import record_audit

LOG = logging.getLogger("fomocopy.shadow_pending")

REVALIDATION_GRACE = timedelta(seconds=30)
MARKET_DATA_UNAVAILABLE = "MARKET_DATA_UNAVAILABLE"
SHADOW_PENDING_ENTRY_RESOLVED = "SHADOW_PENDING_ENTRY_RESOLVED"
USER_OVERRIDE_SIMULATED = "USER_OVERRIDE_SIMULATED"
AUTO_FALLBACK_SIMULATED = "AUTO_FALLBACK_SIMULATED"

AUTO_FALLBACK = "AUTO_FALLBACK"
USER_OVERRIDE = "USER_OVERRIDE"
BASE_UNIT = "BASE_UNIT"

TOO_LATE_REASONS = frozenset(
    {
        R.ENTRY_DEVIATION,
        R.ENTRY_DEVIATION_UNKNOWN,
        R.EVENT_TOO_OLD,
        R.EVENT_AGE_UNKNOWN,
        R.HISTORICAL_NOT_ACTIONABLE,
    }
)
ASSET_NOT_AUTHORIZED_REASONS = frozenset(
    {R.ASSET_NOT_REGISTERED, R.ASSET_AUTHORIZATION_REVOKED}
)

MarketProvider = Callable[[], MarketSnapshot]
HealthProvider = Callable[[Any, datetime], dict]


@dataclass
class PendingResult:
    executed: int = 0
    canceled: int = 0
    expired: int = 0
    failed: list[tuple[UUID, str]] = field(default_factory=list)


def cancel_status(reasons, source_side: str | None) -> str:
    """Section 36-38 cancellation for a failed check, most specific first."""
    present = set(reasons)
    if present & {R.SIGNAL_UNRELIABLE, R.GLOBAL_HEALTH_BLOCKED}:
        return S.CANCELED_SIGNAL_UNRELIABLE
    if present & ASSET_NOT_AUTHORIZED_REASONS:
        return S.CANCELED_ASSET_NOT_AUTHORIZED
    if present & set(R.ASSET_RISK_REASON.values()):
        return S.CANCELED_ASSET_RISK_CHANGED
    if R.SOURCE_POSITION_CHANGED in present:
        return (
            S.CANCELED_SOURCE_CLOSED if source_side is None
            else S.CANCELED_SOURCE_CHANGED
        )
    if present & TOO_LATE_REASONS:
        return S.CANCELED_TOO_LATE
    if R.UNIT_TOO_SMALL_FOR_ASSET in present:
        return S.CANCELED_UNIT_TOO_SMALL
    return S.CANCELED_RISK


def sizing_for(state: S.EntryState, capital) -> tuple[str, Decimal, Decimal | None]:
    """(sizing source, target notional, owner amount) at revalidation.

    Current capital is used, never the one stored with the entry. The Risk
    Engine may still reduce the target or block it; it is never increased.
    """
    override = state.override
    if override is None:
        return AUTO_FALLBACK, capital.fallback_maximum, None
    if override.sizing_choice == "BASE_UNIT" or override.preset_id == "BASE_UNIT":
        return BASE_UNIT, capital.base_unit, override.requested_amount
    if override.preset_id == "FALLBACK_MAX":
        return USER_OVERRIDE, capital.fallback_maximum, override.requested_amount
    return USER_OVERRIDE, override.requested_amount, override.requested_amount


class _Processor:
    def __init__(
        self,
        engine,
        *,
        owner_id: str,
        follow_owner: str,
        market_provider: MarketProvider,
        health_provider: HealthProvider,
        policy: ScoringPolicy,
    ):
        self.engine = engine
        self.owner_id = owner_id
        self.follow_owner = follow_owner
        self.market_provider = market_provider
        self.health_provider = health_provider
        self.policy = policy
        self.market: MarketSnapshot | None = None
        self.result = PendingResult()

    def run(self) -> PendingResult:
        with self.engine.connect() as connection:
            ids = S.active_entry_ids(connection, self.owner_id)
        if not ids:
            return self.result
        try:  # outside any transaction; a failure leaves no price
            self.market = self.market_provider()
        except Exception as exc:
            LOG.warning("Market snapshot unavailable: %s", type(exc).__name__)
            self.market = None
        for entry_id in ids:
            try:
                with self.engine.begin() as connection:
                    self._one(connection, entry_id)
            except Exception as exc:
                LOG.error(
                    "Pending entry failed entry=%s error=%s",
                    entry_id,
                    type(exc).__name__,
                    exc_info=exc,
                )
                self.result.failed.append((entry_id, type(exc).__name__))
        return self.result

    # -- one entry -------------------------------------------------------

    def _one(self, connection, entry_id: UUID) -> None:
        # Same order as the decision pass: owner, then entry.
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"fomocopy_shadow_pipeline_v1:{self.owner_id}"},
        )
        S.lock_entry(connection, entry_id)
        state = S.load_entry_state(connection, entry_id, self.owner_id)
        if state is None or state.terminal is not None:
            return  # resolved by a concurrent run
        now = db_now(connection)
        market = self._fresh_market(now)
        if not state.due(now):
            self._watch(connection, state, now, market)
            return
        due_at = (
            state.override.created_at
            if state.override is not None and state.override.execute_now
            else state.entry.timer_expires_at
        )
        stale = now - due_at > REVALIDATION_GRACE
        if market is None and not stale:
            return  # retried next pass, still within the grace period
        if market is None or stale:
            self._finish(
                connection,
                state,
                S.EXPIRED,
                {
                    "reasons": [MARKET_DATA_UNAVAILABLE] if market is None else [],
                    "due_at": due_at,
                    "processed_at": now,
                },
            )
            self.result.expired += 1
            return
        self._revalidate(connection, state, now, market)

    def _fresh_market(self, now: datetime) -> MarketSnapshot | None:
        if self.market is None or now - self.market.fetched_at > MARKET_MAX_AGE:
            return None
        return self.market

    def _evaluate(
        self,
        connection,
        state: S.EntryState,
        now: datetime,
        market: MarketSnapshot,
        target: Decimal,
        sizing_source: str,
    ):
        """Current evidence against current exposure, without this entry."""
        entry = state.entry
        part = Part(E.source_event(connection, entry.source_event_id), "OPEN")
        configuration = current_capital_configuration(connection, self.owner_id)
        if configuration is None:
            raise RuntimeError("The owner has no capital configuration")
        capital_id, capital = configuration
        exposure = E.load_exposure(connection, self.owner_id, now).without_pending(
            part.chain
        )
        candidate = _gather(
            connection,
            part,
            now=now,
            owner_id=self.owner_id,
            follow_owner=self.follow_owner,
            capital_id=capital_id,
            capital=capital,
            market=market,
            health=self.health_provider(connection, now),
            exposure=exposure,
            policy=self.policy,
            scored=False,
        )
        # Section 35 refreshes price, entry quality and TOO_LATE, not the age
        # of the source event: that was checked when the entry was accepted.
        candidate = replace(candidate, age=entry.decision_event_age_seconds)
        evaluation = evaluate_candidate(
            candidate,
            exposure,
            market,
            self.policy,
            target=target,
            sizing_source=sizing_source,
            scored=False,
        )
        return candidate, evaluation, exposure, capital

    def _watch(
        self,
        connection,
        state: S.EntryState,
        now: datetime,
        market: MarketSnapshot | None,
    ) -> None:
        if market is None:
            return  # nothing to check against; the T+60 rules still apply
        entry = state.entry
        candidate, evaluation, _, _ = self._evaluate(
            connection, state, now, market, entry.reserved_notional, BASE_UNIT
        )
        if not evaluation.reasons:
            return
        status = cancel_status(
            evaluation.reasons,
            E.source_side(connection, entry.trader_candidate_id, entry.asset),
        )
        self._finish(
            connection,
            state,
            status,
            {
                "stage": "DURING_TIMER",
                "reasons": list(evaluation.reasons),
                "reject_reason_code": R.stored_code(evaluation.reasons),
                "asset_risk_state": candidate.asset_risk_state,
                "signal_status": candidate.signal_status,
                "processed_at": now,
            },
        )
        self.result.canceled += 1

    def _revalidate(
        self,
        connection,
        state: S.EntryState,
        now: datetime,
        market: MarketSnapshot,
    ) -> None:
        entry = state.entry
        configuration = current_capital_configuration(connection, self.owner_id)
        sizing_source, target, owner_amount = sizing_for(state, configuration[1])
        candidate, evaluation, exposure, _ = self._evaluate(
            connection, state, now, market, target, sizing_source
        )
        reject_code = R.stored_code(evaluation.reasons)
        before = exposure.positions.get(candidate.part.chain)
        after = before if reject_code else opened(candidate, evaluation, before)
        fields, live_reasons = new_risk_fields(
            candidate, evaluation, self.policy, rank=None, before=before, after=after
        )
        fields["parent_intent_id"] = entry.execution_intent_id
        fields["user_override_amount"] = owner_amount
        fields["decision_detail"].update(
            {
                "stage": "T60_REVALIDATION",
                "pending_entry_id": str(entry.pending_entry_id),
                "sizing_source": sizing_source,
                "pending_entry": False,
            }
        )
        intent_id = persist_intent(
            connection,
            fields,
            evaluation.risk,
            evaluation.sized,
            EngineVerdict(self.policy, reject_code, live_reasons),
        )
        if reject_code is None:
            record_mutation(
                connection,
                Mutation(self.owner_id, intent_id, candidate.part,
                         candidate.direction, before, after, now,
                         sizing_source=sizing_source),
                market,
            )
            status = S.EXECUTED_SHADOW
            self.result.executed += 1
        else:
            status = cancel_status(
                evaluation.reasons,
                E.source_side(connection, entry.trader_candidate_id, entry.asset),
            )
            self.result.canceled += 1
        self._finish(
            connection,
            state,
            status,
            _result_detail(evaluation, sizing_source, reject_code, now),
            result_intent_id=intent_id,
        )

    def _finish(
        self,
        connection,
        state: S.EntryState,
        status: str,
        detail: dict[str, Any],
        *,
        result_intent_id: UUID | None = None,
    ) -> None:
        override = state.override
        if override is not None:
            detail = {**detail, "override_event_id": str(override.event_id)}
        event_id = S.record_terminal(
            connection, state, status, detail=detail, result_intent_id=result_intent_id
        )
        simulated = override is not None and status == S.EXECUTED_SHADOW
        if status == S.EXECUTED_SHADOW:
            action = USER_OVERRIDE_SIMULATED if simulated else AUTO_FALLBACK_SIMULATED
        else:
            action = SHADOW_PENDING_ENTRY_RESOLVED
        entry = state.entry
        subject = f"pending_entry:{entry.pending_entry_id}"
        if status == S.EXECUTED_SHADOW:
            A.raise_alert(connection, entry.owner_id, action,
                          str(entry.pending_entry_id), subject=subject,
                          detail={"asset": entry.asset})
        elif status == S.CANCELED_SIGNAL_UNRELIABLE:
            A.raise_alert(connection, entry.owner_id,
                          A.SIGNAL_LOSS_DURING_PENDING_ENTRY,
                          str(entry.pending_entry_id), subject=subject,
                          detail={"asset": entry.asset, "wallet": entry.source_wallet})
        record_audit(
            connection,
            action=action,
            target=f"pending_entry:{state.entry.pending_entry_id}",
            after={
                "pending_entry_id": str(state.entry.pending_entry_id),
                "status": status,
                "event_id": str(event_id),
                "result_intent_id": None
                if result_intent_id is None
                else str(result_intent_id),
                "override_client_request_id": None
                if override is None
                else str(override.client_request_id),
                "execution_mode": "SHADOW",
            },
        )


def _result_detail(
    evaluation: Evaluation,
    sizing_source: str,
    reject_code: str | None,
    now: datetime,
) -> dict[str, Any]:
    sized = evaluation.sized
    return {
        "stage": "T60_REVALIDATION",
        "reasons": list(evaluation.reasons),
        "reject_reason_code": reject_code,
        "sizing_source": sizing_source,
        "target_notional": str(evaluation.target),
        "final_notional": None
        if reject_code or sized is None
        else str(sized.notional),
        "processed_at": now,
    }


def process_pending(
    engine,
    *,
    owner_id: str,
    follow_owner: str,
    market_provider: MarketProvider,
    health_provider: HealthProvider = default_health,
    policy: ScoringPolicy | None = None,
) -> PendingResult:
    """Check, revalidate or expire every active entry of one owner. Safe to
    repeat or interrupt: each entry commits on its own, and an entry can have
    only one terminal status."""
    return _Processor(
        engine,
        owner_id=owner_id,
        follow_owner=follow_owner,
        market_provider=market_provider,
        health_provider=health_provider,
        policy=policy or ScoringPolicy(),
    ).run()
