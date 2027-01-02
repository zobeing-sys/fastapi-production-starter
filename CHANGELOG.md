# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Memecoin rug check (migration 0042, `app/memecoin/rug_check.py`): each paper
  entry is given a PASS, BLOCK or UNKNOWN verdict from the chain (mint and
  freeze authority, Token-2022 rules, share of the ten largest holders). It
  blocks nothing: the strategy lab compares `RUG_PASS` with `RUG_BLOCK`. Pool
  liquidity locks are not checked. `MEMECOIN_RUG_CHECK_ENABLED=false` turns it
  off. Read-only, simulated.
- Memecoin decision journal (`GET /service/memecoin/journal`): each simulated
  buy, skip and sell with its reason and rug check.
- Leader copy paper, second group (`LARGE_LEADERS`): @volatoms (Invo) and ten
  large Hyperliquid accounts picked on 2026-12-31 for regular gains (7+
  winning months of 12, best month at most 35 % of the profit), copied on
  paper from 2027-01-01 with the same rules. Logged once a day as `Leader copy
  paper large`. Read-only public data, no order.
- Leader copy paper (`app/paper_strategy/leader_copy.py`): eight Hyperliquid
  leaders picked on 2026-12-28 from the public leaderboard (positive month
  and all-time, 4+ months, 60 %+ winning months, worst drop under 35 %) are
  copied on paper from 2026-12-29: their fills replayed 2 minutes late at the
  5-minute close, with fees and funding, beside the leaders' own return.
  Logged once a day by trader-discovery as `Leader copy paper`. Read-only
  public data, no order.
- Memecoin exit lab (`app/memecoin/exit_lab.py`): the closed paper entries
  replayed with take-profit (+50 %, +100 %) and stop-loss (-30 %) rules
  instead of selling when the wallet sells, using the swaps of every followed
  wallet on the same token as the prices seen. Logged hourly in the paper
  evidence line (`exit_*`, with coverage). Simulated only.

- Candidate paper test (`app/paper_strategy/candidates.py`): beside the real
  trend trial, trader-discovery logs once a day the forward paper result of
  two strategies found by backtest on 2026-12-25, judged from that day only:
  BTC/ETH weighted by 20/60/120/250-day momentum and scaled to 40 % yearly
  volatility (at most 2x), and BTC/ETH funding carry (spot long, perp short).
  No order and nothing stored.

- Trend trial (migration 0041, `/service/trend-trial`): the owner's real-money
  trial of the daily trend strategy, decided on 2026-12-25. Each day the BTC
  and ETH sides are stored and an alert is raised when one changes; an order
  is sent only when the owner clicks Execute in the app. Hard caps in code
  and database: BTC and ETH only, 25 USD per opening order (27 USD with
  slippage), 1x isolated, IOC only, no new risk below 35 USD of account value
  (the trial pauses), an emergency close-all that only reduces. Signed with an
  Agent Wallet that cannot withdraw (`HL_TREND_MAINNET_AGENT_KEY`); sending is
  off until `TREND_TRIAL_MAINNET_ENABLED=true`, and a preflight signs without
  sending. The signer matches hyperliquid-python-sdk 0.24.1 on a fixed vector.
  Copy trading on Mainnet stays locked.
- Forward paper test of a daily trend strategy on Hyperliquid perps (`app/paper_strategy/trend.py`): 20/50-day moving averages, long or short, ten coins, equal weight, no leverage, chosen by backtest on 2026-12-24 and judged only on days from 2026-12-25. Once a day after the daily close, trader-discovery recomputes it from public candles and funding (lowest-priority work class, 20 requests) and logs `Trend paper start=... days=... return=... max_drawdown=... buy_and_hold=... trades=... positions=...`. Nothing is stored and no order exists. `TREND_PAPER_ENABLED=false` turns it off.
- Memecoin strategy lab: each strategy compares, on the same closed trades, what the trader made himself (his own buy and sell prices from the recorded trades) with what the copy made (`compared`, `trader_avg_return`, `copy_avg_return_same_trades`, `copy_gap`, `trader_win_rate`). The hourly line adds `vs_<key>=compared/trader_avg/copy_avg`.
- Memecoin strategy lab (simulation): the same paper entries compared under six copy filters, each using only what was known when the entry was taken: copy everything, only a wallet's first buy of a token, only buys three times its usual size, only a token another followed wallet bought within the hour, only wallets the copy usually reaches in time (median chase at most 10 %), and first buy plus another wallet. Each is given before and after a fixed 0.15 $ fee per side on a 10 $ stake. Shown as `strategy_lab` in the memecoin ranking and as `lab_<key>=closed/pnl` on the hourly evidence line. No chain read is added.
- Memecoin paper copy: an entry whose market price read is more than 50 % below what the trader paid, or whose copy return is above 50x, is set aside as `suspect` and left out of every result (per wallet, portfolio, strategy lab). The hourly evidence line gives their count and the largest ones (`suspect_top`). The first strategy-lab line showed one such entry turning 253 copies into +13 072 $.

### Changed
- Memecoin Shadow: a followed wallet with no memecoin trade in the last 7 days is dormant. It is read every 6 hours instead of every pass, the ranking marks it `dormant` and ranks it last, and it is active again once a new trade of it is read.
- Memecoin Shadow: a Solana RPC call refused with HTTP 429 or 5xx is tried again up to 3 times (1 s, 2 s, 4 s), and followed wallets are read 0.5 s apart, so a free RPC plan no longer fails wallets with `HTTPError`.
- Followed memecoin wallets are read every 5 minutes instead of every minute (`MEMECOIN_INTERVAL_SECONDS`, minimum 60), to keep Solana RPC usage within a free plan.

