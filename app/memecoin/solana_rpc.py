"""Read-only Solana JSON-RPC: signatures of an address and one transaction.

Only two read methods are ever called. There is no send method here.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from urllib.request import Request, urlopen

RPC_URL_ENV = "SOLANA_RPC_URL"
DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
READ_METHODS = frozenset({"getSignaturesForAddress", "getTransaction"})
MAX_RESPONSE_BYTES = 4_000_000
# Newest transaction format the reader accepts (legacy, v0 and v1 are read).
TX_VERSION = 1

Transport = Callable[[str, list], object]


class SolanaRpcError(RuntimeError):
    pass


def http_transport(environ=None) -> Transport:
    url = (environ if environ is not None else os.environ).get(
        RPC_URL_ENV) or DEFAULT_RPC_URL

    def call(method: str, params: list):
        if method not in READ_METHODS:
            raise SolanaRpcError(f"method not allowed: {method}")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params}).encode()
        request = Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json"})
        with urlopen(request, timeout=20) as response:
            payload = json.loads(response.read(MAX_RESPONSE_BYTES))
        if "error" in payload:
            raise SolanaRpcError(str(payload["error"].get("message"))[:200])
        return payload.get("result")

    return call


def signatures(rpc: Transport, wallet: str, *, until: str | None,
               limit: int) -> list[dict]:
    options: dict = {"limit": limit, "commitment": "finalized"}
    if until:
        options["until"] = until
    return rpc("getSignaturesForAddress", [wallet, options]) or []


def transaction(rpc: Transport, signature: str) -> dict | None:
    return rpc("getTransaction", [signature, {
        "encoding": "jsonParsed", "commitment": "finalized",
        "maxSupportedTransactionVersion": TX_VERSION}])
