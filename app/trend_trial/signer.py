"""Mainnet signer of the trend trial (the only Mainnet signer in FomoCopy).

Signs Hyperliquid L1 actions exactly as the official SDK does
(L1 action signing with the Mainnet source): msgpack of the action, the
8-byte nonce and a "no vault" byte, hashed with keccak; the hash is the
``connectionId`` of a phantom agent with source "a", signed as EIP-712.

The key is an Agent (API) Wallet approved by the owner on Hyperliquid: it can
place and cancel orders for the owner's account but cannot withdraw. It is
read from ``HL_TREND_MAINNET_AGENT_KEY`` only here, never logged, never
returned, and the signer cannot be serialised.
"""

from __future__ import annotations

import os
import re
from typing import Any

import msgpack
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak, to_hex

KEY_ENV = "HL_TREND_MAINNET_AGENT_KEY"
MAINNET_SOURCE = "a"
_KEY = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")
_DOMAIN = {
    "chainId": 1337,
    "name": "Exchange",
    "verifyingContract": "0x0000000000000000000000000000000000000000",
    "version": "1",
}
_TYPES = {
    "Agent": [
        {"name": "source", "type": "string"},
        {"name": "connectionId", "type": "bytes32"},
    ],
    "EIP712Domain": [
        {"name": "name", "type": "string"},
        {"name": "version", "type": "string"},
        {"name": "chainId", "type": "uint256"},
        {"name": "verifyingContract", "type": "address"},
    ],
}


class SignerUnavailable(RuntimeError):
    """The Agent Wallet key is missing or malformed (value never shown)."""


def action_hash(action: dict[str, Any], nonce: int) -> bytes:
    if not isinstance(nonce, int) or nonce <= 0:
        raise ValueError("nonce must be a positive integer")
    return keccak(msgpack.packb(action) + nonce.to_bytes(8, "big") + b"\x00")


def _typed(digest: bytes) -> dict[str, Any]:
    return {"domain": _DOMAIN, "types": _TYPES, "primaryType": "Agent",
            "message": {"source": MAINNET_SOURCE, "connectionId": digest}}


def recover(action: dict[str, Any], nonce: int, signature: dict) -> str:
    message = encode_typed_data(full_message=_typed(action_hash(action, nonce)))
    return Account.recover_message(
        message, vrs=(signature["v"], signature["r"], signature["s"])).lower()


class TrendSigner:
    __slots__ = ("_account", "address")

    def __init__(self, key: str) -> None:
        value = (key or "").strip().strip("\"'")
        if not _KEY.fullmatch(value):
            raise SignerUnavailable(f"{KEY_ENV} is not a 32-byte hex key")
        if not value.startswith("0x"):
            value = "0x" + value
        account = Account.from_key(value)
        object.__setattr__(self, "_account", account)
        object.__setattr__(self, "address", account.address.lower())

    def __setattr__(self, *_args) -> None:
        raise AttributeError("TrendSigner is immutable")

    def __repr__(self) -> str:
        return "TrendSigner(***)"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("TrendSigner cannot be serialised")

    def sign(self, action: dict[str, Any], nonce: int) -> dict[str, Any]:
        signed = self._account.sign_message(
            encode_typed_data(full_message=_typed(action_hash(action, nonce))))
        return {"r": to_hex(signed.r), "s": to_hex(signed.s), "v": signed.v}


def load_signer(environ=None) -> TrendSigner | None:
    env = os.environ if environ is None else environ
    raw = (env.get(KEY_ENV) or "").strip()
    return TrendSigner(raw) if raw else None
