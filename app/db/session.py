from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.url import database_url_for_engine


def build_connect_args(settings: Settings) -> dict[str, str]:
    connect_args = {"sslmode": settings.database_ssl_mode}
    if settings.database_ssl_mode in {"verify-ca", "verify-full"}:
        connect_args["sslrootcert"] = settings.database_ssl_rootcert
    return connect_args


def create_engine_from_settings(settings: Settings) -> Engine:
    """Create a synchronous engine. Connections are opened on first use."""
    url = database_url_for_engine(settings.database_url)
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args=build_connect_args(settings),
    )


def create_migration_engine(settings: Settings) -> Engine:
    """Engine for Alembic and operator tools (MIGRATION_DATABASE_URL).

    When DB_OWNER_ROLE is set every connection runs `SET ROLE <owner>`, so
    objects are created and altered as the NOLOGIN owner role. Never used by
    the API or the workers.
    """
    url = database_url_for_engine(settings.migration_url)
    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args=build_connect_args(settings),
    )
    owner = settings.db_owner_role
    if owner:
        from app.db.privileges import quote_role

        statement = f"SET ROLE {quote_role(owner)}"

        @event.listens_for(engine, "connect")
        def _set_owner_role(dbapi_connection, _record) -> None:
            with dbapi_connection.cursor() as cursor:
                cursor.execute(statement)
            dbapi_connection.commit()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def session_from_factory(
    session_factory: sessionmaker[Session],
) -> Iterator[Session]:
    session = session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
