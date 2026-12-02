"""
FomoCopy V1 - Hyperliquid Public Account State Reader.

Reads public perpetual position state for one wallet.

READ ONLY.
NO SIGNING.
NO EXCHANGE ENDPOINT.
NO ORDERS.
NO DATABASE WRITES.
NO COPY TRADING.
"""

import json
import re

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


INFO_URL = "https://api.hyperliquid.xyz/info"

WALLET_PATTERN = re.compile(
    r"^0x[0-9a-f]{40}$"
)

MAX_RESPONSE_BYTES = 2_000_000


@dataclass(frozen=True)
class PublicPosition:
    """
    One normalized Hyperliquid perpetual position.

    size is absolute.

    Direction is carried by side.
    """

    asset: str
    side: str
    size: Decimal
    entry_price: Decimal | None


@dataclass(frozen=True)
class AccountSnapshot:
    """
    Read-only snapshot of one wallet.

    source_time_ms is Hyperliquid's response timestamp
    when supplied by the endpoint.
    """

    wallet: str
    positions: tuple[PublicPosition, ...]
    source_time_ms: int | None
    observed_at: datetime


def utc_now():
    return datetime.now(timezone.utc)


def normalize_wallet(value):
    if not isinstance(value, str):
        raise ValueError(
            "Wallet must be a string"
        )

    wallet = value.strip().lower()

    if not WALLET_PATTERN.fullmatch(wallet):
        raise ValueError(
            "Invalid Hyperliquid wallet address"
        )

    return wallet


def decimal_or_error(
    value,
    field_name,
):
    if value is None:
        raise ValueError(
            f"Missing {field_name}"
        )

    if isinstance(value, bool):
        raise ValueError(
            f"Invalid {field_name}"
        )

    try:
        result = Decimal(str(value))

    except (
        InvalidOperation,
        ValueError,
        TypeError,
    ) as exc:
        raise ValueError(
            f"Invalid {field_name}"
        ) from exc

    if not result.is_finite():
        raise ValueError(
            f"Invalid {field_name}"
        )

    return result


def optional_positive_decimal(
    value,
    field_name,
):
    if value is None:
        return None

    result = decimal_or_error(
        value,
        field_name,
    )

    if result <= 0:
        raise ValueError(
            f"Invalid {field_name}"
        )

    return result


def normalize_asset_position(item):
    """
    Normalize one assetPositions entry.

    Returns None for zero-size positions.
    """

    if not isinstance(item, dict):
        raise ValueError(
            "Invalid asset position"
        )

    position = item.get("position")

    if not isinstance(position, dict):
        raise ValueError(
            "Position payload missing"
        )

    asset = position.get("coin")

    if (
        not isinstance(asset, str)
        or not asset.strip()
    ):
        raise ValueError(
            "Invalid position asset"
        )

    signed_size = decimal_or_error(
        position.get("szi"),
        "position size",
    )

    if signed_size == 0:
        return None

    side = (
        "LONG"
        if signed_size > 0
        else "SHORT"
    )

    absolute_size = abs(signed_size)

    entry_price = optional_positive_decimal(
        position.get("entryPx"),
        "entry price",
    )

    return PublicPosition(
        asset=asset.strip(),
        side=side,
        size=absolute_size,
        entry_price=entry_price,
    )


def parse_clearinghouse_state(
    wallet,
    payload,
):
    """
    Convert one public Hyperliquid response into
    a deterministic account snapshot.
    """

    normalized_wallet = normalize_wallet(
        wallet
    )

    if not isinstance(payload, dict):
        raise ValueError(
            "Invalid clearinghouse response"
        )

    raw_positions = payload.get(
        "assetPositions"
    )

    if not isinstance(raw_positions, list):
        raise ValueError(
            "assetPositions missing"
        )

    positions = []

    for item in raw_positions:

        normalized = normalize_asset_position(
            item
        )

        if normalized is not None:
            positions.append(normalized)

    # Stable ordering makes two snapshots directly
    # comparable independent of response ordering.

    positions.sort(
        key=lambda position: position.asset
    )

    raw_time = payload.get("time")

    source_time_ms = None

    if raw_time is not None:

        if (
            isinstance(raw_time, bool)
            or not isinstance(raw_time, int)
            or raw_time < 0
        ):
            raise ValueError(
                "Invalid Hyperliquid response time"
            )

        source_time_ms = raw_time

    return AccountSnapshot(
        wallet=normalized_wallet,
        positions=tuple(positions),
        source_time_ms=source_time_ms,
        observed_at=utc_now(),
    )


def fetch_account_snapshot(
    wallet,
):
    """
    Perform one public Hyperliquid info request.

    No authentication or wallet signing is used.
    """

    normalized_wallet = normalize_wallet(
        wallet
    )

    request_body = {
        "type": "clearinghouseState",
        "user": normalized_wallet,
    }

    request = Request(
        INFO_URL,

        data=json.dumps(
            request_body
        ).encode("utf-8"),

        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },

        method="POST",
    )

    try:
        with urlopen(
            request,
            timeout=15,
        ) as response:

            if response.status != 200:
                raise RuntimeError(
                    "Hyperliquid account state "
                    "request failed"
                )

            body = response.read(
                MAX_RESPONSE_BYTES + 1
            )

    except HTTPError as exc:
        raise RuntimeError(
            f"Hyperliquid HTTP {exc.code}"
        ) from exc

    except (
        URLError,
        TimeoutError,
        OSError,
    ) as exc:
        raise RuntimeError(
            "Hyperliquid account state unavailable"
        ) from exc

    if len(body) > MAX_RESPONSE_BYTES:
        raise RuntimeError(
            "Hyperliquid response too large"
        )

    try:
        payload = json.loads(body)

    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "Invalid Hyperliquid JSON"
        ) from exc

    return parse_clearinghouse_state(
        normalized_wallet,
        payload,
    )
