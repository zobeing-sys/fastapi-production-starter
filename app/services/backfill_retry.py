"""
FomoCopy V1 - bounded exponential backoff for Hyperliquid fill backfills.

A failed backfill (fills request failed, was denied by the rate-limit
budget, or returned data that cannot be trusted) is never retried on the
next worker cycle. The retry state is persisted per wallet in
wallet_source_evidence, so it survives worker restarts:

    delay = min(max_delay, base * 2 ** (failures - 1))   (exponential, bounded)
    delay = delay * uniform(0.5, 1.0)                     (equal jitter)
    delay = max(delay, min(Retry-After, RETRY_AFTER_CAP))  (provider wins)

While a wallet is backing off, its snapshot is still observed (source
freshness), but no fills request is made, the baseline is NOT advanced,
reconciliation stays UNAVAILABLE (never VERIFIED) and no diff events are
emitted, so a missed OPEN / INCREASE can never be replayed as live. A later
successful backfill is state-convergent exactly as before and clears the
retry state.

Defaults are overridable with FOMOCOPY_BACKFILL_RETRY_BASE_SECONDS and
FOMOCOPY_BACKFILL_RETRY_MAX_SECONDS.

OBSERVATION ONLY. NO TRADING.
"""

from __future__ import annotations

import os
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text

from app.services.critical_evidence import _aware, utc_now

RETRY_AFTER_CAP_SECONDS = 3600


@dataclass(frozen=True)
class BackoffPolicy:
    base_seconds: int = 30
    max_seconds: int = 900


def load_backoff_policy(environ: dict | None = None) -> BackoffPolicy:
    env = os.environ if environ is None else environ
    values = {}
    for field, key in (("base_seconds", "FOMOCOPY_BACKFILL_RETRY_BASE_SECONDS"),
                       ("max_seconds", "FOMOCOPY_BACKFILL_RETRY_MAX_SECONDS")):
        raw = env.get(key)
        if raw is None or not str(raw).strip():
            continue
        try:
            value = int(str(raw).strip())
        except ValueError:
            continue
        if value > 0:
            values[field] = value
    policy = BackoffPolicy(**values)
    if policy.base_seconds > policy.max_seconds:
        return BackoffPolicy()
    return policy


def backoff_seconds(
    failures: int,
    *,
    retry_after_seconds: float | None = None,
    policy: BackoffPolicy | None = None,
    rng=random.random,
) -> float:
    policy = policy or load_backoff_policy()
    exponent = max(0, failures - 1)
    delay = min(policy.max_seconds, policy.base_seconds * (2 ** min(exponent, 30)))
    delay = delay * (0.5 + 0.5 * rng())
    if retry_after_seconds is not None and retry_after_seconds > 0:
        delay = max(delay, min(float(retry_after_seconds), RETRY_AFTER_CAP_SECONDS))
    return delay


def retry_after_from(exc: BaseException | None) -> float | None:
    """Provider Retry-After carried by an exception (or its cause)."""
    seen = 0
    while exc is not None and seen < 5:
        value = getattr(exc, "retry_after_seconds", None)
        if isinstance(value, int | float) and value > 0:
            return float(value)
        exc = exc.__cause__
        seen += 1
    return None


def backfill_retry_state(connection, wallet: str) -> dict:
    row = connection.execute(text("""
        SELECT backfill_failures, backfill_next_attempt_at,
               backfill_last_failure_at, backfill_last_error
        FROM wallet_source_evidence WHERE wallet_address = :wallet
    """), {"wallet": wallet.lower()}).mappings().first()
    if row is None:
        return {"failures": 0, "next_attempt_at": None, "last_error": None}
    return {
        "failures": row["backfill_failures"],
        "next_attempt_at": _aware(row["backfill_next_attempt_at"]),
        "last_failure_at": _aware(row["backfill_last_failure_at"]),
        "last_error": row["backfill_last_error"],
    }


def backfill_due(state: dict, now: datetime | None = None) -> bool:
    next_attempt = state.get("next_attempt_at")
    return next_attempt is None or (now or utc_now()) >= next_attempt


def record_backfill_failure(
    connection,
    wallet: str,
    *,
    error: str,
    retry_after_seconds: float | None = None,
    now: datetime | None = None,
    policy: BackoffPolicy | None = None,
    rng=random.random,
) -> datetime:
    """Persist one failed attempt and schedule the next; returns its time."""
    now = now or utc_now()
    wallet = wallet.lower()
    connection.execute(text("""
        INSERT INTO wallet_source_evidence (wallet_address, updated_at)
        VALUES (:wallet, :now) ON CONFLICT (wallet_address) DO NOTHING
    """), {"wallet": wallet, "now": now})
    failures = connection.execute(text("""
        SELECT backfill_failures FROM wallet_source_evidence
        WHERE wallet_address = :wallet FOR UPDATE
    """), {"wallet": wallet}).scalar_one() + 1
    delay = backoff_seconds(failures, retry_after_seconds=retry_after_seconds,
                            policy=policy, rng=rng)
    next_attempt = now + timedelta(seconds=delay)
    connection.execute(text("""
        UPDATE wallet_source_evidence SET
            backfill_failures = :failures,
            backfill_next_attempt_at = :next_attempt,
            backfill_last_failure_at = :now,
            backfill_last_error = :error
        WHERE wallet_address = :wallet
    """), {"failures": failures, "next_attempt": next_attempt, "now": now,
           "error": error[:500], "wallet": wallet})
    return next_attempt


def clear_backfill_retry(connection, wallet: str) -> None:
    connection.execute(text("""
        UPDATE wallet_source_evidence SET
            backfill_failures = 0, backfill_next_attempt_at = NULL
        WHERE wallet_address = :wallet
          AND (backfill_failures <> 0 OR backfill_next_attempt_at IS NOT NULL)
    """), {"wallet": wallet.lower()})


def record_recovery_gap(
    connection,
    wallet: str,
    *,
    gap_started_at: datetime,
    detected_at: datetime | None = None,
) -> None:
    """Persist that a checkpoint gap forced a recovery for this wallet.

    Written in the same transaction as the backfill outcome (success or
    failure), so the signal-state evaluator can open an outage for every
    gap-triggered recovery, however short the gap was.
    """
    detected_at = detected_at or utc_now()
    wallet = wallet.lower()
    connection.execute(text("""
        INSERT INTO wallet_source_evidence (wallet_address, updated_at)
        VALUES (:wallet, :now) ON CONFLICT (wallet_address) DO NOTHING
    """), {"wallet": wallet, "now": detected_at})
    connection.execute(text("""
        UPDATE wallet_source_evidence SET
            recovery_gap_started_at = LEAST(:started, :detected),
            recovery_gap_detected_at = :detected
        WHERE wallet_address = :wallet
    """), {"started": gap_started_at, "detected": detected_at, "wallet": wallet})
