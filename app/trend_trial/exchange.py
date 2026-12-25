"""Hyperliquid Mainnet reads and the one exchange client of the trend trial.

Reads go through the shared, rate-limited /info client. The exchange client
posts one signed action to the Mainnet /exchange endpoint and classifies the
answer; it never retries (a lost answer is reported as UNKNOWN, to be checked
on Hyperliquid, never sent twice).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

EXCHANGE_URL = "https://api.hyperliquid.xyz/exchange"
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 64_000

Info = Callable[[dict], object]
Send = Callable[[dict], object]


class ExchangeUnknown(RuntimeError):
    """The action was sent but its answer is not known."""


def default_info(priority: str) -> Info:
    from app.services.hyperliquid_account_state import post_info_request
    from app.services.rate_limit_priority import request_priority

    def info(body: dict) -> object:
        with request_priority(priority):
            return post_info_request(body)
    return info


def default_send(payload: dict) -> object:
    request = Request(EXCHANGE_URL, data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"},
                      method="POST")
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, OSError) as exc:
        raise ExchangeUnknown(type(exc).__name__) from exc
    try:
        return json.loads(raw[:MAX_RESPONSE_BYTES])
    except ValueError as exc:
        raise ExchangeUnknown("unreadable_answer") from exc


def dec(value: object) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def classify_order(answer: object) -> dict:
    """{status: FILLED|PARTIAL|REJECTED|UNKNOWN, filled, avg_price, error}."""
    if not isinstance(answer, dict):
        return {"status": "UNKNOWN", "error": "answer_not_an_object"}
    if answer.get("status") == "err":
        return {"status": "REJECTED", "error": str(answer.get("response"))[:300]}
    data = answer.get("response") if answer.get("status") == "ok" else None
    statuses = ((data or {}).get("data") or {}).get("statuses") if isinstance(
        data, dict) else None
    if not isinstance(statuses, list) or len(statuses) != 1 \
            or not isinstance(statuses[0], dict):
        return {"status": "UNKNOWN", "error": "answer_unrecognised"}
    entry = statuses[0]
    if "error" in entry:
        return {"status": "REJECTED", "error": str(entry["error"])[:300]}
    filled = entry.get("filled")
    if isinstance(filled, dict) and dec(filled.get("totalSz")) is not None:
        return {"status": "FILLED", "filled": dec(filled["totalSz"]),
                "avg_price": dec(filled.get("avgPx")), "oid": filled.get("oid")}
    return {"status": "UNKNOWN", "error": "answer_unrecognised"}


def classify_simple(answer: object) -> dict:
    """Answer of an action without statuses (updateLeverage)."""
    if isinstance(answer, dict) and answer.get("status") == "ok":
        return {"status": "OK"}
    if isinstance(answer, dict) and answer.get("status") == "err":
        return {"status": "REJECTED", "error": str(answer.get("response"))[:300]}
    return {"status": "UNKNOWN", "error": "answer_unrecognised"}
