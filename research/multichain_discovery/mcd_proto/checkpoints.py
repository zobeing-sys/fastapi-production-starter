"""Durable checkpoints and idempotent event storage (prototype: SQLite, caller-chosen file).

Invariant: the cursor for a stream only advances in the SAME transaction that stores the
events read up to that cursor. A crash before commit leaves both unchanged, so the next run
re-reads the same window and dedup by ``event_id`` makes it idempotent.

This is a stand-in for a future PostgreSQL design. It creates no migration and never
connects to a FomoCopy database.

Cursor formats
--------------
* Hyperliquid ``userFillsByTime`` stream (per wallet): ``{"last_time_ms": int}``. The next
  request uses ``startTime = last_time_ms`` (inclusive overlap) because several fills can
  share one millisecond and the 2,000-per-response cap can cut inside it.
* Solana address stream (per wallet or per bonding curve): ``{"signature": str, "slot": int}``
  of the newest FINALIZED signature fully processed. Only ``finalized`` commitment advances
  a cursor; ``confirmed`` data may be shown but never checkpointed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from .events import ActivityEvent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stream_checkpoints (
    stream_key TEXT PRIMARY KEY,
    cursor_json TEXT NOT NULL,
    version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS activity_events (
    event_id TEXT PRIMARY KEY,
    stream_key TEXT NOT NULL,
    wallet_key TEXT NOT NULL,
    instrument_key TEXT NOT NULL,
    source_chain TEXT NOT NULL,
    source_tx_id TEXT NOT NULL,
    source_component TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    action TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    UNIQUE (source_chain, source_tx_id, source_component, wallet_key)
);
"""


def stream_key(kind: str, subject_key: str) -> str:
    """e.g. stream_key('hl:userFillsByTime', wallet.key)."""
    return f"{kind}|{subject_key}"


@dataclass
class BatchResult:
    inserted: int
    duplicates: int
    cursor_version: int


class CheckpointStore:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def cursor(self, stream: str) -> dict | None:
        row = self._db.execute(
            "SELECT cursor_json FROM stream_checkpoints WHERE stream_key = ?", (stream,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def event_count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM activity_events").fetchone()[0]

    def commit_batch(
        self,
        stream: str,
        events: Iterable[ActivityEvent],
        new_cursor: dict,
        *,
        expected_version: int | None = None,
        _fail_after_events: bool = False,
    ) -> BatchResult:
        """Store events and advance the cursor atomically.

        ``expected_version`` gives optimistic concurrency: two workers reading the same
        stream cannot both advance it (the loser rolls back and re-reads).
        ``_fail_after_events`` is a test hook that simulates a crash before the cursor moves.
        """
        db = self._db
        db.execute("BEGIN IMMEDIATE")
        try:
            inserted = dup = 0
            for ev in events:
                cur = db.execute(
                    "INSERT OR IGNORE INTO activity_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        ev.event_id,
                        stream,
                        ev.wallet.key,
                        ev.instrument.key,
                        ev.source.chain_value,
                        ev.source.tx_id,
                        ev.source.component,
                        ev.occurred_at.isoformat(),
                        ev.action.value,
                        ev.evidence.evidence_id,
                    ),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    dup += 1
            if _fail_after_events:
                raise RuntimeError("simulated crash before checkpoint advance")
            row = db.execute(
                "SELECT version FROM stream_checkpoints WHERE stream_key = ?", (stream,)
            ).fetchone()
            current_version = row[0] if row else 0
            if expected_version is not None and expected_version != current_version:
                raise RuntimeError("checkpoint version conflict")
            new_version = current_version + 1
            db.execute(
                "INSERT INTO stream_checkpoints VALUES (?,?,?) "
                "ON CONFLICT(stream_key) DO UPDATE SET cursor_json = excluded.cursor_json, "
                "version = excluded.version",
                (stream, json.dumps(new_cursor, sort_keys=True), new_version),
            )
            db.execute("COMMIT")
            return BatchResult(inserted, dup, new_version)
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def version(self, stream: str) -> int:
        row = self._db.execute(
            "SELECT version FROM stream_checkpoints WHERE stream_key = ?", (stream,)
        ).fetchone()
        return row[0] if row else 0


def hl_next_start_time(cursor: dict | None, default_start_ms: int) -> int:
    return default_start_ms if cursor is None else int(cursor["last_time_ms"])
