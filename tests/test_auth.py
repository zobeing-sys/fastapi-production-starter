"""User/auth coverage after the public /auth routes were removed.

The HTTP routes are intentionally no longer mounted (see app.main). The
user service, password hashing, JWT handling and request schemas still
exist and are exercised here directly, and the removed routes are pinned
to 404 so they cannot silently reappear.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    InvalidAccessTokenError,
    create_access_token,
    decode_access_token,
    verify_password,
)
from app.db.session import create_engine_from_settings
from app.models.user import User
from app.schemas.auth import UserCreate
from app.services.users import (
    DuplicateEmailError,
    authenticate_user,
    create_user,
    get_user_by_email,
    get_user_by_id,
)
from tests.helpers import TEST_JWT_SECRET, TEST_PASSWORD, make_settings, unique_email


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/auth/register"), ("post", "/auth/login"), ("get", "/auth/me")],
)
def test_removed_auth_routes_stay_unmounted(client: TestClient, method, path) -> None:
    response = getattr(client, method)(path)
    assert response.status_code == 404


def test_user_create_rejects_invalid_email() -> None:
    with pytest.raises(ValidationError):
        UserCreate(email="not-an-email", password=TEST_PASSWORD)


def test_user_create_rejects_short_password() -> None:
    with pytest.raises(ValidationError):
        UserCreate(email=unique_email(), password="short")


def test_user_create_rejects_oversized_password() -> None:
    with pytest.raises(ValidationError):
        UserCreate(email=unique_email(), password="a" * 73)
    with pytest.raises(ValidationError):  # 72 chars but more than 72 bytes
        UserCreate(email=unique_email(), password="é" * 40)


def test_user_create_normalizes_email() -> None:
    user = UserCreate(email="Someone@Example.COM", password=TEST_PASSWORD)
    assert user.email == "someone@example.com"


def test_access_token_round_trip() -> None:
    settings = make_settings()
    user_id = uuid4()
    token = create_access_token(user_id, settings)
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    assert decode_access_token(token, settings) == user_id


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        jwt.encode({"sub": str(uuid4()),
                    "exp": datetime.now(UTC) - timedelta(seconds=5)},
                   TEST_JWT_SECRET, algorithm="HS256"),
        jwt.encode({"sub": str(uuid4()),
                    "exp": datetime.now(UTC) + timedelta(minutes=5)},
                   "other-secret-not-for-production-use-32", algorithm="HS256"),
        jwt.encode({"exp": datetime.now(UTC) + timedelta(minutes=5)},
                   TEST_JWT_SECRET, algorithm="HS256"),
        jwt.encode({"sub": "not-a-uuid",
                    "exp": datetime.now(UTC) + timedelta(minutes=5)},
                   TEST_JWT_SECRET, algorithm="HS256"),
    ],
    ids=["malformed", "expired", "bad-signature", "no-subject", "bad-subject"],
)
def test_invalid_access_tokens_are_rejected(token: str) -> None:
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, make_settings())


@pytest.fixture
def session(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    db = Session(engine)
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.mark.integration
def test_create_user_normalizes_and_hashes(session) -> None:
    local = unique_email("Norm").split("@")[0]
    user = create_user(session, f"  {local}@Example.COM ", TEST_PASSWORD)
    assert user.email == f"{local.lower()}@example.com"
    stored = session.scalar(select(User).where(User.id == user.id))
    assert stored is not None
    assert stored.hashed_password != TEST_PASSWORD
    assert TEST_PASSWORD not in stored.hashed_password
    assert verify_password(TEST_PASSWORD, stored.hashed_password) is True
    assert get_user_by_id(session, user.id).email == user.email
    assert get_user_by_email(session, user.email.upper()).id == user.id


@pytest.mark.integration
def test_create_user_rejects_duplicate_email(session) -> None:
    email = unique_email()
    create_user(session, email, TEST_PASSWORD)
    with pytest.raises(DuplicateEmailError):
        create_user(session, email.upper(), "another-valid-pass")


@pytest.mark.integration
def test_authenticate_user(session) -> None:
    email = unique_email()
    created = create_user(session, email, TEST_PASSWORD)
    assert authenticate_user(session, email, TEST_PASSWORD).id == created.id
    assert authenticate_user(session, email, "wrong-password-value") is None
    assert authenticate_user(session, unique_email(), TEST_PASSWORD) is None


@pytest.mark.integration
def test_token_for_missing_user_resolves_to_nobody(session) -> None:
    settings = make_settings()
    token = create_access_token(uuid4(), settings)
    assert get_user_by_id(session, decode_access_token(token, settings)) is None
