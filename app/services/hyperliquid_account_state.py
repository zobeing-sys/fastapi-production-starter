"""
FomoCopy V1 - Hyperliquid Public Account State Reader.

Reads public perpetual position state for one wallet.

A snapshot is returned ONLY when the entire response
passes validation.

A malformed or incomplete response must never be
converted into an empty-position snapshot.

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
MAX_ASSET_LENGTH = 100


@dataclass(frozen=True)
class PublicPosition:
    """
    One normalized Hyperliquid perpetual position.

    size is absolute.
    Direction is represented by side.
    """

    asset: str
    side: str
    size: Decimal
    entry_price: Decimal | None


@dataclass(frozen=True)
class AccountSnapshot:
    """
    Fully validated read-only account snapshot.

    positions=() is meaningful:

    it means the upstream response was structurally
    valid and contained no non-zero positions.

    It must never be used to represent a parsing or
    connectivity failure.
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
        result = Decimal(
            str(value)
        )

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


def normalize_asset(
    value,
):

    if not isinstance(value, str):
        raise ValueError(
            "Invalid position asset"
        )

    asset = value.strip()

    if (
        not asset
        or len(asset) > MAX_ASSET_LENGTH
    ):
        raise ValueError(
            "Invalid position asset"
        )

    return asset


def normalize_asset_position(
    item,
):
    """
    Normalize one assetPositions entry.

    Returns None only when the entry itself is valid
    and explicitly represents a zero-size position.

    Malformed entries raise ValueError.
    """

    if not isinstance(item, dict):
        raise ValueError(
            "Invalid asset position"
        )

    if "position" not in item:
        raise ValueError(
            "Position payload missing"
        )

    position = item["position"]

    if not isinstance(position, dict):
        raise ValueError(
            "Invalid position payload"
        )

    asset = normalize_asset(
        position.get("coin")
    )

    signed_size = decimal_or_error(
        position.get("szi"),
        "position size",
    )

    # A valid explicit zero position can be ignored.
    if signed_size == 0:
        return None

    side = (
        "LONG"
        if signed_size > 0
        else "SHORT"
    )

    absolute_size = abs(
        signed_size
    )

    entry_price = optional_positive_decimal(
        position.get("entryPx"),
        "entry price",
    )

    return PublicPosition(
        asset=asset,
        side=side,
        size=absolute_size,
        entry_price=entry_price,
    )


def validate_source_time(
    payload,
):

    if "time" not in payload:
        return None

    raw_time = payload["time"]

    if (
        isinstance(raw_time, bool)
        or not isinstance(raw_time, int)
        or raw_time < 0
    ):
        raise ValueError(
            "Invalid Hyperliquid response time"
        )

    return raw_time


def parse_clearinghouse_state(
    wallet,
    payload,
):
    """
    Convert one COMPLETE validated Hyperliquid response
    into a deterministic AccountSnapshot.

    Critical distinction:

    valid response + assetPositions=[]
        -> valid empty snapshot

    missing/malformed assetPositions
        -> ValueError

    duplicated assets
        -> ValueError

    No malformed response becomes positions=().
    """

    normalized_wallet = normalize_wallet(
        wallet
    )

    if not isinstance(payload, dict):
        raise ValueError(
            "Invalid clearinghouse response"
        )

    if "assetPositions" not in payload:
        raise ValueError(
            "assetPositions missing"
        )

    raw_positions = payload[
        "assetPositions"
    ]

    if not isinstance(raw_positions, list):
        raise ValueError(
            "assetPositions must be a list"
        )

    source_time_ms = validate_source_time(
        payload
    )

    positions = []
    seen_assets = set()

    for item in raw_positions:

        normalized = normalize_asset_position(
            item
        )

        if normalized is None:
            # Valid explicit zero-size entry.
            continue

        if normalized.asset in seen_assets:
            raise ValueError(
                "Duplicate asset in Hyperliquid response"
            )

        seen_assets.add(
            normalized.asset
        )

        positions.append(
            normalized
        )

    # Stable ordering prevents response ordering from
    # producing a false account-state difference.

    positions.sort(
        key=lambda position: (
            position.asset
        )
    )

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
    Perform exactly one public Hyperliquid /info request.

    No API key.
    No wallet signing.
    No /exchange endpoint.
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

            status = getattr(
                response,
                "status",
                None,
            )

            if status != 200:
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

        payload = json.loads(
            body
        )

    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
    ) as exc:

        raise RuntimeError(
            "Invalid Hyperliquid JSON"
        ) from exc

    try:

        return parse_clearinghouse_state(
            normalized_wallet,
            payload,
        )

    except ValueError as exc:

        # Parsing failure is intentionally surfaced
        # as a failed upstream snapshot read.
        #
        # The caller must NOT replace its baseline
        # or create FULL_CLOSE events.

        raise RuntimeError(
            f"Invalid Hyperliquid account state: {exc}"
        ) from exc
