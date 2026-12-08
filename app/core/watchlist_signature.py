"""Verify signed Base44 Watchlist owner assertions.

FOLLOW != MONITORING != TRADING.
No signing of transactions or financial execution.

Signature versions (header ``X-Owner-Signature-Version``; absent means v1):

v1 - legacy, accepted ONLY for requests without a body (GET, DELETE)::

    v1
    METHOD
    /raw/path?raw_query
    owner_id
    epoch_seconds

v2 - binds the exact request body; REQUIRED on body-bearing routes such as
the consent-bearing POST endpoints::

    v2
    METHOD
    /raw/path?raw_query
    owner_id
    epoch_seconds
    lowercase hex SHA-256 of the exact raw request body bytes

For a request without a body the v2 body hash is the SHA-256 of zero bytes.
Path and query are the exact bytes sent on the wire (no decoding, no
re-ordering). The signature is lowercase or uppercase hex HMAC-SHA256 with
the shared Base44 signing secret. Timestamps must be within 60 seconds.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time

from fastapi import HTTPException, Request, status

MAX_SIGNATURE_AGE_SECONDS = 60
SIGNATURE_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
SIGNATURE_VERSION_HEADER = "X-Owner-Signature-Version"
SIGNATURE_V1 = "v1"
SIGNATURE_V2 = "v2"
SUPPORTED_VERSIONS = frozenset({SIGNATURE_V1, SIGNATURE_V2})


def _reject_signature() -> None:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid Watchlist owner signature",
    )


def body_sha256_hex(body: bytes) -> str:
    """Lowercase hex SHA-256 of the exact request body bytes."""

    return hashlib.sha256(body).hexdigest()


def build_canonical_string(
    *,
    version: str,
    method: str,
    path_and_query: str,
    owner_id: str,
    timestamp: str,
    body: bytes = b"",
) -> str:
    """Canonical string signed by Base44 for the given signature version."""

    parts = [
        version,
        method.upper(),
        path_and_query,
        owner_id,
        timestamp,
    ]

    if version == SIGNATURE_V2:
        parts.append(body_sha256_hex(body))
    elif version != SIGNATURE_V1:
        raise ValueError(f"Unsupported signature version: {version}")

    return "\n".join(parts)


def _declares_body(request: Request) -> bool:
    """True when the request framing announces a (possibly unread) body."""

    if request.headers.get("transfer-encoding"):
        return True

    content_length = request.headers.get("content-length")

    if content_length is None:
        return False

    return content_length.strip() not in {"", "0"}


def verify_watchlist_owner_signature(
    request: Request,
    owner_id: str,
    signing_secret: str,
    *,
    body: bytes | None = None,
) -> str:
    """Verify the owner assertion signed by Base44.

    ``body`` must be the exact raw request body for routes that accept one;
    such routes require a v2 signature. Routes without a body pass ``None``
    and accept v1 (legacy) or v2, but v1 is refused if the request carries
    a body anyway.
    """

    if not signing_secret or len(signing_secret) < 32:
        _reject_signature()

    signed_owner = request.headers.get("X-Owner-Id")
    timestamp = request.headers.get("X-Owner-Timestamp")
    signature = request.headers.get("X-Owner-Signature")
    version = request.headers.get(SIGNATURE_VERSION_HEADER, SIGNATURE_V1)

    if not signed_owner or not timestamp or not signature:
        _reject_signature()

    if version not in SUPPORTED_VERSIONS:
        _reject_signature()

    if version == SIGNATURE_V1:
        # v1 cannot bind a body: only bodyless routes and requests.
        if body is not None or _declares_body(request):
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

    try:
        raw_path = request.scope.get(
            "raw_path",
            request.url.path.encode("ascii"),
        ).decode("ascii")

        raw_query = request.scope.get("query_string", b"").decode(
            "ascii"
        )
    except UnicodeDecodeError:
        _reject_signature()

    path_and_query = raw_path

    if raw_query:
        path_and_query += "?" + raw_query

    canonical = build_canonical_string(
        version=version,
        method=request.method,
        path_and_query=path_and_query,
        owner_id=signed_owner,
        timestamp=timestamp,
        body=body if body is not None else b"",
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
