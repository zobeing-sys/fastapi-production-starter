"""Clock Health gate before signing (Prompt 4 Section 11).

OPEN and INCREASE need a VERIFIED, fresh clock. REDUCE, FULL_CLOSE and
RECOVERY_CLOSE stay possible while the clock is only in WARNING, because a
risk-reducing action must not be blocked by a small drift. When the clock is
CRITICAL, UNAVAILABLE, stale or unknown, nothing may be signed and the
decision asks for SAFE_MODE.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text

RISK_INCREASING = frozenset({"OPEN", "INCREASE", "REVERSAL"})
RISK_REDUCING = frozenset({"REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE"})
REDUCE_TOLERATED = frozenset({"VERIFIED", "WARNING"})
DEFAULT_MAX_AGE = timedelta(minutes=5)


@dataclass(frozen=True)
class ClockDecision:
    allowed: bool
    clock_status: str
    reason: str
    safe_mode_required: bool


def clock_gate(event_type: str, clock_status: str | None) -> ClockDecision:
    status = clock_status or "UNAVAILABLE"
    if event_type not in RISK_INCREASING | RISK_REDUCING:
        return ClockDecision(False, status, "unknown_event_type", False)
    if status == "VERIFIED":
        return ClockDecision(True, status, "clock_verified", False)
    if event_type in RISK_REDUCING and status in REDUCE_TOLERATED:
        return ClockDecision(True, status, "risk_reducing_allowed_on_warning", False)
    if event_type in RISK_INCREASING and status == "WARNING":
        return ClockDecision(False, status, "clock_warning_blocks_new_risk", False)
    return ClockDecision(False, status, "clock_unsafe", True)


def current_clock_status(connection, now: datetime,
                         max_age: timedelta = DEFAULT_MAX_AGE) -> str:
    """Read the clock evidence; stale or missing evidence is UNAVAILABLE."""
    row = connection.execute(
        text("""
            SELECT status, checked_at FROM critical_evidence_checks
            WHERE evidence_key = 'clock'
        """)
    ).mappings().one_or_none()
    if row is None or row["checked_at"] is None:
        return "UNAVAILABLE"
    if now - row["checked_at"] > max_age:
        return "UNAVAILABLE"
    return row["status"] or "UNAVAILABLE"


def clock_gate_now(connection, event_type: str, now: datetime) -> ClockDecision:
    return clock_gate(event_type, current_clock_status(connection, now))
