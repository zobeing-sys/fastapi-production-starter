# FomoCopy V1: Prompt 4 Testnet readiness report (Sections 74-78)

- **Date:** 2026-12-22.
- **Scope:** backend `fastapi-production-starter`, from Prompt 4 lot 1 to lot 4 (PRs #42-#48) plus this branch.
- **Mainnet:** not enabled anywhere. No Mainnet signer, order or fill, and no real funds moved.
- **Evidence levels (Section 75):**
  - 4 = controlled test on PostgreSQL 16;
  - 3 = runtime on the deployed Railway service against Hyperliquid Testnet;
  - 2 = code reading;
  - 1 = design only;
  - 0 = nothing.
- A control is PASS only with level 3 or level 4 evidence.

## Verdict first

**PROMPT 5 READINESS = NO_GO.**

- Prompt 4 lots 1-4 built and proved the Testnet foundations and a **manual**, single-order Testnet path.
- Section 74 asks for much more. Most of it is about the **automatic** Testnet copy loop:
  - the Decision Engine → Testnet execution;
  - INCREASE, REVERSAL and partial handling;
  - Testnet reconciliation and the attribution ledger;
  - signal recovery with live Testnet positions;
  - the three emergency controls.
- That loop is not built yet. Section 74 says one working order is not enough. Section 78 forbids GO with any critical UNVERIFIED or FAIL item.

## 1. Runtime evidence (level 3)

Account: Testnet master `0x6269…72a4`. Agent Wallet `0x61eb…dd6b` (ACTIVE, APPROVED).

Each result below was checked on public Testnet data (`clearinghouseState`, `historicalOrders`, `userFills`).

| # | When (UTC) | Order | Result on Hyperliquid Testnet | What it proves |
|---|---|---|---|---|
| 1 | 2026-12-21 14:25 | BUY OPEN 0.015 ETH, limit 1035 (far under market) | `iocCancelRejected`, no fill | IOC never rests; no fill leaves nothing open |
| 2 | 2026-12-21 21:37 | BUY OPEN 0.01 ETH, limit 1478 | **filled** 0.01 @ 1466.75 avg (2 fills), cloid `0x8f2f…4558` | Full chain Base44 → backend → gates → signature → exchange → fill; cloid matches |
| 3 | 2026-12-21 21:40 | FULL_CLOSE sent as **BUY** (operator error) | `reduceOnlyRejected` | Reduce-only stopped the mistake on the exchange. The backend did not catch it then; fixed in this branch |
| 4 | 2026-12-22 09:58 | SELL FULL_CLOSE 0.01, limit 1462 | not matched (best bid 1461.7) | Limit respected; rejection handled and shown |
| 5 | 2026-12-22 09:59 | SELL FULL_CLOSE 0.01, limit 1454 | **filled** 0.01 @ 1461.56 avg, cloid `0x5821…453a` | Reduce-only close; position back to **0**; no open orders |

Round trip:
- realized PnL -0.052 USDC, fees 0.013 USDC;
- Testnet USDC 999.00 → 998.93.

Earlier runtime findings, all fixed:
- the key was accepted only with `0x` (PR #48);
- an address was pasted instead of the key;
- the old Mainnet API Wallet key was used. It was refused as `agent_key_mismatch`, and a new Testnet API Wallet replaced it.

## 2. Test status

- Full local suite on PostgreSQL 16: **1568 passed, 0 failed** with this branch's two fixes.
- `test_register_verify_and_list` used a date that is now past, so it had expired on its own. The test is fixed; no product change.
- New on this branch: 14 tests for the reducing-order guard (`tests/test_testnet_manual_orders.py`).

## 3. Section 74 controls

**Legend:**
- PASS (lvl): proven at that evidence level.
- PARTIAL: part of the control is proven.
- UNVERIFIED: built for Shadow only, or not proven on Testnet.
- NOT BUILT: no Testnet implementation.
- "Crit." marks the controls Section 78 needs for GO.

| Control | Status | Lvl | Evidence | Crit. |
|---|---|---|---|---|
| Environment isolation (Testnet only, Mainnet locked) | PASS | 4 + 3 | `test_endpoints_are_testnet_only`, `test_mainnet_execution_cannot_be_enabled_even_by_the_owner`, `test_database_refuses_mainnet_execution_state`; host pinned to `api.hyperliquid-testnet.xyz` | yes |
| Shared Decision Engine unchanged | PASS | 4 | Day-2 `test_decision_package_has_no_mode_branches`; Prompt 4 did not touch `app/decision` | yes |
| Agent Wallet security / signing boundary | PASS | 4 + 3 | key never logged or serialised (tests); Base44 never sees it; approval needs `userRole` + `extraAgents` to agree; wrong key refused at runtime (`agent_key_mismatch`) | yes |
| Clock Health gate | PASS | 4 | `test_clock_gate`, `test_stale_clock_blocks_new_risk_and_releases_the_lease` | yes |
| Nonce Manager (incl. concurrency) | PASS | 4 | `test_nonce_is_unique_increasing…`, `test_nonce_concurrency_never_duplicates` | yes |
| Execution locks / one financial worker | PASS | 4 | `test_execution_lock_prevents_two_workers_on_one_intent`, `test_concurrent_lease_has_exactly_one_winner` | yes |
| Client Order ID | PASS | 4 + 3 | `test_client_order_id_is_stable_and_well_formed`; runtime cloids match the exchange | yes |
| Unknown-order recovery (no blind retry) | PASS | 4 | `test_unknown_order_is_never_resent_blindly`, `test_transport_failure_makes_the_order_unknown_and_never_resent`, `test_a_stuck_submission_becomes_unknown_then_is_resolved` | yes |
| Order rejection handling | PASS | 4 + 3 | `test_rejected_order_is_final…`; runtime #1, #3 and #4 | yes |
| OPEN | PASS | 3 | runtime #2 (manual) | yes |
| FULL_CLOSE | PASS | 3 | runtime #5 (manual, reduce-only, position 0) | yes |
| Opposite-direction protection on exits | PASS | 4 + 3 | exchange reduce-only (runtime #3), plus the backend guard on this branch | yes |
| REDUCE | PARTIAL | 4 | route and guard tested; no runtime partial reduce yet | yes |
| Partial OPEN / partial fill / partial exit | UNVERIFIED | 2 | IOC partial fills are recorded; no Testnet test of partial handling in a position | yes |
| INCREASE, REVERSAL | NOT BUILT | 0 | refused on purpose by the manual path (`event_type_not_allowed`) | yes |
| Asset Risk enforcement on Testnet | UNVERIFIED | 4 (Shadow) | proven on the Shadow path (Day 2); not wired to Testnet orders | yes |
| 60 s timer, T+60, user override, Auto Fallback | UNVERIFIED | 4 (Shadow) | Shadow only (Day 2); no Testnet execution behind them | yes |
| Signal-aware / Asset-Risk cancellation | UNVERIFIED | 4 (Shadow) | Shadow only | yes |
| Position mapping, attribution ledger, same-asset attribution | UNVERIFIED | 4 (Shadow) | Shadow ledger only; no Testnet ledger | yes |
| Reconciliation with the Testnet account | NOT BUILT | 0 | the ledger cannot yet match the actual Testnet account | yes |
| Safe Mode on Testnet execution | UNVERIFIED | 2 | Safe Mode exists for Shadow; not a gate of the Testnet path | yes |
| Frontend-offline autonomy, phone-offline exits | NOT BUILT | 0 | Testnet orders exist only on the operator's click | yes |
| Short / prolonged signal recovery, zombie, backfill, missed REDUCE/FULL_CLOSE recovery, no blind OPEN replay, duplicate backfill | UNVERIFIED | 4 (Day 1-2) | built for monitoring and Shadow; not tied to Testnet positions | yes |
| Database-failure protection | UNVERIFIED | 4 (Day 1) | D1 (workers roll back and reconnect); not tested with an open Testnet position | yes |
| Financial-worker failure detection | PARTIAL | 4 | lease expiry and `WORKER_CRASH` marking tested; no watchdog alert for the Testnet worker | yes |
| False-green, backend restart, Pending Entry restart, duplicate intent | PARTIAL | 4 | duplicate intent and restart idempotency tested on orders; not as a Testnet campaign | yes |
| Rate-limit priorities | UNVERIFIED | 4 (Day 1) | shared limiter exists; Testnet calls are not under pressure tests | no |
| STOP NEW RISK, CLOSE & STOP TRADER, CLOSE ALL | NOT BUILT | 0 | no implementation | yes |
| Alerts, audit journal | PARTIAL | 4 | verification and orders are audited; no Testnet alert rules | no |
| Shadow regression | PASS | 4 | full suite green; Day-2 suites unchanged | yes |
| Proof of zero Mainnet execution | PASS | 4 + 3 | MAINNET row locked by a CHECK constraint; no Mainnet endpoint in code; Mainnet order and fill count = 0 | yes |

## 4. Evidence summary (Section 77)

- **PASS:** 14.
- **PARTIAL:** 4.
- **UNVERIFIED:** 9.
- **NOT BUILT:** 4 (counted as FAIL for GO).

Several rows group more than one item; the counts are by row.

## 5. Section 75 critical NO-GO conditions

| Condition | Status |
|---|---|
| Testnet can route to Mainnet | No (proven) |
| Base44 can access the signing secret | No (proven) |
| Mainnet signer active, Mainnet order submitted, real Mainnet funds moved | No |
| Same Execution Intent executes twice | No (tested) |
| Unknown result causes a blind retry | No (tested) |
| Nonce Manager unreliable | No (tested) |
| Clock Health ignored | No (tested) |
| FULL_CLOSE unreliable | Manual close proven once; automatic close not built |
| Missed source close not recovered | **Not proven on Testnet** |
| Ledger cannot match the actual Testnet account | **True today:** no Testnet reconciliation |
| Phone or browser required for exits | **True today:** exits are manual clicks |

The last three are NO_GO conditions on their own.

## 6. Final verdict (Section 78)

**Day-3 Testnet compliance: 14 / 31 rows = 45 %.**
- Only PASS rows count.
- PARTIAL rows count as 0, so a part-proven control never adds to the score.

**PROMPT 5 READINESS = NO_GO.**

## 7. Blockers and the work to clear them

| # | Blocker | Why | Exact correction | Retest and evidence |
|---|---|---|---|---|
| B1 | Automatic Testnet copy loop | Section 74 needs the Shadow decisions executed on Testnet, without clicks | A Testnet executor fed by the same Decision Engine and Pending Entry path as Shadow, behind its own flag, reusing the manual path's gates | Testnet campaign with a followed trader: OPEN, INCREASE, REDUCE, FULL_CLOSE, REVERSAL copied, with runtime evidence |
| B2 | INCREASE, REVERSAL, partials | refused today | Allow them in the executor. REVERSAL = close then open, never one order | Controlled tests + runtime |
| B3 | Testnet reconciliation and ledger | ledger cannot match the Testnet account | Reconcile `clearinghouseState` against the ledger and raise a mismatch incident | Injected mismatch test + clean runtime run |
| B4 | Exits without a phone | exits need a click | Automatic exits from the executor; Safe Mode allows exits, blocks new risk | Exit while Base44 is closed |
| B5 | Emergency controls | not built | STOP NEW RISK, CLOSE & STOP TRADER, CLOSE ALL as service routes; never blocked by risk gates | Tests + one runtime CLOSE ALL on Testnet |
| B6 | Signal-recovery and failure tests on Testnet | proven on Shadow only | Run the Day-1/Day-2 recovery and failure suites with an open Testnet position | Campaign report |

## 8. Owner decisions recorded since Prompt 5 was received

- **Trader selection:** the Top 100 is a pool, never a list to copy. Filters, then Shadow, then 3 to 5 traders copied for real. See `docs/specs/TRADER_SELECTION_RULE.md`.
- **Leverage:** copied positions mirror the trader's own leverage and margin mode, with no leverage filter. This overrides Prompt 5's "prefer 1x" for copied positions.
- **Fomo Perps and Invo:** they are Hyperliquid accounts and enter through the same pool. Fomo Tokens and pump.fun are Solana spot: Shadow only, in a separate later module.

Nothing in Prompt 5 starts until this verdict is GO.
