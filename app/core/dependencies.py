from collections.abc import Iterator
from hmac import compare_digest
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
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

    session_factory: sessionmaker[Session] = (
        request.app.state.session_factory
    )

    yield from session_from_factory(session_factory)


def get_current_user(
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_db)],
) -> User:
    """Authenticate and return the current application user."""

    settings: Settings = request.app.state.settings

    try:
        user_id = decode_access_token(token, settings)
    except InvalidAccessTokenError:
        raise _unauthorized() from None

    user = get_user_by_id(session, user_id)

    if user is None:
        raise _unauthorized()

    return user


def verify_backend_service_token(
    request: Request,
    x_service_token: Annotated[
        str | None,
        Header(
            alias="X-Service-Token",
            description=(
                "Scoped service token used by the FomoCopy "
                "Base44 control plane"
            ),
        ),
    ] = None,
) -> None:
    """
    Authenticate trusted Base44-to-backend service requests.

    The expected token is loaded from the Railway environment variable
    BACKEND_SERVICE_TOKEN.

    The token must be supplied through the X-Service-Token HTTP header.

    This authentication method is separate from application-user JWT
    authentication and grants no wallet-signing or withdrawal authority.
 tings: Settings = request.app.state.settings

    if x_service_token is None:
        raise _service_unauthorized(
            "Missing service authentication token"
        )

    supplied_token = x_service_token.strip()
    expected_token = settings.backend_service_token

    if not supplied_token:
        raise _service_unauthorized(
            "Missing service authentication token"
        )

    if not compare_digest(supplied_token, expected_token):
        raise _service_unauthorized(
            "Invalid service authentication token"
        )


def _unauthorized() -> HTTPException:
    """Create the standard application-user authentication error."""

    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _service_unauthorized(detail: str) -> HTTPException:
    """Create the Base44-to-backend service authentication error."""

    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "ServiceToken"},
    )
