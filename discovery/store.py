"""Discovery research store (SQLite file chosen by the operator).

This is deliberately NOT the FomoCopy PostgreSQL database: the MVP creates no production
migration and never writes Day-1, Watchlist, Shadow or Prompt 3 tables. The only shared
production resource the Discovery worker touches is the Hyperliquid rate-limit ledger, through
the unmodified Day-1 limiter API (see ``discovery.budget``).

Every write that ingests events also moves the stream checkpoint in the same transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal

from discovery.core.events import Action, ActivityEvent, Direction, SourceTxRef
from discovery.core.evidence import Evidence, EvidenceSource
from discovery.core.identity import InstrumentRef, WalletRef

MAX_ACTIVE_SOLANA_RESEARCH_WALLETS = 10  # owner decision MC-5

_SCHEMA = f"""
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY, source TEXT NOT NULL, effective_source TEXT NOT NULL,
    method TEXT NOT NULL, retrieved_at TEXT NOT NULL, raw_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY, wallet_key TEXT NOT NULL, chain TEXT NOT NULL,
    instrument_key TEXT NOT NULL, instrument_kind TEXT NOT NULL, venue_id TEXT NOT NULL,
    action TEXT NOT NULL, direction TEXT NOT NULL, size_delta TEXT NOT NULL,
    position_before TEXT NOT NULL, position_after TEXT NOT NULL, price TEXT,
    notional_quote TEXT, quote_asset TEXT NOT NULL, fee_quote TEXT, occurred_at TEXT NOT NULL,
    tx_id TEXT NOT NULL, component TEXT NOT NULL, block_ref TEXT, order_hint INTEGER NOT NULL,
    consistency TEXT NOT NULL, protocol TEXT NOT NULL, normalization_version TEXT NOT NULL,
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id), extra_json TEXT NOT NULL,
    UNIQUE (chain, tx_id, component, wallet_key)
);
CREATE INDEX IF NOT EXISTS ix_events_wallet_time ON events (wallet_key, occurred_at);
CREATE TABLE IF NOT EXISTS checkpoints (
    stream_key TEXT PRIMARY KEY, cursor_json TEXT NOT NULL, version INTEGER NOT NULL,
    coverage_from TEXT, coverage_complete INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS attributions (
    event_id TEXT PRIMARY KEY REFERENCES events(event_id), headline TEXT,
    execution_app TEXT, execution_app_verified INTEGER NOT NULL,
    protocols_json TEXT NOT NULL, reasons_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_wallets (
    wallet_key TEXT PRIMARY KEY, chain TEXT NOT NULL, status TEXT NOT NULL
        CHECK (status IN ('ACTIVE', 'REMOVED')),
    reason TEXT NOT NULL, added_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS research_wallet_cap_insert
BEFORE INSERT ON research_wallets
WHEN NEW.status = 'ACTIVE' AND NEW.chain LIKE 'solana:%' AND
     (SELECT COUNT(*) FROM research_wallets WHERE status = 'ACTIVE' AND chain LIKE 'solana:%')
     >= {MAX_ACTIVE_SOLANA_RESEARCH_WALLETS}
BEGIN SELECT RAISE(ABORT, 'research wallet cap reached'); END;
CREATE TRIGGER IF NOT EXISTS research_wallet_cap_update
BEFORE UPDATE OF status ON research_wallets
WHEN NEW.status = 'ACTIVE' AND OLD.status <> 'ACTIVE' AND NEW.chain LIKE 'solana:%' AND
     (SELECT COUNT(*) FROM research_wallets WHERE status = 'ACTIVE' AND chain LIKE 'solana:%')
     >= {MAX_ACTIVE_SOLANA_RESEARCH_WALLETS}
BEGIN SELECT RAISE(ABORT, 'research wallet cap reached'); END;
CREATE TABLE IF NOT EXISTS hl_leaders (
    wallet_key TEXT PRIMARY KEY, reason TEXT NOT NULL, added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_observations (
    chain TEXT NOT NULL, leader_key TEXT NOT NULL, candidate_key TEXT NOT NULL,
    leader_ref TEXT NOT NULL, candidate_ref TEXT NOT NULL, lag_s REAL NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (leader_key, candidate_key, leader_ref)
);
CREATE TABLE IF NOT EXISTS candidates (
    leader_key TEXT NOT NULL, candidate_key TEXT NOT NULL, chain TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('OBSERVED', 'PROMOTED', 'VERIFIED', 'EXPIRED')),
    promoted_at TEXT, verified_at TEXT, coverage_complete INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (leader_key, candidate_key)
);
CREATE TABLE IF NOT EXISTS discovery_windows (
    leader_event_id TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL,
    processed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS inferences (
    run_id TEXT NOT NULL, leader_key TEXT NOT NULL, follower_key TEXT NOT NULL,
    label TEXT NOT NULL, policy_version TEXT NOT NULL, coverage_complete INTEGER NOT NULL,
    features_json TEXT NOT NULL, reasons_json TEXT NOT NULL, counter_json TEXT NOT NULL,
    created_at TEXT NOT NULL, PRIMARY KEY (run_id, leader_key, follower_key)
);
CREATE TABLE IF NOT EXISTS provider_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, method TEXT NOT NULL,
    units INTEGER NOT NULL, outcome TEXT NOT NULL, at_epoch REAL NOT NULL,
    day TEXT NOT NULL, month TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_usage ON provider_usage (provider, at_epoch);
CREATE TABLE IF NOT EXISTS builder_fill_links (
    chain TEXT NOT NULL, trade_ref TEXT NOT NULL, builder TEXT NOT NULL,
    evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id),
    PRIMARY KEY (chain, trade_ref, builder)
);
CREATE TABLE IF NOT EXISTS unreadable_transactions (
    chain TEXT NOT NULL, signature TEXT NOT NULL, context TEXT NOT NULL,
    slot INTEGER, reason TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (chain, signature, context)
);
CREATE TABLE IF NOT EXISTS optin_challenges (
    challenge_id TEXT PRIMARY KEY, handle TEXT NOT NULL, wallet_key TEXT NOT NULL,
    nonce TEXT NOT NULL UNIQUE, message TEXT NOT NULL, created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ISSUED', 'CONSUMED', 'REJECTED', 'EXPIRED')),
    closed_at REAL, reason TEXT
);
CREATE TABLE IF NOT EXISTS optin_verifications (
    wallet_key TEXT NOT NULL, handle TEXT NOT NULL, platform TEXT NOT NULL,
    verified_at REAL NOT NULL, valid_until REAL NOT NULL, method TEXT NOT NULL,
    challenge_id TEXT NOT NULL UNIQUE REFERENCES optin_challenges(challenge_id)
);
"""


def _d(v) -> str | None:
    return None if v is None else str(v)


def _dec(v) -> Decimal | None:
    return None if v is None else Decimal(v)


class DiscoveryStore:
    def __init__(self, path: str) -> None:
        if path.startswith(("postgres", "postgresql")):
            raise ValueError("Discovery store must be a local research file, not a database URL")
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------ evidence / events
    @staticmethod
    def _put_evidence(db, ev: Evidence) -> None:
        db.execute(
            "INSERT OR IGNORE INTO evidence VALUES (?,?,?,?,?,?,?)",
            (
                ev.evidence_id, ev.source.value, ev.effective_source.value, ev.method,
                ev.retrieved_at.isoformat(), ev.raw_sha256,
                json.dumps(ev.payload, sort_keys=True, default=str),
            ),
        )

    @classmethod
    def _put_event(cls, db, e: ActivityEvent) -> bool:
        cls._put_evidence(db, e.evidence)
        cur = db.execute(
            "INSERT OR IGNORE INTO events VALUES "
            "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                e.event_id, e.wallet.key, e.wallet.chain.value, e.instrument.key,
                e.instrument.kind, e.instrument.venue_id, e.action.value, e.direction.value,
                str(e.size_delta), str(e.position_before), str(e.position_after), _d(e.price),
                _d(e.notional_quote), e.quote_asset, _d(e.fee_quote), e.occurred_at.isoformat(),
                e.source.tx_id, e.source.component, e.source.block_ref, e.order_hint,
                e.extra.get("consistency", "VERIFIED"), e.protocol, e.normalization_version,
                e.evidence.evidence_id, json.dumps(e.extra, sort_keys=True, default=str),
            ),
        )
        return cur.rowcount == 1

    def ingest(
        self,
        stream_key: str,
        events: Iterable[ActivityEvent],
        cursor: dict,
        *,
        coverage_from: datetime | None,
        coverage_complete: bool,
        attributions: dict[str, dict] | None = None,
    ) -> tuple[int, int]:
        """Store events (+ attributions) and move the checkpoint atomically."""
        inserted = dup = 0
        with self.tx() as db:
            for e in events:
                if self._put_event(db, e):
                    inserted += 1
                else:
                    dup += 1
                a = (attributions or {}).get(e.event_id)
                if a is not None:
                    db.execute(
                        "INSERT OR REPLACE INTO attributions VALUES (?,?,?,?,?,?)",
                        (e.event_id, a["headline"], a["execution_app"],
                         int(a["execution_app_verified"]), json.dumps(a["protocols"]),
                         json.dumps(a["reasons"])),
                    )
            row = db.execute(
                "SELECT version, coverage_from, coverage_complete FROM checkpoints "
                "WHERE stream_key = ?", (stream_key,)
            ).fetchone()
            version = (row["version"] if row else 0) + 1
            # Coverage only ever widens: keep the earliest start that was fully covered.
            prev_from = row["coverage_from"] if row else None
            cov_from = coverage_from.isoformat() if coverage_from else prev_from
            if prev_from and cov_from and prev_from < cov_from:
                cov_from = prev_from
            complete = int(coverage_complete or bool(row and row["coverage_complete"]))
            db.execute(
                "INSERT INTO checkpoints VALUES (?,?,?,?,?) ON CONFLICT(stream_key) DO UPDATE SET "
                "cursor_json = excluded.cursor_json, version = excluded.version, "
                "coverage_from = excluded.coverage_from, "
                "coverage_complete = excluded.coverage_complete",
                (stream_key, json.dumps(cursor, sort_keys=True), version, cov_from, complete),
            )
        return inserted, dup

    def checkpoint(self, stream_key: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM checkpoints WHERE stream_key = ?", (stream_key,)
        ).fetchone()
        if row is None:
            return None
        return {
            "cursor": json.loads(row["cursor_json"]),
            "version": row["version"],
            "coverage_from": row["coverage_from"],
            "coverage_complete": bool(row["coverage_complete"]),
        }

    def covers(self, stream_key: str, window_start: datetime) -> bool:
        cp = self.checkpoint(stream_key)
        return bool(
            cp and cp["coverage_complete"] and cp["coverage_from"]
            and cp["coverage_from"] <= window_start.isoformat()
        )

    def events_for(self, wallet_key: str, since: datetime | None = None) -> list[ActivityEvent]:
        q = "SELECT e.*, v.source AS ev_source, v.effective_source, v.method, v.retrieved_at, " \
            "v.payload_json FROM events e JOIN evidence v USING (evidence_id) WHERE wallet_key = ?"
        args: list = [wallet_key]
        if since is not None:
            q += " AND occurred_at >= ?"
            args.append(since.isoformat())
        q += " ORDER BY occurred_at, order_hint"
        return [self._row_to_event(r) for r in self.db.execute(q, args)]

    def event_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    @staticmethod
    def _row_to_event(r) -> ActivityEvent:
        wallet = WalletRef.parse(r["wallet_key"])
        src = EvidenceSource(r["ev_source"])
        ev = Evidence(
            source=src,
            stands_in_for=EvidenceSource(r["effective_source"])
            if src is EvidenceSource.FIXTURE else None,
            method=r["method"],
            retrieved_at=datetime.fromisoformat(r["retrieved_at"]),
            payload=json.loads(r["payload_json"]),
        )
        return ActivityEvent(
            wallet=wallet,
            instrument=InstrumentRef(wallet.chain, r["instrument_kind"], r["venue_id"]),
            action=Action(r["action"]),
            direction=Direction(r["direction"]),
            size_delta=Decimal(r["size_delta"]),
            position_before=Decimal(r["position_before"]),
            position_after=Decimal(r["position_after"]),
            price=_dec(r["price"]),
            notional_quote=_dec(r["notional_quote"]),
            quote_asset=r["quote_asset"],
            fee_quote=_dec(r["fee_quote"]),
            occurred_at=datetime.fromisoformat(r["occurred_at"]),
            source=SourceTxRef(wallet.chain.value, r["tx_id"], r["component"], r["block_ref"]),
            evidence=ev,
            protocol=r["protocol"],
            order_hint=r["order_hint"],
            extra=json.loads(r["extra_json"]),
            normalization_version=r["normalization_version"],
        )

    # ------------------------------------------------------------ registries
    def add_research_wallet(self, wallet: WalletRef, reason: str) -> None:
        if not reason.strip():
            raise ValueError("a reason is required")
        with self.tx() as db:
            db.execute(
                "INSERT INTO research_wallets VALUES (?,?,?,?,?) ON CONFLICT(wallet_key) DO "
                "UPDATE SET status = 'ACTIVE', reason = excluded.reason",
                (wallet.key, wallet.chain.value, "ACTIVE", reason, _now_iso()),
            )

    def remove_research_wallet(self, wallet: WalletRef) -> None:
        with self.tx() as db:
            db.execute(
                "UPDATE research_wallets SET status = 'REMOVED' WHERE wallet_key = ?", (wallet.key,)
            )

    def research_wallets(self) -> list[WalletRef]:
        rows = self.db.execute(
            "SELECT wallet_key FROM research_wallets WHERE status = 'ACTIVE' ORDER BY added_at"
        )
        return [WalletRef.parse(r[0]) for r in rows]

    def add_hl_leader(self, wallet: WalletRef, reason: str) -> None:
        if not reason.strip():
            raise ValueError("a reason is required")
        with self.tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO hl_leaders VALUES (?,?,?)", (wallet.key, reason, _now_iso())
            )

    def hl_leaders(self) -> list[WalletRef]:
        return [WalletRef.parse(r[0]) for r in self.db.execute("SELECT wallet_key FROM hl_leaders")]

    # ------------------------------------------------------------ candidates
    def record_observation(
        self, chain: str, leader_key: str, candidate_key: str, leader_ref: str,
        candidate_ref: str, lag_s: float,
    ) -> bool:
        with self.tx() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO candidate_observations VALUES (?,?,?,?,?,?,?)",
                (chain, leader_key, candidate_key, leader_ref, candidate_ref, lag_s, _now_iso()),
            )
            db.execute(
                "INSERT OR IGNORE INTO candidates (leader_key, candidate_key, chain, status) "
                "VALUES (?,?,?, 'OBSERVED')",
                (leader_key, candidate_key, chain),
            )
            return cur.rowcount == 1

    def candidate_rows(self, leader_key: str | None = None) -> list[dict]:
        q = (
            "SELECT c.*, (SELECT COUNT(*) FROM candidate_observations o WHERE "
            "o.leader_key = c.leader_key AND o.candidate_key = c.candidate_key) AS observations "
            "FROM candidates c"
        )
        args: list = []
        if leader_key:
            q += " WHERE leader_key = ?"
            args.append(leader_key)
        return [dict(r) for r in self.db.execute(q + " ORDER BY observations DESC", args)]

    def set_candidate_status(self, leader_key: str, candidate_key: str, status: str, **kw) -> None:
        cols = ", ".join(f"{k} = ?" for k in kw)
        sql = "UPDATE candidates SET status = ?" + (f", {cols}" if cols else "")
        with self.tx() as db:
            db.execute(sql + " WHERE leader_key = ? AND candidate_key = ?",
                       (status, *kw.values(), leader_key, candidate_key))

    def mark_window(self, leader_event_id: str, status: str, detail: str) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO discovery_windows VALUES (?,?,?,?)",
                (leader_event_id, status, detail, _now_iso()),
            )

    def window_status(self, leader_event_id: str) -> str | None:
        row = self.db.execute(
            "SELECT status FROM discovery_windows WHERE leader_event_id = ?", (leader_event_id,)
        ).fetchone()
        return row[0] if row else None

    # ------------------------------------------------------------ inferences
    def save_inference(self, run_id: str, inf, coverage_complete: bool) -> None:
        with self.tx() as db:
            db.execute(
                "INSERT OR REPLACE INTO inferences VALUES (?,?,?,?,?,?,?,?,?,?)",
                (run_id, inf.leader.key, inf.follower.key, inf.label.value, inf.policy_version,
                 int(coverage_complete), json.dumps(inf.features, default=str),
                 json.dumps(inf.reasons), json.dumps(inf.counter_evidence), _now_iso()),
            )

    def inference_rows(self, leader_key: str | None = None, label: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM inferences WHERE 1=1", []
        if leader_key:
            q += " AND leader_key = ?"
            args.append(leader_key)
        if label:
            q += " AND label = ?"
            args.append(label)
        return [dict(r) for r in self.db.execute(q + " ORDER BY created_at DESC", args)]

    def attribution_for(self, event_id: str) -> dict | None:
        r = self.db.execute("SELECT * FROM attributions WHERE event_id = ?", (event_id,)).fetchone()
        return dict(r) if r else None

    # ------------------------------------------------------------ builder fills
    def add_builder_link(self, chain: str, trade_ref: str, builder: str, ev: Evidence) -> None:
        with self.tx() as db:
            self._put_evidence(db, ev)
            db.execute(
                "INSERT OR IGNORE INTO builder_fill_links VALUES (?,?,?,?)",
                (chain, trade_ref, builder, ev.evidence_id),
            )

    def builder_links(self, chain: str, trade_ref: str) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT l.*, v.source, v.effective_source, v.method, v.retrieved_at, v.payload_json "
            "FROM builder_fill_links l JOIN evidence v USING (evidence_id) "
            "WHERE chain = ? AND trade_ref = ?", (chain, trade_ref)))

    def record_unreadable(self, chain: str, signature: str, context: str, reason: str,
                          slot: int | None = None) -> None:
        """Explicit record of a finalized transaction that could not be read. Never an event."""
        now = _now_iso()
        with self.tx() as db:
            db.execute(
                "INSERT INTO unreadable_transactions VALUES (?,?,?,?,?,?,?,1) "
                "ON CONFLICT (chain, signature, context) DO UPDATE SET "
                "reason = excluded.reason, last_seen = excluded.last_seen, "
                "attempts = attempts + 1",
                (chain, signature, context, slot, reason, now, now),
            )

    def unreadable_rows(self, context: str | None = None) -> list[dict]:
        q = "SELECT * FROM unreadable_transactions"
        args: tuple = ()
        if context is not None:
            q += " WHERE context = ?"
            args = (context,)
        return [dict(r) for r in self.db.execute(q + " ORDER BY first_seen", args)]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
