import json
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.core.security import (
    BCRYPT_ROUNDS,
    InvalidAccessTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from tests.helpers import TEST_JWT_SECRET, TEST_PASSWORD, make_settings


def test_hash_password_does_not_store_plaintext() -> None:
    hashed = hash_password(TEST_PASSWORD)
    assert hashed != TEST_PASSWORD
    assert TEST_PASSWORD not in hashed
    assert hashed.startswith("$2b$12$")
    assert str(BCRYPT_ROUNDS) in hashed.split("$")[2]


def test_verify_password_accepts_correct_password() -> None:
    hashed = hash_password(TEST_PASSWORD)
    assert verify_password(TEST_PASSWORD, hashed) is True


def test_verify_password_rejects_incorrect_password() -> None:
    hashed = hash_password(TEST_PASSWORD)
    assert verify_password("wrong-password-value", hashed) is False


def test_verify_password_rejects_invalid_hash() -> None:
    assert verify_password(TEST_PASSWORD, "not-a-bcrypt-hash") is False
    assert verify_password(TEST_PASSWORD, "") is False


def test_create_and_decode_access_token() -> None:
    settings = make_settings()
    user_id = uuid4()
    token = create_access_token(user_id, settings)
    assert token
    assert TEST_JWT_SECRET not in token
    header = jwt.get_unverified_header(token)
    assert header["alg"] == "HS256"
    assert decode_access_token(token, settings) == user_id


def test_decode_rejects_expired_token() -> None:
    settings = make_settings()
    user_id = uuid4()
    token = jwt.encode(
        {
            "sub": str(user_id),
            "exp": datetime.now(UTC) - timedelta(seconds=5),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_rejects_invalid_signature() -> None:
    settings = make_settings()
    other = make_settings(jwt_secret="other-secret-not-for-production-use-32")
    token = create_access_token(uuid4(), other)
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_rejects_malformed_token() -> None:
    settings = make_settings()
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token("not-a-jwt", settings)


def _unsigned_token(payload: dict[str, object]) -> str:
    def encode(data: dict[str, object]) -> str:
        raw = json.dumps(data, separators=(",", ":")).encode()
        return urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(payload)}."


def test_decode_rejects_algorithm_none() -> None:
    settings = make_settings()
    token = _unsigned_token(
        {
            "sub": str(uuid4()),
            "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
        }
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_rejects_unexpected_algorithm() -> None:
    settings = make_settings()
    # HS512 warns if the HMAC key is under 64 bytes. Production tokens stay
    # HS256; this longer key is only for forging a rejected algorithm.
    forged_key = (settings.jwt_secret + "x" * 64)[:64]
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        forged_key,
        algorithm="HS512",
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_requires_sub_claim() -> None:
    settings = make_settings()
    token = jwt.encode(
        {"exp": datetime.now(UTC) + timedelta(minutes=5)},
        settings.jwt_secret,
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)
