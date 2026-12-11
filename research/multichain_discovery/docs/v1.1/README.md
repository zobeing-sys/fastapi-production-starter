# FomoCopy V1.1 multi-chain discovery: decision package

| Field | Value |
|---|---|
| Status | DESIGN AND DOCUMENTATION ONLY, 2026-12-11. Nothing merged, deployed, migrated or subscribed |
| Owner decisions | MC-1..MC-7 (Hans, 2026-12-11), recorded in `ARCHITECTURE-DECISIONS.md` |
| Preserved | Prompt 1 Master (amendment is a draft), Day-1 production, PR 24, Prompt 3 implementation/plan, no trading or signing, no production migrations |

## Deliverables

| File | Content |
|---|---|
| `ARCHITECTURE-DECISIONS.md` | ADR-002 draft: the 7 owner decisions, their design consequences, 9 derived decisions, explicit non-changes |
| `MASTER-AMENDMENT-DRAFT.md` | Draft Master Amendment M-1: Solana as research chain, Shadow defined but inactive, separate 10-wallet research cap, memecoins always SHADOW_ONLY, Observed Copy Inference, app attribution rule, 6-point activation gate |
| `MEMECOIN-RISK-POLICY.md` | `memecoin-risk-v0.1.0-proposed`: 16 checks, worst-of, unknown → blocked, CAUTION also blocks for memecoins, exits never blocked |
| `FOMO-ACCESS-REQUEST.md` | Draft message to FOMO Labs Inc. (not sent): official builder addresses, other-chain fee accounts, authorized profile access, consent basis, usage terms |
| `DISCOVERY-WORKER.md` | Independent read-only worker: pipeline, HL budget ≤ 60 weight/min and ≤ 30,000/day at P3, 0 user-specific WS subs, Solana budget, 0 Nansen, schema `discovery.*`, kill switch, tests |
| `HELIUS-FREE-TIER.md` | Free tier is feasible for research at ≈ 40 % of 1M credits/month, internal cap 60 %, 4 req/s; no webhooks; not a production dependency |

Research basis: `../REPORT.md`; prototype branch `claude/project-thread-89gswp` (59 tests).

## Remaining blockers

| # | Blocker | Owner | Blocks |
|---|---|---|---|
| RB-1 | Approve (or edit) Master Amendment M-1 | Hans | Anything beyond research for Solana |
| RB-2 | Approve memecoin risk check list and research thresholds, after calibration on golden fixtures | Hans | Risk producer; Solana Shadow (with RB-1) |
| RB-3 | Send the FOMO request and receive a written answer | Hans → FOMO | Verified FOMO attribution; any access to FOMO profiles |
| RB-4 | Verify HL builder-fills files (`stats-data.hyperliquid.xyz`) format, size and retention from a machine with access (blocked in the cloud sandbox) | Anyone with access | HL protocol attribution |
| RB-5 | D-W1: discovery may read candidate wallet addresses from Day-1 via a read-only view | Hans | HL leader set |
| RB-6 | D-W2: join the shared HL limiter as P3 (small reviewed Day-1 change) or separate egress IP | Hans | Any HL REST call by discovery |
| RB-7 | D-W3: which ≤ 5 HL coins to stream | Hans | HL candidate finder |
| RB-8 | Create a Helius Free account and store the key as a secret (only when implementation is authorized) | Hans | Solana ingestion beyond fixtures |
| RB-9 | Golden mainnet fixtures (read-only capture) to validate the pump.fun decoder and HL normalizer on real data | Engineering, needs network access | Trustworthy decoder; risk calibration |
| RB-10 | Existing gates: Prompt 3 not authorized; PR 24 unmerged; production backup + role cutover pending. New `discovery` schema migration would come after the current chain | Hans | Any migration / deployment |
| RB-11 | Solana Shadow capital pool (currency, SOL/USD source, limits) | Hans | Amendment A7 activation only |
| RB-12 | HL history limit (10,000 most recent fills) means very active wallets stay `INSUFFICIENT_DATA`; deeper history needs a paid or partner archive, which MC-7's spirit excludes for now | Accept for V1.1 | Inference on bot-like wallets |

## Recommended next steps (after approvals)

1. RB-4 and RB-9 (verification on real data, read-only), then recalibrate thresholds.
2. Send the FOMO request (RB-3).
3. Decide RB-5 to RB-7, then implement the worker behind `DISCOVERY_ENABLED=false` in a PR for review (no deployment).
