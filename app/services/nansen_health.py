"""Read-only Nansen authentication evidence from PostgreSQL.

This module never contacts Nansen and never extends
evidence freshness.
"""

from datetime import datetime, timezone

from sqlalchemy import text


VALID_FOR_SECONDS = 23 * 60 * 60


def _as_utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)

    return value.astimezone(timezone.utc)


def get_nansen_evidence(engine) -> dict:
    """
    Classify the latest actual Nansen probe.

    Skipped cooldown attempts never refresh evidence.
    """

    evidence = {
        "nansen_status": "unverified",
        "nansen_last_checked_at": None,
        "nansen_check_age_seconds": None,
        "nansen_last_http_status": None,
        "evidence_valid": False,
        "freshness_limit_seconds": VALID_FOR_SECONDS,
    }

    try:
        with engine.connect() as db:

            connection = db.execute(
                text("""
                    SELECT state
                    FROM system_connections
                    WHERE id = 'nansen'
                """)
            ).scalar_one_or_none()

            latest = db.execute(
                text("""
                    SELECT
                        state,
                        checked_at,
                        detail
                    FROM service_health
                    WHERE service = 'nansen'
                    ORDER BY checked_at DESC, id DESC
                    LIMIT 1
                """)
            ).mappings().first()

        if not latest:
            evidence["nansen_status"] = (
                "not_configured"
                if connection == "NOT_CONFIGURED"
                else "unverified"
            )

            return evidence

        checked_at = _as_utc(
            latest["checked_at"]
        )

        detail = (
            latest["detail"]
            if isinstance(latest["detail"], dict)
            else {}
        )

        http_status = detail.get("http_status")

        evidence["nansen_last_http_status"] = http_status

        if checked_at is None:
            return evidence

        age = (
            datetime.now(timezone.utc) - checked_at
        ).total_seconds()

        evidence["nansen_last_checked_at"] = (
            checked_at.isoformat().replace(
                "+00:00", "Z"
            )
        )

        evidence["nansen_check_age_seconds"] = max(
            0,
            int(age),
        )

        if latest["state"] == "NOT_CONFIGURED":
            evidence["nansen_status"] = "not_configured"

        elif (
            latest["state"] != "CONNECTED"
            or http_status != 200
        ):
            evidence["nansen_status"] = "error"

        elif 0 <= age < VALID_FOR_SECONDS:
            evidence["nansen_status"] = "ok"
            evidence["evidence_valid"] = True

        else:
            evidence["nansen_status"] = "stale"

    except Exception:
        evidence["nansen_status"] = "unverified"
        evidence["evidence_valid"] = False

    return evidence
