from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from pwdlib.hashers.bcrypt import BcryptHasher

from app.core.config import ALLOWED_JWT_ALGORITHMS, Settings

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72
BCRYPT_ROUNDS = 12

# Precomputed bcrypt hash used only to keep missing-user verification work
# similar to a real check. The corresponding password is never a valid login.
_DUMMY_PASSWORD_HASH = (
    "$2b$12$UwZurd/aDf7zK9o9FV7eWuhjNvgB4yzGu6Vmqrcyc.kaEVBi98Qd6"
)

_password_hash = PasswordHash((BcryptHasher(rounds=BCRYPT_ROUNDS),))


class InvalidAccessTokenError(Exception):
    """Raised when a JWT cannot be trusted."""


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    try:
        return _password_hash.verify(password, hashed_password)
    except (UnknownHashError, ValueError, TypeError):
        return False


def dummy_password_verify(password: str) -> None:
    """Run a password verify against a dummy hash to reduce timing variance."""
    verify_password(password, _DUMMY_PASSWORD_HASH)


def create_access_token(user_id: UUID, settings: Settings) -> str:
    algorithm = settings.jwt_algorithm
    if algorithm not in ALLOWED_JWT_ALGORITHMS:
        raise ValueError("JWT algorithm is not allowed")
    expire = datetime.now(UTC) + timedelta(minutes=settings.jwt_expire_minutes)
    payload = {"sub": str(user_id), "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm=algorithm)


def decode_access_token(token: str, settings: Settings) -> UUID:
    algorithm = settings.jwt_algorithm
    if algorithm not in ALLOWED_JWT_ALGORITHMS:
        raise InvalidAccessTokenError
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[algorithm],
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidAccessTokenError from exc

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        raise InvalidAccessTokenError
    try:
        return UUID(subject)
    except ValueError as exc:
        raise InvalidAccessTokenError from exc
