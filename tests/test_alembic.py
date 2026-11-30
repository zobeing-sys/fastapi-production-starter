import os

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db.base import Base
from app.db.session import create_engine_from_settings, create_session_factory
from app.db.url import normalize_database_url
from app.models import Base as ModelsBase
from tests.helpers import alembic_config


def test_alembic_script_has_initial_revision() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    revision = script.get_revision("0001_initial_schema")
    assert revision.down_revision is None


def test_alembic_script_chains_users_and_tasks_revisions() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert script.get_heads() == ["0003_create_tasks"]
    users = script.get_revision("0002_create_users")
    assert users.down_revision == "0001_initial_schema"
    tasks = script.get_revision("0003_create_tasks")
    assert tasks.down_revision == "0002_create_users"


def test_models_package_exports_same_base() -> None:
    assert ModelsBase is Base


@pytest.mark.integration
def test_tasks_migration_from_existing_schema(postgres_settings) -> None:
    config = alembic_config()
    os.environ["DATABASE_URL"] = postgres_settings.database_url
    os.environ["DATABASE_SSL_MODE"] = postgres_settings.database_ssl_mode
    get_settings.cache_clear()
    try:
        command.downgrade(config, "base")
        command.upgrade(config, "0001_initial_schema")
        engine = create_engine_from_settings(postgres_settings)
        try:
            tables = inspect(engine).get_table_names()
            assert "alembic_version" in tables
            assert "users" not in tables
            assert "tasks" not in tables
        finally:
            engine.dispose()

        command.upgrade(config, "0002_create_users")
        engine = create_engine_from_settings(postgres_settings)
        try:
            tables = inspect(engine).get_table_names()
            assert "users" in tables
            assert "tasks" not in tables
        finally:
            engine.dispose()

        command.upgrade(config, "head")
        engine = create_engine_from_settings(postgres_settings)
        try:
            inspector = inspect(engine)
            tables = inspector.get_table_names()
            assert "users" in tables
            assert "tasks" in tables
            with engine.connect() as connection:
                version = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
            assert version == "0003_create_tasks"
            columns = {column["name"] for column in inspector.get_columns("tasks")}
            assert columns == {
                "id",
                "user_id",
                "title",
                "description",
                "completed",
                "created_at",
                "updated_at",
            }
            foreign_keys = inspector.get_foreign_keys("tasks")
            assert any(
                key["referred_table"] == "users"
                and key["constrained_columns"] == ["user_id"]
                for key in foreign_keys
            )
        finally:
            engine.dispose()
    finally:
        command.upgrade(config, "head")
        get_settings.cache_clear()


@pytest.mark.integration
def test_integration_database_is_postgresql_16(postgres_settings) -> None:
    engine = create_engine_from_settings(postgres_settings)
    try:
        with engine.connect() as connection:
            version = connection.execute(text("SELECT version()")).scalar_one()
        assert "PostgreSQL 16" in version
    finally:
        engine.dispose()


@pytest.mark.integration
def test_migration_creates_alembic_version(migrated_postgres) -> None:
    engine = create_engine_from_settings(migrated_postgres)
    try:
        inspector = inspect(engine)
        assert "alembic_version" in inspector.get_table_names()
        assert "users" in inspector.get_table_names()
        assert "tasks" in inspector.get_table_names()
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
        assert version == "0003_create_tasks"
    finally:
        engine.dispose()


@pytest.mark.integration
def test_task_foreign_key_rejects_unknown_user(migrated_postgres) -> None:
    engine = create_engine_from_settings(migrated_postgres)
    try:
        with engine.connect() as connection:
            try:
                connection.execute(
                    text(
                        "INSERT INTO tasks (id, user_id, title) "
                        "VALUES (gen_random_uuid(), gen_random_uuid(), 'orphan')"
                    )
                )
                connection.commit()
            except IntegrityError:
                connection.rollback()
            else:
                pytest.fail("Expected foreign key IntegrityError")
    finally:
        engine.dispose()


@pytest.mark.integration
def test_alembic_metadata_matches_database(migrated_postgres) -> None:
    engine = create_engine_from_settings(migrated_postgres)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            diffs = compare_metadata(context, Base.metadata)
        assert diffs == []
    finally:
        engine.dispose()


@pytest.mark.integration
def test_session_executes_and_closes(migrated_postgres) -> None:
    engine = create_engine_from_settings(migrated_postgres)
    session_factory = create_session_factory(engine)
    session = session_factory()
    try:
        result = session.execute(text("SELECT 1")).scalar_one()
        assert result == 1
        assert engine.pool.checkedout() >= 1
        session.close()
        assert engine.pool.checkedout() == 0
    finally:
        session.close()
        engine.dispose()


@pytest.mark.integration
def test_normalize_url_used_by_engine(migrated_postgres) -> None:
    normalized = normalize_database_url(migrated_postgres.database_url)
    assert normalized.startswith("postgresql+psycopg://")
    engine = create_engine(normalized, connect_args={"sslmode": "prefer"})
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        engine.dispose()
