"""Shadow Decision Engine pipeline (Prompt 3 Sections 5, 14-16, 20-25, 41).

``run_pass`` turns source events into stored decisions. SHADOW ONLY: it writes
``execution_intents`` rows and audit events, never an order. Scoring uses the
PROVISIONAL policy, which is approved for development and synthetic testing
only.

Restart safety. Pending work is every event without its primary decision, so
there is no checkpoint to lose. Each decision commits together with its audit
event and its projected position. The OPEN candidates of a pass are ranked and
stored in ONE transaction, so a crash cannot produce two "top-ranked" picks.

Order. Events of one trader and asset are decided strictly in source order. A
REVERSAL is a FULL_CLOSE followed by an OPEN. Exits are never blocked, and a
failing entry never delays a later exit.

An accepted NEW OPEN does not open anything: it becomes a durable Pending
Entry with a server-side 60-second timer (batch B3, ``app.decision.pending``).
Only its T+60 revalidation can open the position. An accepted INCREASE, REDUCE
or FULL_CLOSE mirrors at once.

Every accepted fill goes through the Shadow executor (batch B4,
``app.decision.shadow_ledger``) in the decision's own transaction: a simulated
fill with estimated fee and slippage, the per-trader Attribution Ledger and a
reconciliation. The projected attribution stays in the decision record and is
what the Risk Engine reads; reconciliation checks that the ledger agrees.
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
from app.decision import evidence as E
from app.decision import reasons as R
from app.decision.alerts import health_alert
from app.decision.capital import CapitalSnapshot
from app.decision.capital_store import current_capital_configuration
from app.decision.entry_quality import classify
from app.decision.evidence import (
    Attribution,
    Exposure,
    MarketSnapshot,
    Part,
    PendingHold,
)
from app.decision.intents import EngineVerdict, persist_decision_once
from app.decision.order_sizing import (
    ACCEPTED,
    HYPERLIQUID_PERP,
    AssetExecutionConstraints,
    SizedOrder,
    full_close_plan,
    min_notional_for,
    normalize,
    reduce_plan,
)
from app.decision.pending_store import create_pending_entry
from app.decision.policy import RISK_REDUCING_ACTIONS
from app.decision.risk_engine import BLOCK, RiskInput, RiskResult, evaluate
from app.decision.scoring import (
    REJECT,
    Score,
    auto_profile,
    copy_quality,
    copyability,
    opportunity_score,
    trader_score,
)
from app.decision.scoring_policy import ScoringPolicy
from app.decision.shadow_evidence import copyability_evidence
from app.decision.shadow_ledger import Mutation, record_mutation
from app.services.asset_risk_gate import (
    HARD_BLOCK_STATES,
    REVOKED_AUTHORIZATION,
    SHADOW_NEW_OPEN,
    ShadowCautionContext,
    evaluate_asset_risk_gate,
)
from app.services.critical_evidence import (
    MARKET_IDENTIFIER_PREFIX,
    REQUIRED_MARKET_FEEDS,
    market_identifier_for,
)
from app.services.service_incidents import global_health_evidence
from app.services.signal_state import LIVE, read_subject_signal_states

LOG = logging.getLogger("fomocopy.shadow_decision")

ZERO = Decimal(0)
MARKET_MAX_AGE = timedelta(seconds=15)  # never price a decision with older data
MARKET_REFRESH_AGE = timedelta(seconds=5)
UNVERSIONED_SOURCE = "unversioned"
# A REDUCE whose source size change is unknown cannot be mirrored: the
# projection keeps its size and the decision is flagged for reconciliation.
SOURCE_SIZE_UNKNOWN = "SOURCE_SIZE_UNKNOWN"
HEALTH_BLOCKED = "BLOCKED"
ALREADY_DECIDED = "ALREADY_DECIDED"  # by a concurrent consumer; nothing written

# Risk Engine codes that only reduce the size. They explain a rejection only
# when the reduced size fell below the executable minimum.
SIZE_ONLY_REASONS = frozenset(
    {
        R.CAPITAL_UNAVAILABLE,
        R.RESERVE_NOT_AUTO_USED,
        R.PORTFOLIO_EXPOSURE_LIMIT,
        R.ASSET_EXPOSURE_LIMIT,
        R.FALLBACK_MAXIMUM_LIMIT,
    }
)

MarketProvider = Callable[[], MarketSnapshot | None]
HealthProvider = Callable[[Any, datetime], dict]


class PipelineNotConfigured(RuntimeError):
    """No owner mapping; nothing can be decided. Fail closed."""


@dataclass
class PassResult:
    decided: int = 0
    accepted: int = 0
    rejected: int = 0
    failed: list[tuple[UUID, str, str]] = field(default_factory=list)

    def add(self, outcome: str) -> None:
        if outcome == ALREADY_DECIDED:
            return
        self.decided += 1
        if outcome == "ACCEPTED":
            self.accepted += 1
        else:
            self.rejected += 1


def default_health(connection, now: datetime) -> dict:
    """Global Health, with the durable feed evidence as market-feed input."""
    states = read_subject_signal_states(connection, "", now=now)
    live = all(states.get(feed) == LIVE for feed in REQUIRED_MARKET_FEEDS)
    return global_health_evidence(
        connection, feed_status="VERIFIED" if live else "UNVERIFIED", now=now
    )


# --------------------------------------------------------------------------
# New risk: evidence (database) then evaluation (pure)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """One OPEN or INCREASE with all its evidence, independent of exposure."""

    part: Part
    direction: str
    now: datetime
    capital_id: UUID
    capital: CapitalSnapshot
    blockers: tuple[str, ...]
    asset_risk_state: str
    gate: dict[str, Any]
    signal_status: str
    health_state: str | None
    age: Decimal | None
    price: Decimal | None
    source_price: Decimal | None
    entry_quality: str
    adverse_bps: Decimal | None
    constraints: AssetExecutionConstraints | None
    base_unit_executable: bool | None
    trader: Score | None
    copyable: Score | None
    authorization: str
    shadow_evidence: dict[str, Any] | None = None  # Section 57, not scored


@dataclass(frozen=True)
class Evaluation:
    """Decision for one candidate against one exposure state."""

    reasons: tuple[str, ...]
    risk: RiskResult
    sized: SizedOrder | None
    target: Decimal
    daily_loss: Decimal | None
    quality: str | None = None
    score: Decimal | None = None
    profile_misses: tuple[str, ...] = ()


def _asset_risk(gate: dict[str, Any]) -> tuple[str, list[str]]:
    """Asset state for the Risk Engine, and reasons that state cannot express.

    The Risk Engine only knows the stored state. When the gate blocks an asset
    stored as RISK_NORMAL (expired certification, unresolved warning, missing
    evidence), the asset is treated as unknown, or as blocked when there is a
    hard blocker.
    """
    if gate["risk_state"] is None:
        return "RISK_UNKNOWN", [R.ASSET_NOT_REGISTERED]
    state, extra = gate["risk_state"], []
    causes = set(gate["reasons"])
    revoked = f"authorization:{REVOKED_AUTHORIZATION}"
    if revoked in causes:
        extra.append(R.ASSET_AUTHORIZATION_REVOKED)
        causes.discard(revoked)
    if gate["hard_blockers"] and state not in HARD_BLOCK_STATES:
        state = "RISK_BLOCKED"
    elif gate["decision"] == "BLOCKED" and causes and state == "RISK_NORMAL":
        state = "RISK_UNKNOWN"
    return state, extra


def _signal_status(states: dict[str, str], wallet: str) -> str:
    """LIVE only when the trader's feed and every market feed are LIVE."""
    for subject in (wallet, *REQUIRED_MARKET_FEEDS):
        state = states.get(subject, "UNVERIFIED")
        if state != LIVE:
            return state
    return LIVE


