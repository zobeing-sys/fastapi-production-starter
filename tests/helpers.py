import os
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy.engine.url import make_url

from app.core.config import KNOWN_TEST_JWT_SECRET, Settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]

TEST_JWT_SECRET = KNOWN_TEST_JWT_SECRET
TEST_DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/app"
TEST_PASSWORD = "correct-horse-battery"


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid4().hex}@example.com"


def unique_jwt_secret() -> str:
    return f"exclusive-{uuid4().hex}-jwt-secret"


LOCAL_TEST_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
FORBIDDEN_TEST_PORTS = frozenset({5433})
FORBIDDEN_TEST_DATABASES = frozenset({"app"})
ALLOWED_TEST_SCHEMES = frozenset({"postgresql", "postgresql+psycopg"})


class UnsafeTestDatabaseError(RuntimeError):
    """Raised when integration tests would target an unsafe PostgreSQL URL."""


def require_isolated_test_database_url(raw_url: str | None = None) -> str:
    """Return TEST_DATABASE_URL after rejecting the application database.

    Integration tests may run ``alembic downgrade`` to ``base``. There is no
    silent fallback to ``127.0.0.1:{POSTGRES_HOST_PORT|5432}/app``.
    """
    value = (os.environ.get("TEST_DATABASE_URL", "") if raw_url is None else raw_url)
    value = value.strip() if value else ""
    if not value:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL is required for integration tests. Set it only "
            "for the test process to a disposable local PostgreSQL (for "
            "example host 127.0.0.1, port 55432, database app_test). Never "
            "use the API database (name app), local API port 5433, a shared "
            "development database, or a remote/production host. One test "
            "runs alembic downgrade to base on that URL."
        )
    try:
        parsed = make_url(value)
    except Exception as exc:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL is not a valid database URL"
        ) from exc

    driver = (parsed.drivername or "").strip().lower()
    if driver not in ALLOWED_TEST_SCHEMES:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL must use postgresql:// or postgresql+psycopg://."
        )

    host = (parsed.host or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host not in LOCAL_TEST_HOSTS:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL host must be a local loopback address "
            "(127.0.0.1, localhost, or ::1), not a remote server."
        )

    port = 5432 if parsed.port is None else int(parsed.port)
    if port in FORBIDDEN_TEST_PORTS:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL must not use port 5433 (the local API PostgreSQL)."
        )

    database = (parsed.database or "").strip()
    if not database or database.lower() in FORBIDDEN_TEST_DATABASES:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL must not use the application database name 'app'. "
            "Use a disposable test database such as app_test."
        )
    return value


def test_database_url() -> str:
    return require_isolated_test_database_url()


def alembic_config() -> Config:
    return Config(str(PROJECT_ROOT / "alembic.ini"))


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_and_login(
    client: TestClient, email: str | None = None
) -> tuple[dict[str, object], str]:
    user_email = email or unique_email()
    created = client.post(
        "/auth/register",
        json={"email": user_email, "password": TEST_PASSWORD},
    )
    assert created.status_code == 201
    login = client.post(
        "/auth/login",
        data={"username": user_email, "password": TEST_PASSWORD},
    )
    assert login.status_code == 200
    payload: dict[str, object] = created.json()
    return payload, login.json()["access_token"]


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_name": "fastapi-production-starter",
        "environment": "test",
        "debug": False,
        "database_url": TEST_DATABASE_URL,
        "database_ssl_mode": "prefer",
        "database_ssl_rootcert": "",
        "jwt_secret": TEST_JWT_SECRET,
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 60,
        "cors_origins": "",
        "port": 8000,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)
