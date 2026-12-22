import re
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
ROLE_NAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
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

    # Runtime connection (API and workers). In production this is the
    # least-privileged runtime role, never the object owner.
    database_url: str = Field(min_length=1)
    database_ssl_mode: AllowedSslMode = "prefer"
    database_ssl_rootcert: str = ""

    # Alembic / operator connection (MIGRATION_DATABASE_URL). Required in
    # production; outside production Alembic falls back to DATABASE_URL.
    migration_database_url: str = ""
    # Role that owns every schema object (DB_OWNER_ROLE). When set, the
    # migration connection runs `SET ROLE <owner>` so objects it creates are
    # owned by the NOLOGIN owner role, not by the login migration role.
    db_owner_role: str = ""
    # Runtime role (DB_RUNTIME_ROLE). When set, Alembic re-applies the
    # runtime grants after every upgrade (app/db/privileges.py).
    db_runtime_role: str = ""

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

    # Shadow API v1 (Prompt 3 B2): development and local testing only. The
    # routes do not exist unless enabled, and production refuses the flag
    # until activation is separately approved.
    shadow_api_enabled: bool = False
    # Shadow decision pipeline with the PROVISIONAL scoring policy: development
    # and synthetic testing only. Production refuses the flag.
    shadow_decision_engine_enabled: bool = False
    # Prompt 4 lot 5: the owner's explicit approval to run the Shadow API and
    # the Shadow decision engine in production. Shadow sends no orders; Testnet
    # orders need their own flags on top (TESTNET_MIRROR_ENABLED and
    # TESTNET_ORDER_SUBMISSION_ENABLED).
    shadow_production_approved: bool = False
    # Owner-chosen Authorized Trading Capital ("100.00", "500.00" or
    # "1000.00") that the Shadow worker records once at start when the owner
    # has no capital configuration yet. Empty: record nothing.
    shadow_bootstrap_capital: str = Field(default="", max_length=10)
    # Base44 user id that owns the Day-1 Follow rows (owner "primary").
    # Empty means unmapped: /shadow/traders fails closed.
    shadow_primary_owner_id: str = Field(default="", max_length=50)

    # service_health probe rows older than this are purged by the position
    # worker watchdog (the latest row of each service is always kept).
    service_health_retention_hours: int = Field(default=48, ge=1)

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

    @field_validator("db_owner_role", "db_runtime_role")
    @classmethod
    def role_name_must_be_simple(cls, value: str) -> str:
        role = value.strip()
        if role and not ROLE_NAME_PATTERN.fullmatch(role):
            raise ValueError(
                "Database role names must match ^[a-z_][a-z0-9_]{0,62}$")
        return role

    @property
    def migration_url(self) -> str:
        """URL Alembic and operator tools use (never the runtime role in prod)."""
        url = self.migration_database_url.strip()
        if url:
            if self.environment == "production" and (
                _url_user(url) == _url_user(self.database_url)
            ):
                raise ValueError(
                    "MIGRATION_DATABASE_URL and DATABASE_URL must use different "
                    "database roles in production")
            return url
        if self.environment == "production":
            raise ValueError(
                "MIGRATION_DATABASE_URL is required in production: migrations "
                "must not run with the runtime DATABASE_URL")
        return self.database_url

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

            if self.shadow_api_enabled and not self.shadow_production_approved:
                raise ValueError(
                    "SHADOW_API_ENABLED is not approved for production"
                )

            if (self.shadow_decision_engine_enabled
                    and not self.shadow_production_approved):
                raise ValueError(
                    "SHADOW_DECISION_ENGINE_ENABLED is not approved for production"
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


def _url_user(raw: str) -> str | None:
    from sqlalchemy.engine.url import make_url

    try:
        return make_url(raw.strip()).username
    except Exception:
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
