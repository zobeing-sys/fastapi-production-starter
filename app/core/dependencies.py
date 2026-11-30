from collections.abc import Iterator
from hmac import compare_digest

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.security import InvalidAccessTokenError
from app.core.security import decode_access_token
from app.db.session import session_from_factory
from app.models.user import User
from app.services.users import get_user_by_id


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_db(request: Request) -> Iteratorsession_factory: sessionmaker[Session]
    session_factory = request.app.state.session_factory
    yield from session_from_factory(session_factory)


def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    session: Session = Depends(get_db),
) -> User:
    settings: Settings = request.app.state.settings

    try:
        user_id = decode_access_token(token, settings)
    except InvalidAccessTokenError:
        raise unauthorized_error() from None

    user = get_user_by_id(session, user_id)

    if user is None:
        raise unauthorized_error()

    return user


def verify_backend_service_token(
    request: Request,
    x_service_token: str | None = Header(
        default=None,
        alias="X-Service-Token",
    ),
) -> None:
    settings: Settings = request.app.state.settings

    if x_service_token is None:
        raise service_token_error(
            "Missing service authentication token"
        )

    supplied_token = x_service_token.strip()
    expected_token = settings.backend_service_token.strip()

    if not supplied_token:
        raise service_token_error(
            "Missing service authentication token"
        )

    if not compare_digest(supplied_token, expected_token):
        raise service_token_error(
            "Invalid service authentication token"
        )


def unauthorized_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def service_token_error(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "ServiceToken"},
    )
