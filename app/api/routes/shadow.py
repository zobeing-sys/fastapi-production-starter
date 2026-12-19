"""Shadow API v1, batches B2-B5 (contract 3.1-3.10).

Mounted only when SHADOW_API_ENABLED is true, which settings refuse in
production. No route here evaluates a decision, opens a position (simulated or
real), starts monitoring or authorizes trading. A pending entry override is
only recorded; the server-side T+60 revalidation decides what happens to it.

SHADOW ONLY. NO TRADING. NO ORDERS. NO FUNDS MOVEMENT.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import (
    BaseModel,
    ConfigDict,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
)
from sqlalchemy import text

from app.core.shadow_api import (
    ShadowApiError,
    ShadowOwner,
    ShadowRoute,
    not_found,
    success_response,
)
from app.decision.capital import (
    CapitalConfigInput,
    UnapprovedAllocationUnits,
    UnapprovedCapitalConfiguration,
)
from app.decision.capital_store import (
    insert_capital_configuration,
)
from app.decision.policy import CapitalPolicy
from app.services.audit_journal import record_audit
from app.services.shadow_api_requests import DuplicateRequestConflict, run_idempotent
from app.services.shadow_lab import (
    CachedMarket,
    InvalidWindow,
    capital_data,
    lab_summary,
    parse_window,
    performance_report,
)
from app.services.shadow_opportunities import (
    InvalidOpportunityQuery,
    list_opportunities,
    parse_query,
)
from app.services.shadow_pending_entries import (
    OverrideRefused,
    OverrideRequest,
    PendingEntryNotFound,
    list_pending_entries,
    parse_list_query,
    pending_entry_data,
    record_user_override,
)
from app.services.shadow_positions import (
    PositionNotFound,
    list_positions,
    parse_positions_query,
    position_data,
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


class OverrideBody(_Body):
    sizing_choice: StrictStr
    preset_id: StrictStr | None = None
    amount: StrictStr | None = None
    execute_now: StrictBool = False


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


@router.get("/capital-configuration")
def get_capital_configuration(request: Request, owner_id: ShadowOwner):
    with request.app.state.engine.connect() as connection:
        return success_response(connection, capital_data(connection, owner_id))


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
            before = capital_data(connection, owner_id)
            insert_capital_configuration(
                connection, owner_id, config, actor=f"user:{owner_id}"
            )
            data = capital_data(connection, owner_id)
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


# --------------------------------------------------------------------------
# 3.4 / 3.5 / 3.6 Pending entries (B3)
# --------------------------------------------------------------------------

MONEY_PATTERN = re.compile(r"[0-9]{1,7}\.[0-9]{2}")


def _entry_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise not_found() from None  # never reveals which ids exist


@router.get("/pending-entries")
def get_pending_entries(request: Request, owner_id: ShadowOwner):
    try:
        query = parse_list_query(request.query_params.multi_items())
    except InvalidOpportunityQuery as exc:
        raise ShadowApiError(
            422, "VALIDATION_ERROR", f"Invalid query parameter: {exc}."
        ) from None
    with request.app.state.engine.connect() as connection:
        return success_response(
            connection, list_pending_entries(connection, owner_id, query)
        )


@router.get("/pending-entries/{pending_entry_id}")
def get_pending_entry(pending_entry_id: str, request: Request, owner_id: ShadowOwner):
    entry_id = _entry_id(pending_entry_id)
    with request.app.state.engine.connect() as connection:
        try:
            data = pending_entry_data(connection, owner_id, entry_id)
        except PendingEntryNotFound:
            raise not_found() from None
        return success_response(connection, data)


def _override_request(body: OverrideBody) -> OverrideRequest:
    """Contract 3.6 shape: preset_id only with PRESET, amount only with CUSTOM."""
    choice, preset, amount = body.sizing_choice, body.preset_id, body.amount
    invalid = (
        choice not in ("BASE_UNIT", "PRESET", "CUSTOM")
        or (choice == "PRESET") != (preset is not None)
        or (choice == "CUSTOM") != (amount is not None)
        or (preset is not None and preset not in ("BASE_UNIT", "FALLBACK_MAX"))
        or (amount is not None and not MONEY_PATTERN.fullmatch(amount))
    )
    if invalid:
        raise ShadowApiError(
            422,
            "VALIDATION_ERROR",
            "The request body is invalid. Check: sizing_choice, preset_id, amount.",
        )
    return OverrideRequest(
        body.client_request_id,
        choice,
        preset,
        None if amount is None else Decimal(amount),
        body.execute_now,
    )


@router.post("/pending-entries/{pending_entry_id}/override")
async def post_pending_entry_override(
    pending_entry_id: str, request: Request, owner_id: ShadowOwner
):
    entry_id = _entry_id(pending_entry_id)
    body = await _parse(request, OverrideBody)
    override = _override_request(body)
    return await run_in_threadpool(
        _override, request, owner_id, entry_id, body, override
    )


def _override(
    request: Request,
    owner_id: str,
    entry_id: UUID,
    body: OverrideBody,
    override: OverrideRequest,
):
    with request.app.state.engine.begin() as connection:
        try:
            status, data = run_idempotent(
                connection,
                owner_id=owner_id,
                client_request_id=body.client_request_id,
                operation=f"POST pending-entries/{entry_id}/override",
                payload=body.model_dump(mode="json", exclude={"client_request_id"}),
                status=202,
                action=lambda: record_user_override(
                    connection,
                    owner_id=owner_id,
                    pending_entry_id=entry_id,
                    request=override,
                ),
            )
        except DuplicateRequestConflict:
            raise _conflict() from None
        except PendingEntryNotFound:
            raise not_found() from None
        except OverrideRefused as exc:
            raise ShadowApiError(exc.status_code, exc.code, exc.message) from None
        return success_response(connection, data, status)


# --------------------------------------------------------------------------
# 3.8 Shadow positions (B4)
# --------------------------------------------------------------------------


@router.get("/positions")
def get_positions(request: Request, owner_id: ShadowOwner):
    try:
        query = parse_positions_query(request.query_params.multi_items())
    except InvalidOpportunityQuery as exc:
        raise ShadowApiError(
            422, "VALIDATION_ERROR", f"Invalid query parameter: {exc}."
        ) from None
    with request.app.state.engine.connect() as connection:
        return success_response(connection, list_positions(connection, owner_id, query))


@router.get("/positions/{position_id}")
def get_position(position_id: str, request: Request, owner_id: ShadowOwner):
    identifier = _entry_id(position_id)
    with request.app.state.engine.connect() as connection:
        try:
            data = position_data(connection, owner_id, identifier)
        except PositionNotFound:
            raise not_found() from None
        return success_response(connection, data)


# --------------------------------------------------------------------------
# 3.3 Shadow Lab summary and 3.9 Shadow performance (B5)
# --------------------------------------------------------------------------


def _health_provider(request: Request):
    provider = getattr(request.app.state, "shadow_health_provider", None)
    if provider is None:
        from app.decision.pipeline import default_health

        provider = default_health
    return provider


def _market_provider(request: Request):
    provider = getattr(request.app.state, "shadow_market_provider", None)
    if provider is None:
        from app.services.market_snapshot import fetch_market_snapshot

        provider = request.app.state.shadow_market_provider = CachedMarket(
            fetch_market_snapshot)
    return provider


@router.get("/lab/summary")
def get_lab_summary(request: Request, owner_id: ShadowOwner):
    with request.app.state.engine.connect() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        data = lab_summary(connection, owner_id, now,
                           health_provider=_health_provider(request),
                           market_provider=_market_provider(request))
        return success_response(connection, data)


@router.get("/performance")
def get_performance(request: Request, owner_id: ShadowOwner):
    try:
        window = parse_window(request.query_params.multi_items())
    except InvalidWindow:
        raise ShadowApiError(
            422, "VALIDATION_ERROR", "Invalid query parameter: window."
        ) from None
    with request.app.state.engine.connect() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        data = performance_report(connection, owner_id, now, window,
                                  market_provider=_market_provider(request))
        return success_response(connection, data)
