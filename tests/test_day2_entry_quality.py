"""Day-2 B1 Entry Quality (T14). Pure. SHADOW ONLY."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.decision.entry_quality import GOOD, MOVED, TOO_LATE, classify
from app.decision.reasons import ENTRY_QUALITY_UNAVAILABLE


@pytest.mark.parametrize(
    ("current", "expected", "bps"),
    [
        ("100.30", GOOD, "30"),
        ("100.31", MOVED, "31"),
        ("101.00", MOVED, "100"),
        ("101.01", TOO_LATE, "101"),
        ("100.00", GOOD, "0"),
    ],
)
def test_long_entry_quality_boundaries(current: str, expected: str, bps: str) -> None:
    quality, adverse = classify("LONG", "100.00", current)
    assert quality == expected
    assert adverse == Decimal(bps)


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("99.70", GOOD),
        ("99.69", MOVED),
        ("99.00", MOVED),
        ("98.99", TOO_LATE),
    ],
)
def test_short_entry_quality_boundaries(current: str, expected: str) -> None:
    assert classify("SHORT", "100.00", current)[0] == expected


@pytest.mark.parametrize(
    ("direction", "current"), [("LONG", "95.00"), ("SHORT", "105.00")]
)
def test_favorable_move_is_good(direction: str, current: str) -> None:
    quality, adverse = classify(direction, "100.00", current)
    assert quality == GOOD
    assert adverse < 0


@pytest.mark.parametrize(
    ("source", "current", "direction"),
    [
        (None, "100", "LONG"),
        ("100", None, "LONG"),
        ("0", "100", "LONG"),
        ("100", "-1", "SHORT"),
        ("abc", "100", "LONG"),
        ("100", "100", "FLAT"),
        ("NaN", "100", "LONG"),
        (True, "100", "LONG"),
    ],
)
def test_missing_or_invalid_price_is_not_good(source, current, direction) -> None:
    assert classify(direction, source, current) == (ENTRY_QUALITY_UNAVAILABLE, None)
