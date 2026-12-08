"""Tests for Base44 Watchlist HMAC signature verification (v1 and v2)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.core.watchlist_signature import (
    build_canonical_string,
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


# --- v2: body-bound signatures ---------------------------------------------

POST_PATH = "/service/watchlist/0xabc/request"
CONSENT_BODY = json.dumps(
    {"owner_id": OWNER, "explicitly_authorized": True},
    separators=(",", ":"),
).encode()
DENIED_BODY = json.dumps(
    {"owner_id": OWNER, "explicitly_authorized": False},
    separators=(",", ":"),
).encode()


def v2_signature(
    *,
    method: str,
    path: str,
    owner: str,
    timestamp: int,
    body: bytes,
    secret: str = SECRET,
) -> str:
    """Independent reference implementation of the v2 canonical string."""
    canonical = "\n".join(
        [
            "v2",
            method,
            path,
            owner,
            str(timestamp),
            hashlib.sha256(body).hexdigest(),
        ]
    )
    return hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def make_v2_request(
    *,
    signed_body: bytes = CONSENT_BODY,
    owner: str = OWNER,
    timestamp: int | None = None,
    method: str = "POST",
    path: str = POST_PATH,
    include_signature: bool = True,
    version: str | None = "v2",
    signature_override: str | None = None,
    content_length: int | None = None,
) -> Request:
    if timestamp is None:
        timestamp = int(time.time())

    signature = signature_override or v2_signature(
        method=method,
        path=path,
        owner=owner,
        timestamp=timestamp,
        body=signed_body,
    )
    path_only, _, query = path.partition("?")
    headers = [
        (b"x-owner-id", owner.encode()),
        (b"x-owner-timestamp", str(timestamp).encode()),
    ]
    if include_signature:
        headers.append((b"x-owner-signature", signature.encode()))
    if version is not None:
        headers.append((b"x-owner-signature-version", version.encode()))
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))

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


def assert_rejected(request: Request, *, owner: str = OWNER, body=None):
    with pytest.raises(HTTPException) as exc:
        verify_watchlist_owner_signature(request, owner, SECRET, body=body)
    assert exc.value.status_code == 401


def test_v2_valid_signature_binds_exact_body():
    request = make_v2_request()

    assert verify_watchlist_owner_signature(
        request,
        OWNER,
        SECRET,
        body=CONSENT_BODY,
    ) == OWNER


def test_v2_modified_consent_flag_rejected():
    # The owner signed a denial; an attacker flips the flag to true.
    request = make_v2_request(signed_body=DENIED_BODY)

    assert_rejected(request, body=CONSENT_BODY)


def test_v2_modified_owner_in_body_rejected():
    request = make_v2_request()
    tampered = CONSENT_BODY.replace(OWNER.encode(), b"another-owner")

    assert_rejected(request, body=tampered)


def test_v2_modified_owner_header_rejected():
    request = make_v2_request()
    request.scope["headers"] = [
        (name, b"another-owner" if name == b"x-owner-id" else value)
        for name, value in request.scope["headers"]
    ]

    assert_rejected(request, owner="another-owner", body=CONSENT_BODY)


@pytest.mark.parametrize(
    "tampered",
    [
        CONSENT_BODY + b" ",
        CONSENT_BODY.replace(b",", b", "),
        json.dumps({"explicitly_authorized": True, "owner_id": OWNER}).encode(),
        CONSENT_BODY[:-1] + b',"extra":1}',
        b"",
    ],
    ids=["trailing-space", "whitespace", "reordered-keys", "extra-field", "empty"],
)
def test_v2_any_body_modification_rejected(tampered):
    request = make_v2_request()

    assert_rejected(request, body=tampered)


@pytest.mark.parametrize("skew", [-61, -120, 61, 120])
def test_v2_expired_or_future_signature_rejected(skew):
    request = make_v2_request(timestamp=int(time.time()) + skew)

    assert_rejected(request, body=CONSENT_BODY)


@pytest.mark.parametrize("skew", [-59, 59])
def test_v2_within_sixty_seconds_accepted(skew):
    request = make_v2_request(timestamp=int(time.time()) + skew)

    assert verify_watchlist_owner_signature(
        request, OWNER, SECRET, body=CONSENT_BODY
    ) == OWNER


def test_v2_missing_signature_rejected():
    request = make_v2_request(include_signature=False)

    assert_rejected(request, body=CONSENT_BODY)


def test_v1_signature_rejected_on_body_route():
    """A correct v1 signature cannot authorize a body-bearing request."""
    request = make_request(method="POST", path=POST_PATH)

    assert_rejected(request, body=CONSENT_BODY)


def test_v1_signature_rejected_on_body_route_even_with_empty_body():
    request = make_request(method="POST", path=POST_PATH)

    assert_rejected(request, body=b"")


def test_v2_signature_cannot_be_downgraded_to_v1():
    # Same signature bytes, version header stripped.
    request = make_v2_request(version=None)

    assert_rejected(request, body=CONSENT_BODY)


def test_v1_signature_cannot_be_upgraded_to_v2():
    v1 = make_request(method="POST", path=POST_PATH)
    signature = v1.headers["x-owner-signature"]
    request = make_v2_request(signature_override=signature)

    assert_rejected(request, body=CONSENT_BODY)


@pytest.mark.parametrize("version", ["v3", "V2", "", "v2 "])
def test_unknown_signature_version_rejected(version):
    request = make_v2_request(version=version)

    assert_rejected(request, body=CONSENT_BODY)


def test_v1_bodyless_request_declaring_a_body_rejected():
    request = make_request()
    request.scope["headers"].append((b"content-length", b"12"))

    assert_rejected(request)


def test_v1_bodyless_request_with_zero_content_length_accepted():
    request = make_request(method="DELETE", path=PATH)
    request.scope["headers"].append((b"content-length", b"0"))

    assert verify_watchlist_owner_signature(request, OWNER, SECRET) == OWNER


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_v1_remains_valid_for_bodyless_get_and_delete(method):
    request = make_request(method=method)

    assert verify_watchlist_owner_signature(request, OWNER, SECRET) == OWNER


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_v2_valid_for_bodyless_get_and_delete(method):
    request = make_v2_request(method=method, path=PATH, signed_body=b"")

    assert verify_watchlist_owner_signature(request, OWNER, SECRET) == OWNER


def test_v2_canonical_string_reference_vector():
    """Fixed vector Base44 can use to verify its v2 implementation."""
    canonical = build_canonical_string(
        version="v2",
        method="post",
        path_and_query="/service/watchlist/0xabc/request",
        owner_id="owner-1",
        timestamp="1700000000",
        body=b'{"owner_id":"owner-1","explicitly_authorized":true}',
    )

    assert canonical == (
        "v2\n"
        "POST\n"
        "/service/watchlist/0xabc/request\n"
        "owner-1\n"
        "1700000000\n"
        + hashlib.sha256(
            b'{"owner_id":"owner-1","explicitly_authorized":true}'
        ).hexdigest()
    )
    assert build_canonical_string(
        version="v2",
        method="GET",
        path_and_query="/x",
        owner_id="o",
        timestamp="1",
    ).endswith(
        "\ne3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )
