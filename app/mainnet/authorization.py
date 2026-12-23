"""Trader and asset live authorization (Prompt 5 Sections 25-27).

FOLLOW is not enough: a Mainnet NEW OPEN needs the trader LIVE_AUTHORIZED,
the asset LIVE_AUTHORIZED and Asset Risk RISK_NORMAL. Every other asset is
SHADOW_ONLY, even when a live-authorized trader trades it.
"""

from __future__ import annotations

from sqlalchemy import text


def new_open_refusal(*, trader_status: str | None, asset_status: str | None,
                     asset_risk: str | None) -> str | None:
    if trader_status != "LIVE_AUTHORIZED":
        return "trader_not_live_authorized"
    if asset_status != "LIVE_AUTHORIZED":
        return "asset_shadow_only"
    if asset_risk != "RISK_NORMAL":
        return "asset_risk_not_normal"
    return None


def traders(connection, owner_id: str) -> list[dict]:
    return [dict(r) for r in connection.execute(text("""
        SELECT wallet_address, status, updated_at
        FROM mainnet_trader_authorizations WHERE owner_id = :o
        ORDER BY wallet_address
    """), {"o": owner_id}).mappings()]


def assets(connection) -> list[dict]:
    return [dict(r) for r in connection.execute(text("""
        SELECT asset, status, initial_candidate, updated_at
        FROM mainnet_asset_authorizations ORDER BY asset
    """)).mappings()]


def live_authorized_count(connection, owner_id: str) -> tuple[int, int]:
    trader_count = connection.execute(text(
        "SELECT count(*) FROM mainnet_trader_authorizations WHERE owner_id = :o "
        "AND status = 'LIVE_AUTHORIZED'"), {"o": owner_id}).scalar_one()
    asset_count = connection.execute(text(
        "SELECT count(*) FROM mainnet_asset_authorizations "
        "WHERE status = 'LIVE_AUTHORIZED'")).scalar_one()
    return trader_count, asset_count
