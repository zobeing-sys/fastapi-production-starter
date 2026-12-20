"""Server-side Testnet signer (Prompt 4 batch 3, Sections 8, 9 and 12).

Signs Hyperliquid L1 actions with the Testnet Agent Wallet key, the same way
as the official Hyperliquid SDK: the action is msgpack-encoded, followed by
the 8-byte nonce and a "no vault" byte; its keccak hash becomes the
``connectionId`` of a phantom agent, which is signed as EIP-712 typed data.

Testnet only, by construction:

- the phantom agent source is always "b" (Testnet); the Mainnet source "a"
  does not exist in this module and there is no parameter to choose it;
- there is no vault address and no ``expiresAfter``;
- the key comes only from ``TestnetAgentKey`` (``HL_TESTNET_AGENT_PRIVATE_KEY``)
  and never leaves this object: ``repr`` and ``str`` are masked and the
  signer cannot be serialised.
"""

from __future__ import annotations

from typing import Any

import msgpack
from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import keccak, to_hex

from app.execution.credentials import TestnetAgentKey

TESTNET_SOURCE = "b"
_MASK = "TestnetSigner(***)"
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


def testnet_action_hash(action: dict[str, Any], nonce: int) -> bytes:
    """Hash of an L1 action for Testnet: no vault, no expiry."""
    if not isinstance(nonce, int) or nonce <= 0:
        raise ValueError("nonce must be a positive integer")
    data = msgpack.packb(action) + nonce.to_bytes(8, "big") + b"\x00"
    return keccak(data)


def _typed_data(connection_id: bytes) -> dict[str, Any]:
    return {
        "domain": _DOMAIN,
        "types": _TYPES,
        "primaryType": "Agent",
        "message": {"source": TESTNET_SOURCE, "connectionId": connection_id},
    }


def recover_testnet_signer(action: dict[str, Any], nonce: int,
                           signature: dict[str, Any]) -> str:
    """The lowercase address that signed ``action`` for Testnet."""
    message = encode_typed_data(
        full_message=_typed_data(testnet_action_hash(action, nonce)))
    address = Account.recover_message(
        message, vrs=(signature["v"], signature["r"], signature["s"]))
    return address.lower()


class TestnetSigner:
    __slots__ = ("_account", "address")

    def __init__(self, key: TestnetAgentKey) -> None:
        if not isinstance(key, TestnetAgentKey):
            raise TypeError("TestnetSigner needs a TestnetAgentKey")
        account = Account.from_key(key.reveal_for_signing())
        object.__setattr__(self, "_account", account)
        object.__setattr__(self, "address", account.address.lower())

    def __setattr__(self, *_args) -> None:
        raise AttributeError("TestnetSigner is immutable")

    def __repr__(self) -> str:
        return _MASK

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("TestnetSigner cannot be serialised")

    def sign_testnet_action(self, action: dict[str, Any],
                            nonce: int) -> tuple[dict[str, Any], str]:
        """Return the signature and the hex action hash it covers."""
        digest = testnet_action_hash(action, nonce)
        message = encode_typed_data(full_message=_typed_data(digest))
        signed = self._account.sign_message(message)
        signature = {"r": to_hex(signed.r), "s": to_hex(signed.s),
                     "v": signed.v}
        return signature, "0x" + digest.hex()
