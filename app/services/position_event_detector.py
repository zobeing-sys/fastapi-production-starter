"""
FomoCopy V1 - Deterministic Position Event Detector.

Pure comparison logic only.

INPUT:
previous position state
current position state

OUTPUT:
OPEN
INCREASE
REDUCE
FULL_CLOSE
REVERSAL
or None

NO NETWORK.
NO DATABASE WRITE.
NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal


# Version of the lifecycle normalization rules in this module. Persisted on
# every source event so a later rule change never silently rewrites how a
# historical event was classified (Prompt 2C section 14). Bump it whenever
# detect_position_event's classification changes.
SOURCE_NORMALIZATION_VERSION = "hl-position-lifecycle-v1"

PositionSide = Literal["LONG", "SHORT"]

EventType = Literal[
    "OPEN",
    "INCREASE",
    "REDUCE",
    "FULL_CLOSE",
    "REVERSAL",
]


@dataclass(frozen=True)
class PositionState:
    """
    Normalized position state for one asset.

    size is always absolute and non-negative.

    Direction is represented only by side.
    """

    side: PositionSide
    size: Decimal
    entry_price: Decimal | None = None


@dataclass(frozen=True)
class PositionEvent:
    """
    Deterministic result of comparing two position states.
    """

    event_type: EventType

    previous_side: PositionSide | None
    current_side: PositionSide | None

    previous_size: Decimal
    current_size: Decimal

    previous_entry_price: Decimal | None
    current_entry_price: Decimal | None


def decimal_value(
    value,
) -> Decimal | None:
    """
    Convert supported numeric input to Decimal.

    Invalid, non-finite or negative values are rejected.
    """

    if value is None:
        return None

    if isinstance(value, bool):
        return None

    try:
        result = Decimal(str(value))

    except (
        InvalidOperation,
        ValueError,
        TypeError,
    ):
        return None

    if not result.is_finite():
        return None

    if result < 0:
        return None

    return result


def normalize_position(
    side,
    size,
    entry_price=None,
) -> PositionState | None:
    """
    Normalize one raw position.

    Zero size means no position.

    Returns None when there is no open position.

    Raises ValueError for malformed active positions.
    """

    normalized_size = decimal_value(size)

    if normalized_size is None:
        raise ValueError(
            "Invalid position size"
        )

    if normalized_size == 0:
        return None

    if side not in (
        "LONG",
        "SHORT",
    ):
        raise ValueError(
            "Invalid active position side"
        )

    normalized_entry = None

    if entry_price is not None:

        normalized_entry = decimal_value(
            entry_price
        )

        if normalized_entry is None:
            raise ValueError(
                "Invalid entry price"
            )

    return PositionState(
        side=side,
        size=normalized_size,
        entry_price=normalized_entry,
    )


def detect_position_event(
    previous: PositionState | None,
    current: PositionState | None,
) -> PositionEvent | None:
    """
    Compare previous and current state.

    Deterministic transition rules:

    None -> position:
        OPEN

    position -> None:
        FULL_CLOSE

    same side, larger size:
        INCREASE

    same side, smaller size:
        REDUCE

    opposite side:
        REVERSAL

    identical side and size:
        None

    Entry-price-only changes do not create lifecycle events.
    """

    # -----------------------------------------------
    # NO POSITION -> NO POSITION
    # -----------------------------------------------

    if previous is None and current is None:
        return None

    # -----------------------------------------------
    # OPEN
    # -----------------------------------------------

    if previous is None and current is not None:

        return PositionEvent(
            event_type="OPEN",

            previous_side=None,
            current_side=current.side,

            previous_size=Decimal("0"),
            current_size=current.size,

            previous_entry_price=None,
            current_entry_price=current.entry_price,
        )

    # -----------------------------------------------
    # FULL CLOSE
    # -----------------------------------------------

    if previous is not None and current is None:

        return PositionEvent(
            event_type="FULL_CLOSE",

            previous_side=previous.side,
            current_side=None,

            previous_size=previous.size,
            current_size=Decimal("0"),

            previous_entry_price=(
                previous.entry_price
            ),

            current_entry_price=None,
        )

    # At this point both states exist.

    assert previous is not None
    assert current is not None

    # -----------------------------------------------
    # REVERSAL
    # -----------------------------------------------

    if previous.side != current.side:

        return PositionEvent(
            event_type="REVERSAL",

            previous_side=previous.side,
            current_side=current.side,

            previous_size=previous.size,
            current_size=current.size,

            previous_entry_price=(
                previous.entry_price
            ),

            current_entry_price=(
                current.entry_price
            ),
        )

    # -----------------------------------------------
    # INCREASE
    # -----------------------------------------------

    if current.size > previous.size:

        return PositionEvent(
            event_type="INCREASE",

            previous_side=previous.side,
            current_side=current.side,

            previous_size=previous.size,
            current_size=current.size,

            previous_entry_price=(
                previous.entry_price
            ),

            current_entry_price=(
                current.entry_price
            ),
        )

    # -----------------------------------------------
    # REDUCE
    # -----------------------------------------------

    if current.size < previous.size:

        return PositionEvent(
            event_type="REDUCE",

            previous_side=previous.side,
            current_side=current.side,

            previous_size=previous.size,
            current_size=current.size,

            previous_entry_price=(
                previous.entry_price
            ),

            current_entry_price=(
                current.entry_price
            ),
        )

    # -----------------------------------------------
    # SAME SIDE + SAME SIZE
    # -----------------------------------------------

    return None