### Fixed
- Trend paper test: its first runs on 2026-12-25 were refused (`RateLimitDenied`, the lowest-priority share of the Hyperliquid budget was taken by trader selection) and the day was then counted as done. Every run was in fact refused by the limiter itself: `candleSnapshot` and `fundingHistory` had no response bound, so they failed closed without a log line. They now have their documented page sizes (5000 candles, 500 rates), funding is read page by page, such a refusal is logged, and the 20 daily reads count as market data (P2, the lowest share is held by trader selection most of the day), a refused read waits and is tried again up to 5 times, a refused run is tried again every 30 minutes the same day, and the reads are spread 2 s apart.
- Memecoin ranking: a lot bought and sold in USDC (how traders on Fomo pay) is measured in USD without needing a SOL price; before, every such trade read more than 5 minutes after it happened was excluded as unpriced. `trader_realized_pnl_usd` is added beside `trader_realized_pnl_sol`.

- Owner wallet verification always answered 503 `arbitrum_unreachable`: the public Arbitrum RPC refuses the default Python user agent (HTTP 403). Requests now send a named user agent, and a refused or failed RPC call is logged with its HTTP status or error type.
- Automatic trader selection failed on every tick from 2026-12-23 06:00Z: a trader whose account held a few cents 90 days ago got a 10^14 % return, which overflowed the evaluation table, so the tick stopped before rotation. A starting account under $100 now gives no percentage (the trader fails `return_90d_unmeasurable`), and a row that cannot be stored no longer blocks the other traders.
- Automatic selection: its fills pages (P2) could fill the P2 ceiling and starve the asset-risk refresh (seen in production on the night of 2026-12-22). Work class `TRADER_SELECTION_FILLS` now stops at 40 % of the window, so asset risk always keeps room up to the P2 ceiling.
- Automatic selection: a trader's fills page (weight 120) never fit under the P3 ceiling (150 of 600) beside the monitoring baseline, so every tick read the portfolio and then stopped. Fills are now read under their own P2 work class `TRADER_SELECTION_FILLS` (the cheap portfolio stage stays P3), and a page refused because the window is full is retried after a pause instead of being restarted.

### Added
- Memecoin paper evidence, hourly: trader-discovery logs one line an hour (`Memecoin paper evidence entries=… closed=… wallets_enough=… wallets_enough_positive=… portfolio_taken=… portfolio_pnl_usd=…`), so it can be seen from the logs alone when enough paper copies have closed to judge the followed wallets.
- Memecoin paper copy (migration 0040, simulated): each followed swap seen is followed on paper at the market price read on the chain when it was seen (the newest swap of the token, by a trader or a pool), not at the trader's price. An entry is skipped when the market is already 25% above the trader's price, a BUY seen more than 15 minutes late is not followed, and a sell closes the same share. The ranking adds per wallet `paper` (realistic copy return, win rate, detection delay, price chased) and `paper_portfolio`: the entries replayed under copy rules (10 USD per entry, a wallet copied only after 10 positive closed paper entries, at most 10 open, no new entry after 30 USD lost in a UTC day). Still no Solana key and no transaction.
- Memecoin live stream (`MEMECOIN_STREAM_ENABLED=true`): the trader-discovery worker watches the followed wallets that are not dormant over a websocket `logsSubscribe`, so a swap is seen within seconds instead of at the next 5-minute poll, which stays as the safety net.
- Owner withdrawal wallet (Prompt 6 Section 22, migration 0039): the owner records one public Arbitrum One address, such as a Binance USDC deposit address, through owner-signed routes under `/service/withdrawal/wallet`. It is verified from the receipt of a small test deposit, read on Arbitrum, together with the owner's confirmation that the deposit was credited. It is never replaced silently, and every change is audited. The USDC Hyperliquid → Arbitrum route is registered UNVERIFIED. Nothing moves money.
- Memecoin Shadow module (Solana spot, observation only): followed Solana wallets (`/service/memecoin/wallets`), swaps read from public Solana RPC by the trader-discovery worker while `MEMECOIN_SHADOW_ENABLED=true`, and `/service/memecoin/ranking` with what a copy would have returned (FIFO lots, copy friction of 2% per side shown as an assumption). No Solana key, no transaction.
- Prompt 5 foundation, locked to `MAINNET_DISABLED`: activation states (a database CHECK accepts only DISABLED and STOPPED), Prompt 4 verdict record (NO_GO), jurisdiction gate (UNRESOLVED by default), the $100 capital profile, trader and asset live authorization rules (BTC, ETH, SOL seeded SHADOW_ONLY), funding readiness and live authorization blockers, and `GET /service/mainnet/status`. No Mainnet endpoint, signer, Agent Wallet or order.
- Testnet entries are skipped while Global Health is not HEALTHY (Safe Mode row of the Prompt 4 audit); exits still go. `GET /service/testnet/accounts/{id}/evidence` reports what happened on the Testnet account over a window, for blocker B6 and the re-audit.
- Withdrawal foundation (Prompt 6, no money movement): migration 0036 (providers, routes, beneficiaries, quotes, withdrawals, capital holds, events, provider webhook events), Safe Withdrawable and capital impact rules, the withdrawal state machine, idempotent confirm with one capital hold, read-only `/service/withdrawal/health` (UNAVAILABLE) and `/history`. No transfer or payout code exists.
- Testnet reconciliation (Prompt 4 blocker B3): once a minute the Testnet account is checked against FomoCopy's own fills (`testnet_reconciliations`, migration 0035); a mismatch opens a HIGH incident, and new Testnet entries need a current MATCH. Exits are never blocked.
- Testnet emergency controls (blocker B5): STOP NEW RISK, CLOSE & STOP TRADER and CLOSE ALL as service routes under `/service/testnet/accounts/{id}`; closes are reduce-only and never wait for a risk gate.
- Lot 5b, Testnet mirror follows the copied trader's leverage and margin mode: before each mirrored entry the trader's current setting is read from the public Mainnet clearinghouse state and applied on Testnet with a signed `updateLeverage` action under the order gates. An unreadable setting skips the entry; a setting above the Testnet maximum, a conflict with a position another trader opened, or a refused or lost change refuses it. Exits never change the setting. Runbook `docs/operations/testnet-mirror.md`.
- Lot 6, automatic trader selection (Shadow only): one owner authorization (`/service/auto-selection`) replaces the per-trader monitoring request. The `trader-discovery` worker evaluates the Top 100 pool and the owner's follows against the validated rule (90-day history, PnL positive over 30 and 90 days, drawdown ≤ 35 %, no order above 50 % of gains, ≤ 100 fills a day) from public Hyperliquid data, ranks the traders that pass, and fills the free monitoring slots. A trader that fails or is outranked is paused for new risk, kept until its Shadow positions close, then released. Migration `0034_auto_trader_selection`; runbook `docs/operations/auto-selection.md`; tests `tests/test_auto_trader_selection.py`.

