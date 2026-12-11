# Multi-chain wallet discovery and copy-relationship intelligence (research prototype)

> **Moved (V1.1 MVP):** the prototype package now lives in `discovery/core` and its tests in
> `discovery/tests/core`. See `discovery/README.md`. Commands below use the new paths.

**Status: isolated research prototype. Not integrated, not deployed, no migrations, no trading.**

Standalone Python package (`mcd_proto`) that exercises the designs in the report
`reports/multichain-discovery/REPORT.md` (project files) on synthetic fixtures only.

| Module | What it shows |
|---|---|
| `identity.py` | Chain-qualified wallet keys (CAIP-10 style). EVM hex lower-cased; Solana base58 case-preserved and length-checked. Same 0x string on HyperCore / HyperEVM / Base gives different keys. Cross-chain links need evidence. |
| `evidence.py` | Evidence provenance (`evidence_id` = hash of source + method + payload) and the four attribution categories. An app (e.g. FOMO) is only *verified* for a trade when a per-trade record links that exact trade to an address the app officially owns. |
| `events.py` | Normalized `ActivityEvent` (OPEN / INCREASE / REDUCE / CLOSE / FLIP) with explicit `SourceTxRef`. Event id includes the wallet (HL buyer and seller share a `tid`). |
| `hyperliquid_normalizer.py` | `userFills` item to event, from `startPosition` + signed size; `dir` is a cross-check only. |
| `solana_pump.py` | pump.fun `TradeEvent` decoding from `Program data:` logs (IDL discriminator), cross-checked against the wallet's token-balance delta. |
| `checkpoints.py` | Atomic "events + cursor" commit, optimistic versioning, inclusive-overlap resume (SQLite stand-in). |
| `copy_detection.py` | Observed copy inference: matching, lag, sizing, exits, time-shift null model, lead/lag asymmetry, leader specificity. Correlation caps at `COPY_RELATIONSHIP_STRONGLY_SUPPORTED`. |
| `solana_shadow.py` | Read-only Solana adapter (3 read methods), token identity and risk flags, bonding-curve quotes, buy / partial sell / full sell research replay, recovery. Every token is `SHADOW_ONLY`. |

Run (not part of the application's CI, which only collects `tests/`):

```bash
python -m pytest -p no:cacheprovider discovery/tests/core
python research/multichain_discovery/run_demo.py
```

All addresses, signatures and trades in the fixtures are synthetic. The pump.fun decoder has
not been checked against real mainnet bytes (no Solana RPC access from the build sandbox).
