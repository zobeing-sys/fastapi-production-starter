"""Retention for the service_health probe log.

service_health receives one row per probe: the position worker watchdog
alone writes two every 10 seconds (position_worker and backend), about
17,000 rows a day. Nothing ever removed them, and on 2026-12-16 the table
filled the 500 MB staging volume (96 % of the database) and the watchdog
crashed with DiskFull.

Every reader of the table only needs recent evidence: the latest row of a
service (watchdog status, Nansen evidence and cooldown, global health).
So rows older than the retention window are deleted, except that the
latest row of each service is always kept, whatever its age, so that a
service probed rarely (Nansen: once per 24 h) never loses its evidence.

Deletion runs in small batches, each in its own transaction, so it never
holds long locks against the probes that insert into the same table.
NO TRADING.
"""

from __future__ import annotations

import logging

from sqlalchemy import text

LOG = logging.getLogger("fomocopy.service_health_retention")

DEFAULT_RETENTION_HOURS = 48
DEFAULT_BATCH_SIZE = 5000
# Upper bound on batches per call, so one call stays bounded even after a
# long outage; the next call carries on.
DEFAULT_MAX_BATCHES = 200

_DELETE_BATCH = text("""
    DELETE FROM service_health
    WHERE id IN (
        SELECT old.id
        FROM service_health AS old
        WHERE old.checked_at < now() - make_interval(hours => :retention_hours)
          AND old.id <> (
              SELECT latest.id
              FROM service_health AS latest
              WHERE latest.service = old.service
              ORDER BY latest.checked_at DESC, latest.id DESC
              LIMIT 1
          )
        ORDER BY old.checked_at
        LIMIT :batch_size
    )
""")


def purge_service_health(
    engine,
    *,
    retention_hours: int = DEFAULT_RETENTION_HOURS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_batches: int = DEFAULT_MAX_BATCHES,
) -> int:
    """Delete probe rows older than the window; return how many were deleted."""
    if retention_hours < 1:
        raise ValueError("retention_hours must be at least 1")
    if batch_size < 1 or max_batches < 1:
        raise ValueError("batch_size and max_batches must be positive")

    deleted = 0
    for _ in range(max_batches):
        with engine.begin() as connection:
            count = connection.execute(
                _DELETE_BATCH,
                {"retention_hours": retention_hours, "batch_size": batch_size},
            ).rowcount
        deleted += count
        if count < batch_size:
            break
    return deleted
