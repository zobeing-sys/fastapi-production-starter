"""Solana / pump.fun public-transaction discovery (read-only).

1. ``ingest_wallet``: research wallets (max 10) and promoted candidates. Pages finalized
   signatures newest -> older until the checkpoint or the window start, then processes oldest
   first and commits events + attribution + checkpoint atomically. Coverage is complete only
   when the walk reached the window start (or the wallet's first transaction).
2. ``discover_after_leader_buy``: for one leader buy, read the mint's finalized signatures that
   come AFTER the leader's transaction (``until`` = leader signature, so ledger order is
   exact, including inside the same slot) and record same-mint buys by other wallets within
   120 s as candidate observations. If the page budget cannot reach the leader's transaction,
   the window is marked INCOMPLETE and nothing is recorded.
3. ``promote_candidates``: candidates seen after >= 3 distinct leader buys are promoted
   (max 20 per run) and then ingested for verification.

No signing, no sending, no Shadow: only reads through ``SolanaReadSource``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from discovery.attribution import attribute_event
from discovery.core.events import ActivityEvent
from discovery.core.evidence import Evidence, EvidenceSource
from discovery.core.identity import Chain, WalletRef
from discovery.core.solana_pump import normalize_transaction
from discovery.core.solana_shadow import SolanaReadSource
from discovery.core.solana_tx import (
    MAX_SUPPORTED_TRANSACTION_VERSION,
    UnreadableTransaction,
    validate_transaction,
)
from discovery.store import DiscoveryStore

SOLANA_MAX_LAG = timedelta(seconds=120)  # FD-15
MIN_DISTINCT_LEADER_EVENTS = 3
MAX_PROMOTIONS_PER_RUN = 20
MAX_WINDOW_TXS = 200


GET_TRANSACTION_METHOD = (
    "rpc:getTransaction(finalized,jsonParsed,"
    f"maxSupportedTransactionVersion={MAX_SUPPORTED_TRANSACTION_VERSION})"
)


def _evidence(sig: str, slot: int, source_kind: EvidenceSource, retrieved_at: datetime,
              fixture: bool, version: object = "legacy") -> Evidence:
    return Evidence(
        source=EvidenceSource.FIXTURE if fixture else source_kind,
        stands_in_for=source_kind if fixture else None,
        method=GET_TRANSACTION_METHOD,
        retrieved_at=retrieved_at,
        payload={"signature": sig, "slot": slot, "transaction_version": version},
    )


def _read_tx(source: SolanaReadSource, signature: str) -> tuple[dict | None, object]:
    """(tx, version). None = not yet available. Raises UnreadableTransaction when the
    transaction exists but its version is unsupported or it fails validation."""
    tx = source.get_transaction(signature)
    if tx is None:
        return None, None
    return tx, validate_transaction(tx, signature)


@dataclass
class IngestReport:
    wallet_key: str
    inserted: int = 0
    duplicates: int = 0
    failed_txs: int = 0
    unreadable_txs: int = 0
    unverified_events: int = 0
    coverage_complete: bool = False
    stopped_reason: str | None = None
    events: list[ActivityEvent] = field(default_factory=list)


def ingest_wallet(
    source: SolanaReadSource,
    store: DiscoveryStore,
    wallet: WalletRef,
    *,
    since: datetime,
    now: datetime | None = None,
    page_limit: int = 100,
    max_pages: int = 10,
    fixture: bool = False,
) -> IngestReport:
    if wallet.chain is not Chain.SOLANA_MAINNET:
        raise ValueError("Solana discovery only accepts Solana wallets")
    now = now or datetime.now(UTC)
    rep = IngestReport(wallet.key)
    skey = f"sol:signatures|{wallet.key}"
    cp = store.checkpoint(skey)
    until = cp["cursor"]["signature"] if cp else None
    sigs: list[dict] = []
    before = None
    reached = False
    for _ in range(max_pages):
        page = source.get_signatures_for_address(
            wallet.address, before=before, until=until, limit=page_limit
        )
        for s in page:
            bt = s.get("blockTime")
            if bt is not None and datetime.fromtimestamp(bt, UTC) < since:
                reached = True
                break
            sigs.append(s)
        if reached or len(page) < page_limit:
            reached = True  # window start or end of history (or the checkpoint) reached
            break
        before = page[-1]["signature"]
    if not reached:
        rep.stopped_reason = "page_budget_exhausted_before_window_start"
    sigs.reverse()

    processed: list[dict] = []
    for s in sigs:
        if s.get("err") is not None:
            rep.failed_txs += 1
            processed.append(s)
            continue
        try:
            tx, version = _read_tx(source, s["signature"])
        except UnreadableTransaction as exc:
            # Exists at finalized but cannot be read: record it explicitly, emit no event,
            # and mark this stream's coverage incomplete (it may have held a trade).
            store.record_unreadable(Chain.SOLANA_MAINNET.value, s["signature"], skey,
                                    exc.reason, s.get("slot"))
            rep.unreadable_txs += 1
            processed.append(s)
            continue
        if tx is None:  # not yet retrievable at finalized: never skip past it
            rep.stopped_reason = "transaction_not_yet_finalized"
            reached = False
            break
        ev = _evidence(s["signature"], tx["slot"], EvidenceSource.SOLANA_RPC_FINALIZED, now,
                       fixture, version)
        norm = normalize_transaction(tx, ev)
        rep.failed_txs += int(norm.failed)
        for e in norm.events:
            if e.wallet == wallet:
                rep.events.append(e)
                rep.unverified_events += int(e.extra.get("consistency") != "VERIFIED")
        processed.append(s)

    attrs = {e.event_id: attribute_event(store, e) for e in rep.events}
    if processed:
        cursor = {"signature": processed[-1]["signature"], "slot": processed[-1]["slot"]}
    elif cp:
        cursor = cp["cursor"]
    else:
        cursor = None
    rep.coverage_complete = reached and rep.stopped_reason is None and rep.unreadable_txs == 0
    if cursor is not None:
        rep.inserted, rep.duplicates = store.ingest(
            skey, rep.events, cursor,
            coverage_from=since if (rep.coverage_complete and not cp) else None,
            coverage_complete=rep.coverage_complete and (cp is None or cp["coverage_complete"]),
            attributions=attrs,
        )
    return rep


@dataclass
class WindowReport:
    leader_event_id: str
    status: str  # COMPLETE | INCOMPLETE | SKIPPED
    observations: int = 0
    detail: str = ""


def discover_after_leader_buy(
    source: SolanaReadSource,
    store: DiscoveryStore,
    leader_event: ActivityEvent,
    *,
    page_limit: int = 100,
    max_pages: int = 3,
    max_txs: int = MAX_WINDOW_TXS,
    fixture: bool = False,
) -> WindowReport:
    if not leader_event.opens_or_adds or leader_event.wallet.chain is not Chain.SOLANA_MAINNET:
        return WindowReport(leader_event.event_id, "SKIPPED", detail="not a Solana buy")
    if store.window_status(leader_event.event_id) == "COMPLETE":
        return WindowReport(leader_event.event_id, "SKIPPED", detail="already processed")
    mint = leader_event.instrument.venue_id
    leader_sig = leader_event.source.tx_id
    t0 = leader_event.occurred_at
    newer: list[dict] = []  # newest first, all strictly after the leader tx in ledger order
    before, reached = None, False
    for _ in range(max_pages):
        page = source.get_signatures_for_address(mint, before=before, until=leader_sig,
                                                 limit=page_limit)
        newer.extend(page)
        if len(page) < page_limit:
            reached = True
            break
        before = page[-1]["signature"]
    if not reached:
        store.mark_window(leader_event.event_id, "INCOMPLETE", "page budget before leader tx")
        return WindowReport(leader_event.event_id, "INCOMPLETE",
                            detail="could not reach the leader transaction")
    in_window = [
        s for s in reversed(newer)
        if s.get("err") is None and s.get("blockTime") is not None
        and 0 <= s["blockTime"] - t0.timestamp() <= SOLANA_MAX_LAG.total_seconds()
    ]
    if len(in_window) > max_txs:
        store.mark_window(leader_event.event_id, "INCOMPLETE", f">{max_txs} txs in window")
        return WindowReport(leader_event.event_id, "INCOMPLETE", detail="window too busy")
    obs = 0
    now = datetime.now(UTC)
    for s in in_window:
        try:
            tx, version = _read_tx(source, s["signature"])
        except UnreadableTransaction as exc:
            store.record_unreadable(Chain.SOLANA_MAINNET.value, s["signature"],
                                    f"window|{leader_event.event_id}", exc.reason, s.get("slot"))
            store.mark_window(leader_event.event_id, "INCOMPLETE", f"unreadable tx: {exc.reason}")
            return WindowReport(leader_event.event_id, "INCOMPLETE", obs,
                                f"unreadable tx: {exc.reason}")
        if tx is None:
            store.mark_window(leader_event.event_id, "INCOMPLETE", "tx not yet finalized")
            return WindowReport(leader_event.event_id, "INCOMPLETE", obs, "tx not finalized")
        norm = normalize_transaction(
            tx, _evidence(s["signature"], tx["slot"], EvidenceSource.SOLANA_RPC_FINALIZED, now,
                          fixture, version))
        for e in norm.events:
            if (e.wallet != leader_event.wallet and e.instrument == leader_event.instrument
                    and e.opens_or_adds and e.extra.get("consistency") == "VERIFIED"):
                lag = (e.occurred_at - t0).total_seconds()
                if store.record_observation(Chain.SOLANA_MAINNET.value, leader_event.wallet.key,
                                            e.wallet.key, leader_event.event_id, e.event_id, lag):
                    obs += 1
    store.mark_window(leader_event.event_id, "COMPLETE", f"{len(in_window)} txs")
    return WindowReport(leader_event.event_id, "COMPLETE", obs, f"{len(in_window)} txs")


def promote_candidates(store: DiscoveryStore, *, chain: str,
                       min_distinct: int = MIN_DISTINCT_LEADER_EVENTS,
                       max_promotions: int = MAX_PROMOTIONS_PER_RUN) -> list[tuple[str, str]]:
    promoted = []
    for row in store.candidate_rows():
        if len(promoted) >= max_promotions:
            break
        if row["chain"] != chain or row["status"] != "OBSERVED":
            continue
        if row["observations"] >= min_distinct:
            store.set_candidate_status(row["leader_key"], row["candidate_key"], "PROMOTED",
                                       promoted_at=datetime.now(UTC).isoformat())
            promoted.append((row["leader_key"], row["candidate_key"]))
    return promoted
