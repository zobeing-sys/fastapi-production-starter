# FomoCopy V1: Multi-chain wallet discovery and copy-relationship intelligence

| Field | Value |
|---|---|
| Mode | ISOLATED RESEARCH AND PROTOTYPE. Nothing integrated, deployed or migrated |
| Date | 2026-12-11 |
| Base | `main` @ `cfe5485` (PR 24 untouched) |
| Prototype | branch `claude/project-thread-89gswp`, commit `a97edc6`, folder `research/multichain_discovery/` (59 tests pass, ruff clean). No PR opened |
| Authority | Prompt 1 Master, Prompt 2A-2E, Prompt 3 Day-2 Final (`docs/specs/`), ADR-001 + Amendment 1, FINAL-DECISIONS.md (D1-D9, OD-1..OD-6, Shadow only) |
| Evidence rule | Every provider limit or price below cites a source. Anything not read from a source is marked **INFERRED** |

---

## 0. Summary

1. **A Hyperliquid trade can be attributed to FOMO only through a per-trade builder record**, and even then only to a builder *address*. Fills (`userFills`) carry `builderFee` (an amount) but **no builder address** ([HL info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint.md)). Hyperliquid publishes per-builder daily trade files at `stats-data.hyperliquid.xyz/Mainnet/builder_fills/{builder}/{YYYYMMDD}.csv.lz4` ([builder codes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/builder-codes.md)). The two builder addresses associated with FOMO (`0xb838e4d1…6adb`, `0x2a2b6b09…0d17`) come **only from a third party** (DefiLlama adapter). FOMO itself was not found publishing them. So today every "traded via FOMO" claim stays `UNVERIFIED_EXECUTION_APPLICATION`, by design.
2. **Copy detection is feasible with free Hyperliquid data**, but history is shallow: only the **10,000 most recent fills** per wallet are reachable, so busy bot wallets will often be `INSUFFICIENT_DATA` (coverage incomplete).
3. **The 10-wallet cap is also a Hyperliquid WebSocket limit**: "Maximum of 10 unique users across user-specific websocket subscriptions" per IP ([rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits.md)). Discovery must never use user-specific WebSocket subscriptions on the production egress, or it competes with the Watchlist.
4. **Solana/Pump.fun read-only ingestion is cheap** (Helius Free or Developer tier is enough for research volumes, see section 7). It is **blocked on spec, not on technology**: the Master is Hyperliquid-first (sections 1, 15), and approved D8 makes `RISK_UNKNOWN` block new risk in Shadow. No Solana Asset Risk policy exists, so a Solana "Shadow" would reject every entry. The prototype therefore labels Solana simulation `RESEARCH_REPLAY`, not `SHADOW`.
5. **Name collision found**: "Copy Relationship" already means *a FomoCopy user's relationship to a source trader* (Master section 43, Prompt 3 Shadow mapping). This work uses **Observed Copy Inference** for "wallet B appears to copy wallet A".
6. **Prototype** proves the identity model (no cross-chain collisions), the attribution ladder, atomic checkpoints with idempotent recovery, the copy detector (including two false-positive traps it catches), and a read-only pump.fun replay (buy, partial sell, full sell, fees, slippage, liquidity, dedup).

### Spec conflicts (Master section 0 format)

| # | CONFLICT_DETECTED | Master / approved requirement | This mission | Recommended resolution |
|---|---|---|---|---|
| C1 | Market scope | M §1 "Hyperliquid-first"; M §15 "Initial market: Hyperliquid perpetuals … Do not aggressively expand asset coverage during MVP" | Solana/Pump.fun discovery and future multi-chain Shadow | Keep as research until the product owner writes a Master amendment (like ADR-001 Amendment 1) that admits Solana **Shadow-only** |
| C2 | Term "Copy Relationship" | M §43 / P3 Shadow open: FomoCopy user to source trader | "Copy relationship detection" between external wallets | Use `observed_copy_inference` in code, tables and UI |
| C3 | Asset Risk in Shadow | D8 (approved): RISK_UNKNOWN blocks new risk | Solana Shadow buys | Write and approve a Solana memecoin Asset Risk policy first; until then `RESEARCH_REPLAY` only |
| C4 | Watchlist capacity | M §13 10 real-time wallets; ADR-001 global cap; HL 10 unique WS users per IP | Monitoring many candidate copiers | Discovery uses REST at the lowest limiter priority, or coin-level `trades` WS, never `userFills`/`userEvents` WS on the production IP. Solana monitoring needs its own, separately decided cap |

---

