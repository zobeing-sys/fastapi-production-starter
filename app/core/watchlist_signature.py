"""Verify signed Base44 Watchlist owner assertions.

FOLLOW != MONITORING != TRADING.
No signing of transactions or financial execution.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time

from fastapi import HTTPException, Request, status


MAX_SIGNATURE_AGE_SECONDS = 60
SIGNATURE_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def _reject_signature() -> None:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid Watchlist owner signature",
    )


def verify_watchlist_owner_signature(
    request: Request,
    owner_id: str,
    signing_secret: str,
) -> str:
    """Verify the owner assertion signed by Base44."""

    if not signing_secret or len(signing_secret) < 32:
        _reject_signature()

    signed_owner = request.headers.get("X-Owner-Id")
    timestamp = request.headers.get("X-Owner-Timestamp")
    signature = request.headers.get("X-Owner-Signature")

    if not signed_owner or not timestamp or not signature:
        _reject_signature()

    if signed_owner != owner_id:
        _reject_signature()

    if not timestamp.isascii() or not timestamp.isdecimal():
        _reject_signature()

    if not SIGNATURE_PATTERN.fullmatch(signature):
        _reject_signature()

    now = int(time.time())
    signed_at = int(timestamp)

    if abs(now - signed_at) > MAX_SIGNATURE_AGE_SECONDS:
        _reject_signature()

    method = request.method.upper()

    raw_path = request.scope.get(
        "raw_path",
        request.url.path.encode("ascii"),
    ).decode("ascii")

    raw_query = request.scope.get("query_string", b"").decode(
        "ascii"
    )

    path_and_query = raw_path

    if raw_query:
        path_and_query += "?" + raw_query

    canonical = "\n".join(
        [
            "v1",
            method,
            path_and_query,
            signed_owner,
            timestamp,
        ]
    )

    expected = hmac.new(
        signing_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(
        expected,
        signature.lower(),
    ):
        _reject_signature()

    return signed_owner
