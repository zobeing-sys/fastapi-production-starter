# FomoCopy V1.1 multi-chain discovery: decision package

| Field | Value |
|---|---|
| Status | DESIGN AND DOCUMENTATION ONLY, 2026-12-11. Nothing merged, deployed, migrated or subscribed |
| Owner decisions | MC-1..MC-7 and final research decisions FD-1..FD-16 (Hans, 2026-12-11), recorded in `ARCHITECTURE-DECISIONS.md` (decision register) |
| Implementation | **Not started.** No application code, migrations or deployment |
| Copy detection | Thresholds (FD-15) and validation targets (FD-16) **provisional, offline research only**; targets are not achieved results. **User-facing copy detection: NOT AUTHORIZED** |
| Preserved | Prompt 1 Master (amendment is a draft), Day-1 production, PR 24, Prompt 3 implementation/plan, no trading or signing, no production migrations |

## Deliverables

| File | Content |
|---|---|
| `ARCHITECTURE-DECISIONS.md` | ADR-002 draft: the 7 owner decisions, their design consequences, 9 derived decisions, explicit non-changes |
| `MASTER-AMENDMENT-DRAFT.md` | V1.1 Amendment M-1, **APPROVED_IN_PRINCIPLE_NOT_ACTIVE** (V1 Master unchanged): Solana as research chain, Shadow defined but inactive, separate 10-wallet research cap, memecoins always SHADOW_ONLY, Observed Copy Inference, app attribution rule, 6-point activation gate |
| `MEMECOIN-RISK-POLICY.md` | `memecoin-risk-v0.1.0-proposed`: 16 checks, worst-of, unknown → blocked, CAUTION also blocks for memecoins, exits never blocked |
| `FOMO-ACCESS-REQUEST.md` | Draft message to FOMO Labs Inc. (not sent): official builder addresses, other-chain fee accounts, authorized profile access, consent basis, usage terms |
| `DISCOVERY-WORKER.md` | Independent read-only worker: pipeline, HL budget ≤ 60 weight/min and ≤ 30,000/day at P3, 0 user-specific WS subs, Solana budget, 0 Nansen, schema `discovery.*`, kill switch, tests |
| `COPY-DETECTION-THRESHOLDS.md` | Observed Copy Inference thresholds, **provisionally approved for offline research only** (FD-15) |
| `VALIDATION-PROTOCOL.md` | Real-data validation protocol (false positives, crowd effects) and evidence required before any user-facing classification |
| `HELIUS-FREE-TIER.md` | Free tier is feasible for research at ≈ 40 % of 1M credits/month, internal cap 60 %, 4 req/s; no webhooks; not a production dependency |

Research basis: `../REPORT.md`; prototype branch `claude/project-thread-89gswp` (59 tests).

## Remaining blockers

| # | Blocker | Owner | Blocks |
|---|---|---|---|
| RB-1 | Master Amendment M-1: **APPROVED_IN_PRINCIPLE_NOT_ACTIVE** (FD-1, 2026-12-11, V1.1 only). Solana Shadow still NOT AUTHORIZED until M-1 §A7 is met | Hans | Solana Shadow activation only |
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

## Genuine unresolved implementation dependencies

Only items that would actually stop a V1.1 Discovery implementation (if and when it is started). Items that only matter for Solana Shadow are excluded, because Shadow is not authorized (FD-4).

