import pytest
from sqlalchemy.engine.url import make_url

from app.db.session import build_connect_args, create_engine_from_settings
from app.db.url import database_url_for_engine, normalize_database_url
from tests.helpers import make_settings, unique_jwt_secret


def test_normalize_postgresql_scheme() -> None:
    result = normalize_database_url("postgresql://user:pass@db:5432/app")
    url = make_url(result)
    assert url.drivername == "postgresql+psycopg"
    assert url.username == "user"
    assert url.password == "pass"
    assert url.host == "db"
    assert url.port == 5432
    assert url.database == "app"


def test_normalize_postgres_scheme() -> None:
    result = normalize_database_url("postgres://user:pass@db:5432/app")
    assert make_url(result).drivername == "postgresql+psycopg"


def test_normalize_psycopg_scheme_is_unchanged() -> None:
    raw = "postgresql+psycopg://user:pass@db:5432/app"
    result = normalize_database_url(raw)
    url = make_url(result)
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "pass"


def test_normalize_preserves_percent_encoded_password() -> None:
    raw = "postgresql://user:p%40ss%2Fword@db:5432/app"
    result = normalize_database_url(raw)
    url = make_url(result)
    assert url.username == "user"
    assert url.password == "p@ss/word"
    rendered = url.render_as_string(hide_password=False)
    assert "%40" in rendered
    assert "%2F" in rendered or "%2f" in rendered
    assert "p@ss/word" not in rendered


def test_normalize_preserves_query_parameters() -> None:
    raw = "postgresql://user:pass@db:5432/app?application_name=starter&connect_timeout=5"
    result = normalize_database_url(raw)
    url = make_url(result)
    assert url.query["application_name"] == "starter"
    assert url.query["connect_timeout"] == "5"


def test_normalize_rejects_sqlite() -> None:
    with pytest.raises(ValueError, match="not supported"):
        normalize_database_url("sqlite:///local.db")


def test_normalize_rejects_asyncpg() -> None:
    with pytest.raises(ValueError, match="not supported"):
        normalize_database_url("postgresql+asyncpg://user:pass@db:5432/app")


def test_normalize_rejects_empty() -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        normalize_database_url("   ")


def test_engine_url_strips_sslmode_query() -> None:
    raw = "postgresql://user:pass@db:5432/app?sslmode=disable&application_name=starter"
    url = database_url_for_engine(raw)
    assert "sslmode" not in url.query
    assert url.query["application_name"] == "starter"


def test_production_ssl_require_overrides_url_sslmode_disable() -> None:
    settings = make_settings(
        environment="production",
        jwt_secret=unique_jwt_secret(),
        database_ssl_mode="require",
        database_url="postgresql://user:pass@db:5432/app?sslmode=disable",
    )
    assert build_connect_args(settings)["sslmode"] == "require"
    url = database_url_for_engine(settings.database_url)
    assert "sslmode" not in url.query
    engine = create_engine_from_settings(settings)
    try:
        assert "sslmode" not in engine.url.query
    finally:
        engine.dispose()


def test_development_connect_args_use_prefer() -> None:
    settings = make_settings(database_ssl_mode="prefer")
    assert build_connect_args(settings) == {"sslmode": "prefer"}


def test_verify_full_includes_rootcert() -> None:
    settings = make_settings(
        database_ssl_mode="verify-full",
        database_ssl_rootcert="/certs/root.crt",
    )
    assert build_connect_args(settings) == {
        "sslmode": "verify-full",
        "sslrootcert": "/certs/root.crt",
    }
