import pytest
from pydantic import ValidationError

from tests.helpers import TEST_JWT_SECRET, make_settings, unique_jwt_secret


def test_settings_accept_valid_development_values() -> None:
    settings = make_settings(environment="development", cors_origins="http://localhost:3000")
    assert settings.jwt_algorithm == "HS256"
    assert settings.cors_origin_list == ["http://localhost:3000"]
    assert settings.database_ssl_mode == "prefer"


def test_settings_accept_valid_production_values() -> None:
    exclusive_secret = unique_jwt_secret()
    settings = make_settings(
        environment="production",
        debug=False,
        jwt_secret=exclusive_secret,
        database_ssl_mode="require",
        cors_origins="https://example.com",
    )
    assert settings.environment == "production"
    assert settings.jwt_secret == exclusive_secret
    assert settings.jwt_algorithm == "HS256"
    assert settings.cors_origin_list == ["https://example.com"]


def test_settings_reject_known_test_jwt_secret_in_production() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            environment="production",
            debug=False,
            jwt_secret=TEST_JWT_SECRET,
            database_ssl_mode="require",
        )
    assert "JWT_SECRET is too weak" in str(exc_info.value)


def test_settings_allow_known_test_jwt_secret_outside_production() -> None:
    settings = make_settings(environment="test", jwt_secret=TEST_JWT_SECRET)
    assert settings.jwt_secret == TEST_JWT_SECRET
    assert settings.jwt_algorithm == "HS256"


def test_settings_reject_empty_jwt_secret() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(jwt_secret="   ")
    assert "JWT_SECRET must not be empty" in str(exc_info.value)


def test_settings_reject_weak_jwt_secret() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(jwt_secret="changeme")
    assert "JWT_SECRET is too weak" in str(exc_info.value)


def test_settings_reject_short_jwt_secret_in_production() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(environment="production", jwt_secret="short-but-not-weak")
    assert "at least 32 characters" in str(exc_info.value)


def test_settings_reject_unknown_jwt_algorithm() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(jwt_algorithm="none")
    assert "JWT_ALGORITHM must be one of" in str(exc_info.value)


def test_settings_reject_cors_wildcard() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(environment="production", cors_origins="*")
    assert "CORS_ORIGINS cannot include '*'" in str(exc_info.value)


def test_settings_reject_ssl_disable_in_production() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            environment="production",
            jwt_secret=unique_jwt_secret(),
            database_ssl_mode="disable",
        )
    assert "must be require, verify-ca, or verify-full in production" in str(
        exc_info.value
    )


def test_settings_reject_ssl_prefer_in_production() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            environment="production",
            jwt_secret=unique_jwt_secret(),
            database_ssl_mode="prefer",
        )
    assert "must be require, verify-ca, or verify-full in production" in str(
        exc_info.value
    )


def test_settings_require_rootcert_for_verify_full() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(database_ssl_mode="verify-full", database_ssl_rootcert="")
    assert "DATABASE_SSL_ROOTCERT is required" in str(exc_info.value)


def test_settings_reject_debug_in_production() -> None:
    with pytest.raises(ValidationError) as exc_info:
        make_settings(
            environment="production",
            debug=True,
            jwt_secret=unique_jwt_secret(),
            database_ssl_mode="require",
        )
    assert "DEBUG must be false in production" in str(exc_info.value)


def test_settings_allow_ssl_disable_in_development() -> None:
    settings = make_settings(environment="development", database_ssl_mode="disable")
    assert settings.database_ssl_mode == "disable"


def test_empty_cors_origins_means_no_wildcard() -> None:
    settings = make_settings(cors_origins="")
    assert settings.cors_origin_list == []