def _event_age(part: Part, now: datetime) -> Decimal | None:
    at = part.event.source_event_at
    if at is None or at > now:
        return None  # unknown, or a clock problem: never "fresh"
    return E.to_seconds(now - at)


def _gather(
    connection,
    part: Part,
    *,
    now: datetime,
    owner_id: str,
    follow_owner: str,
    capital_id: UUID,
    capital: CapitalSnapshot,
    market: MarketSnapshot | None,
    health: dict,
    exposure: Exposure,
    policy: ScoringPolicy,
    scored: bool = True,
) -> Candidate:
    """All evidence for one OPEN or INCREASE. ``scored=False`` (the T+60
    revalidation) skips the trader scores, which Section 35 does not refresh."""
    event, direction = part.event, part.direction
    if direction is None:
        raise ValueError("Source event has no side")
    price = market.price(event.asset) if market else None
    constraints = market.constraints(event.asset) if market else None
    entered = E.source_price(part)
    quality, bps = classify(direction, entered, price)
    trader = E.trader_state(
        connection,
        owner_id=owner_id,
        follow_owner=follow_owner,
        candidate_id=event.candidate_id,
    )
    signal_status = _signal_status(
        read_subject_signal_states(connection, event.wallet, now=now), event.wallet
    )
    gate = evaluate_asset_risk_gate(
        connection,
        market_identifier=market_identifier_for(event.asset),
        action=SHADOW_NEW_OPEN,
        now=now,
        caution=ShadowCautionContext(
            requested_notional=capital.base_unit,
            base_unit=capital.base_unit,
            caution_positions=E.caution_position_count(
                connection, exposure, MARKET_IDENTIFIER_PREFIX
            ),
            entry_quality=quality,
        ),
    )
    asset_risk_state, blockers = _asset_risk(gate)
    if not trader.followed:
        blockers.append(R.TRADER_NOT_FOLLOWED)
    if not trader.authorized:
        blockers.append(R.TRADER_NOT_AUTHORIZED)
    if trader.paused:
        blockers.append(R.NEW_RISK_PAUSED)
    if health.get("new_risk_gate") in (None, HEALTH_BLOCKED):
        blockers.append(R.GLOBAL_HEALTH_BLOCKED)
        health_alert(connection, owner_id, health.get("state"), now)
    if event.processing_status != "APPLIED":
        # A recovered transition is history and is never replayed as a signal.
        blockers.append(R.HISTORICAL_NOT_ACTIONABLE)
    if E.source_side(connection, event.candidate_id, event.asset) != direction:
        blockers.append(R.SOURCE_POSITION_CHANGED)

    trader_result = copyable = fits = shadow_evidence = None
    if part.action == "OPEN" and scored:  # scores never apply to an INCREASE
        shadow_evidence = copyability_evidence(
            connection, owner_id, event.wallet, now=now,
            window_days=policy.copyability_window_days,
        )
        trader_result = trader_score(
            E.metrics_snapshots(connection, event.candidate_id, now, policy),
            now,
            policy,
        )
        copyable = copyability(
            E.observed_opens(connection, owner_id, event.wallet, now, policy),
            E.completed_positions(connection, event.candidate_id, now, policy),
            None if trader.monitored_since is None
            else max(0, (now - trader.monitored_since).days),
            policy,
        )
        if price is not None and constraints is not None:
            fits = normalize(capital.base_unit, price, constraints).status == ACCEPTED
    return Candidate(
        part=part,
        direction=direction,
        now=now,
        capital_id=capital_id,
        capital=capital,
        blockers=tuple(blockers),
        asset_risk_state=asset_risk_state,
        gate=gate,
        signal_status=signal_status,
        health_state=health.get("state"),
        age=_event_age(part, now),
        price=price,
        source_price=entered,
        entry_quality=quality,
        adverse_bps=bps,
        constraints=constraints,
        base_unit_executable=fits,
        trader=trader_result,
        copyable=copyable,
        authorization="SHADOW" if trader.followed and trader.authorized
        else "NOT_AUTHORIZED",
        shadow_evidence=shadow_evidence,
    )


