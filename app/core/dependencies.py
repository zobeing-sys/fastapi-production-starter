from hmac import compare_digest
from typing import Generator

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.security import InvalidAccessTokenError, decode_access_token
from app.db.session import session_from_factory
from app.services.users import get_user_by_id


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def get_db(request: Request) -> Generator[Session, None, None]:
    session_factory = request.app.state.session_factory
    yield from session_from_factory(session_factory)


def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    session: Session = Depends(get_db),
):
    settings = request.app.state.settings

    try:
        user_id = decode_access_token(token, settings)
    except InvalidAccessTokenError:
        raise user_authentication_error() from None

    user = get_user_by_id(session, user_id)

    if user is None:
        raise user_authentication_error()

    return user


def verify_backend_service_token(
    request: Request,
    x_service_token: str | None = Header(
        default=None,
        alias="X-Service-Token",
    ),
) -> None:
    settings = request.app.state.settings
    verify_service_token_value(
        x_service_token,
        settings.backend_service_token,
    )


def verify_backend_bearer_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    if authorization is None:
        raise service_authentication_error(
            "Missing service authentication token"
        )

    scheme, separator, token = authorization.partition(" ")

    if not separator or scheme.lower() != "bearer":
        raise service_authentication_error(
            "Invalid service authentication scheme"
        )

    settings = request.app.state.settings

    verify_service_token_value(
        token,
        settings.backend_service_token,
    )


def verify_service_token_value(
    supplied_value: str | None,
    expected_value: str,
) -> None:
    if supplied_value is None:
        raise service_authentication_error(
            "Missing service authentication token"
        )

    supplied_token = supplied_value.strip()
    expected_token = expected_value.strip()

    if not supplied_token:
        raise service_authentication_error(
            "Missing service authentication token"
        )

    if not compare_digest(supplied_token, expected_token):
        raise service_authentication_error(
            "Invalid service authentication token"
        )


def user_authentication_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def service_authentication_error(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )
