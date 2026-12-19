"""Shadow API 3.4, 3.5 and 3.6: Pending Entries. Synthetic data only.

SHADOW ONLY. The override is recorded; only the server-side revalidation acts.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.decision import pending_store as S
from app.main import create_app
from app.services.shadow_opportunities import encode_cursor
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_api import SECRET, TOKEN, Api

pytestmark = pytest.mark.integration
ENTRIES = "/shadow/pending-entries"
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
ITEM_KEYS = {
    "pending_entry_id", "execution_intent_id", "status", "display_status",
    "countdown", "trader", "asset", "direction", "asset_authorization",
    "asset_risk", "trader_score", "copyability", "copy_quality", "entry_quality",
    "opportunity_rank", "risk_result", "base_unit", "auto_fallback_maximum",
    "allowed_presets", "user_override", "sizing_source", "final_amount",
    "result_execution_intent_id", "cancel_reason", "live_eligible",
    "live_ineligible_reasons",
}


@pytest.fixture
def lab(migrated_postgres, engine, make_asset):  # noqa: F811
    """One accepted NEW OPEN waiting on its timer, behind the Shadow API."""
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    world.open_event = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    application = create_app(migrated_postgres.model_copy(update={
        "backend_service_token": TOKEN, "watchlist_signing_secret": SECRET,
        "shadow_api_enabled": True, "shadow_primary_owner_id": world.owner}))
    with TestClient(application) as client:
        api = Api(client, engine, world.owner)
        api.world = world
        api.entry_id = str(world.entry(world.open_event).pending_entry_id)
        api.other = f"b44-{uuid4().hex}"
        yield api
    application.state.engine.dispose()
    world.purge()


def data(response, status=200):
    assert response.status_code == status, response.text
    body = response.json()
    assert (body["mode"], body["simulated"], body["trading"]) == (
        "SHADOW", True, "disabled")
    return body["data"]


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


def override(lab, body=None, entry_id=None, **fields):
    payload = {"client_request_id": str(uuid4()), "sizing_choice": "BASE_UNIT",
               **fields} if body is None else body
    return lab.post(f"{ENTRIES}/{entry_id or lab.entry_id}/override", payload)


# --- 3.5 ----------------------------------------------------------------------


def test_pending_entry_matches_the_contract(lab):
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert set(item) == ITEM_KEYS
    assert (item["status"], item["display_status"]) == (
        "PENDING_ENTRY", "SHADOW · NEW OPPORTUNITY")
    assert ISO.fullmatch(item["countdown"]["timer_started_at"])
    assert ISO.fullmatch(item["countdown"]["timer_expires_at"])
    assert item["trader"] == {"wallet": lab.world.wallet, "display_name": "Synthetic"}
    assert (item["asset"], item["direction"]) == (lab.world.coin, "LONG")
    assert item["asset_risk"]["state"] == "RISK_NORMAL"
    assert item["asset_authorization"]["live_eligible_asset"] is False
    assert item["trader_score"]["state"] == "ESTABLISHED"
    assert item["trader_score"]["value"] is not None
    assert set(item["copyability"]) == {"state", "band", "pending_data"}
    assert item["copy_quality"] == "HIGH" and item["opportunity_rank"] == 1
    assert item["risk_result"] == {"result": "PASS", "reasons": []}
    assert (item["base_unit"], item["auto_fallback_maximum"]) == ("100.00", "250.00")
    assert item["allowed_presets"] == [
        {"preset_id": "BASE_UNIT", "amount": "100.00"},
        {"preset_id": "FALLBACK_MAX", "amount": "250.00"}]
    assert item["user_override"] is None and item["cancel_reason"] is None
    assert item["live_eligible"] is False
    assert "LIVE_NOT_AUTHORIZED_DAY2" in item["live_ineligible_reasons"]


def test_due_entry_reports_revalidating_without_a_countdown(lab):
    lab.world.expire_timer(lab.world.open_event)
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert (item["status"], item["display_status"], item["countdown"]) == (
        "REVALIDATING", "SHADOW · REVALIDATING", None)


def test_executed_entry_reports_the_final_amount(lab):
    lab.world.expire_timer(lab.world.open_event)
    lab.world.pending()
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert (item["status"], item["display_status"], item["countdown"]) == (
        "EXECUTED_SHADOW", "SHADOW · SIMULATED ENTRY OPENED", None)
    assert (item["sizing_source"], item["final_amount"]) == ("AUTO_FALLBACK", "250.00")
    assert item["result_execution_intent_id"] is not None


def test_canceled_entry_reports_its_reason(lab):
    lab.world.pause(lab.world.wallet)
    lab.world.pending()
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert (item["status"], item["display_status"], item["countdown"]) == (
        "CANCELED_RISK", "ENTRY CANCELED · RISK LIMIT", None)
    assert item["cancel_reason"] == "NEW_RISK_PAUSED"
    assert item["final_amount"] is None


def test_another_owner_and_unknown_ids_get_404(lab):
    error(lab.get(f"{ENTRIES}/{lab.entry_id}", owner=lab.other), 404, "NOT_FOUND")
    error(lab.get(f"{ENTRIES}/{uuid4()}"), 404, "NOT_FOUND")
    error(lab.get(f"{ENTRIES}/not-a-uuid"), 404, "NOT_FOUND")
    error(override(lab, entry_id=str(uuid4())), 404, "NOT_FOUND")
    response = lab.post(f"{ENTRIES}/{lab.entry_id}/override",
                        {"client_request_id": str(uuid4()),
                         "sizing_choice": "BASE_UNIT"}, owner=lab.other)
    error(response, 404, "NOT_FOUND")


# --- 3.4 ----------------------------------------------------------------------


def test_list_filters_by_status_and_pages(lab):
    active = data(lab.get(ENTRIES))
    assert [i["pending_entry_id"] for i in active["items"]] == [lab.entry_id]
    assert active["next_cursor"] is None
    assert data(lab.get(f"{ENTRIES}?status=terminal"))["items"] == []
    lab.world.pause(lab.world.wallet)
    lab.world.pending()
    lab.world.pause(lab.world.wallet, paused=False)
    second = lab.world.event(lab.world.wallet, lab.world.coin, "OPEN")
    lab.world.run()
    second_id = str(lab.world.entry(second).pending_entry_id)
    assert [i["pending_entry_id"] for i in data(lab.get(ENTRIES))["items"]] == [
        second_id]
    terminal = data(lab.get(f"{ENTRIES}?status=terminal"))["items"]
    assert [i["status"] for i in terminal] == ["CANCELED_RISK"]
    first_page = data(lab.get(f"{ENTRIES}?status=all&limit=1"))
    assert [i["pending_entry_id"] for i in first_page["items"]] == [second_id]
    rest = data(lab.get(f"{ENTRIES}?status=all&limit=1&cursor="
                        f"{first_page['next_cursor']}"))
    assert [i["pending_entry_id"] for i in rest["items"]] == [lab.entry_id]
    assert rest["next_cursor"] is None
    assert data(lab.get(ENTRIES, owner=lab.other))["items"] == []


@pytest.mark.parametrize("query", [
    "status=open", "limit=0", "limit=101", "limit=x", "cursor=%%%",
    "status=active&status=all"])
def test_invalid_list_query_is_422(lab, query):
    error(lab.get(f"{ENTRIES}?{query}"), 422, "VALIDATION_ERROR")


def test_cursor_from_the_opportunities_list_is_accepted(lab):
    assert data(lab.get(f"{ENTRIES}?cursor={encode_cursor(1)}"))["items"] == []


# --- 3.6 ----------------------------------------------------------------------


def test_override_is_recorded_then_applied_by_the_server(lab):
    request_id = str(uuid4())
    body = {"client_request_id": request_id, "sizing_choice": "CUSTOM",
            "amount": "15.00", "execute_now": False}
    accepted = data(override(lab, body), 202)
    assert accepted == {"status": "USER_OVERRIDE_RECEIVED",
                        "accepted_amount_requested": "15.00", "final_amount": None}
    assert data(override(lab, body), 202) == accepted  # idempotent retry
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert (item["status"], item["display_status"]) == (
        "USER_OVERRIDE_RECEIVED", "SHADOW · YOUR AMOUNT RECEIVED")
    assert item["countdown"] is not None
    assert item["user_override"]["amount_requested"] == "15.00"
    error(override(lab, sizing_choice="BASE_UNIT"), 409, "OVERRIDE_ALREADY_RECEIVED")
    error(override(lab, {**body, "amount": "16.00"}), 409,
          "DUPLICATE_REQUEST_CONFLICT")
    lab.world.expire_timer(lab.world.open_event)
    lab.world.pending()
    item = data(lab.get(f"{ENTRIES}/{lab.entry_id}"))
    assert (item["status"], item["sizing_source"], item["final_amount"]) == (
        "EXECUTED_SHADOW", "USER_OVERRIDE", "15.00")


def test_execute_now_and_terminal_entries(lab):
    data(override(lab, execute_now=True), 202)
    lab.world.pending()
    assert data(lab.get(f"{ENTRIES}/{lab.entry_id}"))["status"] == "EXECUTED_SHADOW"


def test_expired_timer_is_409(lab):
    lab.world.expire_timer(lab.world.open_event)
    error(override(lab), 409, "TIMER_EXPIRED")


def test_terminal_entry_is_409(lab):
    lab.world.pause(lab.world.wallet)
    lab.world.pending()
    error(override(lab), 409, "ENTRY_NOT_PENDING")


@pytest.mark.parametrize(("fields", "status", "code"), [
    ({"sizing_choice": "CUSTOM", "amount": "9.99"}, 422,
     "AMOUNT_BELOW_EXCHANGE_MINIMUM"),
    ({"sizing_choice": "CUSTOM", "amount": "1000.01"}, 422,
     "AMOUNT_ABOVE_AUTHORIZED_CAPITAL"),
    ({"sizing_choice": "CUSTOM"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "CUSTOM", "amount": "15"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "CUSTOM", "amount": 15.0}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "PRESET"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "PRESET", "preset_id": "ALL_IN"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "BASE_UNIT", "amount": "15.00"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "MAX"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "BASE_UNIT", "execute_now": "yes"}, 422, "VALIDATION_ERROR"),
    ({"sizing_choice": "BASE_UNIT", "leverage": 3}, 422, "VALIDATION_ERROR"),
])
def test_invalid_override_is_refused_and_not_recorded(lab, fields, status, code):
    error(override(lab, **fields), status, code)
    entry_id = lab.world.entry(lab.world.open_event).pending_entry_id
    assert lab.world.entry_events(entry_id) == []
    # A refused request is not stored: the owner may still choose.
    data(override(lab, sizing_choice="PRESET", preset_id="FALLBACK_MAX"), 202)


def test_statuses_cover_the_contract_mapping():
    from app.services.shadow_pending_entries import DISPLAY_STATUS

    assert set(DISPLAY_STATUS) == set(S.ALL_STATUSES)
