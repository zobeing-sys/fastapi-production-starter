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

    session.execute.return_value.scalar_one_or_none.return_value = None

    asset = SimpleNamespace(
        id="asset-1",
        asset_symbol="BTC",
        risk_state="RISK_HIGH",
        risk_categories=["LIQUIDITY_RISK"],
        last_risk_evaluated_at=None,
    )

    with patch(
        "app.services.asset_risk_service.AssetRiskEvent.__init__",
        return_value=None,
    ) as constructor:
        record_risk_warning(
            session,
            asset=asset,
            category="SPREAD_RISK",
            severity="INFO",
            source="feed",
            evidence_summary="Observation",
            observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        )

    assert asset.risk_state == "RISK_HIGH"
    assert constructor.call_args.kwargs["new_risk_state"] == "RISK_HIGH"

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


# ==================================================
# DAY-1 REMEDIATION: INFO MUST NEVER PROMOTE RISK
# ==================================================

from app.services.asset_risk_policy import (  # noqa: E402
    CRITICAL_CHECK_NAMES,
    coverage_level,
)
from app.services.asset_risk_service import (  # noqa: E402
    CRITICAL_COVERAGE_CATEGORIES,
    LEVELS,
    submit_signed_review,
    warning_target_state,
)


def test_info_severity_maps_to_no_risk_state() -> None:
    assert LEVELS["INFO"] is None
    assert "RISK_NORMAL" not in LEVELS.values()


@pytest.mark.parametrize(
    "current",
    [
        "RISK_UNKNOWN",
        "RISK_NORMAL",
        "RISK_CAUTION",
        "RISK_HIGH",
        "RISK_BLOCKED",
    ],
)
def test_info_never_changes_risk_state(current: str) -> None:
    assert (
        warning_target_state(current, "SPREAD_RISK", "INFO")
        == current
    )


def test_info_in_blocking_category_still_blocks() -> None:
    assert (
        warning_target_state(
            "RISK_UNKNOWN", "MARKET_SUSPENSION", "INFO"
        )
        == "RISK_BLOCKED"
    )


def test_info_warning_keeps_unknown_asset_unknown() -> None:
    session = MagicMock()
    session.execute.return_value.scalar_one_or_none.return_value = None

    asset = SimpleNamespace(
        id="asset-1",
        asset_symbol="BTC",
        risk_state="RISK_UNKNOWN",
        risk_categories=[],
        last_risk_evaluated_at=None,
    )

    with patch(
        "app.services.asset_risk_service.AssetRiskEvent.__init__",
        return_value=None,
    ) as constructor:
        record_risk_warning(
            session,
            asset=asset,
            category="SPREAD_RISK",
            severity="INFO",
            source="feed",
            evidence_summary="Observation",
            observed_at=datetime(2026, 12, 6, tzinfo=UTC),
        )

    assert asset.risk_state == "RISK_UNKNOWN"
    kwargs = constructor.call_args.kwargs
    assert kwargs["previous_risk_state"] == "RISK_UNKNOWN"
    assert kwargs["new_risk_state"] == "RISK_UNKNOWN"
    session.refresh.assert_called_with(asset, with_for_update=True)


def test_critical_coverage_is_the_reviewed_subset() -> None:
    # Hans's minimum critical set (asset identity, market availability,
    # suspension, price integrity, liquidity, depth, spread, execution
    # feasibility) maps to these seven categories; the other nine stay
    # visible but do not block a reviewed certification.
    assert set(CRITICAL_COVERAGE_CATEGORIES) == {
        "UNVERIFIED_ASSET", "MARKET_SUSPENSION", "PRICE_INTEGRITY_RISK",
        "LIQUIDITY_RISK", "MARKET_DEPTH_RISK", "SPREAD_RISK", "SLIPPAGE_RISK",
    }
    assert set(CRITICAL_CHECK_NAMES) == {
        "ASSET_IDENTITY", "MARKET_AVAILABILITY", "MARKET_SUSPENSION",
        "PRICE_INTEGRITY", "LIQUIDITY", "ORDER_BOOK_DEPTH", "SPREAD",
        "EXECUTION_FEASIBILITY",
    }


def test_certification_api_has_no_caller_supplied_evidence() -> None:
    import inspect

    params = inspect.signature(submit_signed_review).parameters
    # Only a signed request: no caller evidence, clock or policy.
    assert list(params) == ["factory", "request"]


def test_coverage_level_vocabulary() -> None:
    from app.models.asset_registry import RISK_CATEGORIES

    all_verified = {c: "VERIFIED" for c in RISK_CATEGORIES}
    assert coverage_level(all_verified) == "SUPPORTED"
    critical_only = {c: "VERIFIED" for c in CRITICAL_COVERAGE_CATEGORIES}
    assert coverage_level(critical_only) == "PARTIALLY_SUPPORTED"
    missing_critical = dict(critical_only, SPREAD_RISK="NOT_AVAILABLE")
    assert coverage_level(missing_critical) == "NOT_AVAILABLE"
    assert coverage_level({}) == "NOT_AVAILABLE"


def test_manipulation_warning_is_a_hard_flag() -> None:
    assert warning_target_state(
        "RISK_NORMAL", "MARKET_MANIPULATION_RISK", "WARNING") == "RISK_HIGH"
    assert warning_target_state(
        "RISK_UNKNOWN", "MARKET_MANIPULATION_RISK", "INFO") == "RISK_UNKNOWN"


def test_policy_overrides_are_validated() -> None:
    from app.services.asset_risk_policy import AssetRiskPolicy, load_policy

    assert load_policy({}) == AssetRiskPolicy()
    spread = {"FOMOCOPY_ASSET_RISK_MAX_SPREAD_BPS": "30"}
    assert load_policy(spread).max_spread_bps == 30
    negative = {"FOMOCOPY_ASSET_RISK_MAX_SPREAD_BPS": "-1"}
    assert load_policy(negative) == AssetRiskPolicy()
    # Soft threshold above hard threshold: defaults, never a looser policy.
    assert load_policy({
        "FOMOCOPY_ASSET_RISK_PRICE_DIVERGENCE_SOFT_BPS": "900",
    }) == AssetRiskPolicy()
