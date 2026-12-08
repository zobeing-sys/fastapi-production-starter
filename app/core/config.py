from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


AllowedEnvironment = Literal["development", "production", "test"]

AllowedSslMode = Literal[
    "disable",
    "allow",
    "prefer",
    "require",
    "verify-ca",
    "verify-full",
]


ALLOWED_JWT_ALGORITHMS = frozenset({"HS256"})

KNOWN_TEST_JWT_SECRET = "test-secret-not-for-production-use-32"

WEAK_JWT_SECRETS = frozenset(
    {
        "secret",
        "changeme",
        "password",
        "jwt_secret",
        "your-secret-key",
        "supersecret",
        "123456",
        KNOWN_TEST_JWT_SECRET,
    }
)

MIN_PRODUCTION_JWT_SECRET_LENGTH = 32
MIN_BACKEND_SERVICE_TOKEN_LENGTH = 32
watchlist_signing_secret: str = ""

class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "fastapi-production-starter"
    environment: AllowedEnvironment = "development"
    debug: bool = False

    database_url: str = Field(min_length=1)
    database_ssl_mode: AllowedSslMode = "prefer"
    database_ssl_rootcert: str = ""

    jwt_secret: str = Field(min_length=1)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=60, gt=0)

    # FomoCopy control-plane authentication.
    # Loaded from the Railway environment variable:
    # BACKEND_SERVICE_TOKEN
    #
    # Never hardcode the real token in GitHub.
    backend_service_token: str = Field(
        min_length=MIN_BACKEND_SERVICE_TOKEN_LENGTH
    )

    watchlist_signing_secret: str = ""

    cors_origins: str = ""
    port: int = Field(default=8000, gt=0)

    @property
    def cors_origin_list(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @field_validator("jwt_secret")
    @classmethod
    def jwt_secret_must_not_be_blank(cls, value: str) -> str:
        secret = value.strip()

        if not secret:
            raise ValueError("JWT_SECRET must not be empty")

        return secret

    @field_validator("backend_service_token")
    @classmethod
    def backend_service_token_must_be_valid(cls, value: str) -> str:
        token = value.strip()

        if not token:
            raise ValueError("BACKEND_SERVICE_TOKEN must not be empty")

        if len(token) < MIN_BACKEND_SERVICE_TOKEN_LENGTH:
            raise ValueError(
                "BACKEND_SERVICE_TOKEN must be at least "
                f"{MIN_BACKEND_SERVICE_TOKEN_LENGTH} characters"
            )

        return token

    @field_validator("jwt_algorithm")
    @classmethod
    def jwt_algorithm_must_be_allowed(cls, value: str) -> str:
        algorithm = value.strip()

        if algorithm not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            raise ValueError(
                f"JWT_ALGORITHM must be one of: {allowed}"
            )

        return algorithm

    @field_validator("database_url")
    @classmethod
    def database_url_must_not_be_blank(cls, value: str) -> str:
        url = value.strip()

        if not url:
            raise ValueError("DATABASE_URL must not be empty")

        return url

    @model_validator(mode="after")
    def validate_security_rules(self) -> Self:
        if "*" in self.cors_origin_list:
            raise ValueError(
                "CORS_ORIGINS cannot include '*'; "
                "list explicit origins instead"
            )

        listed_weak_secret = (
            self.jwt_secret.lower() in WEAK_JWT_SECRETS
        )

        if listed_weak_secret and (
            self.environment == "production"
            or len(self.jwt_secret)
            < MIN_PRODUCTION_JWT_SECRET_LENGTH
        ):
            raise ValueError("JWT_SECRET is too weak")

        if self.environment == "production":
            if (
                len(self.jwt_secret)
                < MIN_PRODUCTION_JWT_SECRET_LENGTH
            ):
                raise ValueError(
                    "JWT_SECRET must be at least "
                    f"{MIN_PRODUCTION_JWT_SECRET_LENGTH} "
                    "characters in production"
                )

            if self.database_ssl_mode not in {
                "require",
                "verify-ca",
                "verify-full",
            }:
                raise ValueError(
                    "DATABASE_SSL_MODE must be require, "
                    "verify-ca, or verify-full in production"
                )

            if self.debug:
                raise ValueError(
                    "DEBUG must be false in production"
                )

        if self.database_ssl_mode in {
            "verify-ca",
            "verify-full",
        }:
            if not self.database_ssl_rootcert:
                raise ValueError(
                    "DATABASE_SSL_ROOTCERT is required when "
                    "DATABASE_SSL_MODE is verify-ca or "
                    "verify-full"
                )

        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
