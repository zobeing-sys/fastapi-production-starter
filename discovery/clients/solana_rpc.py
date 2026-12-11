"""Read-only Solana JSON-RPC client (Helius Free tier or any standard RPC).

* Method allowlist; everything else is refused before any network call. There is no send,
  simulate, airdrop or keypair code path.
* Commitment is always ``finalized``. Transactions are requested with
  ``maxSupportedTransactionVersion: 1`` (legacy, v0 and SIMD-0385 v1). A version the RPC
  cannot return (-32015) or a response that fails validation raises
  ``UnreadableTransaction``; the caller records it, nothing is guessed.
* Every call is charged to ``HeliusCreditBudget`` first (fails closed when the plan limit is
  not verified or the budget is used up).
* The endpoint URL contains the API key: it is read from ``HELIUS_RPC_URL`` and never
  logged, stored or returned.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from discovery.budget import BudgetDenied, HeliusCreditBudget
from discovery.clients.hyperliquid import ProviderThrottled
from discovery.core.solana_tx import (
    MAX_SUPPORTED_TRANSACTION_VERSION,
    RPC_UNSUPPORTED_TRANSACTION_VERSION,
    UnreadableTransaction,
    validate_transaction,
)

ALLOWED_METHODS = frozenset({
    "getSignaturesForAddress", "getTransaction", "getAccountInfo", "getMultipleAccounts",
    "getTokenLargestAccounts",
})
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

Transport = Callable[[str, dict], object]


def _http_transport(url: str, payload: dict) -> object:
    if not url.startswith("https://"):
        raise BudgetDenied("helius", "rpc_url_must_be_https")
    req = Request(url, data=json.dumps(payload).encode(),
                  headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=20) as resp:  # noqa: S310 - operator-provided https URL
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        if exc.code == 429:
            raise ProviderThrottled(None) from exc
        raise RuntimeError(f"RPC HTTP {exc.code}") from None  # never echo the URL
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("RPC response too large")
    return json.loads(raw)


class RpcError(RuntimeError):
    def __init__(self, method: str, code: object) -> None:
        super().__init__(f"RPC error on {method} (code {code})")  # never echo the URL
        self.method = method
        self.code = code


class SolanaRpcReader:
    """Implements discovery.core.solana_shadow.SolanaReadSource (read-only)."""

    def __init__(self, budget: HeliusCreditBudget, *, environ: dict | None = None,
                 transport: Transport = _http_transport) -> None:
        env = os.environ if environ is None else environ
        self._url = env.get("HELIUS_RPC_URL") or ""
        self.budget = budget
        self.transport = transport
        self._id = 0

    def _call(self, method: str, params: list) -> object:
        if method not in ALLOWED_METHODS:
            raise BudgetDenied("helius", f"method_not_allowed:{method}")
        if not self._url:
            raise BudgetDenied("helius", "rpc_url_missing_fail_closed")
        usage_id = self.budget.reserve(method)
        self._id += 1
        try:
            resp = self.transport(self._url, {"jsonrpc": "2.0", "id": self._id,
                                              "method": method, "params": params})
        except ProviderThrottled:
            self.budget.settle(usage_id, "THROTTLED")
            raise
        except BaseException:
            self.budget.settle(usage_id, "FAILED")
            raise
        if not isinstance(resp, dict) or "error" in resp:
            self.budget.settle(usage_id, "RPC_ERROR")
            code = resp.get("error", {}).get("code") if isinstance(resp, dict) else None
            if code == 429:
                raise ProviderThrottled(None)
            raise RpcError(method, code)
        self.budget.settle(usage_id, "OK")
        return resp.get("result")

    # --- SolanaReadSource ---------------------------------------------------------------
    def get_signatures_for_address(self, address: str, *, before: str | None,
                                   until: str | None, limit: int) -> list[dict]:
        cfg: dict = {"commitment": "finalized", "limit": max(1, min(limit, 1000))}
        if before:
            cfg["before"] = before
        if until:
            cfg["until"] = until
        result = self._call("getSignaturesForAddress", [address, cfg])
        return list(result or [])

    def get_transaction(self, signature: str) -> dict | None:
        """None = not (yet) available at finalized. Raises UnreadableTransaction when the
        transaction exists but cannot be read or validated."""
        try:
            tx = self._call("getTransaction", [signature, {
                "commitment": "finalized", "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": MAX_SUPPORTED_TRANSACTION_VERSION,
            }])
        except RpcError as exc:
            if exc.code == RPC_UNSUPPORTED_TRANSACTION_VERSION:
                raise UnreadableTransaction(signature, "rpc_unsupported_transaction_version") \
                    from None
            raise
        if tx is None:
            return None
        validate_transaction(tx, signature)
        return tx

    def get_account_info(self, address: str) -> dict | None:
        result = self._call("getAccountInfo", [address, {"commitment": "finalized",
                                                          "encoding": "jsonParsed"}])
        return result.get("value") if isinstance(result, dict) else None
