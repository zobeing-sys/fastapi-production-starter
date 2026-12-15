"""Shadow API v1, batch B2 (contract 3.1, 3.2, 3.7 and 3.10).

Mounted only when SHADOW_API_ENABLED is true, which settings refuse in
production. No route here evaluates a decision, opens a position (simulated or
real), starts monitoring or authorizes trading.

SHADOW ONLY. NO TRADING. NO ORDERS. NO FUNDS MOVEMENT.
"""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, ValidationError
from sqlalchemy import text

from app.core.shadow_api import (
    ShadowApiError,
    ShadowOwner,
    ShadowRoute,
    iso_utc,
    not_found,
    success_response,
)
from app.decision.capital import (
    CapitalConfigInput,
    UnapprovedAllocationUnits,
    UnapprovedCapitalConfiguration,
)
from app.decision.capital_store import (
    current_capital_configuration,
    insert_capital_configuration,
)
from app.decision.policy import CapitalPolicy
from app.decision.versions import RISK_POLICY_VERSION
from app.services.audit_journal import record_audit
from app.services.shadow_api_requests import DuplicateRequestConflict, run_idempotent
from app.services.shadow_opportunities import (
    InvalidOpportunityQuery,
    list_opportunities,
    parse_query,
)
from app.services.shadow_traders import (
    OwnerMappingNotConfigured,
    ShadowTraderNotFound,
    follow_owner_for,
    list_shadow_traders,
    set_new_risk_paused,
)

SHADOW_CAPITAL_CONFIGURED = "SHADOW_CAPITAL_CONFIGURED"
WALLET_PATTERN = re.compile(r"0x[0-9a-f]{40}")

router = APIRouter(prefix="/shadow", tags=["shadow"], route_class=ShadowRoute)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID


class CapitalConfigurationBody(_Body):
    authorized_trading_capital: StrictStr
    allocation_mode: StrictStr
    allocation_units: StrictInt
    auto_profile: StrictStr


class TraderActionBody(_Body):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


async def _parse[BodyT: _Body](request: Request, model: type[BodyT]) -> BodyT:
    """Parse the exact bytes the signature covered (Starlette caches them)."""
    try:
        raw = json.loads(
            await request.body(), object_pairs_hook=_reject_duplicate_keys
        )
    except (ValueError, RecursionError):
        raise ShadowApiError(
            400, "INVALID_JSON", "The body is not valid JSON."
        ) from None
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        invalid = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
        fields = sorted(invalid & set(model.model_fields))  # never echo unknown keys
        detail = f" Check: {', '.join(fields)}." if fields else ""
        raise ShadowApiError(
            422, "VALIDATION_ERROR", f"The request body is invalid.{detail}"
        ) from None


def _conflict() -> ShadowApiError:
    return ShadowApiError(
        409,
        "DUPLICATE_REQUEST_CONFLICT",
        "This client_request_id was already used for a different request.",
    )


# --------------------------------------------------------------------------
# 3.1 / 3.2 Capital configuration
# --------------------------------------------------------------------------


def _capital_data(connection, owner_id: str) -> dict[str, Any] | None:
    current = current_capital_configuration(connection, owner_id)
    if current is None:
        return None
    configuration_id, capital = current
    effective_from = connection.execute(
        text("SELECT effective_from FROM capital_configurations WHERE id = :id"),
        {"id": configuration_id},
    ).scalar_one()
    policy = CapitalPolicy()
    return {
        "configuration_id": str(configuration_id),
        "authorized_trading_capital": str(capital.authorized_trading_capital),
        "allocation_mode": capital.allocation_mode,
        "allocation_units": capital.allocation_units,
        "base_unit": str(capital.base_unit),
        "management_reserve": str(capital.management_reserve),
        "normal_capacity": str(capital.normal_capacity),
        "auto_fallback_maximum": str(capital.fallback_maximum),
        "max_simultaneous_positions": capital.max_positions,
        "auto_profile": capital.auto_profile,
        "reserve_auto_use": capital.reserve_auto_use,
        "capital_policy_version": capital.capital_policy_version,
        "risk_policy_version": RISK_POLICY_VERSION,
        "effective_from": iso_utc(effective_from),
        "allowed_allocation_options": [
            {
                "allocation_mode": mode,
                "allocation_units": units,
                "default": mode == policy.default_allocation_mode,
            }
            for mode, units in policy.allocation_units
        ],
    }


@router.get("/capital-configuration")
def get_capital_configuration(request: Request, owner_id: ShadowOwner):
    with request.app.state.engine.connect() as connection:
        return success_response(connection, _capital_data(connection, owner_id))


@router.post("/capital-configuration")
async def post_capital_configuration(request: Request, owner_id: ShadowOwner):
    """Explicit owner action: appends a version, never resizes a position."""
    body = await _parse(request, CapitalConfigurationBody)
    return await run_in_threadpool(_save_capital, request, owner_id, body)


