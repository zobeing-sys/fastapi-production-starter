"""Current Hyperliquid prices and execution constraints for Shadow decisions.

One public, read-only ``metaAndAssetCtxs`` request through the shared rate
budget. Markets that are not in the default perpetual universe have no price
here, so new risk on them is rejected. NO TRADING. NO SIGNING.
"""

from __future__ import annotations

from app.core.reference_clock import reference_now
from app.decision.evidence import MarketSnapshot
from app.services.asset_risk_market_evidence import parse_meta_and_asset_ctxs
from app.services.hyperliquid_account_state import post_info_request
from app.services.rate_limit_priority import MARKET_DATA, request_priority


def fetch_market_snapshot() -> MarketSnapshot:
    """Raises when the request is refused, fails or is malformed."""
    started_at = reference_now()  # before the request, so age is never understated
    with request_priority(MARKET_DATA):
        payload = post_info_request({"type": "metaAndAssetCtxs"})
    return MarketSnapshot(started_at, parse_meta_and_asset_ctxs(payload))
