"""
Test helpers for Prompt 3 / Day-2 batch B1 (SHADOW only).

Synthetic coins below are labelled ``_T``: their marks, ``szDecimals`` and
``maxLeverage`` are test values, not authoritative exchange data.

`purge_day2_rows` is a TEST-ONLY cleanup. The Day-2 tables are append-only,
so it bypasses the triggers with ``SET LOCAL session_replication_role =
replica`` (superuser test database only), exactly like
``tests/asset_risk_review_helpers.purge_asset_risk_rows``. It never deletes
the real ``policy_versions`` rows of the current code.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text

from app.decision.capital import CapitalConfigInput, derive
from app.decision.order_sizing import constraints_from_meta
from app.decision.policy import CURRENT_POLICIES
from app.decision.risk_engine import RiskInput
from app.services.asset_risk_market_evidence import parse_meta_and_asset_ctxs
from tests.asset_risk_review_helpers import fixture_meta
from tests.evidence_helpers import random_wallet

SOURCE_NORMALIZATION_VERSION = "test-source-normalization-v1"
HL_PERP_MIN_NOTIONAL = Decimal("10")  # Hyperliquid perps venue minimum (policy)

SETUPS = {
    "100-STANDARD_10-10": ("100.00", "STANDARD_10", 10),
    "100-CUSTOM-8": ("100.00", "CUSTOM", 8),
    "500-STANDARD_10-10": ("500.00", "STANDARD_10", 10),
    "1000-STANDARD_10-10": ("1000.00", "STANDARD_10", 10),
}
# atc, units -> base_unit, reserve, normal_capacity, fallback_max, max_positions
EXPECTED_DERIVATION = {
    "100-STANDARD_10-10": ("10.00", "10.00", "90.00", "25.00", 3),
    "100-CUSTOM-8": ("12.50", "12.50", "87.50", "25.00", 3),
    "500-STANDARD_10-10": ("50.00", "50.00", "450.00", "125.00", 3),
    "1000-STANDARD_10-10": ("100.00", "100.00", "900.00", "250.00", 3),
}
SYNTHETIC_COINS = {
    "BTC_T": ("97000", 5, 40),
    "ETH_T": ("3500", 4, 25),
    "SOL_T": ("150", 2, 20),
    "LOWLEV_T": ("10", 1, 2),
}


def capital_config(
    atc: str = "100.00",
    mode: str = "STANDARD_10",
    units: int = 10,
    profile: str = "BEST_OPPORTUNITIES_ONLY",
) -> CapitalConfigInput:
    return CapitalConfigInput(Decimal(atc), mode, units, profile)


def setup_config(setup_id: str) -> CapitalConfigInput:
    atc, mode, units = SETUPS[setup_id]
    return capital_config(atc, mode, units)


def snapshot(setup_id: str = "100-STANDARD_10-10"):
    return derive(setup_config(setup_id))


def risk_input(setup_id: str = "100-STANDARD_10-10", **overrides: Any) -> RiskInput:
    """Defaults always PASS: $100 / 10 units, OPEN, target $10.00."""
    values: dict[str, Any] = {
        "capital": snapshot(setup_id),
        "action": "OPEN",
        "target_notional": Decimal("10.00"),
        "min_executable_notional": HL_PERP_MIN_NOTIONAL,
    }
    values.update(overrides)
    return RiskInput(**values)


def meta_entry(
    coin: str,
    mark: str | None = None,
    sz_decimals: int | None = None,
    max_leverage: int | None = None,
) -> dict:
    default_mark, default_sz, default_lev = SYNTHETIC_COINS[coin]
    payload = fixture_meta(
        coin,
        mark=mark or default_mark,
        szDecimals=default_sz if sz_decimals is None else sz_decimals,
        maxLeverage=default_lev if max_leverage is None else max_leverage,
    )
    return parse_meta_and_asset_ctxs(payload)[coin][0]


def constraints(
    coin: str,
    mark: str | None = None,
    sz_decimals: int | None = None,
    max_leverage: int | None = None,
    policy=None,
):
    return constraints_from_meta(
        meta_entry(coin, mark, sz_decimals, max_leverage), policy=policy
    )


def new_owner_id() -> str:
    return "test-day2-" + uuid4().hex[:12]


def insert_source_event(
    connection,
    *,
    event_type: str = "OPEN",
    asset: str = "BTC",
    source_event_at: datetime | None = None,
) -> tuple[UUID, str]:
    """One real trader_position_events row (and its candidate)."""
    wallet = random_wallet()
    candidate_id = connection.execute(
        text("""
        INSERT INTO trader_candidates (id, wallet_address, source, display_label)
        VALUES (gen_random_uuid(), :wallet, 'day2_test', 'Day-2 test')
        RETURNING id
    """),
        {"wallet": wallet},
    ).scalar_one()
    now = datetime.now(UTC)
    event_id = connection.execute(
        text("""
        INSERT INTO trader_position_events
            (id, trader_candidate_id, wallet_address, asset, event_type,
             current_side, current_size, source, source_event_at, observed_at,
             deduplication_key, raw_evidence, processing_status)
        VALUES (gen_random_uuid(), :cid, :wallet, :asset, :etype, 'LONG', 1,
                'day2_test', :t0, :t1, :dedup, CAST('{}' AS jsonb), 'APPLIED')
        RETURNING id
    """),
        {
            "cid": candidate_id,
            "wallet": wallet,
            "asset": asset,
            "etype": event_type,
            "t0": source_event_at or now,
            "t1": now,
            "dedup": f"day2-test-{uuid4().hex}",
        },
    ).scalar_one()
    return event_id, wallet


def intent_fields(
    *,
    source_event_id,
    source_wallet,
    capital_configuration_id,
    capital,
    **overrides: Any,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    fields: dict[str, Any] = {
        "source_event_id": source_event_id,
        "source_wallet": source_wallet,
        "capital_configuration_id": capital_configuration_id,
        "asset": "BTC",
        "direction": "LONG",
        "normalized_event_type": "OPEN",
        "requested_notional": capital.base_unit,
        "base_unit": capital.base_unit,
        "fallback_maximum": capital.fallback_maximum,
        "asset_risk_state": "RISK_NORMAL",
        "signal_status": "LIVE",
        "t0_source_event_at": now,
        "t1_detected_at": now,
        "t2_decided_at": now,
        "source_normalization_version": SOURCE_NORMALIZATION_VERSION,
        "auto_profile": capital.auto_profile,
        "entry_quality": "GOOD",
    }
    fields.update(overrides)
    return fields


def purge_day2_rows(engine, *, owner_ids=(), event_ids=(), policy_versions=()) -> None:
    """TEST-ONLY: remove Day-2 rows a test created (see module docstring)."""
    protected = {policy.version for policy in CURRENT_POLICIES}
    if protected & set(policy_versions):
        raise ValueError("Refusing to purge the current code's policy rows")
    owners, events = list(owner_ids), [str(e) for e in event_ids]
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        intents = [
            str(row[0])
            for row in connection.execute(
                text("""
            SELECT i.execution_intent_id FROM execution_intents i
            LEFT JOIN capital_configurations c ON c.id = i.capital_configuration_id
            WHERE c.owner_id = ANY(:o) OR i.source_event_id::text = ANY(:e)
        """),
                {"o": owners, "e": events},
            )
        ]
        connection.execute(
            text("DELETE FROM audit_events WHERE target = ANY(:t)"),
            {"t": [f"execution_intent:{i}" for i in intents]},
        )
        connection.execute(
            text(
                "DELETE FROM execution_intents "
                "WHERE execution_intent_id::text = ANY(:i)"
            ),
            {"i": intents},
        )
        connection.execute(
            text("DELETE FROM capital_configurations WHERE owner_id = ANY(:o)"),
            {"o": owners},
        )
        connection.execute(
            text("DELETE FROM policy_versions WHERE policy_version = ANY(:v)"),
            {"v": list(policy_versions)},
        )
        wallets = [
            row[0]
            for row in connection.execute(
                text(
                    "SELECT wallet_address FROM trader_position_events "
                    "WHERE id::text = ANY(:e)"
                ),
                {"e": events},
            )
        ]
        connection.execute(
            text("DELETE FROM trader_position_events WHERE id::text = ANY(:e)"),
            {"e": events},
        )
        connection.execute(
            text("DELETE FROM trader_candidates WHERE wallet_address = ANY(:w)"),
            {"w": wallets},
        )
