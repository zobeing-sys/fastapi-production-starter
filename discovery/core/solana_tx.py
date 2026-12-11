"""Solana transaction-version handling (pure, no I/O).

Transaction formats readable by Discovery: ``legacy``, ``0`` and ``1``. Version 1 is
SIMD-0385 (Agave 4.2). Per Helius (helius.dev/docs/rpc/transaction-v1, read 2026-12-11):

* full-transaction requests must send ``maxSupportedTransactionVersion: 1``; a request with
  ``0`` (or none) that touches a v1 transaction fails with JSON-RPC error -32015;
* a v1 response reports ``"version": 1`` and its message carries ``transactionConfig``
  (compute budget / priority fee) instead of ComputeBudget instructions.

Discovery decodes pump.fun trades from ``meta.logMessages`` and token balances only, which
are the same for all versions, so the decoder itself needs no version branch. What changes
is the request and the validation below. Anything that cannot be read or checked raises
``UnreadableTransaction``: callers record it explicitly, never guess its contents.
"""

from __future__ import annotations

MAX_SUPPORTED_TRANSACTION_VERSION = 1
SUPPORTED_TRANSACTION_VERSIONS: frozenset = frozenset({"legacy", 0, 1})
RPC_UNSUPPORTED_TRANSACTION_VERSION = -32015


class UnreadableTransaction(RuntimeError):
    """A finalized transaction that Discovery could not read or validate."""

    def __init__(self, signature: str, reason: str) -> None:
        super().__init__(f"{reason}: {signature}")
        self.signature = signature
        self.reason = reason


def transaction_version(tx: dict) -> object:
    """``legacy`` / ``0`` / ``1`` as returned by the RPC. Absent means legacy (old nodes)."""
    return tx.get("version", "legacy")


def validate_transaction(tx: object, signature: str) -> object:
    """Check identity, version and required fields. Returns the version."""
    if not isinstance(tx, dict):
        raise UnreadableTransaction(signature, "malformed_transaction")
    version = transaction_version(tx)
    if isinstance(version, bool) or version not in SUPPORTED_TRANSACTION_VERSIONS:
        raise UnreadableTransaction(signature, f"unsupported_transaction_version:{version!r}")
    try:
        sigs = tx["transaction"]["signatures"]
        slot = tx["slot"]
        meta = tx["meta"]
    except (KeyError, TypeError):
        raise UnreadableTransaction(signature, "missing_required_fields") from None
    if not isinstance(sigs, list) or not sigs or sigs[0] != signature:
        raise UnreadableTransaction(signature, "signature_mismatch")
    if not isinstance(meta, dict) or not isinstance(slot, int):
        raise UnreadableTransaction(signature, "missing_required_fields")
    return version
