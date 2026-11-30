from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.dependencies import get_current_user, get_db
from app.core.security import MAX_PASSWORD_BYTES, create_access_token
from app.models.user import MAX_EMAIL_LENGTH, User
from app.schemas.auth import TokenResponse, UserCreate, UserPublic
from app.services.users import DuplicateEmailError, authenticate_user, create_user

router = APIRouter(prefix="/auth", tags=["auth"])

INVALID_CREDENTIALS_DETAIL = "Invalid email or password"


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: UserCreate,
    session: Annotated[Session, Depends(get_db)],
) -> User:
    try:
        return create_user(session, payload.email, payload.password)
    except DuplicateEmailError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from None


@router.post("/login", response_model=TokenResponse)
def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: Annotated[Session, Depends(get_db)],
    request: Request,
) -> TokenResponse:
    if _credentials_are_unusable(form_data.username, form_data.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS_DETAIL,
        )
    user = authenticate_user(session, form_data.username, form_data.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS_DETAIL,
        )
    settings: Settings = request.app.state.settings
    return TokenResponse(
        access_token=create_access_token(user.id, settings),
        token_type="bearer",
    )


@router.get("/me", response_model=UserPublic)
def read_me(current_user: Annotated[User, Depends(get_current_user)]) -> User:
    return current_user


def _credentials_are_unusable(username: str, password: str) -> bool:
    if not username or not password:
        return True
    if len(username) > MAX_EMAIL_LENGTH:
        return True
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return True
    return False
