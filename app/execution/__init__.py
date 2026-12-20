"""Prompt 4 Testnet execution foundations (batch 1).

This package holds the guards an order path will need: environment
separation, credential isolation, the clock gate, the nonce manager, the
execution lock, the single financial worker lease, client order identity and
the ORDER_STATUS_UNKNOWN lifecycle.

It contains NO order submission path and NO signer. Nothing here sends a
request to any Hyperliquid exchange endpoint. MAINNET has no endpoint in this
package at all.
"""
