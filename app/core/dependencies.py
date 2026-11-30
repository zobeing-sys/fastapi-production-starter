from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import InvalidAccessTokenError, decode_access_token
from app.db.session import session_from_factory
from app.models.user import User
from app.services.users import get_user_by_id

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_db(request: Request) -> Iterator[Session]:
    """Yield a request-scoped SQLAlchemy session and always close it."""
    session_factory: sessionmaker[Session] = request.app.state.session_factory
    yield from session_from_factory(session_factory)


def get_current_user(
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_db)],
) -> User:
    settings: Settings = request.app.state.settings
    try:
        user_id = decode_access_token(token, settings)
    except InvalidAccessTokenError:
        raise _unauthorized() from None
    user = get_user_by_id(session, user_id)
    if user is None:
        raise _unauthorized()
    return user


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
