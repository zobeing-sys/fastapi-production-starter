"""Idempotent Shadow writes (contract Section 2, migration 0025).

The stored result and the change it describes commit in ONE transaction, so a
crash leaves either both or neither, and a retry after a restart is safe. Only
successful results are stored; a refused request may be corrected and resent.

SHADOW ONLY. NO TRADING.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import text

from app.decision.policy import sha256_hex


class DuplicateRequestConflict(Exception):
    """The client_request_id was already used for a different request."""


def run_idempotent(
    connection,
    *,
    owner_id: str,
    client_request_id: UUID,
    operation: str,
    payload: dict[str, Any],
    status: int,
    action: Callable[[], dict[str, Any]],
) -> tuple[int, dict[str, Any]]:
    """Run ``action`` once per (owner, client_request_id); else replay.

    ``payload`` is the validated body without the request id; ``operation``
    names the route and its target, so an id cannot be reused elsewhere.
    Writes of one owner are serialized, which also orders pause / resume.
    """
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"fomocopy_shadow_api_v1:{owner_id}"},
    )
    digest = sha256_hex({"operation": operation, "payload": payload})
    stored = connection.execute(
        text("""
            SELECT request_hash, response_status, response_data
            FROM shadow_api_requests
            WHERE owner_id = :owner AND client_request_id = :request_id
        """),
        {"owner": owner_id, "request_id": client_request_id},
    ).one_or_none()
    if stored is not None:
        if stored.request_hash != digest:
            raise DuplicateRequestConflict
        return stored.response_status, stored.response_data

    data = action()
    connection.execute(
        text("""
            INSERT INTO shadow_api_requests
                (owner_id, client_request_id, operation, request_hash,
                 response_status, response_data)
            VALUES (:owner, :request_id, :operation, :hash, :status,
                    CAST(:data AS jsonb))
        """),
        {
            "owner": owner_id,
            "request_id": client_request_id,
            "operation": operation,
            "hash": digest,
            "status": status,
            "data": json.dumps(data),
        },
    )
    return status, data
