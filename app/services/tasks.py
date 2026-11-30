from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.task import Task


def list_tasks_for_user(session: Session, user_id: UUID) -> list[Task]:
    statement = (
        select(Task)
        .where(Task.user_id == user_id)
        .order_by(Task.created_at.asc(), Task.id.asc())
    )
    return list(session.scalars(statement).all())


def get_task_for_user(session: Session, user_id: UUID, task_id: UUID) -> Task | None:
    return session.scalar(
        select(Task).where(Task.id == task_id, Task.user_id == user_id)
    )


def create_task_for_user(
    session: Session,
    user_id: UUID,
    title: str,
    description: str | None,
    completed: bool,
) -> Task:
    task = Task(
        user_id=user_id,
        title=title,
        description=description,
        completed=completed,
    )
    session.add(task)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    session.refresh(task)
    return task


def update_task_for_user(
    session: Session,
    user_id: UUID,
    task_id: UUID,
    changes: dict[str, object],
) -> Task | None:
    task = get_task_for_user(session, user_id, task_id)
    if task is None:
        return None
    for field, value in changes.items():
        setattr(task, field, value)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    session.refresh(task)
    return task


def delete_task_for_user(session: Session, user_id: UUID, task_id: UUID) -> bool:
    task = get_task_for_user(session, user_id, task_id)
    if task is None:
        return False
    session.delete(task)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise
    return True