def _save_capital(request: Request, owner_id: str, body: CapitalConfigurationBody):
    # The contract accepts these exact strings only ("100.00", never "100").
    approved = {str(a): a for a in CapitalPolicy().approved_capital_amounts}
    amount = approved.get(body.authorized_trading_capital)
    if amount is None:
        raise ShadowApiError(
            422,
            "UNAPPROVED_CAPITAL_AMOUNT",
            f"authorized_trading_capital must be one of: {', '.join(approved)}.",
        )
    config = CapitalConfigInput(
        authorized_trading_capital=amount,
        allocation_mode=body.allocation_mode,
        allocation_units=body.allocation_units,
        auto_profile=body.auto_profile,
    )

    with request.app.state.engine.begin() as connection:

        def save() -> dict[str, Any]:
            before = _capital_data(connection, owner_id)
            insert_capital_configuration(
                connection, owner_id, config, actor=f"user:{owner_id}"
            )
            data = _capital_data(connection, owner_id)
            record_audit(
                connection,
                action=SHADOW_CAPITAL_CONFIGURED,
                target=f"capital_configuration:{data['configuration_id']}",
                actor_type="user",
                actor_id=owner_id,
                before=before,
                after={
                    **data,
                    "client_request_id": str(body.client_request_id),
                    "execution_mode": "SHADOW",
                },
            )
            return data

        try:
            status, data = run_idempotent(
                connection,
                owner_id=owner_id,
                client_request_id=body.client_request_id,
                operation="POST capital-configuration",
                payload=body.model_dump(exclude={"client_request_id"}),
                status=201,
                action=save,
            )
        except DuplicateRequestConflict:
            raise _conflict() from None
        except UnapprovedAllocationUnits:
            raise ShadowApiError(
                422,
                "UNAPPROVED_ALLOCATION_UNITS",
                "Approved: STANDARD_10 with 10 units, or CUSTOM with 8 units "
                "for 100.00 only.",
            ) from None
        except UnapprovedCapitalConfiguration:
            raise ShadowApiError(
                422, "VALIDATION_ERROR", "Unknown auto_profile."
            ) from None
        return success_response(connection, data, status)


# --------------------------------------------------------------------------
# 3.7 Opportunities (accepted / rejected ledger)
# --------------------------------------------------------------------------


@router.get("/opportunities")
def get_opportunities(request: Request, owner_id: ShadowOwner):
    try:
        query = parse_query(request.query_params.multi_items())
    except InvalidOpportunityQuery as exc:
        raise ShadowApiError(
            422, "VALIDATION_ERROR", f"Invalid query parameter: {exc}."
        ) from None
    with request.app.state.engine.connect() as connection:
        return success_response(
            connection, list_opportunities(connection, owner_id, query)
        )


# --------------------------------------------------------------------------
# 3.10 Traders
# --------------------------------------------------------------------------


def _follow_owner(request: Request, owner_id: str) -> str | None:
    try:
        return follow_owner_for(
            owner_id, request.app.state.settings.shadow_primary_owner_id
        )
    except OwnerMappingNotConfigured:
        raise ShadowApiError(
            503,
            "OWNER_MAPPING_NOT_CONFIGURED",
            "The backend has no owner mapping, so traders cannot be read.",
        ) from None


@router.get("/traders")
def get_traders(request: Request, owner_id: ShadowOwner):
    follow_owner = _follow_owner(request, owner_id)
    with request.app.state.engine.connect() as connection:
        items = list_shadow_traders(
            connection, owner_id=owner_id, follow_owner=follow_owner
        )
        # At most 10 followed traders, so there is never a second page.
        return success_response(connection, {"items": items, "next_cursor": None})


def _set_paused(
    request: Request, owner_id: str, wallet: str, body: _Body, *, paused: bool
):
    wallet = wallet.lower()
    if not WALLET_PATTERN.fullmatch(wallet):
        raise ShadowApiError(422, "VALIDATION_ERROR", "Invalid trader wallet address.")
    follow_owner = _follow_owner(request, owner_id)
    with request.app.state.engine.begin() as connection:
        try:
            status, data = run_idempotent(
                connection,
                owner_id=owner_id,
                client_request_id=body.client_request_id,
                operation=f"POST traders/{wallet}/{'pause' if paused else 'resume'}",
                payload={},
                status=200,
                action=lambda: set_new_risk_paused(
                    connection,
                    owner_id=owner_id,
                    follow_owner=follow_owner,
                    wallet=wallet,
                    paused=paused,
                    client_request_id=body.client_request_id,
                ),
            )
        except DuplicateRequestConflict:
            raise _conflict() from None
        except ShadowTraderNotFound:
            raise not_found() from None
        return success_response(connection, data, status)


@router.post("/traders/{wallet}/pause")
async def pause_trader(wallet: str, request: Request, owner_id: ShadowOwner):
    """Stop new OPEN / INCREASE; REDUCE and FULL_CLOSE keep mirroring."""
    body = await _parse(request, TraderActionBody)
    return await run_in_threadpool(
        _set_paused, request, owner_id, wallet, body, paused=True
    )


@router.post("/traders/{wallet}/resume")
async def resume_trader(wallet: str, request: Request, owner_id: ShadowOwner):
    """Remove the owner's pause only; every other gate still applies."""
    body = await _parse(request, TraderActionBody)
    return await run_in_threadpool(
        _set_paused, request, owner_id, wallet, body, paused=False
    )
