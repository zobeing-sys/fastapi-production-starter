"""Testnet credential isolation (Prompt 4 Sections 8 and 9).

The Testnet Agent Wallet key is read only from ``HL_TESTNET_AGENT_PRIVATE_KEY``
on the backend. Nothing in this package reads a Mainnet variable. The key is
wrapped so that ``repr``, ``str``, logging and JSON serialisation never show
it; only ``reveal_for_signing`` returns the raw value, for a future
server-side signer. Base44 never receives it.
"""

from __future__ import annotations

import os
import re

TESTNET_AGENT_KEY_ENV = "HL_TESTNET_AGENT_PRIVATE_KEY"
_KEY_PATTERN = re.compile(r"^0x[0-9a-fA-F]{64}$")
MASK = "***TESTNET-AGENT-KEY***"


class CredentialError(RuntimeError):
    """The Testnet credential is missing or malformed (value never shown)."""


class TestnetAgentKey:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not _KEY_PATTERN.fullmatch(value or ""):
            raise CredentialError(f"{TESTNET_AGENT_KEY_ENV} is not a 32-byte hex key")
        object.__setattr__(self, "_value", value)

    def __setattr__(self, *_args) -> None:
        raise AttributeError("TestnetAgentKey is immutable")

    def __repr__(self) -> str:
        return MASK

    __str__ = __repr__

    def __format__(self, _spec: str) -> str:
        return MASK

    def __reduce__(self):
        raise TypeError("TestnetAgentKey cannot be serialised")

    def reveal_for_signing(self) -> str:
        return self._value


def load_testnet_agent_key(environ=None) -> TestnetAgentKey | None:
    """Return the wrapped Testnet key, or None when it is not configured."""
    env = os.environ if environ is None else environ
    raw = (env.get(TESTNET_AGENT_KEY_ENV) or "").strip()
    if not raw:
        return None
    return TestnetAgentKey(raw)
