import os
from collections.abc import Iterator

from tests.helpers import (
    TEST_JWT_SECRET,
    alembic_config,
    make_settings,
    require_isolated_test_database_url,
)

os.environ["APP_NAME"] = "fastapi-production-starter"
os.environ["ENVIRONMENT"] = "test"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_SSL_MODE"] = "prefer"
os.environ["JWT_SECRET"] = TEST_JWT_SECRET
os.environ["JWT_ALGORITHM"] = "HS256"
os.environ["JWT_EXPIRE_MINUTES"] = "60"
os.environ["CORS_ORIGINS"] = ""
os.environ["PORT"] = "8000"
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://invalid:invalid@127.0.0.1:1/unit-tests-do-not-connect",
)

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.db.session import create_engine_from_settings
from app.main import create_app


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    get_settings.cache_clear()
    with TestClient(create_app(settings)) as test_client:
        yield test_client
    get_settings.cache_clear()


@pytest.fixture(scope="module")
def postgres_settings() -> Iterator[Settings]:
    url = require_isolated_test_database_url()
    current = make_settings(database_url=url, database_ssl_mode="prefer")
    engine = create_engine_from_settings(current)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        engine.dispose()
        pytest.fail(
            "PostgreSQL 16 was not reachable at TEST_DATABASE_URL. Set that "
            "variable only for the test process to a disposable local "
            "database (for example host 127.0.0.1, port 55432, name "
            "app_test). Do not use the API database. Integration tests run "
            "migrations and one test runs alembic downgrade to base on that "
            "URL."
        )
    yield current
    engine.dispose()


@pytest.fixture(scope="module")
def migrated_postgres(postgres_settings: Settings) -> Iterator[Settings]:
    os.environ["DATABASE_URL"] = postgres_settings.database_url
    os.environ["DATABASE_SSL_MODE"] = postgres_settings.database_ssl_mode
    get_settings.cache_clear()
    command.upgrade(alembic_config(), "head")
    yield postgres_settings
    get_settings.cache_clear()


@pytest.fixture
def db_client(migrated_postgres: Settings) -> Iterator[TestClient]:
    get_settings.cache_clear()
    with TestClient(create_app(migrated_postgres)) as test_client:
        yield test_client
    get_settings.cache_clear()
