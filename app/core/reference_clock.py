"""FomoCopy V1 - PostgreSQL is the authoritative clock for internal timestamps.

Why: FomoCopy runs as several processes (API, position worker, watchdog,
market worker) whose container wall clocks are not synchronized with each
other. Measured in production on 2026-12-12: the API container and
PostgreSQL agreed within 1 ms, while the three worker containers ran 1.5 s
to 3.0 s ahead. A timestamp written with one process's clock and aged with
another's then looks like it comes from the future, and the fail-closed
readers (which reject negative ages) reported a healthy watchdog as STALE.

Rule: any internal timestamp that another process will compare or age must
come from ONE clock, PostgreSQL ``clock_timestamp()``.

- ``db_now(connection)`` returns the exact reference time (one query).
  Writers that already hold a connection stamp with it; readers age rows
  against it.
- ``reference_now()`` is the local wall clock corrected by this process's
  measured offset to PostgreSQL, for stamps taken where no database round
  trip is possible (the arrival of a WebSocket frame, for example). The
  offset is measured NTP-style: the sample with the smallest round trip
  wins and half that round trip is its uncertainty. Every ``db_now`` call is
  also a calibration sample.
- Until a process has calibrated once, ``reference_now()`` falls back to the
  local clock. Such a stamp can only look older (stale) or in the future
  (rejected): both fail closed, never green.

The local offset itself stays observable (``local_clock_evidence``): a
drifting container is reported, it is not hidden by the correction.

External source timestamps (for example Hyperliquid source time) are never
rewritten by this module; they keep their original meaning.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.engine import Engine

REFERENCE = "postgresql_clock_timestamp"
# A tighter (smaller round trip) sample is kept for this long; after that the
# newest sample replaces it, so the offset follows a clock that keeps drifting.
SAMPLE_LIFETIME_SECONDS = 60.0
CALIBRATION_SAMPLES = 3


@dataclass(frozen=True)
class ClockSample:
    local_minus_reference_ms: float
    uncertainty_ms: float
    rtt_ms: float
    measured_monotonic: float
    measured_at: datetime  # reference time of the sample


class ReferenceClock:
    """Per-process offset between the local wall clock and PostgreSQL."""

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
        rtt_ms = max(0.0, (self._monotonic() - started) * 1000)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        reference = reference.astimezone(UTC)
        local_mid_ms = started_wall * 1000 + rtt_ms / 2
        self._observe(ClockSample(
            local_minus_reference_ms=round(
                local_mid_ms - reference.timestamp() * 1000, 1),
            # Half round trip plus 1 ms for clock_timestamp() resolution and
            # Python/driver overhead.
            uncertainty_ms=round(rtt_ms / 2 + 1, 1),
            rtt_ms=round(rtt_ms, 1),
            measured_monotonic=self._monotonic(),
            measured_at=reference,
        ))
        return reference

    def calibrate(self, connection, samples: int = CALIBRATION_SAMPLES) -> dict:
        for _ in range(max(1, samples)):
            self.db_now(connection)
        return self.evidence()

    def _observe(self, sample: ClockSample) -> None:
        with self._lock:
            current = self._sample
            if (
                current is not None
                and sample.measured_monotonic - current.measured_monotonic
                < SAMPLE_LIFETIME_SECONDS
                and sample.rtt_ms > current.rtt_ms
            ):
                return  # keep the tighter recent sample
            self._sample = sample

    # -- use ---------------------------------------------------------------

    @property
    def calibrated(self) -> bool:
        return self._sample is not None

    def epoch(self) -> float:
        """Reference epoch seconds (local wall clock corrected by the offset)."""
        sample = self._sample
        local = self._wall_clock()
        if sample is None:
            return local
        return local - sample.local_minus_reference_ms / 1000

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.epoch(), UTC)

    def evidence(self) -> dict:
        """Observable local clock offset; never used to hide a drift."""
        sample = self._sample
        if sample is None:
            return {"reference": REFERENCE, "status": "UNCALIBRATED"}
        return {
            "reference": REFERENCE,
            "status": "CALIBRATED",
            "local_minus_reference_ms": sample.local_minus_reference_ms,
            "uncertainty_ms": sample.uncertainty_ms,
            "rtt_ms": sample.rtt_ms,
            "sample_age_seconds": round(
                max(0.0, self._monotonic() - sample.measured_monotonic), 1),
            "measured_at": sample.measured_at.isoformat(),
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
