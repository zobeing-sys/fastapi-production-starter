"""Mirror the copied trader's leverage and margin mode on Testnet (lot 5b).

Owner decision (2026-12-22): a copied position uses the trader's own
leverage and margin mode, never a setting of ours. Before a mirrored entry:

1. the trader's current setting on the asset is read from the public
   Hyperliquid ``clearinghouseState`` (Mainnet, read-only, shared rate-limit
   budget). No open position or an unreadable answer means the setting is
   unknown: the entry is skipped, never sent with a guessed setting;
2. a setting above the Testnet asset's ``maxLeverage`` is refused (we never
   lower it);
3. the Testnet account's position on the asset is read. When one is open
   with another setting (another copied trader on the same asset), the entry
   is refused: changing it would override that trader's setting;
4. otherwise an ``updateLeverage`` action is signed and sent under the same
   gates as an order (``testnet_exchange.set_testnet_leverage``), then the
   order follows.

Exits never change the setting.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.execution.testnet_info import TestnetInfoError, post_testnet_info
from app.services.hyperliquid_account_state import post_info_request
from app.services.rate_limit_priority import (
    SOURCE_MONITORING,
    RateLimitDenied,
    request_priority,
)

MAX_LEVERAGE = 200


class LeverageUnavailable(RuntimeError):
    """A setting could not be read; ``reason`` says which one."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class LeverageSetting:
    value: int
    is_cross: bool

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) \
                or not 1 <= self.value <= MAX_LEVERAGE:
            raise ValueError("Invalid leverage")

    def describe(self) -> dict[str, Any]:
        return {"leverage": self.value,
                "margin_mode": "cross" if self.is_cross else "isolated"}


def parse_leverage(position: object) -> LeverageSetting | None:
    """The ``leverage`` object of one clearinghouse position, or None."""
    raw = position.get("leverage") if isinstance(position, dict) else None
    if not isinstance(raw, dict):
        return None
    kind, value = raw.get("type"), raw.get("value")
    if kind not in ("cross", "isolated"):
        return None
    try:
        return LeverageSetting(value=value, is_cross=kind == "cross")
    except ValueError:
        return None


def _position(payload: object, asset: str) -> dict | None:
    positions = payload.get("assetPositions") if isinstance(payload, dict) else None
    if not isinstance(positions, list):
        raise ValueError("Invalid clearinghouse response")
    wanted = asset.strip().upper()
    for entry in positions:
        position = entry.get("position") if isinstance(entry, dict) else None
        if not isinstance(position, dict):
            raise ValueError("Invalid clearinghouse response")
        if str(position.get("coin", "")).upper() == wanted:
            return position
    return None


def trader_leverage(wallet: str, asset: str, *, info=None) -> LeverageSetting:
    """The trader's current setting on ``asset`` (Mainnet, public read)."""
    info = info or post_info_request
    try:
        with request_priority(SOURCE_MONITORING):
            payload = info({"type": "clearinghouseState", "user": wallet})
        position = _position(payload, asset)
    except RateLimitDenied as exc:
        raise LeverageUnavailable("trader_leverage_unavailable") from exc
    except Exception as exc:  # noqa: BLE001 - any failure leaves it unknown
        raise LeverageUnavailable("trader_leverage_unavailable") from exc
    setting = parse_leverage(position)
    if setting is None:
        raise LeverageUnavailable("trader_leverage_unavailable")
    return setting


def testnet_max_leverage(asset: str, *, transport=None) -> int:
    try:
        meta = post_testnet_info({"type": "meta"}, transport=transport)
    except TestnetInfoError as exc:
        raise LeverageUnavailable("market_data_unavailable") from exc
    universe = meta.get("universe") if isinstance(meta, dict) else None
    if isinstance(universe, list):
        for entry in universe:
            if isinstance(entry, dict) and \
                    str(entry.get("name", "")).upper() == asset.strip().upper():
                value = entry.get("maxLeverage")
                if isinstance(value, int) and not isinstance(value, bool) \
                        and value >= 1:
                    return value
    raise LeverageUnavailable("market_data_unavailable")


def testnet_position_leverage(master: str, asset: str, *,
                              transport=None) -> LeverageSetting | None:
    """The Testnet account's setting on ``asset`` while a position is open;
    None when flat (the exchange then shows no setting)."""
    try:
        payload = post_testnet_info({"type": "clearinghouseState", "user": master},
                                    transport=transport)
        position = _position(payload, asset)
    except (TestnetInfoError, ValueError) as exc:
        raise LeverageUnavailable("position_unavailable") from exc
    if position is None:
        return None
    try:
        size = float(position.get("szi"))
    except (TypeError, ValueError) as exc:
        raise LeverageUnavailable("position_unavailable") from exc
    if size == 0:
        return None
    setting = parse_leverage(position)
    if setting is None:
        raise LeverageUnavailable("position_unavailable")
    return setting


def update_leverage_action(asset_index: int, setting: LeverageSetting) -> dict:
    """The Hyperliquid ``updateLeverage`` action (key order is signed)."""
    if isinstance(asset_index, bool) or not isinstance(asset_index, int) \
            or asset_index < 0:
        raise ValueError("Invalid asset index")
    return {"type": "updateLeverage", "asset": asset_index,
            "isCross": setting.is_cross, "leverage": setting.value}
