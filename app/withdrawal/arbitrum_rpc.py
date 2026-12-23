"""Read-only Arbitrum One JSON-RPC client.

Used for one thing: reading the receipt of a small test deposit to the
owner's withdrawal wallet. Only the read methods below can be called; there
is no key, no signing and no way to send a transaction.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DEFAULT_URL = "https://arb1.arbitrum.io/rpc"
URL_ENV = "ARBITRUM_RPC_URL"
CHAIN_ID = 42161
READ_METHODS = frozenset({"eth_chainId", "eth_getTransactionReceipt"})
# Public RPCs behind a CDN refuse the default "Python-urllib" agent.
HEADERS = {"Content-Type": "application/json", "Accept": "application/json",
           "User-Agent": "fomocopy-withdrawal-check/1.0"}
LOG = logging.getLogger(__name__)

Rpc = Callable[[str, list], object]


class ArbitrumRpcError(RuntimeError):
    """The RPC refused, failed or answered something unexpected."""


def http_transport(environ=None) -> Rpc:
    environ = os.environ if environ is None else environ
    url = environ.get(URL_ENV) or DEFAULT_URL

    def call(method: str, params: list):
        if method not in READ_METHODS:
            raise ArbitrumRpcError(f"method not allowed: {method}")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                           "params": params}).encode()
        request = Request(url, data=body, headers=HEADERS)
        try:
            with urlopen(request, timeout=20) as response:
                payload = json.loads(response.read())
        except HTTPError as exc:
            LOG.warning("Arbitrum RPC %s refused: HTTP %s", method, exc.code)
            raise ArbitrumRpcError(f"HTTP {exc.code}") from exc
        except Exception as exc:  # noqa: BLE001 - reported, never retried blindly
            LOG.warning("Arbitrum RPC %s failed: %s", method,
                        type(exc).__name__)
            raise ArbitrumRpcError(type(exc).__name__) from exc
        if payload.get("error"):
            raise ArbitrumRpcError(str(payload["error"].get("message", "error")))
        return payload.get("result")

    return call


def chain_id(rpc: Rpc) -> int:
    return int(str(rpc("eth_chainId", [])), 16)


def receipt(rpc: Rpc, tx_hash: str) -> dict | None:
    return rpc("eth_getTransactionReceipt", [tx_hash])