- Prompt 4 lot 5a: **Testnet mirror of Shadow fills**, OFF by default (migration `0033_testnet_mirror`).
  - `app/execution/testnet_mirror.py`: each new Shadow fill of the owner (OPEN, INCREASE, REDUCE, FULL_CLOSE) becomes one IOC Testnet order through every manual-order gate (`manual_orders.place_mirror_order`). The client order id comes from the fill's Execution Intent and `testnet_mirror_records` holds one row per fill, so a decision is never sent twice, even after a restart.
  - Entries are sent only within 90 s of the Shadow fill (otherwise `SKIPPED stale_entry`) and are cut down to the 100 USD Testnet cap. Exits are never refused for their value, are cut down to the open Testnet position, and wait for the next pass when position or market data is missing; later fills never overtake a waiting exit.
  - Turning the mirror on never replays the Shadow history: before its first record it looks only at fills of the last 90 s.
  - The Shadow decision worker runs one mirror pass after each decision pass when `TESTNET_MIRROR_ENABLED=true` (on top of `TESTNET_ORDER_SUBMISSION_ENABLED`, the key, the TESTNET switch and an approved Agent Wallet). Leverage stays the account's setting on Hyperliquid.
  - `SHADOW_PRODUCTION_APPROVED` (default false): the owner's explicit approval to run the Shadow API and the Shadow decision engine with `ENVIRONMENT=production`. Without it, production still refuses both flags.
  - Tests: `tests/test_testnet_mirror.py` (real Shadow fills, fake exchange and info).
- Shadow worker start-up: `SHADOW_BOOTSTRAP_CAPITAL` (`100.00`, `500.00` or `1000.00`) records the owner's capital configuration once, through the capital policy and with an audit record, when the owner has none. Without any capital configuration the engine now waits (one warning) instead of failing on the first event. The worker logs one line at start, with the mirror state.

### Fixed

- Manual Testnet orders: a REDUCE or FULL_CLOSE must now go **against** the account's open position on the asset and be no larger than it. The position is read from public Testnet data (`clearinghouseState`) before anything is written. New refusals (409): `side_does_not_reduce_position`, `no_open_position`, `size_above_position`, `position_unavailable` (the position cannot be read: fail closed). Found on 2026-12-21, when a close was sent as a BUY on a long; the exchange's reduce-only refused it. Reduce-only stays on as a second guard.
- Test `test_register_verify_and_list` used an Agent Wallet expiry one day after a fixed date while the route reads the real clock, so it failed from 2026-12-22. That test now uses an expiry ten years ahead.
- Testnet Agent Wallet key: `HL_TESTNET_AGENT_PRIVATE_KEY` is now accepted as wallets display it (with or without `0x`, quoted or not, stray whitespace) and normalised to `0x` + 64 hex. A malformed key is still refused (`agent_key_invalid`); the error and its log line name only the shape problem (`wrong_length`, `non_hex_characters`, `looks_like_an_address`), never the value.

### Added

- Prompt 4 batch 4: manual single Testnet order, **locked by default**. No migration. No worker, pipeline or copy path sends orders; an operator asks for one order at a time.
  - `app/execution/manual_orders.py`: the only caller of the batch 3 order path. Before writing anything it checks the submission flag, the configured key, the operator TESTNET switch, an ACTIVE + APPROVED Agent Wallet whose address is the key's address, the event (OPEN, REDUCE or FULL_CLOSE), a value cap of 100 USD (size times limit price) and the asset in the Testnet perpetuals universe. Each request is its own intent and client order id, sent once as IOC; the account's worker lease is held for the request and given back after it.
  - `refresh_order`: reads public Testnet evidence (`orderStatus`, `userFillsByTime`) for an order whose result is unknown, or SUBMITTED for more than 2 minutes (then marked `WORKER_CRASH`), and applies the existing resolution rules. It never sends anything to the exchange.
  - Routes (service token): `POST /service/testnet/orders`, `GET /service/testnet/orders`, `POST /service/testnet/orders/{cloid}/refresh`, `GET /service/testnet/markets/{asset}`. Every refusal names its gate (409), invalid orders are 422.
  - Testnet info client: read types `meta`, `allMids`, `orderStatus`, `userFillsByTime` added (public reads only). `locks.release_worker_lease` added.
  - Tests: `tests/test_testnet_manual_orders.py` (fake exchange and info). The batch 3 guard now allows exactly one caller of the order path, `execution/manual_orders.py`.
- Prompt 4 batch 3: Testnet signer and order path, **simulated and OFF** (migration `0032_testnet_order_submission`). Nothing in the application calls it; no order is sent.
  - `app/execution/testnet_signer.py`: signs Hyperliquid L1 actions for Testnet only (phantom agent source "b", no vault, no expiry), with the key from `HL_TESTNET_AGENT_PRIVATE_KEY`; matches signature vectors from the official Hyperliquid SDK.
  - `app/execution/order_wire.py`: one IOC limit order per Execution Intent, exact Decimal wire values, tick and size rules, reduce-only for risk-reducing events; REVERSAL refused.
  - `app/execution/testnet_exchange.py`: gated submission (backend flag `TESTNET_ORDER_SUBMISSION_ENABLED`, operator TESTNET switch, order state, APPROVED Agent Wallet, worker lease, execution lock, clock gate), then nonce, signature and SUBMITTED evidence before the network call; transport errors and unreadable answers become ORDER_STATUS_UNKNOWN.
  - New runtime dependencies: `eth-account`, `msgpack`. Static guards rescoped so only the Testnet signer may import `eth_account` and only the Testnet exchange client may use the Testnet exchange route.
  - Tests: `tests/test_testnet_orders.py` with a fake exchange.
