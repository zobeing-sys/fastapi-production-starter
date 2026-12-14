"""FomoCopy V1 - PostgreSQL is the authoritative clock for internal timestamps.

Why: FomoCopy runs as several processes (API, position worker, watchdog,
market worker) whose container wall clocks are not synchronized with each
other. Measured in production on 2026-12-12: the API container and
PostgreSQL agreed within 1 ms, while the three worker containers ran 1.5 s
to 3.0 s ahead. A timestamp written with one process's clock and aged with
another's then looks like it comes from the future, and the fail-closed
heartbeat and watchdog readers (which reject any negative age) reported a
healthy watchdog as STALE.

Rule: any internal timestamp that another process will compare or age must
come from ONE clock, PostgreSQL ``clock_timestamp()``.

- ``db_now(connection)`` returns the exact reference time (one query).
  Writers that already hold a connection stamp with it; readers age rows
  against it.
- ``reference_now()`` serves stamps taken where no database round trip is
  possible (the arrival of a WebSocket frame, for example). It is anchored
  to MONOTONIC time: the reference time of the last accepted calibration
  sample plus the monotonic time elapsed since that sample. A jump of the
  container's wall clock (NTP step, VM migration) therefore cannot move it.
  Calibration is NTP-style: a sample's uncertainty is half its round trip,
  a tighter sample is preferred, and a sample that CONTRADICTS the current
  one beyond their combined uncertainty replaces it immediately. Every
  ``db_now`` call is also a calibration sample.
- Until a process has calibrated once, ``reference_now()`` falls back to the
  local wall clock. Workers calibrate at startup and on every heartbeat, so
  this window is short; a stamp taken in it may be off by the container's
  drift.

How readers treat timestamps from the future is unchanged by this module:
the worker heartbeat and the watchdog check reject any negative age, while
the per-feed / per-evidence freshness readers keep their pre-existing
tolerance of up to ``source_time_max_skew_seconds`` (60 s by default) before
calling a timestamp untrusted.

The local wall-clock offset itself stays observable
(``local_clock_evidence``), computed live: a drifting container is reported,
it is not hidden by the correction.

External source timestamps (for example Hyperliquid source time) are never
rewritten by this module; they keep their original meaning.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

REFERENCE = "postgresql_clock_timestamp"
# A tighter (smaller round trip) sample is kept for this long unless a newer
# sample contradicts it; after that the newest sample replaces it.
SAMPLE_LIFETIME_SECONDS = 60.0
CALIBRATION_SAMPLES = 3


@dataclass(frozen=True)
class ClockSample:
    reference_at: datetime  # PostgreSQL clock_timestamp() of the sample
    monotonic_at: float  # this process's monotonic time at the same instant
    local_minus_reference_ms: float  # wall clock offset when measured
    uncertainty_ms: float
    rtt_ms: float


class ReferenceClock:
    """This process's view of the PostgreSQL reference clock."""

    def __init__(
        self,
        *,
        wall_clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wall_clock = wall_clock
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._sample: ClockSample | None = None

    # -- measurement -------------------------------------------------------

    def db_now(self, connection) -> datetime:
        """Return PostgreSQL clock_timestamp() and record a calibration sample."""
        started_wall = self._wall_clock()
        started = self._monotonic()
        reference = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        finished = self._monotonic()
        rtt_ms = max(0.0, (finished - started) * 1000)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        reference = reference.astimezone(UTC)
        local_mid_ms = started_wall * 1000 + rtt_ms / 2
        self.observe(ClockSample(
            reference_at=reference,
            monotonic_at=started + (finished - started) / 2,
            local_minus_reference_ms=round(
                local_mid_ms - reference.timestamp() * 1000, 1),
            # Half round trip plus 1 ms for clock_timestamp() resolution and
            # Python/driver overhead.
            uncertainty_ms=round(rtt_ms / 2 + 1, 1),
            rtt_ms=round(rtt_ms, 1),
        ))
        return reference

    def calibrate(self, connection, samples: int = CALIBRATION_SAMPLES) -> dict:
        for _ in range(max(1, samples)):
            self.db_now(connection)
        return self.evidence()

    @staticmethod
    def _predict(sample: ClockSample, monotonic_at: float) -> datetime:
        return sample.reference_at + timedelta(
            seconds=monotonic_at - sample.monotonic_at)

    def contradicts(self, current: ClockSample, new: ClockSample) -> bool:
        """True when the two samples disagree beyond their combined uncertainty.

        Checks the reference time (the PostgreSQL clock or this process's
        monotonic clock moved) and the wall-clock offset (the container's
        wall clock jumped).
        """
        limit_ms = current.uncertainty_ms + new.uncertainty_ms
        predicted = self._predict(current, new.monotonic_at)
        reference_gap_ms = abs(
            (new.reference_at - predicted).total_seconds() * 1000)
        offset_gap_ms = abs(
            new.local_minus_reference_ms - current.local_minus_reference_ms)
        return reference_gap_ms > limit_ms or offset_gap_ms > limit_ms

    def observe(self, sample: ClockSample) -> bool:
        """Accept or ignore a calibration sample; returns True when accepted."""
        with self._lock:
            current = self._sample
            keep_current = (
                current is not None
                and sample.monotonic_at - current.monotonic_at
                < SAMPLE_LIFETIME_SECONDS
                and sample.rtt_ms > current.rtt_ms
                and not self.contradicts(current, sample)
            )
            if keep_current:
                return False  # keep the tighter recent, consistent sample
            self._sample = sample
            return True

    # -- use ---------------------------------------------------------------

    @property
    def calibrated(self) -> bool:
        return self._sample is not None

    def now(self) -> datetime:
        sample = self._sample
        if sample is None:
            return datetime.fromtimestamp(self._wall_clock(), UTC)
        return self._predict(sample, self._monotonic())

    def epoch(self) -> float:
        """Reference epoch seconds."""
        return self.now().timestamp()

    def evidence(self) -> dict:
        """Observable local wall-clock offset, computed now; never hides a drift."""
        sample = self._sample
        if sample is None:
            return {"reference": REFERENCE, "status": "UNCALIBRATED"}
        current = self._monotonic()
        reference_ms = self._predict(sample, current).timestamp() * 1000
        return {
            "reference": REFERENCE,
            "status": "CALIBRATED",
            "local_minus_reference_ms": round(
                self._wall_clock() * 1000 - reference_ms, 1),
            "uncertainty_ms": sample.uncertainty_ms,
            "rtt_ms": sample.rtt_ms,
            "sample_age_seconds": round(max(0.0, current - sample.monotonic_at), 1),
            "measured_at": sample.reference_at.isoformat(),
        }


# The process-wide clock. Referenced by name at call time so tests can swap
# it for a clock with a simulated skew.
REFERENCE_CLOCK = ReferenceClock()


def db_now(connection) -> datetime:
    return REFERENCE_CLOCK.db_now(connection)


def reference_now() -> datetime:
    return REFERENCE_CLOCK.now()


def calibrate(engine_or_connection, samples: int = CALIBRATION_SAMPLES) -> dict:
    """Calibrate from an Engine (own short connection) or a Connection."""
    if isinstance(engine_or_connection, Engine):
        with engine_or_connection.connect() as connection:
            return REFERENCE_CLOCK.calibrate(connection, samples)
    return REFERENCE_CLOCK.calibrate(engine_or_connection, samples)


def local_clock_evidence() -> dict:
    return REFERENCE_CLOCK.evidence()


def classify_local_drift(evidence: dict, warning_ms: float) -> str:
    """OK / DRIFT / UNCERTAIN / UNCALIBRATED, with the measurement uncertainty.

    DRIFT only when the offset is certainly beyond the warning threshold; OK
    only when it is certainly within it.
    """
    if evidence.get("status") != "CALIBRATED":
        return "UNCALIBRATED"
    offset = abs(float(evidence["local_minus_reference_ms"]))
    uncertainty = float(evidence["uncertainty_ms"])
    if offset - uncertainty > warning_ms:
        return "DRIFT"
    if offset + uncertainty <= warning_ms:
        return "OK"
    return "UNCERTAIN"
