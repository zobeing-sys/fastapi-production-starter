"""Evidence-based detection of observed copy relationships between two external wallets.

Naming: Prompt 1 Master section 43 and Prompt 3 already use "Copy Relationship" for a FomoCopy
user's own relationship to a source trader. To avoid a collision this module calls its output
an ``ObservedCopyInference`` about two third-party wallets. It never creates, changes or reads
a FomoCopy copy relationship.

Method (policy ``copy-inference-0.1.0-provisional``: thresholds provisionally approved by the
owner for OFFLINE RESEARCH ONLY, decision FD-15, 2026-12-11; not user-facing, FD-16):

1. Entry matching: every follower OPEN / INCREASE / FLIP is matched to at most one leader
   entry on the SAME chain-qualified instrument, SAME direction, strictly BEFORE it, within
   ``max_lag``. Greedy by follower time, nearest leader first, one-to-one. Same-instant (HL)
   or same-slot (Solana) pairs without a known in-block order are AMBIGUOUS and never count.
2. Exit matching: follower REDUCE / CLOSE on a matched instrument is matched to a prior leader
   REDUCE / CLOSE (same rules). Fraction similarity compares the reduced share of position.
3. Sizing: log(follower notional / leader notional) over matched entries in the same quote
   asset. Copy bots size proportionally, so a low spread supports copying.
4. Timing: median lag and MAD. Consistent lag supports automated copying.
5. Null model: the leader timeline is circularly time-shifted by fixed offsets and re-matched.
   p = (1 + #shifts with >= observed matches) / (1 + #shifts). This controls for "both trade
   the popular asset often" without randomness (reproducible).
6. Direction asymmetry: the same matching with roles swapped. A copier follows; a common
   external driver (news, a third wallet) produces symmetric or reversed lead/lag.
7. Leader specificity (population baseline): if many other wallets explain the follower's
   entries as well as the leader does, the signal is common (news, market move), not a copy.
   If one or a few do, they may be co-copiers or a shared upstream source, so the result is
   capped at SUSPECTED. STRONGLY_SUPPORTED requires that a population baseline was supplied.

The p-value floor is 1 / (null_shifts + 1); with 99 shifts STRONG (p <= 0.01) means no shift
matched as often as the real timeline did.

Correlation alone can reach at most COPY_RELATIONSHIP_STRONGLY_SUPPORTED.
CONFIRMED_BY_DIRECT_EVIDENCE requires an allowlisted, verified direct-evidence record that
names exactly these two wallets.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from .events import ActivityEvent
from .evidence import AUTHORITATIVE_ACTIVITY_SOURCES, Evidence, EvidenceSource
from .identity import WalletRef

POLICY_VERSION = "copy-inference-0.1.0-provisional"  # FD-15: offline research only


class CopyLabel(StrEnum):
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    SIMILAR_ACTIVITY = "SIMILAR_ACTIVITY"
    COPY_RELATIONSHIP_SUSPECTED = "COPY_RELATIONSHIP_SUSPECTED"
    COPY_RELATIONSHIP_STRONGLY_SUPPORTED = "COPY_RELATIONSHIP_STRONGLY_SUPPORTED"
    CONFIRMED_BY_DIRECT_EVIDENCE = "CONFIRMED_BY_DIRECT_EVIDENCE"


class DirectEvidenceType(StrEnum):
    PLATFORM_OFFICIAL_COPY_RECORD = "PLATFORM_OFFICIAL_COPY_RECORD"
    ONCHAIN_COPY_PROGRAM_ACCOUNT = "ONCHAIN_COPY_PROGRAM_ACCOUNT"
    SIGNED_FOLLOWER_DECLARATION = "SIGNED_FOLLOWER_DECLARATION"


# Sources that may carry each direct-evidence type. Third-party labels are never enough.
_DIRECT_ALLOWED_SOURCES = {
    DirectEvidenceType.PLATFORM_OFFICIAL_COPY_RECORD: {EvidenceSource.PLATFORM_PUBLIC_PAGE},
    DirectEvidenceType.ONCHAIN_COPY_PROGRAM_ACCOUNT: AUTHORITATIVE_ACTIVITY_SOURCES,
    DirectEvidenceType.SIGNED_FOLLOWER_DECLARATION: {EvidenceSource.PLATFORM_PUBLIC_PAGE},
}


@dataclass(frozen=True)
class DirectEvidence:
    kind: DirectEvidenceType
    leader: WalletRef
    follower: WalletRef
    evidence: Evidence
    verified_by: str  # what check was performed (signature verified, account decoded ...)


@dataclass(frozen=True)
class CopyPolicy:
    version: str = POLICY_VERSION
    max_lag: dict[str, timedelta] = field(
        default_factory=lambda: {
            "hypercore:mainnet": timedelta(seconds=300),
            "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp": timedelta(seconds=120),
        }
    )
    default_max_lag: timedelta = timedelta(seconds=120)
    observation_window: timedelta = timedelta(days=30)  # FD-15 rolling window
    min_entries_each: int = 5
    null_shifts: int = 99
    # SUSPECTED
    suspected_min_matches: int = 5
    suspected_min_match_rate: float = 0.4
    suspected_max_p: float = 0.05
    suspected_min_asymmetry: float = 0.3
    # STRONGLY SUPPORTED
    strong_min_matches: int = 15
    strong_min_match_rate: float = 0.6
    strong_min_instruments: int = 3
    strong_min_days: int = 3
    strong_max_p: float = 0.01
    strong_min_asymmetry: float = 0.6
    strong_max_log_size_spread: float = 0.5
    strong_max_lag_mad_s: float = 10.0
    strong_min_exit_similarity: float = 0.5
    strong_min_follower_exits: int = 5
    exit_fraction_tolerance: float = 0.2
    crowd_rate_cap: float = 0.2  # share of population matching as well -> common signal


@dataclass(frozen=True)
class MatchedPair:
    leader: ActivityEvent
    follower: ActivityEvent
    lag_s: float


@dataclass
class ObservedCopyInference:
    leader: WalletRef
    follower: WalletRef
    label: CopyLabel
    policy_version: str
    features: dict
    reasons: list[str]
    counter_evidence: list[str]
    matched_entries: list[MatchedPair]
    direct_evidence_ids: list[str]

    @property
    def may_be_called_confirmed_copier(self) -> bool:
        return self.label is CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE


def _usable(events: Sequence[ActivityEvent]) -> list[ActivityEvent]:
    return sorted(
        (e for e in events if e.extra.get("consistency", "VERIFIED") == "VERIFIED"),
        key=lambda e: (e.occurred_at, e.order_hint),
    )


def _strictly_before(lead: ActivityEvent, fol: ActivityEvent) -> bool | None:
    """True / False, or None when the order inside one instant or slot is unknown."""
    if lead.source.block_ref and lead.source.block_ref == fol.source.block_ref:
        if lead.order_hint >= 0 and fol.order_hint >= 0:
            return lead.order_hint < fol.order_hint
        return None
    if lead.occurred_at == fol.occurred_at:
        return None
    return lead.occurred_at < fol.occurred_at


def _match(
    leaders: list[ActivityEvent],
    followers: list[ActivityEvent],
    max_lag_for,
    want,
    shift_s: float = 0.0,
    span: tuple[float, float] | None = None,
) -> tuple[list[MatchedPair], int]:
    used: set[int] = set()
    pairs: list[MatchedPair] = []
    ambiguous = 0

    def lt(e: ActivityEvent) -> float:
        t = e.occurred_at.timestamp()
        if shift_s and span:
            lo, width = span[0], span[1] - span[0]
            t = lo + ((t - lo + shift_s) % width)
        return t

    leader_items = [(lt(e), i, e) for i, e in enumerate(leaders) if want(e)]
    for f in followers:
        if not want(f):
            continue
        ft = f.occurred_at.timestamp()
        max_lag = max_lag_for(f).total_seconds()
        best = None
        for t, i, e in leader_items:
            if i in used or e.instrument.key != f.instrument.key or e.direction != f.direction:
                continue
            lag = ft - t
            if lag < 0 or lag > max_lag:
                continue
            if not shift_s:
                order = _strictly_before(e, f)
                if order is None:
                    ambiguous += 1
                    continue
                if not order:
                    continue
            elif lag == 0:
                continue
            if best is None or lag < best[0]:
                best = (lag, i, e)
        if best is not None:
            used.add(best[1])
            pairs.append(MatchedPair(best[2], f, best[0]))
    return pairs, ambiguous


def infer_copy_relationship(
    leader: WalletRef,
    follower: WalletRef,
    leader_events: Sequence[ActivityEvent],
    follower_events: Sequence[ActivityEvent],
    *,
    coverage_complete: bool,
    policy: CopyPolicy | None = None,
    direct_evidence: Sequence[DirectEvidence] = (),
    population_events: dict[str, Sequence[ActivityEvent]] | None = None,
    as_of: datetime | None = None,
) -> ObservedCopyInference:
    p = policy or CopyPolicy()
    if leader == follower:
        raise ValueError("leader and follower must differ")
    all_times = [e.occurred_at for e in [*leader_events, *follower_events]]
    if as_of is None:
        as_of = max(all_times) if all_times else datetime.now(UTC)
    window_start = as_of - p.observation_window

    def in_window(events: Sequence[ActivityEvent]) -> list[ActivityEvent]:
        return [e for e in _usable(events) if window_start <= e.occurred_at <= as_of]

    L = [e for e in in_window(leader_events) if e.wallet == leader]
    F = [e for e in in_window(follower_events) if e.wallet == follower]

    def max_lag_for(e: ActivityEvent) -> timedelta:
        return p.max_lag.get(e.instrument.chain.value, p.default_max_lag)

    def is_entry(e: ActivityEvent) -> bool:
        return e.opens_or_adds

    def is_exit(e: ActivityEvent) -> bool:
        return e.reduces

    reasons: list[str] = []
    counter: list[str] = []

    # Direct evidence first: it is the only path to CONFIRMED.
    direct_ok: list[str] = []
    for d in direct_evidence:
        allowed = _DIRECT_ALLOWED_SOURCES[d.kind]
        if d.leader != leader or d.follower != follower:
            counter.append(f"direct evidence {d.evidence.evidence_id} names other wallets; ignored")
        elif d.evidence.effective_source not in allowed:
            counter.append(
                f"direct evidence {d.evidence.evidence_id} from "
                f"{d.evidence.effective_source.value} is not acceptable for {d.kind.value}; ignored"
            )
        elif not d.verified_by:
            counter.append(f"direct evidence {d.evidence.evidence_id} has no verification step")
        else:
            direct_ok.append(d.evidence.evidence_id)

    l_entries = [e for e in L if is_entry(e)]
    f_entries = [e for e in F if is_entry(e)]
    f_exits = [e for e in F if is_exit(e)]
    pairs, ambiguous = _match(L, F, max_lag_for, is_entry)
    rev_pairs, _ = _match(F, L, max_lag_for, is_entry)

    features: dict = {
        "window_start": window_start.isoformat(),
        "window_end": as_of.isoformat(),
        "leader_entries": len(l_entries),
        "follower_entries": len(f_entries),
        "matched_entries": len(pairs),
        "ambiguous_same_instant": ambiguous,
        "reverse_matches": len(rev_pairs),
    }
    n = len(pairs)
    match_rate = n / len(f_entries) if f_entries else 0.0
    features["follower_match_rate"] = round(match_rate, 4)
    features["leader_coverage"] = round(n / len(l_entries), 4) if l_entries else 0.0
    asym = (n - len(rev_pairs)) / (n + len(rev_pairs)) if (n + len(rev_pairs)) else 0.0
    features["lead_lag_asymmetry"] = round(asym, 4)

    lags = [m.lag_s for m in pairs]
    if lags:
        med = statistics.median(lags)
        mad = statistics.median([abs(x - med) for x in lags])
        features["lag_median_s"], features["lag_mad_s"] = round(med, 3), round(mad, 3)
    instruments = {m.follower.instrument.key for m in pairs}
    days = {m.follower.occurred_at.date() for m in pairs}
    features["distinct_instruments"], features["distinct_days"] = (
        len(instruments),
        len(days),
    )

    log_ratios = [
        math.log(float(m.follower.notional_quote) / float(m.leader.notional_quote))
        for m in pairs
        if m.leader.notional_quote
        and m.follower.notional_quote
        and m.leader.quote_asset == m.follower.quote_asset
    ]
    spread = statistics.pstdev(log_ratios) if len(log_ratios) >= 2 else None
    features["log_size_ratio_spread"] = round(spread, 4) if spread is not None else None
    if log_ratios:
        features["size_ratio_median"] = round(math.exp(statistics.median(log_ratios)), 6)

    exit_pairs, _ = _match(
        L, [e for e in F if e.instrument.key in instruments], max_lag_for, is_exit
    )
    f_exits_on_matched = [e for e in f_exits if e.instrument.key in instruments]
    frac_ok = sum(
        1
        for m in exit_pairs
        if m.leader.reduce_fraction is not None
        and m.follower.reduce_fraction is not None
        and abs(m.leader.reduce_fraction - m.follower.reduce_fraction) <= p.exit_fraction_tolerance
    )
    exit_sim = frac_ok / len(f_exits_on_matched) if f_exits_on_matched else None
    features["follower_exits_on_matched"] = len(f_exits_on_matched)
    features["exit_similarity"] = round(exit_sim, 4) if exit_sim is not None else None

    # Null model: circular shifts of the leader timeline.
    p_value = None
    if L and F and n:
        times = [e.occurred_at.timestamp() for e in L + F]
        lo, hi = min(times), max(times) + 1
        width = hi - lo
        guard = 4 * max(lag.total_seconds() for lag in [*p.max_lag.values(), p.default_max_lag])
        shifts = [width * k / (p.null_shifts + 1) for k in range(1, p.null_shifts + 1)]
        shifts = [s for s in shifts if guard < s < width - guard]
        if shifts:
            ge = sum(
                1
                for s in shifts
                if len(_match(L, F, max_lag_for, is_entry, shift_s=s, span=(lo, hi))[0]) >= n
            )
            p_value = (1 + ge) / (1 + len(shifts))
            features["null_shifts_used"] = len(shifts)
    features["null_p_value"] = round(p_value, 4) if p_value is not None else None

    # Leader specificity: do other wallets explain the follower's entries as well as the
    # leader does? Many -> common signal (news, market move). A few -> possible co-copiers or a
    # shared upstream source; the follower may be copying one of them instead.
    alt_explainers: list[str] = []
    eligible = 0
    if population_events:
        for wkey, evs in population_events.items():
            if wkey in (leader.key, follower.key) or not evs:
                continue
            alt = evs[0].wallet
            alt_events = [e for e in in_window(evs) if e.wallet == alt]
            if sum(1 for e in alt_events if is_entry(e)) < p.min_entries_each:
                continue
            eligible += 1
            alt_pairs, _ = _match(alt_events, F, max_lag_for, is_entry)
            alt_rate = len(alt_pairs) / len(f_entries) if f_entries else 0.0
            if len(alt_pairs) >= p.suspected_min_matches and alt_rate >= match_rate:
                alt_explainers.append(wkey)
    crowd_rate = len(alt_explainers) / eligible if eligible else None
    features["alternative_explainers"] = len(alt_explainers)
    features["population_eligible"] = eligible
    features["crowd_match_share"] = round(crowd_rate, 4) if crowd_rate is not None else None
    common_signal = crowd_rate is not None and crowd_rate >= p.crowd_rate_cap
    co_source = bool(alt_explainers) and not common_signal
    if common_signal:
        counter.append(
            f"{len(alt_explainers)} of {eligible} other wallets explain the follower as well as "
            "the leader: common signal, not a copy"
        )
    elif co_source:
        counter.append(
            "also explained by "
            + ", ".join(alt_explainers)
            + ": possible co-copier or shared upstream source"
        )
    if population_events is None:
        counter.append("no population baseline supplied: common-signal check not run")

    # ---- classification ----
    if direct_ok:
        label = CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE
        reasons.append("verified direct evidence names this leader and follower")
    elif not coverage_complete:
        label = CopyLabel.INSUFFICIENT_DATA
        reasons.append("activity history coverage is incomplete for the window")
    elif len(l_entries) < p.min_entries_each or len(f_entries) < p.min_entries_each:
        label = CopyLabel.INSUFFICIENT_DATA
        reasons.append(f"fewer than {p.min_entries_each} entries for leader or follower")
    elif n == 0:
        label = CopyLabel.INSUFFICIENT_DATA
        reasons.append("no follower entry follows a leader entry within the lag window")
    else:
        label = CopyLabel.SIMILAR_ACTIVITY
        reasons.append(
            f"{n} follower entries follow leader entries on the same instrument/direction"
        )
        suspected = (
            n >= p.suspected_min_matches
            and match_rate >= p.suspected_min_match_rate
            and p_value is not None
            and p_value <= p.suspected_max_p
            and asym >= p.suspected_min_asymmetry
            and not common_signal
        )
        if suspected:
            label = CopyLabel.COPY_RELATIONSHIP_SUSPECTED
            reasons.append(
                "matching beats the time-shift null model and the follower lags the leader"
            )
            strong_checks = {
                "matches": n >= p.strong_min_matches,
                "match_rate": match_rate >= p.strong_min_match_rate,
                "instruments": len(instruments) >= p.strong_min_instruments,
                "days": len(days) >= p.strong_min_days,
                "p_value": p_value <= p.strong_max_p,
                "asymmetry": asym >= p.strong_min_asymmetry,
                "lag_consistency": bool(lags)
                and features["lag_mad_s"]
                <= max(p.strong_max_lag_mad_s, 0.5 * features["lag_median_s"]),
                "sizing": spread is not None and spread <= p.strong_max_log_size_spread,
                "exits": exit_sim is not None
                and len(f_exits_on_matched) >= p.strong_min_follower_exits
                and exit_sim >= p.strong_min_exit_similarity,
            }
            features["strong_checks"] = strong_checks
            strong_checks["leader_specific"] = not co_source and population_events is not None
            if all(strong_checks.values()):
                label = CopyLabel.COPY_RELATIONSHIP_STRONGLY_SUPPORTED
                reasons.append("repeated, proportional, lag-consistent entries and exits")
            else:
                failed = [k for k, v in strong_checks.items() if not v]
                reasons.append("not strongly supported: " + ", ".join(failed))
        else:
            if p_value is None or p_value > p.suspected_max_p:
                counter.append("matching does not beat the time-shift null model")
            if asym < p.suspected_min_asymmetry:
                counter.append("lead/lag is not one-directional")
    if label is not CopyLabel.CONFIRMED_BY_DIRECT_EVIDENCE:
        reasons.append("correlation only: not a confirmed copier")

    return ObservedCopyInference(
        leader=leader,
        follower=follower,
        label=label,
        policy_version=p.version,
        features=features,
        reasons=reasons,
        counter_evidence=counter,
        matched_entries=pairs,
        direct_evidence_ids=direct_ok,
    )
