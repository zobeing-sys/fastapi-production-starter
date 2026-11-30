from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import verify_password
from app.db.session import create_engine_from_settings
from app.models.user import User
from tests.helpers import TEST_JWT_SECRET, TEST_PASSWORD, unique_email


def test_register_rejects_invalid_email(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={"email": "not-an-email", "password": TEST_PASSWORD},
    )
    assert response.status_code == 422


def test_register_rejects_short_password(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={"email": unique_email(), "password": "short"},
    )
    assert response.status_code == 422


def test_register_rejects_oversized_password(client: TestClient) -> None:
    response = client.post(
        "/auth/register",
        json={"email": unique_email(), "password": "a" * 73},
    )
    assert response.status_code == 422


def test_me_without_token_returns_401(client: TestClient) -> None:
    response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").lower().startswith("bearer")


def test_me_with_malformed_token_returns_401(client: TestClient) -> None:
    response = client.get(
        "/auth/me",
        headers={"Authorization": "Bearer not-a-jwt"},
    )
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").lower().startswith("bearer")


@pytest.mark.integration
def test_register_success(db_client: TestClient) -> None:
    email = unique_email()
    response = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["email"] == email
    assert "id" in payload
    assert "created_at" in payload
    assert "hashed_password" not in payload
    assert "password" not in payload
    assert TEST_PASSWORD not in str(payload)


@pytest.mark.integration
def test_register_normalizes_email(db_client: TestClient) -> None:
    local = unique_email("Norm").split("@")[0]
    response = db_client.post(
        "/auth/register",
        json={"email": f"{local}@Example.COM", "password": TEST_PASSWORD},
    )
    assert response.status_code == 201
    assert response.json()["email"] == f"{local.lower()}@example.com"


@pytest.mark.integration
def test_register_rejects_duplicate_email(db_client: TestClient) -> None:
    email = unique_email()
    first = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert first.status_code == 201
    duplicate = db_client.post(
        "/auth/register",
        json={"email": email.upper(), "password": "another-valid-pass"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Email already registered"


@pytest.mark.integration
def test_register_persists_hashed_password(
    db_client: TestClient, migrated_postgres
) -> None:
    email = unique_email()
    response = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    )
    assert response.status_code == 201
    engine = create_engine_from_settings(migrated_postgres)
    session = Session(engine)
    try:
        user = session.scalar(select(User).where(User.email == email))
        assert user is not None
        assert user.hashed_password != TEST_PASSWORD
        assert TEST_PASSWORD not in user.hashed_password
        assert verify_password(TEST_PASSWORD, user.hashed_password) is True
    finally:
        session.close()
        engine.dispose()


@pytest.mark.integration
def test_login_success(db_client: TestClient) -> None:
    email = unique_email()
    db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    )
    response = db_client.post(
        "/auth/login",
        data={"username": email, "password": TEST_PASSWORD},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["token_type"] == "bearer"
    assert payload["access_token"]
    assert "hashed_password" not in payload
    header = jwt.get_unverified_header(payload["access_token"])
    assert header["alg"] == "HS256"


@pytest.mark.integration
def test_login_rejects_invalid_credentials(db_client: TestClient) -> None:
    email = unique_email()
    db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    )
    unknown = db_client.post(
        "/auth/login",
        data={"username": unique_email(), "password": TEST_PASSWORD},
    )
    wrong = db_client.post(
        "/auth/login",
        data={"username": email, "password": "wrong-password-value"},
    )
    assert unknown.status_code == 401
    assert wrong.status_code == 401
    assert unknown.json()["detail"] == "Invalid email or password"
    assert wrong.json()["detail"] == "Invalid email or password"


@pytest.mark.integration
def test_me_with_valid_token(db_client: TestClient) -> None:
    email = unique_email()
    created = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    ).json()
    token = db_client.post(
        "/auth/login",
        data={"username": email, "password": TEST_PASSWORD},
    ).json()["access_token"]
    response = db_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == created["id"]
    assert payload["email"] == email
    assert "hashed_password" not in payload
    assert "password" not in payload


@pytest.mark.integration
def test_me_rejects_expired_token(db_client: TestClient) -> None:
    email = unique_email()
    user_id = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    ).json()["id"]
    token = jwt.encode(
        {
            "sub": user_id,
            "exp": datetime.now(UTC) - timedelta(seconds=5),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    response = db_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").lower().startswith("bearer")


@pytest.mark.integration
def test_me_rejects_invalid_signature(db_client: TestClient) -> None:
    email = unique_email()
    user_id = db_client.post(
        "/auth/register",
        json={"email": email, "password": TEST_PASSWORD},
    ).json()["id"]
    token = jwt.encode(
        {
            "sub": user_id,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        "other-secret-not-for-production-use-32",
        algorithm="HS256",
    )
    response = db_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


@pytest.mark.integration
def test_me_rejects_token_for_missing_user(db_client: TestClient) -> None:
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    response = db_client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
