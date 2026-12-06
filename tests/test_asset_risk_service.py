"""
FomoCopy 2D - Asset Risk Service Tests.

Unit tests only.
No live trading.
No funds movement.
"""

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.services.asset_registry_service import (
    get_mainnet_eligibility,
)
from app.services.asset_risk_service import (
    evaluate_risk,
    event_fingerprint,
    record_risk_warning,
)


def test_empty_evidence_is_unknown() -> None:
    result = evaluate_risk([])

    assert result["risk_state"] == "RISK_UNKNOWN"
    assert (
        result["coverage"]["status"]
        == "RISK_COVERAGE_INCOMPLETE"
    )


def test_info_does_not_certify_normal_risk() -> None:
    result = evaluate_risk(
        [
            {
                "category": "SPREAD_RISK",
                "severity": "INFO",
            }
        ]
    )

    assert result["risk_state"] == "RISK_UNKNOWN"


@pytest.mark.parametrize(
    ("severity", "expected"),
    [
        ("WARNING", "RISK_CAUTION"),
        ("HIGH", "RISK_HIGH"),
        ("CRITICAL", "RISK_BLOCKED"),
    ],
)
def test_severity_escalates_risk(
    severity: str,
    expected: str,
) -> None:
    result = evaluate_risk(
        [
            {
                "category": "LIQUIDITY_RISK",
                "severity": severity,
            }
        ]
    )

    assert result["risk_state"] == expected


def test_blocking_category_overrides_info() -> None:
    result = evaluate_risk(
        [
            {
                "category": "MARKET_SUSPENSION",
                "severity": "INFO",
            }
        ]
    )

    assert result["risk_state"] == "RISK_BLOCKED"


@pytest.mark.parametrize(
    "evidence",
    [
        None,
        {},
        [None],
        [{"category": "SPREAD_RISK"}],
    ],
)
def test_invalid_evidence_rejected(
    evidence: object,
) -> None:
    with pytest.raises(ValueError):
        evaluate_risk(evidence)


def test_fingerprint_is_deterministic() -> None:
    observed_at = datetime(
        2026, 12, 6, 8, 0, tzinfo=UTC
    )

    first = event_fingerprint(
        "asset-1",
        "SPREAD_RISK",
        "feed",
        "ref",
        observed_at,
    )

    second = event_fingerprint(
        "asset-1",
        "SPREAD_RISK",
        "feed",
        "ref",
        observed_at,
    )

    assert first == second
    assert len(first) == 64


def test_fingerprint_normalizes_timezones() -> None:
    observed_at = datetime(
        2026, 12, 6, 8, 0, tzinfo=UTC
    )

    shifted = observed_at.astimezone(
        timezone(timedelta(hours=1))
    )

    first = event_fingerprint(
        "asset-1",
        "SPREAD_RISK",
        "feed",
        "ref",
        observed_at,
    )

    second = event_fingerprint(
        "asset-1",
        "SPREAD_RISK",
        "feed",
        "ref",
        shifted,
    )

    assert first == second


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValueError):
        event_fingerprint(
            "asset-1",
            "SPREAD_RISK",
            "feed",
            "ref",
            datetime(2026, 12, 6),
        )


def test_warning_deduplication() -> None:
    session = MagicMock()
    previous = object()

    session.execute.return_value.scalar_one_or_none.return_value = (
        previous
    )

    asset = SimpleNamespace(
        id="asset-1",
        asset_symbol="BTC",
        risk_state="RISK_HIGH",
    )

    result = record_risk_warning(
        session,
        asset=asset,
        category="LIQUIDITY_RISK",
        severity="HIGH",
        source="feed",
        evidence_summary="Observed warning",
        observed_at=datetime(
            2026, 12, 6, tzinfo=UTC
        ),
    )

    assert result is previous
    session.add.assert_not_called()


def test_high_risk_is_not_downgraded() -> None:
    session = MagicMock()

    session.execute.return_value.scalar_one_or_none.return_value = (
        None
    )

    asset = SimpleNamespace(
        id="asset-1",
        asset_symbol="BTC",
        risk_state="RISK_HIGH",
        risk_categories=["LIQUIDITY_RISK"],
        last_risk_evaluated_at=None,
    )

    with patch(
        "app.services.asset_risk_service.AssetRiskEvent"
    ) as event_type:
        record_risk_warning(
            session,
            asset=asset,
            category="SPREAD_RISK",
            severity="INFO",
            source="feed",
            evidence_summary="Observation",
            observed_at=datetime(
                2026, 12, 6, tzinfo=UTC
            ),
        )

    assert asset.risk_state == "RISK_HIGH"

    assert (
        event_type.call_args.kwargs["new_risk_state"]
        == "RISK_HIGH"
    )


def test_trading_not_automatically_authorized() -> None:
    asset = SimpleNamespace(
        authorization_state="LIVE_ELIGIBLE",
        risk_state="RISK_UNKNOWN",
        risk_coverage={
            "status": "RISK_COVERAGE_INCOMPLETE"
        },
    )

    assert (
        get_mainnet_eligibility(asset)
        == "NOT_YET_AUTHORIZED"
    )
