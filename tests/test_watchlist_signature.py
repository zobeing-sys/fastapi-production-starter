"""Tests for Base44 Watchlist HMAC signature verification."""

from __future__ import annotations

import hashlib
import hmac
import time

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.core.watchlist_signature import (
    verify_watchlist_owner_signature,
)

SECRET = "test-watchlist-signing-secret-32-characters-long"
OWNER = "base44-test-owner"
PATH = "/service/watchlist/status?owner_id=base44-test-owner"


def make_request(
    *,
    owner: str = OWNER,
    timestamp: int | None = None,
    secret: str = SECRET,
    signature_override: str | None = None,
    include_signature: bool = True,
    method: str = "GET",
    path: str = PATH,
) -> Request:
    if timestamp is None:
        timestamp = int(time.time())

    path_only, _, query = path.partition("?")

    canonical = "\n".join(
        [
            "v1",
            method,
            path,
            owner,
            str(timestamp),
        ]
    )

    signature = hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if signature_override is not None:
        signature = signature_override

    headers = [
        (b"x-owner-id", owner.encode()),
        (b"x-owner-timestamp", str(timestamp).encode()),
    ]

    if include_signature:
        headers.append(
            (b"x-owner-signature", signature.encode())
        )

    return Request(
        {
            "type": "http",
            "method": method,
            "path": path_only,
            "raw_path": path_only.encode(),
            "query_string": query.encode(),
            "headers": headers,
        }
    )


def test_valid_signature():
    request = make_request()

    result = verify_watchlist_owner_signature(
        request,
        OWNER,
        SECRET,
    )

    assert result == OWNER


def test_missing_signature_rejected():
    request = make_request(include_signature=False)

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_wrong_owner_rejected():
    request = make_request()

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            "another-owner",
            SECRET,
        )

    assert exc.value.status_code == 401


def test_expired_signature_rejected():
    request = make_request(
        timestamp=int(time.time()) - 120
    )

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_tampered_signature_rejected():
    request = make_request(
        signature_override="0" * 64
    )

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_wrong_signing_key_rejected():
    request = make_request(secret="different-secret-value")

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_missing_signing_key_rejected():
    request = make_request()

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            "",
        )

    assert exc.value.status_code == 401


def test_method_tampering_rejected():
    request = make_request(method="GET")
    request.scope["method"] = "POST"

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_query_tampering_rejected():
    request = make_request()
    request.scope["query_string"] = b"owner_id=another-owner"

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401


def test_future_timestamp_rejected():
    request = make_request(
        timestamp=int(time.time()) + 120
    )

    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(
            request,
            OWNER,
            SECRET,
        )

    assert exc.value.status_code == 401
