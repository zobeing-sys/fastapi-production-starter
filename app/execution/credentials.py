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
_HEX = re.compile(r"^[0-9a-fA-F]*$")
_QUOTES = ("\"", "'")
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


def key_shape_problem(raw: str) -> str:
    """Name what is wrong with a malformed key, never echoing any of it."""
    body = raw[2:] if raw[:2].lower() == "0x" else raw
    if not _HEX.fullmatch(body):
        return "non_hex_characters"
    if len(body) == 40:
        return "looks_like_an_address"
    return "wrong_length"


def normalise_testnet_agent_key(raw: str) -> str:
    """Accept the key as wallets display it: with or without ``0x``, quoted
    or not, with stray whitespace. Returns ``0x`` + 64 hex or the input."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in _QUOTES:
        value = value[1:-1].strip()
    if value[:2] in ("0x", "0X"):
        value = value[2:]
    if len(value) == 64 and _HEX.fullmatch(value):
        return "0x" + value
    return raw.strip()


def load_testnet_agent_key(environ=None) -> TestnetAgentKey | None:
    """Return the wrapped Testnet key, or None when it is not configured."""
    env = os.environ if environ is None else environ
    raw = (env.get(TESTNET_AGENT_KEY_ENV) or "").strip()
    if not raw:
        return None
    value = normalise_testnet_agent_key(raw)
    if not _KEY_PATTERN.fullmatch(value):
        raise CredentialError(
            f"{TESTNET_AGENT_KEY_ENV} is not a 32-byte hex key "
            f"({key_shape_problem(value)})"
        )
    return TestnetAgentKey(value)
