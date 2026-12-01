"""Manual, read-only Nansen authentication probe."""

import json
import os

from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import text


ACCOUNT_URL = "https://api.nansen.ai/api/v1/account"

COOLDOWN_HOURS = 24


def run_nansen_once(engine):
    """
    Execute one Nansen authentication check.

    Prevent repeated probes within 24 hours.
    Never run automatically.
    """

    with engine.begin() as db:

        db.execute(
            text(
                "SELECT pg_advisory_xact_lock(74021, 2)"
            )
        )

        last = db.execute(
            text("""
                SELECT max(checked_at)
                FROM service_health
                WHERE service = 'nansen'
            """)
        ).scalar_one()

        if last is not None:
            age = (
                datetime.now(timezone.utc) - last
            ).total_seconds()

            if age < COOLDOWN_HOURS * 3600:
                return {
                    "result": "SKIPPED_COOLDOWN",
                    "http_status": None,
                }

        key = os.environ.get(
            "NANSEN_API_KEY", ""
        ).strip()

        code = None
        error = None

        if not key:
            state = "NOT_CONFIGURED"
            error = "API key missing"

        else:
            request = Request(
                ACCOUNT_URL,
                headers={"apikey": key},
            )

            try:
                with urlopen(
                    request,
                    timeout=15,
                ) as response:
                    code = response.status

            except HTTPError as exc:
                code = exc.code

            except (
                URLError,
                TimeoutError,
                OSError,
            ) as exc:
                error = type(exc).__name__

            state = (
                "CONNECTED"
                if code == 200
                else "FAILED"
            )

            if state == "FAILED":
                error = error or f"HTTP {code}"

        stamp = datetime.now(timezone.utc)

        db.execute(
            text("""
                UPDATE system_connections
                SET
                    state = :state,
                    last_checked_at = :stamp,
                    last_connected_at =
                        CASE
                            WHEN :ok
                            THEN :stamp
                            ELSE last_connected_at
                        END,
                    last_error = :error,
                    updated_at = :stamp
                WHERE id = 'nansen'
            """),
            {
                "state": state,
                "stamp": stamp,
                "ok": state == "CONNECTED",
                "error": error,
            },
        )

        db.execute(
            text("""
                INSERT INTO service_health
                    (
                        service,
                        state,
                        detail,
                        checked_at
                    )
                VALUES
                    (
                        'nansen',
                        :state,
                        CAST(:detail AS jsonb),
                        :stamp
                    )
            """),
            {
                "state": state,
                "detail": json.dumps({
                    "http_status": code,
                    "probe": "account",
                }),
                "stamp": stamp,
            },
        )

        return {
            "result": (
                "OK"
                if state == "CONNECTED"
                else "FAILED"
            ),
            "http_status": code,
        }
