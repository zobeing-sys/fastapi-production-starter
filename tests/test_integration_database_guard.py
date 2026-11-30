import os

import pytest

from app.core.config import Settings
from tests.helpers import (
    UnsafeTestDatabaseError,
    require_isolated_test_database_url,
)


def test_missing_test_database_url_fails_before_any_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    with pytest.raises(UnsafeTestDatabaseError, match="TEST_DATABASE_URL is required"):
        require_isolated_test_database_url()


def test_application_database_name_app_is_rejected() -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="application database name"):
        require_isolated_test_database_url(
            "postgresql://127.0.0.1:55432/app"
        )


def test_local_api_port_5433_is_rejected() -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="5433"):
        require_isolated_test_database_url(
            "postgresql://127.0.0.1:5433/app_test"
        )


def test_remote_host_is_rejected() -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="loopback"):
        require_isolated_test_database_url(
            "postgresql://db.example.internal:5432/app_test"
        )


def test_isolated_local_app_test_url_is_accepted() -> None:
    accepted = require_isolated_test_database_url(
        "postgresql+psycopg://127.0.0.1:55432/app_test?sslmode=prefer"
    )
    assert "55432" in accepted
    assert accepted.rstrip("/").endswith("app_test") or "/app_test?" in accepted


def test_plain_postgresql_scheme_is_accepted() -> None:
    accepted = require_isolated_test_database_url(
        "postgresql://127.0.0.1:55432/app_test"
    )
    assert accepted.startswith("postgresql://")


def test_non_postgresql_scheme_is_rejected() -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="postgresql"):
        require_isolated_test_database_url(
            "mysql://127.0.0.1:55432/app_test"
        )


def test_app_settings_do_not_require_test_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    settings = Settings(
        _env_file=None,
        database_url="postgresql://localhost:5432/app",
        jwt_secret="local-dev-secret-not-the-test-list-xx",
        environment="development",
        debug=True,
        database_ssl_mode="prefer",
    )
    assert settings.database_url.endswith("/app")
    assert "TEST_DATABASE_URL" not in os.environ


def test_integration_fixtures_validate_url_before_schema_changes() -> None:
    import inspect

    from tests import conftest

    settings_source = inspect.getsource(conftest.postgres_settings)
    assert settings_source.index("require_isolated_test_database_url") < (
        settings_source.index("create_engine_from_settings")
    )
    assert "command.upgrade" not in settings_source
    migrated_source = inspect.getsource(conftest.migrated_postgres)
    assert "command.upgrade" in migrated_source