def evaluate_candidate(
    candidate: Candidate,
    exposure: Exposure,
    market: MarketSnapshot | None,
    policy: ScoringPolicy,
    *,
    target: Decimal | None = None,
    sizing_source: str = "BASE_UNIT",
    scored: bool = True,
) -> Evaluation:
    """Pure. Blockers first; scores only decide among what they let through.

    The T+60 revalidation passes its own ``target`` and ``sizing_source`` and
    ``scored=False``: the entry was already selected, so it is not scored or
    ranked again, but every safety check runs on current evidence.
    """
    part, capital = candidate.part, candidate.capital
    wallet, asset = part.chain
    mapped = exposure.positions.get(part.chain)
    others = exposure.others_on(wallet, asset)
    reasons = set(candidate.blockers)

    if part.action == "OPEN":
        target = capital.base_unit if target is None else target
        if mapped is not None:
            reasons.add(R.MAPPED_POSITION_EXISTS)
        if part.chain in exposure.pending:
            reasons.add(R.PENDING_ENTRY_EXISTS)
    elif mapped is None or mapped.direction != candidate.direction:
        target = ZERO
        reasons.add(R.NO_MAPPED_POSITION)
    else:
        target = (mapped.notional - mapped.deferred) * (E.changed_share(part) or ZERO)

    daily_loss = exposure.daily_loss(market)
    if daily_loss is None:
        reasons.add(R.DAILY_LOSS_UNKNOWN)
    constraints = candidate.constraints
    risk = evaluate(
        RiskInput(
            capital=capital,
            action=part.action,
            target_notional=target,
            sizing_source=sizing_source,
            open_gross_notional=exposure.gross(),
            pending_reserved_notional=exposure.reserved(),
            asset_gross_notional=exposure.gross(asset) + exposure.reserved(asset),
            open_positions=exposure.slots(),
            traders_on_asset=len(others),
            daily_simulated_loss=daily_loss or ZERO,
            event_age_seconds=candidate.age,
            entry_adverse_bps=candidate.adverse_bps,
            signal_status=candidate.signal_status,
            asset_risk_state=candidate.asset_risk_state,
            direction_conflict=any(
                o.direction != candidate.direction for o in others
            ),
            min_executable_notional=constraints.min_notional if constraints else None,
        )
    )
    sized = None
    if risk.result == BLOCK:
        codes = set(risk.reasons)
        if R.UNIT_TOO_SMALL_FOR_ASSET not in codes:
            codes -= SIZE_ONLY_REASONS
        reasons |= codes
    else:
        sized = normalize(risk.max_notional, candidate.price, constraints)
        if sized.status != ACCEPTED:
            reasons.add(sized.status)

    quality = score = None
    misses: list[str] = []
    if part.action == "OPEN" and scored:
        quality = copy_quality(
            candidate.trader,
            candidate.copyable,
            candidate.entry_quality,
            blocked=bool(reasons),
        )
        if not (candidate.trader.usable and candidate.copyable.usable):
            reasons.add(R.COPY_QUALITY_REJECT)
        if quality != REJECT:
            score = opportunity_score(
                candidate.trader,
                candidate.copyable,
                candidate.adverse_bps,
                candidate.age,
                position_on_asset=bool(others),
                policy=policy,
            )
            misses = auto_profile(capital.auto_profile, policy).misses(
                quality, candidate.entry_quality, score
            )
            if misses:
                reasons.add(R.OPPORTUNITY_NOT_SELECTED)
    return Evaluation(
        reasons=tuple(sorted(reasons)),
        risk=risk,
        sized=sized,
        target=target,
        daily_loss=daily_loss,
        quality=quality,
        score=score,
        profile_misses=tuple(misses),
    )


