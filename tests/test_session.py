from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.core.dependencies import get_db
from app.db.base import Base
from app.db.session import session_from_factory
from app.main import create_app
from app.models import Task, User
from tests.helpers import make_settings


def test_get_db_closes_session() -> None:
    session = MagicMock(spec=Session)
    session_factory = MagicMock(return_value=session)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(session_factory=session_factory))
    )

    generator = get_db(request)
    yielded = next(generator)
    assert yielded is session
    generator.close()
    session.close.assert_called_once()


def test_session_from_factory_closes_on_error() -> None:
    session = MagicMock(spec=Session)
    session_factory = MagicMock(return_value=session)
    generator = session_from_factory(session_factory)
    next(generator)
    with pytest.raises(RuntimeError, match="boom"):
        generator.throw(RuntimeError("boom"))
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_create_app_does_not_connect_on_startup() -> None:
    settings = make_settings(
        database_url="postgresql://user:pass@127.0.0.1:1/does-not-exist"
    )
    app = create_app(settings)
    assert app.state.engine is not None
    assert app.state.session_factory is not None
    app.state.engine.dispose()


def test_base_metadata_registers_users_and_tasks() -> None:
    table_names = set(Base.metadata.tables)
    assert User.__tablename__ in table_names
    assert Task.__tablename__ in table_names
    assert "users" in table_names
    assert "tasks" in table_names
