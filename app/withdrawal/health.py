"""Withdrawal health (Prompt 6 Section 57). Read-only.

HEALTHY needs a PRODUCTION_VALIDATED route and, for a fiat route, an
APPROVED provider; until then the state is UNAVAILABLE with the reasons, and
the WITHDRAW screen shows them instead of a button that cannot work. This
foundation has no transfer code, so ``can_move_funds`` is always False here.
"""

from __future__ import annotations

from sqlalchemy import text


def withdrawal_health(connection) -> dict:
    providers = connection.execute(text(
        "SELECT provider, state, funding_model FROM offramp_providers "
        "ORDER BY provider")).mappings().all()
    routes = connection.execute(text("""
        SELECT r.settlement_asset, r.source_network, r.destination_network,
               r.destination_type, r.provider, r.state, p.state AS provider_state
        FROM provider_routes r
        LEFT JOIN offramp_providers p ON p.provider = r.provider
        ORDER BY r.destination_type, r.provider NULLS FIRST
    """)).mappings().all()
    wallets = connection.execute(text("""
        SELECT state, count(*) AS n FROM beneficiaries
        WHERE destination_type = 'OWNER_WALLET' AND state <> 'DISABLED'
        GROUP BY state
    """)).all()
    wallet_states = {w.state: w.n for w in wallets}
    review = connection.execute(text(
        "SELECT count(*) FROM withdrawals WHERE status IN "
        "('REQUIRES_REVIEW','STATUS_UNKNOWN')")).scalar_one()
    usable = [r for r in routes if r["state"] == "PRODUCTION_VALIDATED" and (
        r["destination_type"] == "OWNER_WALLET"
        or r["provider_state"] == "APPROVED")]
    reasons = []
    if not routes:
        reasons.append("no_route_registered")
    elif not usable:
        reasons.append("no_production_validated_route")
    if not wallet_states.get("VERIFIED"):
        reasons.append("no_verified_owner_wallet")
    if not any(p["state"] == "APPROVED" for p in providers):
        reasons.append("no_approved_offramp_provider")
    reasons.append("withdrawal_execution_not_built")
    return {
        "state": "UNAVAILABLE",
        "can_move_funds": False,
        "reasons": reasons,
        "withdrawals_requiring_review": review,
        "owner_wallet_withdrawal": "UNAVAILABLE",
        "owner_wallets": wallet_states,
        "fiat_payout": "UNAVAILABLE",
        "providers": [dict(p) for p in providers],
        "routes": [dict(r) for r in routes],
    }
