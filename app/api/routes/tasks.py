from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_db
from app.models.user import User
from app.schemas.task import TaskCreate, TaskPublic, TaskUpdate
from app.services.tasks import (
    create_task_for_user,
    delete_task_for_user,
    get_task_for_user,
    list_tasks_for_user,
    update_task_for_user,
)

router = APIRouter(prefix="/tasks", tags=["tasks"])

TASK_NOT_FOUND_DETAIL = "Task not found"


@router.get("", response_model=list[TaskPublic])
def list_tasks(
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> list[TaskPublic]:
    return list_tasks_for_user(session, current_user.id)


@router.post("", response_model=TaskPublic, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> TaskPublic:
    return create_task_for_user(
        session,
        current_user.id,
        payload.title,
        payload.description,
        payload.completed,
    )


@router.get("/{task_id}", response_model=TaskPublic)
def read_task(
    task_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> TaskPublic:
    task = get_task_for_user(session, current_user.id, task_id)
    if task is None:
        raise _task_not_found()
    return task


@router.patch("/{task_id}", response_model=TaskPublic)
def patch_task(
    task_id: UUID,
    payload: TaskUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> TaskPublic:
    changes = payload.model_dump(exclude_unset=True)
    task = update_task_for_user(session, current_user.id, task_id, changes)
    if task is None:
        raise _task_not_found()
    return task


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_task(
    task_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_db)],
) -> Response:
    deleted = delete_task_for_user(session, current_user.id, task_id)
    if not deleted:
        raise _task_not_found()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _task_not_found() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=TASK_NOT_FOUND_DETAIL,
    )
