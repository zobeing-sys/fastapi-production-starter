"""Shadow API v1 transport: authentication, envelope and error mapping.

Contract: docs/architecture/shadow-api-contract-v1.md Sections 1 and 2.
Every ``/shadow/*`` route, GET included, needs the service bearer token AND a
v2 owner signature over the exact request bytes. The HMAC check itself is the
existing Watchlist verifier; this module only fixes the version to v2 and
translates failures into the Shadow error envelope.

SHADOW ONLY. NO TRADING. NO SIGNING OF TRANSACTIONS.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import verify_watchlist_owner_signature

LOG = logging.getLogger(__name__)

CONTRACT_VERSION = 1
CONTRACT_HEADER = "X-Shadow-Contract"
MAX_OWNER_ID_LENGTH = 50


class ShadowApiError(Exception):
    """A contract error: HTTP status, stable code and a safe message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message


def not_found() -> ShadowApiError:
    return ShadowApiError(404, "NOT_FOUND", "Not found.")


def error_response(exc: ShadowApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "mode": "SHADOW",
            "error": {"code": exc.code, "message": exc.message},
        },
        headers={"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None,
    )


def iso_utc(value: datetime) -> str:
    return (
        value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def success_response(
    connection, data: dict[str, Any] | None, status_code: int = 200
) -> JSONResponse:
    """Contract envelope; ``server_time`` is the database clock."""
    now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    return JSONResponse(
        status_code=status_code,
        content={
            "mode": "SHADOW",
            "simulated": True,
            "trading": "disabled",
            "contract": CONTRACT_VERSION,
            "server_time": iso_utc(now),
            "data": data,
        },
    )


async def authenticate_shadow_owner(request: Request) -> str:
    """Bearer token, contract version, then the v2 owner signature."""
    authorization = request.headers.get("Authorization")
    if authorization is not None and not authorization.isascii():
        authorization = ""
    verify_backend_bearer_token(request, authorization)

    version = request.headers.get(CONTRACT_HEADER)
    if version is not None and version != str(CONTRACT_VERSION):
        raise ShadowApiError(
            400, "UNSUPPORTED_CONTRACT", "Unsupported Shadow contract version."
        )

    owner_id = request.headers.get("X-Owner-Id", "")
    invalid = ShadowApiError(
        403, "INVALID_OWNER_SIGNATURE", "A valid v2 owner signature is required."
    )
    if not owner_id.strip() or len(owner_id) > MAX_OWNER_ID_LENGTH:
        raise invalid
    body = await request.body()
    try:
        # Passing the body (even empty) makes the verifier refuse v1.
        return verify_watchlist_owner_signature(
            request,
            owner_id,
            request.app.state.settings.watchlist_signing_secret,
            body=body,
        )
    except HTTPException:
        raise invalid from None


ShadowOwner = Annotated[str, Depends(authenticate_shadow_owner)]


class ShadowRoute(APIRoute):
    """Every failure on a Shadow route answers with the Shadow envelope."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def shadow_handler(request: Request):
            try:
                return await handler(request)
            except ShadowApiError as exc:
                return error_response(exc)
            except RequestValidationError:
                return error_response(
                    ShadowApiError(422, "VALIDATION_ERROR", "Invalid request.")
                )
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
                return error_response(
                    ShadowApiError(401, "UNAUTHORIZED", "Invalid service token.")
                )
            except SQLAlchemyError as exc:
                # Fail closed: the transaction rolled back, nothing was written.
                LOG.error("Shadow API database failure: %s", type(exc).__name__)
                return error_response(
                    ShadowApiError(503, "DATABASE_UNAVAILABLE", "Backend unavailable.")
                )

        return shadow_handler
