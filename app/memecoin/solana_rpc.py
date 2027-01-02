"""Read-only Solana JSON-RPC: signatures, transactions and token accounts.

Only the read methods below are ever called. There is no send method here.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

RPC_URL_ENV = "SOLANA_RPC_URL"
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
READ_METHODS = frozenset({
    "getSignaturesForAddress", "getTransaction",
    # the rug check (app.memecoin.rug_check)
    "getAccountInfo", "getTokenLargestAccounts", "getMultipleAccounts"})
MAX_RESPONSE_BYTES = 4_000_000
# Newest transaction format the reader accepts (legacy, v0 and v1 are read).
TX_VERSION = 1
# A provider answers 429 when requests come too fast (free RPC plans), and
# 5xx when briefly unavailable: such a call is tried again after a pause.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
RETRY_DELAYS_SECONDS = (1.0, 2.0, 4.0)

Transport = Callable[[str, list], object]


class SolanaRpcError(RuntimeError):
    pass


def http_transport(environ=None, *, pause=time.sleep) -> Transport:
    url = (environ if environ is not None else os.environ).get(
        RPC_URL_ENV) or DEFAULT_RPC_URL

    def call(method: str, params: list):
        if method not in READ_METHODS:
            raise SolanaRpcError(f"method not allowed: {method}")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params}).encode()
        request = Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json"})
        for delay in (*RETRY_DELAYS_SECONDS, None):
            try:
                with urlopen(request, timeout=20) as response:
                    payload = json.loads(response.read(MAX_RESPONSE_BYTES))
                break
            except HTTPError as exc:
                if delay is None or exc.code not in RETRY_STATUSES:
                    raise
                pause(delay)
        if "error" in payload:
            raise SolanaRpcError(str(payload["error"].get("message"))[:200])
        return payload.get("result")

    return call


def signatures(rpc: Transport, wallet: str, *, until: str | None,
               limit: int, commitment: str = "finalized") -> list[dict]:
    options: dict = {"limit": limit, "commitment": commitment}
    if until:
        options["until"] = until
    return rpc("getSignaturesForAddress", [wallet, options]) or []


def transaction(rpc: Transport, signature: str,
                commitment: str = "finalized") -> dict | None:
    return rpc("getTransaction", [signature, {
        "encoding": "jsonParsed", "commitment": commitment,
        "maxSupportedTransactionVersion": TX_VERSION}])