| # | Dependency | Why it is genuine | Linked blocker |
|---|---|---|---|
| ID-1 | Decide HL limiter integration: P3 work class in the shared durable ledger (small reviewed Day-1 change) vs separate egress IP | Without it the worker cannot make any HL REST call without risking the Watchlist budget | RB-6 |
| ID-2 | Decide the HL leader source (read-only view of candidate addresses vs manual list) and the ≤ 5 streamed coins | The HL candidate finder has no input otherwise | RB-5, RB-7 |
| ID-3 | Real-data validation: golden mainnet fixtures (pump.fun incl. `buy_v2`, multi-trade, Token-2022, truncated logs, `emit_cpi`; HL fills and one day of `trades`) and one day of HL builder-fills files | Decoders and normalizers are only tested on synthetic data; builder-file format is unverified | RB-4, RB-9 |
| ID-4 | Approve the memecoin risk check list and research thresholds after calibration | FD-5 keeps unknown risk blocked; without an approved policy every memecoin stays `RISK_UNKNOWN`, so research replay can only report rejections (discovery itself still works) | RB-2 |
| ID-5 | Helius Free account + key stored as a secret | Solana ingestion beyond fixtures needs an RPC key; public RPC is not for production use | RB-8 |
| ID-6 | Migration ordering: new `discovery` schema comes after the current chain (PR 24, Prompt 3 B1), plus a `discovery_app` DB role in the PR 24 role model | No schema can be created before those land | RB-10 |
| ID-7 | Written FOMO answer | Only needed for **verified** FOMO attribution and any FOMO profile access; discovery runs without it, with FOMO claims kept UNVERIFIED | RB-3 |
| ID-8 | INVO verification message formats: EVM uses an EIP-191 / EIP-712 off-chain message; Solana needs an off-chain message format that cannot be parsed as a transaction (FD-12), plus a 30-min challenge store and 90-day expiry job (FD-8..FD-10) | Required before the INVO opt-in flow can be implemented; owned by the INVO design | INVO thread |
| ID-9 | Involio confirmation channel for wallets that cannot sign messages (FD-13) | Depends on Involio answering the separate data-access request | INVO thread |

Not dependencies for V1.1 Discovery: RB-1 (settled in principle; only gates Shadow), RB-11 (Shadow capital pool; Shadow not authorized), RB-12 (accepted history-depth limitation).

## Unresolved blockers (status after FD-16, 2026-12-11)

Only items still open. Settled or non-blocking: RB-1 (approved in principle, gates Solana Shadow only), RB-11 (Shadow capital; Shadow not authorized), RB-12 (accepted history-depth limit).

| # | Blocker | Blocks | Owner |
|---|---|---|---|
| UB-1 | **Authorization to build the offline research tooling** (30-day window enforcement, population-baseline builder, placebo/crowd harness, campaign report). V1.1 implementation is not started, so no validation campaign can run | Validation campaigns 1 and 2 (U1) | Hans |
| UB-2 | **An offline research environment with network access** to Hyperliquid public endpoints (`api.hyperliquid.xyz`, `stats-data.hyperliquid.xyz` are blocked in this cloud sandbox) | Real-data validation; RB-4 | Hans / environment |
| UB-3 | RB-4 + RB-9: verify HL builder-fills files and capture golden mainnet fixtures | Trustworthy decoders; HL attribution | Engineering, after UB-2 |
| UB-4 | RB-5, RB-6, RB-7: HL leader source, limiter integration (P3 vs separate IP), streamed coins | Discovery worker (not the offline campaigns, which run off-production) | Hans |
| UB-5 | RB-8: Helius Free key | Any Solana real data (validation can start HL-only) | Hans |
| UB-6 | RB-2: memecoin risk policy approval after calibration | Solana research replay beyond rejections | Hans |
| UB-7 | RB-3: FOMO written answer (draft not yet sent, as far as recorded) | Verified FOMO attribution; any FOMO profile access | Hans → FOMO |
| UB-8 | INVO: Involio answer (FD-13 path) and the verification message formats (ID-8) | INVO direct evidence; the positive set P1, so recall stays unknown until then | INVO thread / Involio |
| UB-9 | RB-10: existing gates (Prompt 3 not authorized, PR 24 unmerged, production backup + role cutover). Only for anything touching production or migrations | Discovery worker deployment, `discovery` schema | Hans |
| UB-10 | U1-U11 (`VALIDATION-PROTOCOL.md` Part B) | **Any** user-facing classification (NOT AUTHORIZED) | Hans + legal |

## Recommended next steps (after approvals)

1. RB-4 and RB-9 (verification on real data, read-only), then recalibrate thresholds.
2. Send the FOMO request (RB-3).
3. Decide RB-5 to RB-7, then implement the worker behind `DISCOVERY_ENABLED=false` in a PR for review (no deployment).