def rank_key(candidate: Candidate, evaluation: Evaluation) -> tuple:
    """Score first; then smaller adverse move, earlier source time, event id."""
    event = candidate.part.event
    return (
        evaluation.score is None,
        -(evaluation.score or ZERO),
        candidate.adverse_bps is None,
        candidate.adverse_bps or ZERO,
        event.source_event_at or event.detected_at,
        str(event.id),
    )


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------


def _text(value) -> str | None:
    return None if value is None else str(value)


def _base_fields(
    part: Part,
    direction: str,
    now: datetime,
    capital_id: UUID,
    capital: CapitalSnapshot,
) -> dict[str, Any]:
    event = part.event
    return {
        "source_event_id": event.id,
        "source_wallet": event.wallet,
        "capital_configuration_id": capital_id,
        "asset": event.asset,
        "direction": direction,
        "normalized_event_type": part.action,
        "base_unit": capital.base_unit,
        "fallback_maximum": capital.fallback_maximum,
        "auto_profile": capital.auto_profile,
        "t0_source_event_at": event.source_event_at,
        "t1_detected_at": event.detected_at,
        "t2_decided_at": now,
        "source_normalization_version": event.normalization_version
        or UNVERSIONED_SOURCE,
    }


def _attribution(before: Attribution | None, after: Attribution | None) -> dict:
    return {
        "before": before.record() if before else None,
        "after": after.record() if after else None,
        "basis": "SHADOW_EXECUTOR",
    }


