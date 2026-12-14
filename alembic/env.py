from logging.config import fileConfig

from alembic import context
from sqlalchemy import text

from app.core.config import get_settings
from app.db.base import Base
from app.db.privileges import apply_runtime_grants, quote_role
from app.db.session import create_migration_engine
from app.db.url import normalize_database_url
from app.models import Base as ModelsBase

# Importing app.models registers model metadata for autogenerate.
assert ModelsBase is Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    settings = get_settings()
    url = normalize_database_url(settings.migration_url)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run with MIGRATION_DATABASE_URL (never the runtime role in production).

    With DB_OWNER_ROLE the connection works as the NOLOGIN owner role
    (SET ROLE, see create_migration_engine). With DB_RUNTIME_ROLE the
    least-privilege runtime grants are re-applied in the same transaction
    after the migrations, so new tables are covered and protected tables
    stay INSERT/SELECT-only.
    """
    settings = get_settings()
    connectable = create_migration_engine(settings)

    with connectable.connect() as connection:
        if settings.db_owner_role:
            # Fail closed if the role switch did not happen.
            current = connection.execute(text("SELECT current_user")).scalar_one()
            if current != settings.db_owner_role:
                raise RuntimeError(
                    f"Migrations must run as {quote_role(settings.db_owner_role)}")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()
            if settings.db_runtime_role:
                apply_runtime_grants(connection, settings.db_runtime_role,
                                     settings.db_owner_role or None)

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