- Prompt 3 / Day-2 report (Sections 77-81), `docs/reports/day2-report.md`. Documentation only.
  - 53 critical controls: 51 PASS at level 4, 2 UNVERIFIED (Day-1 critical controls never established as PASS: Prompt 2 NO_GO; the stack is not yet confirmed by CI).
  - DAY-2 COMPLIANCE 96.2 %. **PROMPT 4 READINESS = CONDITIONAL_GO**: Prompt 4 may be built in development, with no Testnet order, Agent Wallet, Mainnet action or funds until both blockers are cleared. The Prompt 2 NO_GO for production stands.
- Prompt 3 / Day-2 gate controlled tests (Sections 64-76), **SHADOW ONLY, development and synthetic testing only**. No migration, no route, no application change.
  - `tests/test_day2_gate.py`: the $100, $500 and $1,000 configurations end to end; timer answers at 10 s and 59 s; PostgreSQL lost during a timer and during an open lifecycle; worker restart with durable state; an existing position turning RISK_HIGH; post-entry actions without a timer; Alpha/Beta/Gamma attribution; state recovery; a full lifecycle with every outbound connection guarded.
  - `docs/reports/day2-gate-test-map.md`: each Section 64-76 item mapped to its test (level 4 evidence).
  - CI step "Run Day-2 gate controlled tests (Sections 64-76)".