def _persist_new_risk(
    connection,
    candidate: Candidate,
    evaluation: Evaluation,
    exposure: Exposure,
    policy: ScoringPolicy,
    rank: int | None = None,
    *,
    owner_id: str,
    market: MarketSnapshot | None = None,
) -> str:
    part, gate = candidate.part, candidate.gate
    before = exposure.positions.get(part.chain)
    reject_code = R.stored_code(evaluation.reasons)
    after = before
    # An accepted OPEN opens nothing yet: it becomes a Pending Entry (B3).
    pending = reject_code is None and part.action == "OPEN"
    if reject_code is None and not pending:
        after = opened(candidate, evaluation, before)
    fields, live_reasons = new_risk_fields(
        candidate, evaluation, policy, rank=rank, before=before, after=after
    )
    fields["decision_detail"]["pending_entry"] = pending
    intent_id, created = persist_decision_once(
        connection,
        fields,
        evaluation.risk,
        evaluation.sized,
        EngineVerdict(policy, reject_code, live_reasons),
    )
    if not created:
        return ALREADY_DECIDED
    if reject_code is None and not pending:  # an accepted INCREASE
        record_mutation(
            connection,
            Mutation(owner_id, intent_id, part, candidate.direction, before, after,
                     candidate.now),
            market,
        )
    exposure.apply(part.chain, after)
    if pending:
        entry_id = create_pending_entry(
            connection,
            owner_id=owner_id,
            execution_intent_id=intent_id,
            part=part,
            direction=candidate.direction,
            now=candidate.now,
            capital=candidate.capital,
            reserved_notional=evaluation.sized.notional,
            asset_authorization_state=gate.get("authorization_state"),
            asset_risk_state=candidate.asset_risk_state,
            signal_status=candidate.signal_status,
            entry_quality=candidate.entry_quality,
            risk_result=evaluation.risk.result,
            event_age_seconds=candidate.age,
        )
        exposure.pending[part.chain] = PendingHold(
            entry_id, candidate.direction, evaluation.sized.notional
        )
    return "REJECTED" if reject_code else "ACCEPTED"


def opened(
    candidate: Candidate, evaluation: Evaluation, before: Attribution | None
) -> Attribution:
    """The projected position after an accepted, sized order."""
    order = evaluation.sized
    if before is not None:
        return before.added(order.size, order.notional)
    return Attribution(candidate.direction, order.size, order.notional, order.price)


