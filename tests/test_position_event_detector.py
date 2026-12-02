"""
Deterministic tests for FomoCopy position lifecycle detection.

NO NETWORK.
NO DATABASE.
NO NANSEN.
NO HYPERLIQUID REQUEST.
NO TRADING.
"""

from decimal import Decimal

import pytest

from app.services.position_event_detector import (
    PositionState,
    detect_position_event,
    normalize_position,
)


def position(
    side: str,
    size: str,
    entry_price: str = "100",
):
    return normalize_position(
        side=side,
        size=size,
        entry_price=entry_price,
    )


# ============================================================
# CORE LIFECYCLE
# ============================================================


def test_open():
    previous = None

    current = position(
        "LONG",
        "2",
        "100",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "OPEN"

    assert event.previous_side is None
    assert event.current_side == "LONG"

    assert event.previous_size == Decimal("0")
    assert event.current_size == Decimal("2")

    assert event.previous_entry_price is None
    assert event.current_entry_price == Decimal("100")


def test_increase():
    previous = position(
        "LONG",
        "2",
        "100",
    )

    current = position(
        "LONG",
        "3",
        "105",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "INCREASE"

    assert event.previous_side == "LONG"
    assert event.current_side == "LONG"

    assert event.previous_size == Decimal("2")
    assert event.current_size == Decimal("3")


def test_reduce():
    previous = position(
        "LONG",
        "3",
        "100",
    )

    current = position(
        "LONG",
        "1",
        "100",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "REDUCE"

    assert event.previous_size == Decimal("3")
    assert event.current_size == Decimal("1")


def test_full_close():
    previous = position(
        "LONG",
        "1",
        "100",
    )

    current = None

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "FULL_CLOSE"

    assert event.previous_side == "LONG"
    assert event.current_side is None

    assert event.previous_size == Decimal("1")
    assert event.current_size == Decimal("0")


def test_reversal():
    previous = position(
        "LONG",
        "1",
        "100",
    )

    current = position(
        "SHORT",
        "1",
        "110",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "REVERSAL"

    assert event.previous_side == "LONG"
    assert event.current_side == "SHORT"

    assert event.previous_size == Decimal("1")
    assert event.current_size == Decimal("1")


def test_same_position_produces_no_event():
    previous = position(
        "LONG",
        "1",
        "100",
    )

    current = position(
        "LONG",
        "1",
        "100",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is None


# ============================================================
# IMPORTANT EDGE CASES
# ============================================================


def test_entry_price_only_change_produces_no_event():
    previous = position(
        "LONG",
        "1",
        "100",
    )

    current = position(
        "LONG",
        "1",
        "105",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is None


def test_short_increase():
    previous = position(
        "SHORT",
        "2",
        "100",
    )

    current = position(
        "SHORT",
        "4",
        "95",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "INCREASE"

    assert event.previous_side == "SHORT"
    assert event.current_side == "SHORT"

    assert event.previous_size == Decimal("2")
    assert event.current_size == Decimal("4")


def test_short_reduce():
    previous = position(
        "SHORT",
        "4",
        "100",
    )

    current = position(
        "SHORT",
        "2",
        "105",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "REDUCE"

    assert event.previous_size == Decimal("4")
    assert event.current_size == Decimal("2")


def test_short_to_long_reversal():
    previous = position(
        "SHORT",
        "2",
        "100",
    )

    current = position(
        "LONG",
        "3",
        "90",
    )

    event = detect_position_event(
        previous,
        current,
    )

    assert event is not None
    assert event.event_type == "REVERSAL"

    assert event.previous_side == "SHORT"
    assert event.current_side == "LONG"


def test_none_to_none_produces_no_event():
    assert detect_position_event(
        None,
        None,
    ) is None


# ============================================================
# NORMALIZATION
# ============================================================


def test_zero_size_means_no_position():
    normalized = normalize_position(
        side="LONG",
        size="0",
        entry_price="100",
    )

    assert normalized is None


def test_decimal_normalization_is_exact():
    normalized = position(
        "LONG",
        "0.123456789123456789",
        "1234.56789123456789",
    )

    assert normalized is not None

    assert normalized.size == Decimal(
        "0.123456789123456789"
    )

    assert normalized.entry_price == Decimal(
        "1234.56789123456789"
    )


@pytest.mark.parametrize(
    "invalid_size",
    [
        "-1",
        "not-a-number",
        float("nan"),
        float("inf"),
        True,
        None,
    ],
)
def test_invalid_size_is_rejected(
    invalid_size,
):
    with pytest.raises(ValueError):
        normalize_position(
            side="LONG",
            size=invalid_size,
            entry_price="100",
        )


@pytest.mark.parametrize(
    "invalid_side",
    [
        "BUY",
        "SELL",
        "long",
        "short",
        "",
        None,
    ],
)
def test_invalid_active_side_is_rejected(
    invalid_side,
):
    with pytest.raises(ValueError):
        normalize_position(
            side=invalid_side,
            size="1",
            entry_price="100",
        )


@pytest.mark.parametrize(
    "invalid_price",
    [
        "-1",
        "not-a-number",
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_entry_price_is_rejected(
    invalid_price,
):
    with pytest.raises(ValueError):
        normalize_position(
            side="LONG",
            size="1",
            entry_price=invalid_price,
        )
