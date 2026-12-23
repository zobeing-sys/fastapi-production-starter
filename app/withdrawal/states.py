"""Withdrawal state machine (Prompt 6 Sections 48, 49, 46).

A transition not listed here is refused. Terminal states never change, so a
late or duplicated provider event can never turn COMPLETED back into
PROCESSING.
"""

from __future__ import annotations

NORMAL = ("REQUESTED", "QUOTED", "AWAITING_USER_CONFIRMATION", "AUTHORIZED",
          "CAPITAL_HELD", "CRYPTO_TRANSFER_PENDING", "CRYPTO_TRANSFER_CONFIRMED",
          "OFFRAMP_PROCESSING", "FIAT_PAYOUT_PENDING", "COMPLETED")
EXCEPTIONS = ("QUOTE_EXPIRED", "CANCELED", "PROVIDER_UNAVAILABLE",
              "TRANSFER_FAILED", "PAYOUT_FAILED", "STATUS_UNKNOWN",
              "REQUIRES_REVIEW", "REFUND_PENDING", "REFUNDED")
ALL = NORMAL + EXCEPTIONS
TERMINAL = frozenset({"COMPLETED", "CANCELED", "REFUNDED"})
# Before any money moved: the user may still walk away.
CANCELABLE = frozenset({"REQUESTED", "QUOTED", "AWAITING_USER_CONFIRMATION",
                        "QUOTE_EXPIRED", "PROVIDER_UNAVAILABLE", "AUTHORIZED",
                        "CAPITAL_HELD"})
# Money may be on its way: reconcile, never retry blindly (Section 52).
IN_FLIGHT = frozenset({"CRYPTO_TRANSFER_PENDING", "OFFRAMP_PROCESSING",
                       "FIAT_PAYOUT_PENDING", "STATUS_UNKNOWN",
                       "REFUND_PENDING"})

TRANSITIONS: dict[str, frozenset[str]] = {
    "REQUESTED": frozenset({"QUOTED", "AWAITING_USER_CONFIRMATION",
                            "PROVIDER_UNAVAILABLE", "REQUIRES_REVIEW"}),
    "QUOTED": frozenset({"AWAITING_USER_CONFIRMATION", "QUOTE_EXPIRED"}),
    "AWAITING_USER_CONFIRMATION": frozenset({"AUTHORIZED", "QUOTE_EXPIRED",
                                             "REQUIRES_REVIEW"}),
    "QUOTE_EXPIRED": frozenset({"QUOTED"}),
    "PROVIDER_UNAVAILABLE": frozenset({"QUOTED"}),
    "AUTHORIZED": frozenset({"CAPITAL_HELD", "REQUIRES_REVIEW"}),
    "CAPITAL_HELD": frozenset({"CRYPTO_TRANSFER_PENDING", "REQUIRES_REVIEW"}),
    "CRYPTO_TRANSFER_PENDING": frozenset({"CRYPTO_TRANSFER_CONFIRMED",
                                          "TRANSFER_FAILED", "STATUS_UNKNOWN"}),
    "CRYPTO_TRANSFER_CONFIRMED": frozenset({"OFFRAMP_PROCESSING", "COMPLETED"}),
    "OFFRAMP_PROCESSING": frozenset({"FIAT_PAYOUT_PENDING", "PAYOUT_FAILED",
                                     "STATUS_UNKNOWN", "REFUND_PENDING"}),
    "FIAT_PAYOUT_PENDING": frozenset({"COMPLETED", "PAYOUT_FAILED",
                                      "STATUS_UNKNOWN", "REFUND_PENDING",
                                      "REQUIRES_REVIEW"}),
    "STATUS_UNKNOWN": frozenset({"CRYPTO_TRANSFER_CONFIRMED", "TRANSFER_FAILED",
                                 "OFFRAMP_PROCESSING", "FIAT_PAYOUT_PENDING",
                                 "COMPLETED", "PAYOUT_FAILED", "REFUND_PENDING",
                                 "REQUIRES_REVIEW"}),
    "TRANSFER_FAILED": frozenset({"REQUIRES_REVIEW"}),
    "PAYOUT_FAILED": frozenset({"REFUND_PENDING", "REQUIRES_REVIEW"}),
    "REFUND_PENDING": frozenset({"REFUNDED", "REQUIRES_REVIEW"}),
    "REQUIRES_REVIEW": frozenset({"COMPLETED", "REFUNDED", "TRANSFER_FAILED",
                                  "PAYOUT_FAILED", "REFUND_PENDING"}),
}
for _state in CANCELABLE:
    TRANSITIONS[_state] = TRANSITIONS.get(_state, frozenset()) | {"CANCELED"}
for _state in TERMINAL:
    TRANSITIONS[_state] = frozenset()


class TransitionRefused(ValueError):
    """The requested state change is not allowed."""


def can_transition(current: str, new: str) -> bool:
    if current not in ALL or new not in ALL:
        return False
    return new in TRANSITIONS[current]


def check_transition(current: str, new: str) -> None:
    if not can_transition(current, new):
        raise TransitionRefused(f"{current} -> {new}")
