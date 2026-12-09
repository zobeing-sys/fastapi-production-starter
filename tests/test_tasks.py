"""Task coverage after the public /tasks routes were removed.

The routes are intentionally not mounted (see app.main); the task service,
its per-user isolation and the request schemas are exercised directly, and
the removed routes are pinned to 404.
"""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.session import create_engine_from_settings
from app.schemas.task import TaskCreate, TaskPublic, TaskUpdate
from app.services.tasks import (
    create_task_for_user,
    delete_task_for_user,
    get_task_for_user,
    list_tasks_for_user,
    update_task_for_user,
)
from app.services.users import create_user
from tests.helpers import TEST_PASSWORD, unique_email


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/tasks"), ("post", "/tasks"), ("get", f"/tasks/{uuid4()}"),
     ("patch", f"/tasks/{uuid4()}"), ("delete", f"/tasks/{uuid4()}")],
)
def test_removed_task_routes_stay_unmounted(client: TestClient, method, path) -> None:
    assert getattr(client, method)(path).status_code == 404


def test_task_schemas_validate_and_strip() -> None:
    assert TaskCreate(title="  Buy milk  ").title == "Buy milk"
    for bad in ({"title": ""}, {"title": "   "}, {"title": "x" * 201},
                {"title": "ok", "description": "d" * 2001},
                {"title": "ok", "user_id": str(uuid4())}):
        with pytest.raises(ValidationError):
            TaskCreate(**bad)
    assert TaskUpdate().model_dump(exclude_unset=True) == {}
    with pytest.raises(ValidationError):
        TaskUpdate(title="   ")
    with pytest.raises(ValidationError):
        TaskUpdate(user_id=str(uuid4()))
    assert "user_id" not in TaskPublic.model_fields


@pytest.fixture
def session(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    db = Session(engine)
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _user(session):
    return create_user(session, unique_email(), TEST_PASSWORD)


@pytest.mark.integration
def test_task_lifecycle_for_owner(session) -> None:
    owner = _user(session)
    task = create_task_for_user(session, owner.id, "Buy milk", "2 liters", False)
    assert (task.title, task.description, task.completed) == (
        "Buy milk", "2 liters", False)
    assert task.created_at is not None and task.updated_at is not None
    assert get_task_for_user(session, owner.id, task.id).id == task.id
    assert get_task_for_user(session, owner.id, uuid4()) is None

    updated = update_task_for_user(session, owner.id, task.id, {"completed": True})
    assert (updated.title, updated.completed) == ("Buy milk", True)
    unchanged = update_task_for_user(session, owner.id, task.id, {})
    assert (unchanged.title, unchanged.description, unchanged.completed) == (
        "Buy milk", "2 liters", True)

    assert delete_task_for_user(session, owner.id, task.id) is True
    assert get_task_for_user(session, owner.id, task.id) is None
    assert delete_task_for_user(session, owner.id, task.id) is False


@pytest.mark.integration
def test_tasks_are_isolated_per_user(session) -> None:
    owner, other = _user(session), _user(session)
    mine = create_task_for_user(session, owner.id, "Owner task", None, False)
    create_task_for_user(session, other.id, "Other task", None, False)

    assert [t.id for t in list_tasks_for_user(session, owner.id)] == [mine.id]
    assert get_task_for_user(session, other.id, mine.id) is None
    assert update_task_for_user(session, other.id, mine.id,
                                {"title": "hijacked"}) is None
    assert delete_task_for_user(session, other.id, mine.id) is False
    session.expire_all()
    assert get_task_for_user(session, owner.id, mine.id).title == "Owner task"