- Prompt 3 / Day-2 batch B5b alerts and audit coverage, **SHADOW ONLY, development and synthetic testing only** (migration `0029_shadow_alerts`). Not deployed; contract Section 11 approved by the product owner on 2026-12-19.
  - `app/decision/alerts.py`: the Section 62 catalogue (CRITICAL, HIGH, WARNING, INFO), stored once per occurrence in the append-only `shadow_alerts` table.
  - A CRITICAL alert opens a Day-1 incident (service `backend`, type `DAY2_<code>`), so Global Health stops new Shadow risk until it is resolved.
  - Hooks in decisions, the ledger, the Pending Entry worker and the health gate; ledger mutations are audited as `SHADOW_OPEN`/`SHADOW_INCREASE`/`SHADOW_REDUCE`/`SHADOW_FULL_CLOSE`, Pending Entries as `SHADOW_PENDING_ENTRY_CREATED`, `AUTO_FALLBACK_SIMULATED` and `USER_OVERRIDE_SIMULATED`.
  - `GET /shadow/lab/summary` gains the `alerts` block (today's counts and grouped items).
  - Tests: `tests/test_day2_shadow_alerts.py` (including the Section 63 coverage map); CI step "Run Day-2 B5b alerts and audit coverage tests".
- Prompt 3 / Day-2 batch B5a Shadow Lab API, **SHADOW ONLY, development and synthetic testing only**. No migration; contract Section 10 approved by the product owner on 2026-12-19.
  - `GET /shadow/lab/summary` (3.3 full): capital, Management Reserve usage, health from Global Health with `new_shadow_risk`, today's opportunity counts, open positions and attribution, simulated performance and Copy Fidelity.
  - `GET /shadow/performance?window=today_utc|7d|30d|all` (3.9): simulated P&L (gross, fees, slippage, net), outcomes, drawdown, duration, capital use, opportunities, Copy Fidelity and counterfactual totals.
  - `app/services/shadow_lab.py`; the 3.1 capital block moved there from the route module.
  - Tests: `tests/test_day2_shadow_lab_api.py`; CI step "Run Day-2 B5 Shadow Lab and performance API tests".
- Prompt 3 / Day-2 batch B4b Shadow evidence, **SHADOW ONLY, development and synthetic testing only**. No migration and no route; contract Section 9 approved by the product owner on 2026-12-19.
  - `app/decision/shadow_evidence.py`: read-only counterfactuals (`HYPOTHETICAL`, costs excluded), Copy Fidelity (`COPY_FIDELITY_NOT_PROFITABILITY`), Shadow performance (`SIMULATED`: gross, fees, slippage, net, wins/losses, drawdown, duration, capital use, opportunity counts) and per-trader Copyability evidence (`SHADOW_EVIDENCE_NOT_MAINNET_PROOF`, not applied to the score).
  - NEW OPEN decisions store `decision_detail.shadow_evidence`.
  - Fill model `shadow-fill-v1.1.0`: exit fees and slippage are charged on the value executed (closed size × reference price) instead of the entry value.
  - Tests: `tests/test_day2_shadow_evidence.py`; CI step "Run Day-2 B4b Shadow evidence tests".
- Prompt 3 / Day-2 batch B4 Shadow executor and Attribution Ledger, **SHADOW ONLY, development and synthetic testing only** (migration `0028_shadow_executor_ledger`). Not deployed; contract Section 8 approved by the product owner on 2026-12-19.
  - `app/decision/shadow_fill.py`: provisional fill model `shadow-fill-v1.0.0` (observed mark price, slippage from a 5 bps floor or the impact spread, 0.045 % taker fee, never a later price).
  - `app/decision/shadow_ledger.py`: one simulated fill per accepted decision, in the decision's transaction; account-style positions with per-trader mappings; the Attribution Ledger; reconciliation after every mutation, audited on mismatch; FULL_CLOSE confirmed only at zero mapped exposure; Management Reserve usage.
  - The Risk Engine's daily loss now includes simulated fees and slippage.
  - `GET /shadow/positions` and `GET /shadow/positions/{id}` (contract 3.8), owner-scoped.
  - Contract Section 7 wording fixed: an override of Base Unit has sizing source `BASE_UNIT`, as implemented in B3.
- Prompt 3 / Day-2 batch B3 Pending Entry and 60-second timer, **SHADOW ONLY, development and synthetic testing only** (migration `0027_shadow_pending_entries`). Not deployed; contract Section 7 approved by the product owner on 2026-12-19.
  - An accepted NEW OPEN creates one durable Pending Entry (`app/decision/pending_store.py`) that reserves its Base Unit and a position slot for 60 s.
  - `app/decision/pending.py`: the worker re-checks active entries every pass and revalidates them at T+60 (or at once with `execute_now`) with the current capital and gates. The result is a child decision and one terminal status: `EXECUTED_SHADOW`, a `CANCELED_*` status or `EXPIRED`.
  - Sizing at T+60: Fallback Maximum without override, otherwise the owner's single override (Base Unit, Fallback Max or a custom amount), still capped by the Risk Engine.
  - `GET /shadow/pending-entries`, `GET /shadow/pending-entries/{id}` and `POST /shadow/pending-entries/{id}/override` (contract 3.4, 3.5, 3.6), owner-scoped and idempotent.
  - Append-only tables, advisory locks instead of row locks, and audit events for every override and resolution.
- Prompt 3 / Day-2 batch B2 decision pipeline, **SHADOW ONLY, development and synthetic testing only** (migration `0026_shadow_decision_pipeline`). Not deployed; the scoring policy is PROVISIONAL.
  - `decision-engine-v1.3.0-provisional` (`app/decision/scoring_policy.py`): Trader Score, Copyability, Copy Quality, Opportunity Score and the AUTO profiles STANDARD >= 50, SELECTIVE >= 65 and BEST_OPPORTUNITIES_ONLY >= 75. Missing inputs give `INSUFFICIENT_DATA`, never a number. `decision-engine-v1.0.0` and every risk limit are unchanged.
  - Return component (decision S8): 30-day total PnL over the current account value, ramped 0–25% (decision S9 lowered the ceiling from 50%). Nansen ROI is profit per dollar traded, so it is stored for audit only and never scored. A zero or negative account value gives `INSUFFICIENT_DATA`.
  - `app/decision/pipeline.py`: decides every pending source event in order. Asset Risk, Capital Engine, Risk Engine, signal, Global Health and pause blockers apply before scores. OPEN candidates are ranked and stored in one transaction; a REVERSAL is a FULL_CLOSE then an OPEN; exits are never blocked.
  - Stored decisions are the only checkpoint, so a restart neither skips nor repeats an event. Accepted decisions are projected as Shadow positions until the B4 executor exists.
  - `GET /shadow/opportunities` (contract 3.7): filters, cursor pages, owner-scoped, without scores or predictions.
  - `app/workers/shadow_decision_worker.py` runs only with `SHADOW_DECISION_ENGINE_ENABLED=true`, which settings refuse in production. It is not part of any deployment.
- Prompt 3 / Day-2 batch B2 foundations, **SHADOW ONLY, development and local testing only** (migration `0025_shadow_api_foundations`). No decision pipeline, scoring, worker or network call.
  - Shadow API routes `GET` / `POST /shadow/capital-configuration`, `GET /shadow/traders` and `POST /shadow/traders/{wallet}/pause` / `/resume`. They exist only with `SHADOW_API_ENABLED=true`, which settings refuse in production.
  - Every `/shadow` route needs the service token and a v2 owner signature, GET included, and answers with the contract envelope and error codes. Database failures answer 503 and write nothing.
  - Idempotent writes: the result is stored with the change in one transaction (`shadow_api_requests`).
  - Pausing a trader is append-only (`shadow_trader_pause_events`) and survives unfollow and re-follow.
  - `SHADOW_PRIMARY_OWNER_ID` maps one Base44 user id to the Day-1 Follow owner `primary`; unset fails closed.
  - `persist_decision_once()` and a unique index allow one primary decision per source event and type.
  - Scoring policy proposal (`docs/architecture/b2-scoring-policy-proposal.md`): draft, not approved, not in code.
- Asset Risk gate action `SHADOW_NEW_OPEN` (F2, no migration): a separate decision for opening a simulated position.
  - RISK_UNKNOWN, RISK_HIGH, RISK_BLOCKED, unregistered assets, hard blockers and assets with a revoked live authorization are blocked. RISK_NORMAL needs a current signed certification and fresh critical evidence.
  - RISK_CAUTION passes only within the CAUTION limits (at most one Base Unit, one CAUTION position, GOOD entry), and is blocked when the caller does not supply those facts.
  - `SHADOW_OBSERVE` and all live actions are unchanged. `risk-v1.0.0` in the Risk Engine still blocks RISK_CAUTION.
- Prompt 3 / Day-2 batch B1: shared Decision Engine foundations, **SHADOW ONLY** (migration `0024_day2_foundations`). No worker, route, network call, order or signing; nothing reads these tables yet.
  - `app/decision/`: pure, deterministic and versioned in code (OD-4). `policy.py` holds `decision-engine-v1.0.0`, `capital-v1.0.0`, `risk-v1.0.0` and `order-sizing-v1.0.0` with the values approved on 2026-12-11 for Shadow only (D1, D2, D3, OD-1 to OD-6, A1); `register_policies()` stores each version once in `policy_versions` and fails closed on any mismatch.
  - Capital Engine: capital exactly $100 / $500 / $1,000; STANDARD 10 units (default) or CUSTOM 8 units for $100 only; Management Reserve = 1 unit and never part of new-risk capacity; fallback maximum 25%; max 3 positions; `final_auto_fallback` = MIN of the six Prompt 3 Section 12 terms, $0 for RISK_HIGH / RISK_BLOCKED.
  - Risk Engine: PASS / PASS_WITH_REDUCED_SIZE / BLOCK with sorted reasons and canonical input/output hashes. Gross-notional limits (90% portfolio, 25% asset) independent of leverage; reduced size below the asset minimum blocks; max 2 traders per asset; 10% daily simulated loss; 15 s event age for OPEN and INCREASE; Entry Quality GOOD <= 0.3%, MOVED <= 1.0%, TOO_LATE > 1.0%; every asset risk state except RISK_NORMAL blocks new risk; REDUCE and FULL_CLOSE are never blocked.
  - Order Sizing: price <= 5 significant figures and <= (6 - szDecimals) decimals; size rounded down to szDecimals, notional never above the target, never padded to the asset minimum (`UNIT_TOO_SMALL_FOR_ASSET`); leverage min(3, asset max), isolated; partial REDUCE below the minimum deferred and accumulated; FULL_CLOSE below the minimum flagged `EXIT_BELOW_MINIMUM_UNVERIFIED`.
  - T10 decision (product owner, 2026-12-13): an order reduced below the asset's minimum executable notional is BLOCKED with `UNIT_TOO_SMALL_FOR_ASSET`; the calculated amount is kept for audit (`calculated_notional`). Minimums are asset-specific (`AssetExecutionConstraints`, per-venue table plus per-asset overrides; no universal $10). See `docs/architecture/day2-t10-minimum-notional.md`.
  - Append-only tables `policy_versions`, `capital_configurations`, `execution_intents` (triggers from 0023, listed in `APPEND_ONLY_TABLES` for runtime INSERT + SELECT only). `execution_mode` is CHECKed to `SHADOW`, `live_eligible` to false, and all five Master Section 6 versions are NOT NULL. `persist_intent()` writes an `EXECUTION_INTENT_RECORDED` audit event in the same transaction.

### Security

- PostgreSQL role separation (no new migration):
  - Alembic and the operator tools use `MIGRATION_DATABASE_URL`. It is required when `ENVIRONMENT=production` and must use a different database user from `DATABASE_URL`. Outside production it falls back to `DATABASE_URL`. `DATABASE_URL` is for the API and workers only.
  - `DB_OWNER_ROLE`: the migration connection runs `SET ROLE <owner>`, so a NOLOGIN owner role owns every object. Migrations refuse to run if the role switch did not happen.
  - `DB_RUNTIME_ROLE`: Alembic re-applies the least-privilege runtime grants (`app/db/privileges.py`) after every upgrade. The runtime role gets DML on operational tables; INSERT and SELECT only on `audit_events`, certifications, nonces and evidence snapshots; SELECT only on `risk_reviewers` and `alembic_version`; no TRUNCATE, TRIGGER, grant option or schema CREATE.
  - `python -m app.db.privileges inspect | show-grants | show-ownership` provides a read-only privilege check and prints the operator SQL.
  - Reviewer and snapshot row locks (`FOR SHARE`) are replaced by advisory locks, because the runtime role cannot take row locks on tables it may only read. The lock order is now reviewer, then asset, for both certification and revocation.
  - The reviewer CLI uses the migration/owner connection.
  - Production plan: `docs/operations/postgres-role-separation.md`.

- Signed Asset Risk certification (migration `0023_asset_risk_signed_cert`); replaces the unsigned `certify_risk_normal` / `review_elevated_risk` calls described below:
  - Per-reviewer Ed25519 public-key allowlist (`risk_reviewers`, permissions CERTIFY / REVIEW). Keys are registered and revoked only with the operator CLI `python -m app.services.asset_risk_reviewer_cli` (no HTTP route), which refuses private key files. The server never generates, receives or stores a private key; reviewers sign locally with `tools/reviewer/asset_risk_review_sign.py`, which is outside the `app` package and not copied into any image.
  - `POST /service/assets/{id}/risk-reviews` needs the service token AND a reviewer signature over reviewer, asset, decision, evidence snapshot id + content hash, policy version, approval scope (SHADOW / MAINNET), review note hash, UUIDv4 nonce and issue time. Validity window is the database clock (120 s old, 30 s ahead at most). Nonces are single use and consumed before any risk precondition is checked. Unknown, revoked, unpermitted, expired, replayed or invalid requests are refused and audited. `GET /service/assets/{id}/risk-evidence/latest` returns what a reviewer signs.
  - Evidence is trusted only if the authoritative collector wrote it: snapshots now store the raw provider inputs, producer and a content hash; certification recomputes every critical check from the raw inputs with the server policy and refuses on any mismatch. Caller clock, thresholds and provenance are never used.
  - Legacy RISK_COVERAGE_COMPLETE and any RISK_NORMAL without a matching, unexpired, unsuperseded signed record under the current policy from an ACTIVE reviewer are rejected by the gate and by Global Health; the migration lapses existing unsigned RISK_NORMAL assets to RISK_UNKNOWN (audited).
  - Append-only audit: database triggers reject UPDATE / DELETE / TRUNCATE on `audit_events`, evidence snapshots, nonces and certification records; reviewer rows only allow ACTIVE to REVOKED. Accepted decisions form a SHA-256 hash chain; Global Health re-verifies links, hashes and every signature and reports REQUIRES_REVIEW on any integrity failure.
  - Reviewer revocation locks the reviewer row (serialized with in-flight certifications) and lapses every asset certified by that key to RISK_UNKNOWN.
  - Mainnet asset-risk policy approval defaults to FALSE (`MAINNET_APPROVED_POLICY_VERSIONS` is empty; changeable only in code, no environment switch). `asset-risk-v1.0.0` is approved for SHADOW only. Live actions are blocked with `policy_not_approved_for_mainnet` and need a MAINNET-scope certification. Execution stays DISABLED.
  - New dependency: `cryptography==51.0.1`.

### Changed

- Asset Risk final compliance (migration `0022_asset_risk_evidence`, policy `asset-risk-v1.0.0`):
  - Asset Authorization, Asset Risk State and Risk Coverage stay separate. RISK_NORMAL now requires a reviewed certification (`certify_risk_normal(reviewed_by, review_note)`) that reads persisted evidence only and refuses unless the latest evidence snapshot is current, produced under the current policy version and every critical check passed, every critical coverage category is VERIFIED and unexpired, and no unresolved non-INFO risk event exists. The former caller-supplied `coverage_inputs` certification is removed. Certifications expire after `certification_ttl_seconds` (24 h default) and lapse to RISK_UNKNOWN (audited, `CERTIFICATION_EXPIRED`).
  - Critical checks for a reviewed RISK_NORMAL: asset identity, market availability, market suspension, price integrity, liquidity, order-book depth, spread and execution feasibility (7 risk categories). The other 9 categories stay visible with their actual coverage; while any lacks evidence the asset carries RISK_COVERAGE_INCOMPLETE and coverage level PARTIALLY_SUPPORTED (Master §21 vocabulary). Nothing claims an asset is fully screened. Thresholds are env-overridable policy values (`FOMOCOPY_ASSET_RISK_*`).
  - Read-only evidence producer from Hyperliquid `metaAndAssetCtxs` (weight 20, once per run) and `l2Book` (weight 2 per asset, at most 10 assets per run) through the shared weighted limiter under work class ASSET_RISK_REFRESH (P2). Evidence snapshots record policy version, source, source time, collection time, expiry and every check with its inputs. Failing checks escalate risk (deduplicated, escalate only); unavailable evidence records NOT_AVAILABLE and never changes risk state.
  - `review_elevated_risk` (ACKNOWLEDGE / RESOLVE_TO_UNKNOWN) gives a controlled, audited way down from CAUTION/HIGH/BLOCKED, only to RISK_UNKNOWN and only while current evidence no longer fails.
  - Per-asset Asset Risk gate (`asset_risk_gate`, `GET /service/assets/{id}/risk-gate`): NEW_OPEN_LIVE / INCREASE / AUTO_FALLBACK require LIVE_AUTHORIZED + certified RISK_NORMAL + fresh passing critical evidence + no hard blocker; REDUCE / FULL_CLOSE / RECOVERY_CLOSE / RECONCILIATION are never blocked by asset risk. Execution stays DISABLED.
  - Global Health `asset_risk` now means the Asset Risk service is available and fresh (Master §56). Per-asset coverage and the gate summary are reported separately (`asset_risk_coverage`, `asset_risk_gate`) and never make an asset safe. RISK_NORMAL without a reviewed certification still forces REQUIRES_REVIEW.
  - A credible manipulation warning is a hard flag (at least RISK_HIGH).

### Documentation

- ADR-001 Amendment 1 (`docs/architecture/ADR-001-watchlist-capacity.md`, Section 13): FOLLOW offers signed monitoring consent and never grants consent, reserves a slot, activates monitoring or authorizes trading by itself. The temporary global 10-wallet MVP policy is unchanged. The ADR now points to the stored Master (`docs/specs/PROMPT_1_MASTER.md`).
- Shadow API contract v1 for Base44 (`docs/architecture/shadow-api-contract-v1.md`), approved for Shadow only and not implemented. Authorized capital limited to $100 / $500 / $1,000; override presets Base Unit and Fallback Max; at most one explicit, audited override per pending entry that always passes revalidation and the Risk Engine, never uses the Management Reserve automatically and never enables real trading.

### Fixed

- Day-1 recovery final safety (migration `0021_day1_recovery_gap`):
  - The position worker now exits non-zero (1) whenever monitoring ends unexpectedly (lost PostgreSQL, lost advisory lock, supervision failure) and exits 0 only after an intentional SIGTERM/SIGINT, so a Railway restart policy of "On Failure" or "Always" restarts it. Previously a database failure ended the process with exit code 0. A restarted worker must re-acquire the advisory lock and reconcile before it observes again.
  - Every checkpoint gap that forces the worker to recover (fill backfill) is persisted on `wallet_source_evidence` (`recovery_gap_started_at`, `recovery_gap_detected_at`) in the same transaction as the backfill outcome, and opens a signal outage (RECONCILING, then RECOVERED only after a reconciliation newer than the recovery start, then LIVE), however short the gap was. The signal evaluator gap is aligned with the worker catch-up threshold (`min(reconciliation_gap_seconds, reconciliation_stale_seconds)`, 60 s by default instead of 120 s). Previously outages between 60 and 120 seconds were reconciled without any outage record.

### Added

- Day-1 reliability remediation (migration `0020_day1_reliability`):
  - Feed classes with their own freshness policy (`freshness_target`, `warning_threshold`, `critical_threshold`, `last_update_at`, `health_status`, `recovery_condition`): INFRASTRUCTURE_HEARTBEAT, MARKET_DATA_FEED, SOURCE_USER_FEED, RECONCILIATION_JOB, ASSET_RISK_DATA_FEED, and USER_ACCOUNT_FEED prepared as NOT_APPLICABLE_DAY_1. No universal inactivity threshold; critical thresholds never exceed the existing Global Health evidence thresholds.
  - Signal state machine (LIVE, SUSPECTED_STALE, DEGRADED, DISCONNECTED, RECONNECTING, BACKFILLING, RECONCILING, RECOVERED) for the market feed and every monitored wallet. Zombie connections (socket open, no data; provider serving an old state; silent producer) are detected from data, not from the socket. Outages, fast reconnects between evaluations and evaluator gaps (worker restart, database outage) can only close through RECOVERED, which requires reconciliation verified after the recovery started (also enforced by a database constraint). Transitions are persisted only when the state changes; signal-loss incidents are deduplicated per subject and resolved only on RECOVERED or when monitoring ends.
  - Shared provider rate-limit priority policy (P0-P3) with P0 capacity protection, anti-starvation and HTTP 429 back-off. Unknown provider limits fail closed. Nansen credit budgets are unchanged.
  - Hyperliquid `/info` requests are accounted in documented REST weight (clearinghouseState 2, userFillsByTime 20 plus weight per 20 returned items, reserved at worst case and settled to the actual response) against `HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE` (1..1200, 600 recommended) in a durable PostgreSQL ledger shared by every worker process. Provider 429 / Retry-After pauses every worker. Store, database or budget unavailable denies the request.
  - Failed fill backfills use persisted, bounded exponential backoff with jitter (default 30 s to 15 min) and honor provider Retry-After; reconciliation stays UNAVAILABLE and no events are replayed while backing off. Backoff survives worker restarts.
  - Public reconciliation vocabulary (CONSISTENT, MISMATCH_DETECTED, RECONCILING, RECONCILED, REQUIRES_REVIEW) projected from unchanged internal reconciliation statuses.
  - Informational execution readiness states (NOT_APPLICABLE_DAY_1, FOUNDATION_READY, BLOCKED_*) in Global Health and `GET /health/trading`. Trading and execution remain DISABLED.
  - The public market worker records `last_connected_at`, `last_disconnected_at` and `disconnect_count`.

- Day-1 remediation (migration `0019_discovery_lifecycle_audit`):
  - Unfollow revokes the unfollowing owner's monitoring consent in the same transaction and moves that owner's watchlist entry to RELEASING; the authoritative position worker confirms RELEASED, which alone frees the slot. `DELETE /service/traders/{wallet}/follow` accepts an optional `owner_id` that requires a Base44 owner signature; without it only the Follow owner's own entry is revoked. Another owner's monitoring is never touched and consent is never restored automatically.
  - Source events persist `source_normalization_version`, `processing_status` (APPLIED / RECOVERED / CONVERGED), and `source_fill_id`, `source_order_id` and `detected_price` when Hyperliquid supplied them. Historical rows keep a NULL version; their status and fill identifiers are derived only from evidence they already stored.
  - A repeated source event (live snapshot, backfill or state convergence) records `DUPLICATE_IGNORED` in `audit_events` and creates no second event or state effect.
  - Audit records `TRADER_FOLLOWED`, `TRADER_UNFOLLOWED`, `WATCHLIST_SLOT_REQUESTED`, `WATCHLIST_SLOT_RELEASED`, `WATCHLIST_FULL_ATTEMPT` and `MONITORING_CONSENT_REVOKED`, without secrets.
  - Backfill runs persist `started_at`, `snapshots_processed`, `state_before` and `state_after`.
  - Nansen Top 100: paginated collection of up to 100 wallets, 30-60 minute refresh interval (default 60), rolling 24-hour credit budget from durable refresh records, `premium_labels=false`, and a separate scheduler process `python -m app.workers.trader_discovery_worker`. API routes still never call Nansen.

- Project scaffolding for Python 3.12: packaging metadata, pinned dependencies, environment template, and MIT license for original source.
- Minimal FastAPI app with `GET /` and liveness endpoint `GET /health`.
- Pydantic Settings with production security checks for JWT, CORS, SSL mode, and debug.
- Dockerfile and Docker Compose (API + PostgreSQL 16) without running migrations on startup.
- Tests for the implemented endpoints and settings validation.
- Synchronous SQLAlchemy engine and session factory, with request-scoped session cleanup.
- Controlled DATABASE_URL normalization to postgresql+psycopg and environment-specific SSL.
- Alembic configured from application settings, with an explicit initial migration and no auto-migrate on startup.
- Optional `POSTGRES_HOST_PORT` so Compose can publish PostgreSQL on a free host port when 5432 is already in use.
- User model, Alembic revision `0002_create_users`, password hashing with bcrypt, and JWT auth endpoints `POST /auth/register`, `POST /auth/login`, and `GET /auth/me`.
- Task model, Alembic revision `0003_create_tasks`, and authenticated CRUD at `/tasks` isolated by the token subject.
- GitHub Actions CI (Ruff, explicit Alembic, pytest against PostgreSQL 16) and a runtime lock file that excludes development tools from the production image.
- Documented Railway production variables, SSL `require` for the provider's Postgres, and explicit Alembic (no auto-migrate, no Marketplace publish).
- Marketplace preparation docs: listing overview, unpublished template composer checklist, and README sections for Railway deploy (SSH migrate, private `DATABASE_URL`). Marketplace publication remains unauthorized.
- Documented the intended one-click migration path as a Railway Pre-Deploy Command (`python -m alembic upgrade head`) configured in the template/dashboard, not in Dockerfile startup. `railway.toml` is not added (Config as Code is deprecated for new services). Publication remains unauthorized.

### Changed

- Integration tests require `TEST_DATABASE_URL` and reject the application database name `app`, local API port `5433`, non-loopback hosts, and non-PostgreSQL URL schemes (`postgresql://` and `postgresql+psycopg://` only) before creating an engine or running Alembic. CI PostgreSQL now uses database `app_test`. Starting the API still does not require `TEST_DATABASE_URL`.
- README Current status records the latest local full suite as 95 passed against isolated `127.0.0.1:55432/app_test`, keeps remote CI on `4000a50` at 86 passed, and states that GitHub Actions has not been re-run for the current working tree.
- README Current status documents the public repository as published. A Railway deploy of the current tree is documented as not validated. The Marketplace template remains unpublished.
- README test instructions warn that `TEST_DATABASE_URL` must target only a disposable isolated database, because one integration test runs `alembic downgrade` to `base`.
- Revised Marketplace and Railway docs: local tests vs previous public Railway validation vs CI workflow present vs unpublished template; private GitHub source; Compose requires `JWT_SECRET` in `.env` even to start only Postgres; listing copy without kickbacks or full-stack/AI-agent claims. Composer settings remain an untested checklist. Marketplace publication remains unauthorized. This entry does not claim a remote CI result.
- Production Settings reject the known local/CI test JWT secret via `WEAK_JWT_SECRETS`. The same test secret remains allowed outside `production` so automated tests can keep using it. This entry does not claim that integration tests were re-run.
- Expanded `.gitignore` and `.dockerignore` to cover local env variants, private keys, logs, database dumps, SQLite files, coverage artifacts, and editor/tooling directories. `.env.example` stays tracked.
- README status is a single snapshot: latest non-integration run vs historical full suite, unconfirmed remote CI, previous application deploy (not the current tree), unvalidated one-click template, and private development vs planned public repository. The README no longer prints the test JWT value; production still rejects that listed secret. Package metadata (`name` and repository URL) target `TECH-NIN9/fastapi-production-starter`. Python import paths are unchanged.
