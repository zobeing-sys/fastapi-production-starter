"""Chain-qualified wallet and instrument identity.

A wallet is never identified by its address alone. The identity key is
``<namespace>:<reference>:<address>`` in the style of CAIP-10, so the same 0x string on
HyperCore, HyperEVM and Ethereum gives three different keys, and a Solana base58 address can
never collide with an EVM hex address.

Canonicalisation rules
----------------------
* EVM-style addresses (HyperCore, HyperEVM, EVM chains): ``0x`` + 40 hex, lower-cased.
  Hex is case-insensitive, so lower-casing loses nothing (EIP-55 checksum is display only).
* Solana: base58, **case preserved** (base58 is case-sensitive; lower-casing would map two
  different keys to one string). Must decode to exactly 32 bytes.

Linking identities across chains (for example the same EVM key used on HyperCore and on
HyperEVM) is NOT done by string equality. It needs an explicit ``WalletLink`` with evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}
_EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class IdentityError(ValueError):
    pass


class Chain(StrEnum):
    """Chain namespaces. Value = '<namespace>:<reference>'.

    HYPERCORE has no CAIP-2 registration we could verify; ``hypercore:mainnet`` is a
    project-local namespace (INFERRED naming, not a standard). HyperEVM uses eip155:999
    (HyperEVM mainnet chain id 999; verify before production use). Solana mainnet uses the
    CAIP-2 genesis-hash reference.
    """

    HYPERCORE_MAINNET = "hypercore:mainnet"
    HYPEREVM_MAINNET = "eip155:999"
    SOLANA_MAINNET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
    BASE_MAINNET = "eip155:8453"

    @property
    def address_kind(self) -> str:
        return "base58_32" if self is Chain.SOLANA_MAINNET else "evm_hex"


def b58decode(value: str) -> bytes:
    if not value:
        raise IdentityError("empty base58 string")
    num = 0
    for ch in value:
        if ch not in _B58_INDEX:
            raise IdentityError(f"invalid base58 character {ch!r}")
        num = num * 58 + _B58_INDEX[ch]
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    leading = len(value) - len(value.lstrip("1"))
    return b"\x00" * leading + raw


def b58encode(data: bytes) -> str:
    num = int.from_bytes(data, "big")
    out = ""
    while num:
        num, rem = divmod(num, 58)
        out = _B58_ALPHABET[rem] + out
    leading = len(data) - len(data.lstrip(b"\x00"))
    return "1" * leading + out


def canonical_address(chain: Chain, address: str) -> str:
    if not isinstance(address, str):
        raise IdentityError("address must be a string")
    address = address.strip()
    if chain.address_kind == "evm_hex":
        if not _EVM_RE.match(address):
            raise IdentityError(f"not an EVM address for {chain.value}: {address!r}")
        return address.lower()
    decoded = b58decode(address)
    if len(decoded) != 32:
        raise IdentityError(f"Solana address must decode to 32 bytes, got {len(decoded)}")
    if b58encode(decoded) != address:
        raise IdentityError("non-canonical base58 encoding")
    return address


@dataclass(frozen=True, order=True)
class WalletRef:
    chain: Chain
    address: str

    @classmethod
    def of(cls, chain: Chain, address: str) -> WalletRef:
        return cls(chain, canonical_address(chain, address))

    @property
    def key(self) -> str:
        return f"{self.chain.value}:{self.address}"

    @classmethod
    def parse(cls, key: str) -> WalletRef:
        chain_part, addr = key.rsplit(":", 1)
        return cls.of(Chain(chain_part), addr)


class LinkBasis(StrEnum):
    """Why two chain-qualified wallets are believed to share a controller."""

    SAME_KEY_DECLARED_BY_PROTOCOL = "SAME_KEY_DECLARED_BY_PROTOCOL"  # e.g. HyperCore<->HyperEVM
    SIGNED_OWNERSHIP_PROOF = "SIGNED_OWNERSHIP_PROOF"
    PLATFORM_PROFILE_LISTS_BOTH = "PLATFORM_PROFILE_LISTS_BOTH"
    FUNDING_FLOW_HEURISTIC = "FUNDING_FLOW_HEURISTIC"  # never sufficient on its own


@dataclass(frozen=True)
class WalletLink:
    a: WalletRef
    b: WalletRef
    basis: LinkBasis
    evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.a == self.b:
            raise IdentityError("cannot link a wallet to itself")
        if not self.evidence_ids:
            raise IdentityError("a wallet link needs at least one evidence id")

    @property
    def is_verified(self) -> bool:
        return self.basis in (
            LinkBasis.SAME_KEY_DECLARED_BY_PROTOCOL,
            LinkBasis.SIGNED_OWNERSHIP_PROOF,
        )


@dataclass(frozen=True, order=True)
class InstrumentRef:
    """Chain-qualified instrument. Symbols are display only and never identity.

    Hyperliquid perps: ``hypercore:mainnet:perp:BTC`` (the venue's coin name is the venue
    identifier). Solana tokens: ``solana:...:mint:<mint address>``.
    """

    chain: Chain
    kind: str  # "perp" | "spot" | "mint"
    venue_id: str

    def __post_init__(self) -> None:
        if self.kind not in ("perp", "spot", "mint"):
            raise IdentityError(f"unknown instrument kind {self.kind}")
        if self.kind == "mint":
            canonical_address(self.chain, self.venue_id)

    @property
    def key(self) -> str:
        return f"{self.chain.value}:{self.kind}:{self.venue_id}"
