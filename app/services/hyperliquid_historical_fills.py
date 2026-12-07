"""
FomoCopy V1 - Hyperliquid public account/fill reader.

Only public /info reads are performed. No signing, orders, or trading.
"""

import hashlib

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from app.services.hyperliquid_account_state import (
    INFO_URL,
    MAX_RESPONSE_BYTES,
    normalize_wallet,
    post_info_request,
)


def parse_user_fills(wallet: str, payload: object) -> list[dict]:
    """Validate and normalize public userFillsByTime response rows."""
    normalize_wallet(wallet)
    if not isinstance(payload, list):
        raise ValueError("Invalid Hyperliquid fills response")
    normalized = []
    seen = set()
    for row in payload:
        if not isinstance(row, dict):
            raise ValueError("Invalid Hyperliquid fill")
        asset = row.get("coin")
        side = row.get("side")
        identity = row.get("tid")
        timestamp = row.get("time")
        if not isinstance(asset, str) or not asset or len(asset) > 100:
            raise ValueError("Invalid Hyperliquid fill asset")
        if side not in ("B", "A"):
            raise ValueError("Invalid Hyperliquid fill side")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
            raise ValueError("Invalid Hyperliquid fill timestamp")
        try:
            size = Decimal(str(row.get("sz")))
            price = Decimal(str(row.get("px")))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("Invalid Hyperliquid fill amount") from exc
        if not size.is_finite() or size <= 0 or not price.is_finite() or price <= 0:
            raise ValueError("Invalid Hyperliquid fill amount")
        if identity is None:
            tx_hash = row.get("hash")
            if not isinstance(tx_hash, str) or not tx_hash:
                raise ValueError("Hyperliquid fill identity missing")
            identity = hashlib.sha256(
                f"{tx_hash}|{timestamp}|{asset}|{side}|{size}|{price}".encode()
            ).hexdigest()
        identity = str(identity)
        if not identity or len(identity) > 255:
            raise ValueError("Invalid Hyperliquid fill identity")
        if identity in seen:
            continue
        seen.add(identity)
        normalized.append({
            "identity": identity,
            "asset": asset,
            "side": side,
            "size": size,
            "price": price,
            "timestamp": datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc),
            "raw": row,
        })
    normalized.sort(key=lambda fill: (fill["timestamp"], fill["identity"]))
    return normalized


def fetch_user_fills(wallet: str, start_time_ms: int, end_time_ms: int | None = None) -> list[dict]:
    """Read wallet fills over the supported public Hyperliquid time range."""
    wallet = normalize_wallet(wallet)
    if isinstance(start_time_ms, bool) or not isinstance(start_time_ms, int) or start_time_ms < 0:
        raise ValueError("Invalid fill range start")
    body = {"type": "userFillsByTime", "user": wallet, "startTime": start_time_ms}
    if end_time_ms is not None:
        if isinstance(end_time_ms, bool) or not isinstance(end_time_ms, int) or end_time_ms < start_time_ms:
            raise ValueError("Invalid fill range end")
        body["endTime"] = end_time_ms
    return parse_user_fills(wallet, post_info_request(body))
