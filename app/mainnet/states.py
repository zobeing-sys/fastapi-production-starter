"""Mainnet activation states (Prompt 5 Section 3).

The three separate states of Section 2 (infrastructure ready, funded, live
authorized) are separate steps here: no transition skips one. The database
allows only MAINNET_DISABLED and MAINNET_STOPPED today
(``ck_mainnet_activation_locked``), so every other state is reachable only
after a migration the owner approves.
"""

from __future__ import annotations

DISABLED = "MAINNET_DISABLED"
INFRASTRUCTURE_READY = "MAINNET_INFRASTRUCTURE_READY"
AWAITING_FUNDING = "AWAITING_USER_FUNDING"
FUNDED = "MAINNET_FUNDED"
AWAITING_LIVE = "AWAITING_LIVE_AUTHORIZATION"
LIVE_AUTHORIZED = "MAINNET_LIVE_AUTHORIZED"
NEW_RISK_PAUSED = "MAINNET_NEW_RISK_PAUSED"
SAFE_MODE = "MAINNET_SAFE_MODE"
STOPPED = "MAINNET_STOPPED"

ALL = (DISABLED, INFRASTRUCTURE_READY, AWAITING_FUNDING, FUNDED, AWAITING_LIVE,
       LIVE_AUTHORIZED, NEW_RISK_PAUSED, SAFE_MODE, STOPPED)
# What the database accepts until the owner approves the next migration.
DB_ALLOWED = frozenset({DISABLED, STOPPED})
# States in which no new Mainnet risk may be opened. Exits stay allowed in
# NEW_RISK_PAUSED and SAFE_MODE (Sections 57, 74).
NO_NEW_RISK = frozenset(set(ALL) - {LIVE_AUTHORIZED})

_STOP = {STOPPED}
TRANSITIONS: dict[str, frozenset[str]] = {
    DISABLED: frozenset({INFRASTRUCTURE_READY} | _STOP),
    INFRASTRUCTURE_READY: frozenset({AWAITING_FUNDING, DISABLED} | _STOP),
    AWAITING_FUNDING: frozenset({FUNDED, DISABLED} | _STOP),
    FUNDED: frozenset({AWAITING_LIVE, SAFE_MODE} | _STOP),
    AWAITING_LIVE: frozenset({LIVE_AUTHORIZED, FUNDED, SAFE_MODE} | _STOP),
    LIVE_AUTHORIZED: frozenset({NEW_RISK_PAUSED, SAFE_MODE} | _STOP),
    NEW_RISK_PAUSED: frozenset({AWAITING_LIVE, SAFE_MODE} | _STOP),
    SAFE_MODE: frozenset({NEW_RISK_PAUSED} | _STOP),
    STOPPED: frozenset({DISABLED}),
}


class InvalidMainnetTransition(ValueError):
    pass


def check_transition(current: str, target: str) -> None:
    if current not in TRANSITIONS or target not in TRANSITIONS[current]:
        raise InvalidMainnetTransition(f"{current} -> {target}")
