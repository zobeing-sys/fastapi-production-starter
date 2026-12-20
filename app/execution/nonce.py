"""Testnet Nonce Manager (Prompt 4 Section 12).

Hyperliquid nonces are millisecond timestamps that must be unique and
increasing per signer. One row per (TESTNET, signer) holds the last nonce;
``next_nonce`` advances it in a single atomic statement to
``max(last + 1, now_ms)``. That gives:

- uniqueness and order under concurrency (the row update serialises callers);
- restart safety (state is in PostgreSQL, never in memory);
- retry safety: a retried signing gets a new, higher nonce, and the stable
  client order id (see client_order.py) identifies the duplicate;
- isolation: the table accepts TESTNET only, so no Mainnet state is shared.
"""

from __future__ import annotations

import re

from sqlalchemy import text

from app.execution.environment import require_testnet

_ADDRESS = re.compile(r"^0x[0-9a-f]{40}$")


def next_nonce(connection, signer_address: str, now_ms: int,
               environment: str = "TESTNET") -> int:
    env = require_testnet(environment)
    signer = (signer_address or "").lower()
    if not _ADDRESS.fullmatch(signer):
        raise ValueError("Invalid signer address")
    if now_ms <= 0:
        raise ValueError("now_ms must be positive")
    return connection.execute(
        text("""
            INSERT INTO execution_nonces (environment, signer_address, last_nonce)
            VALUES (:env, :signer, :now_ms)
            ON CONFLICT (environment, signer_address) DO UPDATE SET
                last_nonce = GREATEST(execution_nonces.last_nonce + 1,
                                      EXCLUDED.last_nonce),
                updated_at = now()
            RETURNING last_nonce
        """),
        {"env": env.value, "signer": signer, "now_ms": int(now_ms)},
    ).scalar_one()
