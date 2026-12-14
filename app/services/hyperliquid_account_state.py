"""
FomoCopy V1 - Hyperliquid Public Account State Reader.

Only public /info requests are made. No key, signing, orders, or DB writes.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.core.reference_clock import reference_now
from app.services.rate_limit_priority import (
    admit_hyperliquid_info,
    settle_hyperliquid_failure,
    settle_hyperliquid_info,
)

INFO_URL = "https://api.hyperliquid.xyz/info"
WALLET_PATTERN = re.compile(r"^0x[0-9a-f]{40}$")
MAX_RESPONSE_BYTES = 2_000_000
MAX_ASSET_LENGTH = 100


@dataclass(frozen=True)
class PublicPosition:
    """One normalized public Hyperliquid perpetual position."""

    asset: str
    side: str
    size: Decimal
    entry_price: Decimal | None


@dataclass(frozen=True)
class AccountSnapshot:
    """Validated read-only account snapshot."""

    wallet: str
    positions: tuple[PublicPosition, ...]
    source_time_ms: int | None
    observed_at: datetime


def utc_now():
    """Observation time: PostgreSQL reference time (app.core.reference_clock).

    It becomes wallet_source_evidence.last_success_at, which other processes
    age. The Hyperliquid source time (source_time_ms) is kept as returned.
    """
    return reference_now()


def normalize_wallet(value):
    if not isinstance(value, str):
        raise ValueError("Wallet must be a string")
    wallet = value.strip().lower()
    if not WALLET_PATTERN.fullmatch(wallet):
        raise ValueError("Invalid Hyperliquid wallet address")
    return wallet


def decimal_or_error(value, field_name):
    if value is None or isinstance(value, bool):
        raise ValueError(f"Invalid {field_name}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid {field_name}") from exc
    if not result.is_finite():
        raise ValueError(f"Invalid {field_name}")
    return result


def optional_positive_decimal(value, field_name):
    if value is None:
        return None
    result = decimal_or_error(value, field_name)
    if result <= 0:
        raise ValueError(f"Invalid {field_name}")
    return result


def normalize_asset(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_ASSET_LENGTH:
        raise ValueError("Invalid position asset")
    return value.strip()


def normalize_asset_position(item):
    if not isinstance(item, dict) or not isinstance(item.get("position"), dict):
        raise ValueError("Invalid asset position")
    position = item["position"]
    asset = normalize_asset(position.get("coin"))
    signed_size = decimal_or_error(position.get("szi"), "position size")
    if signed_size == 0:
        return None
    entry_price = optional_positive_decimal(position.get("entryPx"), "entry price")
    return PublicPosition(asset, "LONG" if signed_size > 0 else "SHORT", abs(signed_size), entry_price)


def validate_source_time(payload):
    if "time" not in payload:
        return None
    value = payload["time"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Invalid Hyperliquid response time")
    return value


def parse_clearinghouse_state(wallet, payload):
    wallet = normalize_wallet(wallet)
    if not isinstance(payload, dict) or not isinstance(payload.get("assetPositions"), list):
        raise ValueError("Invalid clearinghouse response")
    source_time_ms = validate_source_time(payload)
    positions = []
    seen = set()
    for item in payload["assetPositions"]:
        position = normalize_asset_position(item)
        if position is None:
            continue
        if position.asset in seen:
            raise ValueError("Duplicate asset in Hyperliquid response")
        seen.add(position.asset)
        positions.append(position)
    positions.sort(key=lambda position: position.asset)
    return AccountSnapshot(wallet, tuple(positions), source_time_ms, utc_now())


def _retry_after_seconds(exc):
    raw = exc.headers.get("Retry-After") if getattr(exc, "headers", None) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


class HyperliquidHTTPError(RuntimeError):
    """Non-200 HTTP response from Hyperliquid (message kept stable)."""

    def __init__(self, code, retry_after_seconds=None):
        super().__init__(f"Hyperliquid HTTP {code}")
        self.code = code
        self.retry_after_seconds = retry_after_seconds


def post_info_request(request_body):
    """Make one bounded public request to Hyperliquid's read-only /info API.

    Every request first reserves its documented REST weight in the shared,
    durable budget (fail closed when the budget is missing or cannot be
    verified) and settles the response-size-dependent weight afterwards.
    The caller's work class comes from rate_limit_priority.request_priority().
    """
    reservation = admit_hyperliquid_info(request_body)
    try:
        payload = _send_info_request(request_body)
    except BaseException:
        settle_hyperliquid_failure(reservation)
        raise
    settle_hyperliquid_info(reservation, payload)
    return payload


def _send_info_request(request_body):
    request = Request(
        INFO_URL,
        data=json.dumps(request_body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            if getattr(response, "status", None) != 200:
                raise RuntimeError("Hyperliquid public info request failed")
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        retry_after = _retry_after_seconds(exc)
        if exc.code == 429:
            from app.services.rate_limit_priority import hyperliquid_limiter

            hyperliquid_limiter().note_throttle(retry_after)
        raise HyperliquidHTTPError(exc.code, retry_after) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("Hyperliquid public info unavailable") from exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise RuntimeError("Hyperliquid response too large")
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("Invalid Hyperliquid JSON") from exc


def fetch_account_snapshot(wallet):
    wallet = normalize_wallet(wallet)
    payload = post_info_request({"type": "clearinghouseState", "user": wallet})
    try:
        return parse_clearinghouse_state(wallet, payload)
    except ValueError as exc:
        raise RuntimeError(f"Invalid Hyperliquid account state: {exc}") from exc