def new_risk_fields(
    candidate: Candidate,
    evaluation: Evaluation,
    policy: ScoringPolicy,
    *,
    rank: int | None,
    before: Attribution | None,
    after: Attribution | None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Execution intent fields for an OPEN or INCREASE, and live reasons."""
    part, gate = candidate.part, candidate.gate
    live_reasons = []
    if not gate.get("live_eligible"):
        live_reasons.append(R.LIVE_INELIGIBLE_ASSET)
    if R.DIRECTION_CONFLICT in evaluation.reasons:
        live_reasons.append(R.LIVE_INELIGIBLE_DIRECTION_CONFLICT)
    fields = {
        **_base_fields(
            part,
            candidate.direction,
            candidate.now,
            candidate.capital_id,
            candidate.capital,
        ),
        "requested_notional": evaluation.target,
        "asset_risk_state": candidate.asset_risk_state,
        "asset_authorization_state": gate.get("authorization_state"),
        "asset_risk_categories": gate.get("risk_categories"),
        "asset_risk_coverage": gate.get("coverage"),
        "asset_risk_evaluated_at": candidate.now,
        "signal_status": candidate.signal_status,
        "trader_authorization_state": candidate.authorization,
        "entry_quality": candidate.entry_quality,
        "trader_score": candidate.trader.record() if candidate.trader else None,
        "copyability": candidate.copyable.record() if candidate.copyable else None,
        "copy_quality": evaluation.quality,
        "opportunity_score": None
        if evaluation.quality is None
        else {
            "value": _text(evaluation.score),
            "rank": rank,
            "profile_misses": list(evaluation.profile_misses),
        },
        "decision_detail": {
            "scoring_policy_status": policy.status,
            "reasons": list(evaluation.reasons),
            "asset_gate": {
                "decision": gate["decision"],
                "reasons": gate["reasons"],
                "risk_state": gate["risk_state"],
            },
            "global_health": candidate.health_state,
            "event_age_seconds": _text(candidate.age),
            "source_price": _text(candidate.source_price),
            "current_price": _text(candidate.price),
            "adverse_bps": _text(candidate.adverse_bps),
            "daily_loss": _text(evaluation.daily_loss),
            "base_unit_executable": candidate.base_unit_executable,
            "attribution": _attribution(before, after),
            "shadow_evidence": candidate.shadow_evidence,
        },
    }
    return fields, tuple(live_reasons)


def _decide_exit(
    connection,
    part: Part,
    *,
    now: datetime,
    capital_id: UUID,
    capital: CapitalSnapshot,
    market: MarketSnapshot | None,
    exposure: Exposure,
    policy: ScoringPolicy,
    owner_id: str,
) -> str:
    """REDUCE / FULL_CLOSE: mirrors the trader and is never blocked."""
    event = part.event
    before = exposure.positions.get(part.chain)
    after, plan, notes = before, None, []
    requested = amount = ZERO
    reconcile = False
    realized, realized_status = None, "NONE"
    if before is None:
        notes.append(R.NO_MAPPED_POSITION)
    else:
        minimum, _ = min_notional_for(HYPERLIQUID_PERP, event.asset)
        if part.action == "FULL_CLOSE":
            requested = before.notional
            plan = full_close_plan(before.notional, before.deferred, minimum)
        else:
            share = E.changed_share(part)
            if share is None:
                notes.append(SOURCE_SIZE_UNKNOWN)
                reconcile = True
                LOG.warning(
                    "REDUCE size unknown; reconciliation required event=%s",
                    event.id,
                )
            requested = (before.notional - before.deferred) * min(
                share or ZERO, Decimal(1)
            )
            plan = reduce_plan(before.notional, requested, before.deferred, minimum)
        amount = plan.reduce_notional
        after = before.reduced(amount, plan.deferred_notional)
        if amount > 0:
            price = market.price(event.asset) if market else None
            realized_status = "UNKNOWN" if price is None else "KNOWN"
            realized = None if price is None else before.pnl(price, amount)
    direction = before.direction if before else part.direction
    if direction is None:
        raise ValueError("Source event has no side")
    risk = evaluate(
        RiskInput(capital=capital, action=part.action, target_notional=amount)
    )
    fields = {
        **_base_fields(part, direction, now, capital_id, capital),
        "requested_notional": requested,
        "asset_risk_state": "NOT_EVALUATED",
        "signal_status": "NOT_EVALUATED",
        "decision_detail": {
            "scoring_policy_status": policy.status,
            "reasons": [],
            "notes": notes,
            "reconciliation_required": reconcile,
            "exit_plan": None
            if plan is None
            else {
                "status": plan.status,
                "reduce_notional": str(plan.reduce_notional),
                "deferred_notional": str(plan.deferred_notional),
                "full_close": plan.full_close,
            },
            "realized_pnl": _text(realized),
            "realized_pnl_status": realized_status,
            "attribution": _attribution(before, after),
        },
    }
    intent_id, created = persist_decision_once(
        connection, fields, risk, None, EngineVerdict(policy, None)
    )
    if not created:
        return ALREADY_DECIDED
    if before is not None:
        record_mutation(
            connection,
            Mutation(
                owner_id, intent_id, part, direction, before, after, now,
                realized_pnl=realized,
                exit_flag=R.EXIT_BELOW_MINIMUM_UNVERIFIED
                if plan.status == R.EXIT_BELOW_MINIMUM_UNVERIFIED else None,
                reconciliation_required=reconcile,
            ),
            market,
        )
    exposure.apply(part.chain, after)
    return "ACCEPTED"


# --------------------------------------------------------------------------
# The pass
# --------------------------------------------------------------------------


class _Pass:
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
        self.result = PassResult()
        self.failed: set[tuple[UUID, str]] = set()
        self.stalled_entries: set[tuple[str, str]] = set()
        self.stalled_chains: set[tuple[str, str]] = set()
        self.top_pick_taken = False

    # -- helpers ---------------------------------------------------------

    def _lock(self, connection) -> datetime:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"fomocopy_shadow_pipeline_v1:{self.owner_id}"},
        )
        return db_now(connection)

    def _refresh_market(self) -> None:
        """Outside any transaction. A failure leaves no price: new risk stops."""
        with self.engine.connect() as connection:
            now = db_now(connection)
        if (
            self.market is not None
            and now - self.market.fetched_at <= MARKET_REFRESH_AGE
        ):
            return
        try:
            self.market = self.market_provider()
        except Exception as exc:
            LOG.warning("Market snapshot unavailable: %s", type(exc).__name__)
            self.market = None

    def _fresh_market(self, now: datetime) -> MarketSnapshot | None:
        if self.market is None or now - self.market.fetched_at > MARKET_MAX_AGE:
            return None
        return self.market

    def _fail(self, part: Part, exc: Exception) -> None:
        LOG.error(
            "Decision failed event=%s type=%s error=%s",
            part.event.id,
            part.action,
            type(exc).__name__,
            exc_info=exc,
        )
        self.failed.add(part.key)
        self.result.failed.append((part.event.id, part.action, type(exc).__name__))
        if part.action in RISK_REDUCING_ACTIONS:
            self.stalled_chains.add(part.chain)
        else:
            self.stalled_entries.add(part.chain)

    def _heads(self, connection) -> list[Part]:
        """The next part of each trader and asset that may be decided now."""
        since = E.decision_start(connection, self.owner_id)
        if since is None:
            return []
        heads: dict[tuple[str, str], Part] = {}
        for part in E.pending_parts(connection, self.owner_id, since):
            chain = part.chain
            if chain in heads or chain in self.stalled_chains:
                continue
            if (
                chain in self.stalled_entries
                and part.action not in RISK_REDUCING_ACTIONS
            ):
                continue  # retried next pass; must not delay a later exit
            heads[chain] = part
        return list(heads.values())

    def _candidate(self, connection, part, now, exposure, health) -> Candidate:
        capital_id, capital = current_capital_configuration(connection, self.owner_id)
        return _gather(
            connection,
            part,
            now=now,
            owner_id=self.owner_id,
            follow_owner=self.follow_owner,
            capital_id=capital_id,
            capital=capital,
            market=self._fresh_market(now),
            health=health,
            exposure=exposure,
            policy=self.policy,
        )

    # -- steps -----------------------------------------------------------

    def run(self) -> PassResult:
        while True:
            with self.engine.connect() as connection:
                heads = self._heads(connection)
            if not heads:
                return self.result
            self._refresh_market()
            # Exits first: they free capacity and must never wait.
            exits = [p for p in heads if p.action in RISK_REDUCING_ACTIONS]
            increases = [p for p in heads if p.action == "INCREASE"]
            if exits or increases:
                for part in exits + increases:
                    self._single(part)
            else:
                self._open_batch()

    def _single(self, part: Part) -> None:
        try:
            with self.engine.begin() as connection:
                now = self._lock(connection)
                exposure = E.load_exposure(connection, self.owner_id, now)
                market = self._fresh_market(now)
                if part.action in RISK_REDUCING_ACTIONS:
                    capital_id, capital = current_capital_configuration(
                        connection, self.owner_id
                    )
                    outcome = _decide_exit(
                        connection,
                        part,
                        now=now,
                        capital_id=capital_id,
                        capital=capital,
                        market=market,
                        exposure=exposure,
                        policy=self.policy,
                        owner_id=self.owner_id,
                    )
                else:
                    candidate = self._candidate(
                        connection,
                        part,
                        now,
                        exposure,
                        self.health_provider(connection, now),
                    )
                    outcome = _persist_new_risk(
                        connection,
                        candidate,
                        evaluate_candidate(candidate, exposure, market, self.policy),
                        exposure,
                        self.policy,
                        owner_id=self.owner_id,
                        market=market,
                    )
        except Exception as exc:
            self._fail(part, exc)
        else:
            self.result.add(outcome)

    def _open_batch(self) -> None:
        """Rank and decide every waiting OPEN in one transaction."""
        outcomes: list[str] = []
        failures: list[tuple[Part, Exception]] = []
        top_pick_taken = self.top_pick_taken
        with self.engine.begin() as connection:
            now = self._lock(connection)
            # Read again under the lock: another consumer may have decided some.
            opens = [p for p in self._heads(connection) if p.action == "OPEN"]
            market = self._fresh_market(now)
            exposure = E.load_exposure(connection, self.owner_id, now)
            health = self.health_provider(connection, now)
            ranked = []
            for part in opens:
                try:
                    with connection.begin_nested():
                        candidate = self._candidate(
                            connection, part, now, exposure, health
                        )
                    ranked.append(
                        (
                            candidate,
                            evaluate_candidate(
                                candidate, exposure, market, self.policy
                            ),
                        )
                    )
                except Exception as exc:
                    failures.append((part, exc))
            ranked.sort(key=lambda item: rank_key(*item))
            for rank, (candidate, _) in enumerate(ranked, start=1):
                try:
                    # Again, now counting what this pass already accepted.
                    evaluation = evaluate_candidate(
                        candidate, exposure, market, self.policy
                    )
                    profile = auto_profile(candidate.capital.auto_profile, self.policy)
                    if (
                        not evaluation.reasons
                        and profile.top_ranked_only
                        and top_pick_taken
                    ):
                        evaluation = _not_top_ranked(evaluation)
                    with connection.begin_nested():
                        outcome = _persist_new_risk(
                            connection,
                            candidate,
                            evaluation,
                            exposure,
                            self.policy,
                            rank if evaluation.score is not None else None,
                            owner_id=self.owner_id,
                        )
                except Exception as exc:
                    failures.append((candidate.part, exc))
                    continue
                outcomes.append(outcome)
                if outcome == "ACCEPTED":
                    top_pick_taken = True
        # Only reached after the commit.
        self.top_pick_taken = top_pick_taken
        for outcome in outcomes:
            self.result.add(outcome)
        for part, exc in failures:
            self._fail(part, exc)


def _not_top_ranked(evaluation: Evaluation) -> Evaluation:
    return replace(
        evaluation,
        reasons=(R.OPPORTUNITY_NOT_SELECTED,),
        profile_misses=("not_top_ranked",),
    )


def run_pass(
    engine,
    *,
    owner_id: str,
    follow_owner: str,
    market_provider: MarketProvider,
    health_provider: HealthProvider = default_health,
    policy: ScoringPolicy | None = None,
) -> PassResult:
    """Decide everything pending for one owner. Safe to repeat or interrupt."""
    if not owner_id or not follow_owner:
        raise PipelineNotConfigured("SHADOW_PRIMARY_OWNER_ID is not set")
    return _Pass(
        engine,
        owner_id=owner_id,
        follow_owner=follow_owner,
        market_provider=market_provider,
        health_provider=health_provider,
        policy=policy or ScoringPolicy(),
    ).run()