## 1. Data-source feasibility matrix

Legend for the four claim types (Task 1): **A** = verified on-chain activity, **P** = verified protocol interaction, **L** = platform listing, **U** = unverified execution application (default for any app claim).

| Source | What it proves | A | P | L | U | Limits / cost (cited) | Feasibility |
|---|---|---|---|---|---|---|---|
| HL `info` `userFills` / `userFillsByTime` (already used by Day-1) | The wallet's fills: coin, px, sz, side, `startPosition`, `dir`, `hash`, `oid`, `tid`, `fee`, optional `builderFee` | ✔ | only "some builder used" | ✗ | ✗ | Max 2,000 fills per response, only 10,000 most recent fills reachable ([info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint.md)). Weight 20 + extra weight per 20 items; 1,200 weight/min/IP ([rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits.md)). The extra weight per 20 items is **not numerically documented** (Day-1 limiter assumes 1). Free | **High** for recent activity. History depth is the main gap |
| HL WS `trades` (coin-level) | Every trade on a coin with `users: [buyer, seller]` ([subscriptions](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions.md)) | ✔ | ✗ | ✗ | ✗ | Not user-specific, so it does **not** use the 10-unique-user WS limit. Max 10 connections, 1,000 subscriptions per IP. Free | **High** for discovering candidate followers who trade the same coin, same side, seconds after a leader |
| HL `approvedBuilders` / `maxBuilderFee` | The wallet approved builder X (wallet-level, not trade-level) | ✗ | wallet-level only | ✗ | supports | Weight 20. Free | Medium. Supporting evidence only |
| HL builder fills files `stats-data…/builder_fills/{builder}/{date}.csv.lz4` | Trades routed with builder X on that day | ✔ | **✔ per trade** (builder address) | ✗ | → verified only if the builder is officially owned by the app | Free. Address must be lower-case ([builder codes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/builder-codes.md)). **Not reachable from this sandbox** (host not allowed), so column layout and file sizes are **unverified** | **High value, unverified.** First thing to check on a machine with access |
| GoldRush `builderFills` (third-party HL index) | Same as above, queried by builder | ✔ | ✔ (indexer, cross-check) | ✗ | ✗ | "GoldRush-native", no upstream HL equivalent, 1 credit per call, 2,000 fills per response ([GoldRush](https://goldrush.dev/docs/api-reference/hyperliquid-info/builder-fills.md)). Credit price **not retrieved** | Optional fallback |
| FOMO public information | FOMO is a social trading app, Hyperliquid perps (plus Trade[XYZ]) ([FOMO blog](https://fomo.family/blog/perpetuals-now-on-fomo)); self-custodial wallets via Privy, Solana and Base main chains ([Privy case study](https://privy.io/blog/turning-trading-into-a-social-experience-with-fomo)); token trading on Solana, Base, BNB, Ethereum, Monad, Robinhood Chain and fee up to 5 bps per the FOMO help center, quoted by a competitor ([Hyperdash comparison](https://hyperdash.com/learn/hyperdash-vs-fomo)); no automatic copy trading (same source) | ✗ | ✗ | ✔ if a public profile shows a wallet | ✔ | FOMO public profile pages exposing wallet addresses: **not verified**. FOMO terms of use for automated collection: **not checked** | **Low until verified.** Listing never upgrades a trade |
| DefiLlama `dimension-adapters` (`factory/hyperliquid.ts`) | Lists `fomo-perps` builder `0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb` (shared with fomo-spot / fomo-outcome) and `fomo-social-trading-perps` `0x2a2b6b093a9813fbd8cddae800c3d17d46460d17` (from 2026-06-05) ([source file](https://github.com/DefiLlama/dimension-adapters/blob/master/factory/hyperliquid.ts)) | ✗ | ✗ | ✗ | supports | Free | **Third-party ownership claim only.** Good lead; not proof |
| Solana public RPC | Finalized txs | ✔ | ✔ (program ids in tx) | ✗ | ✗ | 100 req/10 s/IP, 40 per method, 100 MB/30 s; "not intended for production applications" ([Solana clusters](https://solana.com/docs/references/clusters)) | Development only |
| Helius (RPC + indexing) | Finalized txs, address history, webhooks | ✔ | ✔ | ✗ | ✗ | Free 1M credits, 10 RPS; Developer $49/mo 10M, 50 RPS; Business $499/mo 100M, 200 RPS ([plans](https://helius.dev/docs/billing/plans)). `getTransaction` / `getSignaturesForAddress` 1 credit; `getTransactionsForAddress` 10 credits per 100 txs; webhook 1 credit per event; DAS 10; LaserStream/WS 20 credits per MB ([credits](https://helius.dev/docs/billing/credits)) | **High.** Recommended primary for research |
| Pump.fun program data | `TradeEvent` (mint, sol_amount, token_amount, is_buy, user, timestamp, virtual/real reserves, fee bps, creator fee bps …), `BondingCurve.complete`, `migrate` to PumpSwap ([pump-public-docs IDL](https://github.com/pump-fun/pump-public-docs)). Program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`, PumpSwap `pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA`, Pump Fees `pfeeUxB6…` | ✔ | ✔ | ✗ | ✗ | Free (comes with the tx). Fee rates vary (fee program, creator fee, cashback, holder rewards), so **read fees from each event, never hard-code** | **High.** Decoder in prototype; not yet checked on real mainnet bytes |
| Nansen API (existing provider) | Leaderboards, smart-money trades, wallet profiler, related wallets, counterparties | ✗ (derived) | ✗ | labels | ✗ | $0.001 per credit; Pro $69/mo monthly with 2,000 credits; `tgm/who-bought-sold` 1, `tgm/dex-trades` 1, `smart-money/dex-trades` 5, `profiler/address/related-wallets` 1, `counterparties` 5, `perp-leaderboard` 5 ([Nansen credits](https://docs.nansen.ai/getting-started/credits.md)). Solana coverage per endpoint **not verified** on that page | Medium. Candidate discovery and enrichment only (Master §9, §14 rule carries over) |
| Birdeye | Token/market data, WS on higher tiers | ✗ (derived) | ✗ | ✗ | ✗ | $39 Lite 2.5M CU 15 rps … $499 Business 60M CU 100 rps; WS from Starter Plus $125 ([pricing](https://data.birdeye.so/docs/guides/payment/pricing)). Wallet endpoints per package **not verified** | Optional, for token metadata / price cross-checks |
| Allium, Bitquery, Dune | Indexed HL builder fills / Pump.fun trades | ✗ (derived) | ✔ (indexed) | ✗ | ✗ | Pricing **not retrieved** | Not evaluated further |

**Rules carried into the design**

* Indexers and Nansen are *cross-check and discovery* sources. Execution-relevant state comes from the venue / finalized chain (Master §9, §14: "CURRENT HYPERLIQUID STATE WINS"; the Solana equivalent is the finalized ledger).
* `confirmed` Solana commitment can be displayed but never advances a checkpoint or verifies activity.
* A wallet appearing on FOMO (listing) says nothing about whether any given trade went through FOMO.

---

## 2. Architecture

```
            ┌──────────────── discovery (new, separate process, lowest priority) ───────────────┐
 HL REST ──►│ HL fill reader ─┐                                                                 │
 HL WS trades►│ candidate finder ├─► normalizer ─► activity_events ─► copy inference (batch) ──►│ research views
 HL builder ►│ builder-fills ───┘        │              ▲                                         │ (internal only)
 files       │                          ▼              │                                          │
 Solana RPC ►│ Solana reader ─► pump decoder ─► evidence_records / protocol_attributions        │
 (Helius)    │       │                                                                           │
             │       └─► Solana RESEARCH_REPLAY (read-only, SHADOW_ONLY assets) ─► replay ledger  │
             └────────────────────────────────────────────────────────────────────────────────────┘
                      ▲ no imports either way ▼
 Day-1 (unchanged): position_monitor_worker, watchdog, public_market_worker, Watchlist, Asset Risk, limiter
```

Principles

1. **Separate process, separate tables, separate budget.** Discovery is a new worker (when authorized). It does not share code paths with `position_monitor_worker`. It uses the durable limiter (`rate_limit_priority`) only at the lowest priority, or better a separate egress IP, so it can never consume the Watchlist's Hyperliquid weight or WS user slots.
2. **Venue-agnostic core, venue adapters at the edge.** `identity`, `evidence`, `events`, `checkpoints` and `copy_detection` know nothing about Hyperliquid or Solana. Adapters (HL fills, pump.fun) produce `ActivityEvent`. The parallel INVO/Involio work can add its own adapter on the same core without duplicating it.
3. **Evidence first.** Every event and every attribution points to an `evidence_record` (source, method, retrieved_at, raw payload hash). Labels are computed from evidence, never stored as free text.
4. **Nothing in this extension can sign, order, move funds or change authorization.** Solana assets are `SHADOW_ONLY` by construction (no other enum value exists in the adapter).
5. **Outputs are internal research data.** Copy inferences about third-party wallets are not shown to owners in Base44 until a product decision covers it (privacy and reputational risk of calling someone a "copier").

---

## 3. Wallet and event schemas

Prototype: `mcd_proto/identity.py`, `evidence.py`, `events.py`, `checkpoints.py`. Below is the **proposed** PostgreSQL shape for a later, reviewed migration. **It is not a migration** and creates nothing.

### 3.1 Identity rules

| Rule | Why |
|---|---|
| Wallet key = `<namespace>:<reference>:<address>` (CAIP-10 style): `hypercore:mainnet:0x…`, `eip155:999:0x…` (HyperEVM), `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp:<base58>` | The same 0x string on HyperCore, HyperEVM and Base becomes three keys; a base58 key can never equal a hex key. `hypercore:mainnet` is a project-local namespace (**INFERRED**, no CAIP-2 registration found) |
| EVM hex lower-cased; Solana base58 **case preserved**, must decode to 32 bytes and re-encode identically | base58 is case-sensitive; lower-casing Solana keys would merge different wallets |
| Cross-chain "same owner" only via `wallet_links` with a basis and evidence. `FUNDING_FLOW_HEURISTIC` is never "verified" | Prevents silent identity merging |
| Instruments are chain-qualified: `hypercore:mainnet:perp:BTC`, `solana:…:mint:<mint>`. Symbols are display only | Memecoin symbols collide constantly; HL `SOL` perp is not any Solana mint |
| The existing `trader_candidates.wallet_address` CHECK (`^0x[0-9a-f]{40}$`) stays. Multi-chain wallets live in new tables | Keeps Day-1 untouched and structurally prevents Solana wallets from entering the Watchlist |

### 3.2 Proposed tables (DDL sketch, not applied)

```sql
-- identity
chain_wallets(wallet_key text PK, chain text, address text, first_seen_at, UNIQUE(chain,address))
wallet_links(id PK, wallet_a, wallet_b, basis text CHECK(...), evidence_ids text[] NOT NULL CHECK(cardinality>0))
instruments(instrument_key text PK, chain text, kind text CHECK(kind IN ('perp','spot','mint')),
            venue_id text, token_program text NULL, decimals int NULL, symbol_display text NULL)

-- provenance (append-only, like Day-1 audit tables)
evidence_records(evidence_id text PK, source text, method text, retrieved_at timestamptz,
                 raw_sha256 text, raw jsonb, finality text)            -- trigger: no UPDATE/DELETE
app_address_registry(app text, chain text, address text, role text,
                     ownership text CHECK(ownership IN ('OFFICIAL','THIRD_PARTY','UNKNOWN')),
                     source_url text, PRIMARY KEY(chain,address,role))
trade_link_records(chain, trade_ref, linked_address, role, evidence_id, PRIMARY KEY(chain,trade_ref,linked_address))

-- activity
source_transactions(chain, tx_id, block_ref, occurred_at, failed bool, evidence_id, PRIMARY KEY(chain,tx_id))
activity_events(event_id text PK,                                   -- sha256(chain|tx_id|component|wallet_key)
                wallet_key, instrument_key, action, direction, size_delta numeric, position_before numeric,
                position_after numeric, price numeric, notional_quote numeric, quote_asset, fee_quote numeric,
                occurred_at, chain, tx_id, component, order_hint int, consistency text, protocol text,
                evidence_id, normalization_version,
                UNIQUE(chain, tx_id, component, wallet_key))
protocol_attributions(event_id, headline text, execution_app text NULL, execution_app_verified bool,
                      reasons jsonb, evidence_ids text[])

-- checkpoints
stream_checkpoints(stream_key text PK, cursor jsonb, version int)   -- advanced in the same tx as the events

-- copy inference (internal research output)
copy_inference_runs(run_id PK, policy_version, window_start, window_end, created_at)
copy_inference_results(run_id, leader_key, follower_key, label, features jsonb, reasons jsonb,
                       counter_evidence jsonb, direct_evidence_ids text[], PRIMARY KEY(run_id,leader_key,follower_key))
direct_copy_evidence(evidence_id PK, kind, leader_key, follower_key, verified_by text NOT NULL)
```

### 3.3 Source transaction identity

| Venue | `tx_id` | `component` | Note |
|---|---|---|---|
| Hyperliquid | fill `hash` | `tid:<tid>` | Buyer and seller fills share `tid`, so the event id always includes the wallet. Never ingest with `aggregateByTime` (merges fills) |
| Solana | signature | `pump:ev:<ordinal>` (prod: `ix:<outer>.<inner>:ev:<n>`) | `block_ref = slot:<n>`; `order_hint` = index in block when known (from `getBlock`), else same-slot order is **unknown** |

### 3.4 Durable checkpoints

* Events and the new cursor commit in **one transaction**; a crash before commit changes nothing (tested).
* Optimistic `version` stops two workers advancing one stream (tested).
* HL resume uses `startTime = last_time_ms` (inclusive overlap) because one millisecond can hold several fills and the 2,000 cap can cut inside it; dedup makes the overlap idempotent (tested).
* Solana: newest **finalized** signature fully processed. If a listed signature is not yet retrievable at `finalized`, processing stops before it so the cursor never skips it (tested).

---

## 4. Copy-detection methodology

Prototype: `mcd_proto/copy_detection.py`, policy `copy-inference-0.1.0-proposed` (all thresholds **PROPOSED**, not approved).

### 4.1 Features

| Feature | Definition | Why |
|---|---|---|
| Asset + direction | Same chain-qualified instrument and direction only. No cross-venue mapping (HL `SOL` perp ≠ any Solana mint) | Prevents symbol coincidences |
| Event ordering | Follower entry strictly after leader entry. Same instant (HL) or same slot without in-block index (Solana) = **AMBIGUOUS, never counts** | Ordering is the core causal signal |
| Time lag | Lag ≤ 300 s (HL) / 120 s (Solana); median and MAD; strong needs MAD ≤ max(10 s, ½ median) | Bots copy with consistent latency |
| Relative sizing | Spread of log(follower notional / leader notional) over matched entries in the same quote asset | Proportional sizing is typical of copy tools |
| Repetition | Matched count, distinct instruments, distinct days | One coincidence is not a pattern |
| Close / reduction similarity | Follower REDUCE/CLOSE matched to a prior leader REDUCE/CLOSE with reduced share within ±0.2 | Copy tools mirror exits too |
| Null model | Leader timeline circularly time-shifted by 99 fixed offsets; p = (1 + #shifts ≥ observed) / 100 | Controls for "both trade popular assets a lot" (deterministic, reproducible) |
| Lead/lag asymmetry | Same matching with roles swapped: (fwd − rev)/(fwd + rev) | A common driver gives symmetric timing; a copier only follows |
| Leader specificity | Share of other population wallets that explain the follower's entries as well as the leader does | ≥ 20 %: common signal (news). A few: co-copiers or shared upstream, cap at SUSPECTED |

### 4.2 Labels

| Label | Rule |
|---|---|
| `CONFIRMED_BY_DIRECT_EVIDENCE` | **Only** an allowlisted, verified direct-evidence record naming exactly this leader and follower: an app's official copy record, an on-chain copy-program account that binds the two, or a follower-signed declaration. A third-party "copier" label is rejected. Statistics cannot produce this label |
| `COPY_RELATIONSHIP_STRONGLY_SUPPORTED` | All of: ≥15 matched entries, match rate ≥ 0.6, ≥3 instruments, ≥3 days, p ≤ 0.01, asymmetry ≥ 0.6, lag consistent, log-size spread ≤ 0.5, ≥5 follower exits with exit similarity ≥ 0.5, **population baseline supplied and leader-specific** |
| `COPY_RELATIONSHIP_SUSPECTED` | ≥5 matched, match rate ≥ 0.4, p ≤ 0.05, asymmetry ≥ 0.3, not a common signal |
| `SIMILAR_ACTIVITY` | At least one ordered match but the suspected bar is not met |
| `INSUFFICIENT_DATA` | Coverage incomplete (e.g. beyond HL's 10,000-fill window), fewer than 5 entries on either side, or no ordered match |

Every non-confirmed result carries the reason "correlation only: not a confirmed copier", and `may_be_called_confirmed_copier` is true only for the confirmed label.

### 4.3 What the prototype demonstrated (synthetic fixtures)

| Scenario | Result |
|---|---|
| Real copier (20 cycles, 4 coins, 5 days, 0.1× size, mirrored exits, some own trades) | STRONGLY_SUPPORTED, p = 0.01, lag median 14 s, size ratio 0.1 |
| Same, no population baseline | capped at SUSPECTED ("no population baseline supplied") |
| **News crowd trap**: leader is just the fastest of 9 wallets reacting to the same events | Without population: SUSPECTED (false positive). With population: **SIMILAR_ACTIVITY**, 8 of 8 alternatives explain the follower |
| Co-copier (another wallet copies the same leader faster) | capped at SUSPECTED, `leader_specific = false` |
| Common driver with random order | SIMILAR_ACTIVITY, asymmetry ≈ 0 |
| Follower actually leads | INSUFFICIENT_DATA, reverse matches 20 |
| Same-instant / same-slot without block index | 0 matches, all counted ambiguous |
| HL `SOL` perp vs a Solana token called SOL | 0 matches |
| Third-party "copier" label as direct evidence | rejected; wrong-pair evidence ignored; valid on-chain record gives CONFIRMED |

### 4.4 Discovery funnel (how candidate pairs are found cheaply)

1. Leaders = Watchlist / Top-100 wallets (existing).
2. For each leader fill, take coin-level `trades` (WS or `recentTrades`) in the next ≤ 300 s; collect wallets on the same side (`users[0]` buyer / `users[1]` seller). On Solana, the same with the bonding-curve account's transactions.
3. Keep wallets that recur after ≥ 3 different leader entries (cheap filter).
4. Only then fetch those wallets' fills (REST, lowest priority) and run the full inference with a population baseline drawn from the same funnel.

---

## 5. Solana Shadow adapter design

Prototype: `mcd_proto/solana_pump.py`, `mcd_proto/solana_shadow.py`.

| Concern | Design |
|---|---|
| Read-only | Interface with exactly three methods: `getSignaturesForAddress`, `getTransaction`, `getAccountInfo` (all `finalized`). No keypair type, no signer, no transaction builder, no send. A safety test scans the code for signing/sending/LIVE identifiers and forbidden imports |
| Token buy / sell | Decode pump.fun `TradeEvent` from `Program data:` logs (IDL discriminator `[189,219,127,211,78,230,97,238]`), only while the pump program is the innermost invoked program (events from other programs are ignored). Tolerates appended fields |
| Partial vs full sell | From the wallet's token balance before/after, **summed over all its token accounts for that mint**: after = 0 → CLOSE (full sell), else REDUCE with `reduce_fraction`. Replay sells the same fraction of the replay position; a full leader exit sells everything |
| Consistency | The event's token amount must equal the wallet's balance delta; truncated logs or mismatch → `UNVERIFIED`, excluded from detection and replay |
| Token identity | Mint address + owning token program (SPL Token or Token-2022) + decimals from the mint account. Symbol/name are display only |
| Risk flags (feed a future Solana Asset Risk policy) | Freeze authority set, mint authority set, Token-2022 transfer fee, restrictive extensions (permanent delegate, transfer hook, non-transferable, default account state). Any flag blocks new risk |
| Liquidity evidence | Virtual/real reserves from the latest **verified** TradeEvent on that mint (any trader). Unknown → `LIQUIDITY_UNKNOWN`, older than 30 s → `LIQUIDITY_STALE`. Curve `complete` / migrated to PumpSwap → not supported in the prototype (needs PumpSwap pool reserves from Buy/SellEvent) |
| Slippage | Constant-product quote on virtual reserves (**ESTIMATE**; exact on-chain rounding and fee placement differ by instruction). Reports all-in cost vs spot (`price_impact_bps`) and vs the leader's own fill price (`adverse_vs_leader_bps`); reject above 300 bps (proposed) |
| Fees | Protocol + creator fee bps taken from the event itself (rates vary; never hard-coded). Network/priority fees: to add from `meta.fee` |
| Timing | Max source age 15 s for entries (mirrors approved OD-5 for HL); INCREASE not mirrored by default; exits always processed |
| Recovery / dedup | Atomic events+cursor checkpoint per wallet; replay ledger ignores already-processed event ids; failed txs (`meta.err`) recorded, never turned into events |
| Authorization | `asset_authorization_state()` returns `SHADOW_ONLY` for every token; the enum has no other member |
| Capital | Replay sizes in SOL (0.1 SOL per entry, research value). FomoCopy Shadow capital is USD ($100/$500/$1,000, D1/OD-2) and would need a SOL/USD price source and a separate pool: **decision needed** |

Sample replay (synthetic curve, `run_demo.py`): buy 0.1 SOL → all-in 150 bps vs spot (fee 125 bps + impact), 160 bps worse than the leader's fill; partial sell 25 % → 131 bps; full sell → 143 bps.

---

## 6. Test plan

### 6.1 In the prototype (59 tests, `python -m pytest research/multichain_discovery/tests`)

| Area | Tests |
|---|---|
| Identity | cross-chain non-collision, base58 case and length, wrong address family per chain, key round-trip, links need evidence, symbols not identity |
| HL normalizer | open/increase/reduce/close/flip from `startPosition`, shared `tid` → different event ids, `dir` disagreement reported, spot rejected |
| Attribution | builderFee alone names no app; third-party builder owner stays UNVERIFIED; official owner verifies; other trade's record or indexer source ignored; listing never verifies; pump program = protocol interaction; `confirmed` commitment not authoritative |
| Pump decoder | round-trip with appended fields, foreign program data ignored, buy/partial/full, multi-account balances, mismatch/truncated/failed tx |
| Checkpoints | crash rollback, overlap dedup, stale writer loses, durable across reopen |
| Copy detection | the scenarios in section 4.3 (12 tests) |
| Solana replay | SHADOW_ONLY only, token flags, buy/partial/full, 5 fail-closed rejections, INCREASE and identity mismatch, quote monotonicity and real-SOL bound, crash recovery, not-yet-finalized tx, non-Solana wallet rejected |
| Safety boundaries | no network/DB/signing/`app` imports in the prototype; `app/` never imports it; no Alembic file mentions its tables |

### 6.2 Before any integration (future)

1. **Golden mainnet fixtures** (read-only capture, hashes stored): 20 HL wallets' fills incl. flips/liquidations/TWAP; one day of a FOMO builder file; 50 pump.fun txs incl. `buy_exact_sol_in`, `buy_v2`, multi-trade txs, Token-2022, truncated logs, `emit_cpi` events, migrated curves.
2. Builder-file ↔ `userFills` reconciliation by `tid`/`hash` for one day.
3. Limiter isolation: discovery at full load cannot delay a Watchlist poll (extends Day-1 rate-limit tests).
4. Property tests: event id stability, replay determinism, checkpoint idempotence under random crash points.
5. Detector calibration on labelled pairs (known copy-bot wallets vs known independent traders); measure false-positive rate before any threshold is approved.
6. Privacy test: no inference result reachable through any Base44 route.

---

## 7. Estimated API costs

Unit prices are cited in section 1. **All volumes are INFERRED assumptions**, stated so they can be replaced with measured numbers.

| Workload | Assumptions (INFERRED) | Units | Cost / month |
|---|---|---|---|
| HL copier discovery | 10 leaders × 30 fills/day; coin `trades` WS; 100 candidate wallets × 5 pages of `userFillsByTime` per week | Weight per page ≈ 20 + 100 (if 1 extra weight per 20 items; undocumented) = 120. 100 × 5 × 120 = 60,000 weight/week | $0. But 60,000 weight = 100 minutes of the whole 600/min budget Day-1 is configured with, so it must run at lowest priority, off-peak, or from another IP |
| HL builder files | 2 FOMO-associated builders × 1 file/day | 60 files | $0 (size unknown) |
| Solana leader monitoring, polling | 10 wallets, `getSignaturesForAddress` every 5 s | 172,800 credits/day ≈ 5.2M/month | Helius Developer $49 (10M credits, 50 RPS) |
| Solana leader monitoring, webhooks | 10 wallets × 50 trades/day | 500 events + 500 `getTransaction` per day ≈ 30k credits/month | Free tier (1M). Needs a public HTTPS endpoint = new production ingress: **decision** |
| Solana copier discovery | 10 leaders × 50 buys/day; 120 s of curve-account history per buy via `getTransactionsForAddress` (20 to 500 txs → 10 to 50 credits) | ≈ 750k credits/month + candidate histories ≈ 80k | Free tier fits on credits, but 10 RPS is tight; Developer $49 recommended |
| Replay state | `getAccountInfo` per decision + mint lookups (cached) | < 50k credits/month | included |
| Nansen enrichment (optional) | 50 tokens/day `tgm/who-bought-sold` (1 credit) + 200 profiler calls/day (1 credit) | ≈ 7,500 credits/month | ≈ $7.50 at $0.001/credit on top of the plan |
| Birdeye (optional) | metadata/price cross-check | | $0 (Standard, 30k CU, 1 rps) to $39 (Lite) |

**Recommended research budget**: Helius Developer **$49/month** + existing Nansen + HL free ≈ **$50 to $60/month**. Production-grade Solana streaming (LaserStream, 20 credits/MB) cannot be estimated without measured data volume.

---

## 8. Dependencies and blockers

| # | Blocker | Owner | Blocks |
|---|---|---|---|
| B1 | Master amendment admitting Solana (and any other chain) **Shadow-only** (C1) | Hans | Anything beyond research for Solana |
| B2 | Solana memecoin Asset Risk policy (flags above + curve completion, holder concentration, liquidity floor, age) and its approval (C3, D8) | Hans + design | Solana Shadow (otherwise RESEARCH_REPLAY only) |
| B3 | Official FOMO builder / fee addresses. Today only DefiLlama (third party) lists them | Hans (ask FOMO) or public FOMO docs | Any verified "via FOMO" attribution |
| B4 | Access check for `stats-data.hyperliquid.xyz` builder files (blocked from this sandbox): format, columns, size, retention | Anyone with network access | HL protocol attribution |
| B5 | FOMO terms of use for reading public profiles; whether profiles expose wallet addresses | Hans | Platform-listing evidence |
| B6 | Decision: where discovery runs (separate Railway service + egress IP vs lowest-priority shared limiter) and its weight budget (C4) | Hans | HL discovery worker |
| B7 | Decision: Solana monitoring cap and whether it counts toward "10 real-time source wallets" | Hans | Solana monitoring |
| B8 | Decision: may copy inferences about third-party wallets be shown to users? | Hans | Any UI |
| B9 | Provider account (Helius Developer) and API key handling (Railway secret, never in repo) | Hans | Solana ingestion beyond fixtures |
| B10 | Existing gates still apply: Prompt 3 not authorized, PR 24 unmerged, production backup + role cutover pending. New tables would continue the migration chain after PR 24 / B1 | Hans | Any migration |
| B11 | HL history depth (10,000 fills). Deeper history needs an archive/indexer (Allium, GoldRush; pricing not retrieved) | Research | Inference on very active wallets |

INVO/Involio: the core (identity, evidence, events, checkpoints, detector) is venue-agnostic; an INVO adapter should plug in as another namespace + normalizer rather than a parallel model. No INVO research was duplicated here.

---

## 9. Recommended implementation sequence

| Phase | Scope | Preconditions |
|---|---|---|
| 0 | Decisions B1, B2 (outline), B3, B5 to B8; settle naming (C2) | none (this report) |
| 1 | Verify sources on a machine with access: one day of FOMO builder files, golden HL + pump.fun fixtures; run the prototype decoders on them | B4 |
| 2 | HL-only discovery read path as a **separate worker**, feature-flagged, lowest priority / separate IP; new tables via reviewed migration after the current chain | B6, B10, Day-2 B1 landed |
| 3 | Offline nightly HL copy inference (internal research view), calibration on labelled pairs; thresholds approved as a versioned policy | Phase 2 |
| 4 | HL protocol attribution from builder files; `OFFICIAL` only after B3 | B3, B4 |
| 5 | Solana read-only ingestion (Helius), pump.fun + PumpSwap decoding, RESEARCH_REPLAY | B1, B9 |
| 6 | Solana Asset Risk producer + approved policy, then Solana Shadow in the shared decision engine with its own capital pool, still SHADOW_ONLY | B2, B7, capital decision |
| Never (V1) | Memecoin LIVE_ELIGIBLE / LIVE_AUTHORIZED, signing, order placement, funds movement | |

---

### Sources

* [Hyperliquid builder codes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/builder-codes.md) · [Info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint.md) · [Rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits.md) · [WS subscriptions](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions.md)
* [DefiLlama dimension-adapters `factory/hyperliquid.ts`](https://github.com/DefiLlama/dimension-adapters/blob/master/factory/hyperliquid.ts) · [DefiLlama fomo Perps](https://defillama.com/protocol/fomo-perps)
* [FOMO: Perpetuals now on fomo](https://fomo.family/blog/perpetuals-now-on-fomo) · [Privy: fomo case study](https://privy.io/blog/turning-trading-into-a-social-experience-with-fomo) · [Hyperdash vs fomo (competitor page)](https://hyperdash.com/learn/hyperdash-vs-fomo) · [Wikipedia: Fomo (platform)](https://en.wikipedia.org/wiki/Fomo_(platform))
* [GoldRush builderFills](https://goldrush.dev/docs/api-reference/hyperliquid-info/builder-fills.md)
* [pump-fun/pump-public-docs](https://github.com/pump-fun/pump-public-docs) (IDL `idl/pump.json`, `idl/pump_amm.json`, `docs/PUMP_PROGRAM_README.md`)
* [Solana clusters / public RPC limits](https://solana.com/docs/references/clusters) · [Helius plans](https://helius.dev/docs/billing/plans) · [Helius credits](https://helius.dev/docs/billing/credits)
* [Nansen credits & pricing](https://docs.nansen.ai/getting-started/credits.md) · [Birdeye pricing](https://data.birdeye.so/docs/guides/payment/pricing)
