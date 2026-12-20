# FomoCopy V1: Day-2 report (Prompt 3, Sections 77-81)

- **Date:** 2026-12-19.
- **Scope:** backend `fastapi-production-starter`, stack of PRs #29 to #36 plus this report.
- **SHADOW ONLY, development and synthetic testing only.** Nothing is deployed. Base44 was not modified, trading is disabled, and no funds exist in the system.
- **Prompt 2:** the Day-1 audit verdict was NO_GO, and it still blocks production.

How this report reads evidence:
- It follows Section 75. A control is PASS only with level 3 (runtime) or level 4 (controlled test) evidence.
- Every level 4 item below is a test on PostgreSQL 16 with synthetic data. Health, prices and time are injected.
- Each Section 64-76 item is mapped to its test in `docs/reports/day2-gate-test-map.md`.

| Evidence source | State |
|---|---|
| Full local suite on PostgreSQL 16 (head of this stack) | **1326 passed**, 0 failed |
| GitHub CI ("Ruff, migrations, and pytest") | Green on PR #29 head `46c3ac5`. **Not run on #30-#36**: they are stacked, and CI runs only on PRs that target `main` |
| Runtime evidence (level 3) | **None for Day 2.** Nothing is deployed, by instruction |

## 1. Implementation status

All of Prompt 3 Sections 4-63 is implemented in the backend, behind `SHADOW_API_ENABLED` and `SHADOW_DECISION_ENGINE_ENABLED`. Both flags default to false and are refused when `ENVIRONMENT=production`.

| Batch | Sections | PR | Migration |
|---|---|---|---|
| B1 decision foundations | 4-12, 26-28 | #27 (merged) | 0024 |
| B2 Decision Engine and Shadow API | 13-25, 53, 3.1/3.2/3.7/3.10 | #29, #30 (S9) | 0025, 0026 |
| B3 Pending Entry and 60 s timer | 31-40, 3.4-3.6 | #31 | 0027 |
| B4 Shadow executor and Attribution Ledger | 29-30, 41-52, 3.8 | #32 | 0028 |
| B4b Shadow evidence | 54-57 | #33 | — |
| B5a Shadow Lab and performance API | 58 (API), 61, 3.3, 3.9 | #34 | — |
| B5b alerts and audit journal | 62-63 | #35 | 0029 |
| Day-2 gate tests | 64-76 | #36 | — |

**Not implemented:** the Base44 screens of Sections 58-60. The backend serves every value they need (contract 3.3-3.10), but Base44 was not modified, by instruction. Status: DESIGNED_NOT_IMPLEMENTED (frontend).

## 2. Test status

- 1326 tests pass locally: 1312 before the gate, plus 14 gate tests.
- The Day-2 suites are:
  - `test_day2_*`: capital, risk engine, order sizing, scoring, entry quality, policy versions, intents, idempotency, decision pipeline, Asset Risk gate, Pending Entry, executor, evidence, Lab, alerts, isolation, API;
  - `test_day2_gate.py`.
- Every Day-1 suite runs unchanged in the same suite.

## 3. Master consistency

| Point | Finding |
|---|---|
| **Prompt 3 precondition** | Prompt 3 says to stop unless Prompt 2 returned GO. **Prompt 2 returned NO_GO.** Day 2 was built anyway, as development and synthetic work only, at the product owner's decision. Production activation stays blocked. This is reported, not hidden |
| One Decision Engine for Shadow, Testnet and Mainnet | Upheld: `app/decision` has no mode branches and does no I/O (`test_decision_package_has_no_mode_branches`, `test_decision_package_does_no_io`) |
| FOLLOW ≠ MONITORING ≠ TRADING | Upheld: trading disabled; `execution_mode` is constrained to `SHADOW`; `live_eligible` cannot be true in Day 2 |
| RISK_UNKNOWN ≠ RISK_NORMAL; hard blockers win; exits never blocked | Upheld (Section 4, items 15-17 below) |
| Product-owner decisions | Contract Sections 6-11 approved on 2026-12-19, development only. Scoring policy `decision-engine-v1.2.0-provisional` (S8, S9) and fill model `shadow-fill-v1.1.0` are **provisional** |

## 4. Critical controls (Section 77)

Level 4 = controlled test on PostgreSQL. `gate` = `tests/test_day2_gate.py`; other test files are named in full or by the
`test_day2_` suffix. "Blocks P4" means it blocks Prompt 4 readiness.

| # | Control | Status | Lvl | Concrete evidence | Gap | Blocks P4 |
|---|---|---|---|---|---|---|
| 1 | Shared Decision Engine operational | PASS | 4 | `decision_pipeline` (44 tests), `pending_entries` | — | NO |
| 2 | Decision versions persist | PASS | 4 | `policy_versions::test_current_versions_returns_all_five_master_versions`, `intents::test_persist_intent_stores_all_five_versions`, `test_missing_version_column_refused` | — | NO |
| 3 | Execution Intents persist | PASS | 4 | `intents` (16 tests, append-only, audit), `decision_idempotency` | — | NO |
| 4 | Capital Engine | PASS | 4 | `capital` (12), `capital_db` (5) | — | NO |
| 5 | 10-unit model | PASS | 4 | `capital::test_standard_requires_exactly_ten_units`, `test_capital_conservation_holds_for_every_setup` | — | NO |
| 6 | Base Unit | PASS | 4 | `gate::test_capital_configuration_runs_every_day2_workflow` (override fills exactly one Base Unit) | — | NO |
| 7 | Management Reserve | PASS | 4 | `capital::test_available_capacity_excludes_reserve`, `executor::test_management_reserve_states`, alerts `RESERVE_PRESSURE` | — | NO |
| 8 | Fallback cap | PASS | 4 | `capital::test_final_auto_fallback_never_exceeds_25_percent`, `pending::test_an_amount_above_an_allowance_is_reduced_never_exceeded`, gate fills = fallback max | — | NO |
| 9 | $100 configuration | PASS | 4 | `gate::…[100.00-BEST_OPPORTUNITIES_ONLY…]` | — | NO |
| 10 | $500 configuration | PASS | 4 | `gate::…[500.00…]` | — | NO |
| 11 | $1,000 configuration | PASS | 4 | `gate::…[1000.00…]` | — | NO |
| 12 | Trader Score operates honestly | PASS | 4 | `scoring` worked examples; `test_nansen_roi_is_recorded_but_never_scored`; `test_missing_trader_input_is_insufficient_data` | Policy is PROVISIONAL (not calibrated on real data) | NO |
| 13 | Copyability evidence-based | PASS | 4 | `scoring::test_copyability_matches_the_approved_worked_examples`; Shadow evidence labelled `SHADOW_EVIDENCE_NOT_MAINNET_PROOF`, never applied to the score (`shadow_evidence`) | — | NO |
| 14 | Asset Authorization Gate | PASS | 4 | `asset_risk_shadow_gate::test_only_a_revoked_authorization_blocks_a_new_open`, `pending::test_revoked_authorization_cancels` | — | NO |
| 15 | Asset Risk Gate | PASS | 4 | `asset_risk_shadow_gate` (15), `test_every_risk_state_has_an_expected_decision` | — | NO |
| 16 | Risk Coverage visible | PASS | 4 | `asset_risk_coverage` stored on every intent; `test_normal_needs_a_current_certification` | — | NO |
| 17 | Hard Asset Risk blockers win | PASS | 4 | `pipeline::test_perfect_scores_never_override_asset_risk`, `test_hard_blocker_overrides_the_stored_state` | — | NO |
| 18 | Copy Quality | PASS | 4 | `pipeline::test_good_open_is_accepted_and_fully_recorded`; `COPY_QUALITY_REJECT` path | — | NO |
| 19 | Entry Quality | PASS | 4 | `entry_quality` (4), `pipeline::test_late_or_unverifiable_entries_are_too_late` | — | NO |
| 20 | Opportunity Score | PASS | 4 | `scoring::test_opportunity_score_matches_the_approved_worked_examples` | Provisional policy | NO |
| 21 | AUTO Profiles | PASS | 4 | `pipeline::test_best_profile_takes_only_the_top_ranked_open_of_a_pass`, `test_standard_profile_accepts_in_rank_order_up_to_the_limits`, `test_profile_minimum_is_enforced` | — | NO |
| 22 | Risk Engine deterministic | PASS | 4 | `risk_engine` (43); `decision_idempotency::test_restart_returns_the_first_decision_even_if_inputs_changed` | — | NO |
| 23 | Order Normalization | PASS | 4 | `order_sizing` (18): `test_output_never_exceeds_target_grid`, `test_no_round_up_api_exists` | — | NO |
| 24 | Unit-too-small safe | PASS | 4 | `order_sizing::test_base_unit_10_on_btc_is_unit_too_small`, `intents::test_unit_too_small_is_rejected_intent`, `pipeline::test_hundred_dollar_units_respect_the_exchange_minimum` | — | NO |
| 25 | Pending Entry durable | PASS | 4 | `pending::test_accepted_open_creates_a_durable_pending_entry`, `gate::test_database_unavailable_during_the_timer_loses_nothing` | — | NO |
| 26 | 60 s timer durable | PASS | 4 | `pending::test_timer_is_exactly_sixty_seconds_in_the_database`, `gate::test_worker_restart_during_the_timer_resolves_once` | — | NO |
| 27 | T+60 revalidation | PASS | 4 | `pending::test_revalidation_is_fresh_not_the_initial_decision` | — | NO |
| 28 | User override | PASS | 4 | `pending::test_override_does_not_bypass_safety`, `gate::test_user_response_inside_the_timer_executes_once[10/59]` | — | NO |
| 29 | Signal-loss cancellation | PASS | 4 | `pending::test_signal_loss_cancels_and_recovery_never_revives` | — | NO |
| 30 | Asset-Risk-change cancellation | PASS | 4 | `pending::test_asset_risk_change_cancels` | — | NO |
| 31 | Source-close cancellation | PASS | 4 | `pending::test_source_full_close_cancels` | — | NO |
| 32 | TOO_LATE cancellation | PASS | 4 | `pending::test_entry_deterioration_cancels_too_late` | — | NO |
| 33 | Auto Fallback bounded | PASS | 4 | `capital::test_final_auto_fallback_is_min_of_all_terms`, `test_final_auto_fallback_zero_for_hard_asset_risk` | — | NO |
| 34 | Shadow Executor isolated | PASS | 4 | `gate::test_full_lifecycle_opens_no_outbound_connection`, `executor::test_shadow_executor_cannot_reach_an_exchange_or_a_key`, `shadow_isolation` (5) | — | NO |
| 35 | Shadow OPEN | PASS | 4 | `executor::test_t60_open_creates_a_mapped_position_with_a_simulated_fill` | — | NO |
| 36 | Shadow INCREASE | PASS | 4 | `executor::test_increase_mirrors_without_a_timer`, `pipeline::test_increase_is_priced_at_the_added_fill_not_the_average` | — | NO |
| 37 | Shadow REDUCE | PASS | 4 | `executor::test_reduce_is_proportional_and_full_close_confirms_zero`, `executor::test_deferred_reduction_marks_reduce_pending` | — | NO |
| 38 | Shadow FULL_CLOSE | PASS | 4 | same tests, `executor::test_ledger_drift_is_detected_and_blocks_a_confirmed_close` | — | NO |
| 39 | Shadow REVERSAL | PASS | 4 | `executor::test_reversal_closes_then_opens_a_fresh_pending_entry`, `pipeline::test_crash_between_the_reversal_parts_resumes_with_the_open` | — | NO |
| 40 | Position Mapping durable | PASS | 4 | `gate::test_restart_with_position_mapping_and_pending_entry`, `executor::test_ledger_tables_are_append_only` | — | NO |
| 41 | Attribution Ledger correct | PASS | 4 | `executor` attribution tests; alerts §63 coverage (`attribution_before`/`after`) | — | NO |
| 42 | Same-asset attribution | PASS | 4 | `gate::test_same_asset_attribution_then_opposite_direction`, `executor::test_two_traders_share_a_position_with_independent_attribution` | — | NO |
| 43 | Opposite-direction conflict | PASS | 4 | same gate test; `pipeline::test_conflict_concentration_and_asset_exposure` (`DIRECTION_CONFLICT`, `LIVE_INELIGIBLE_DIRECTION_CONFLICT`) | Code name `DIRECTION_CONFLICT` for the spec's `OPPOSITE_DIRECTION_CONFLICT` | NO |
| 44 | Shadow Reconciliation | PASS | 4 | `executor::test_unknown_reduce_size_is_a_lifecycle_mismatch_and_audited`; alerts CRITICAL → incident → gate closed | — | NO |
| 45 | Accepted/Rejected Ledger | PASS | 4 | `shadow_opportunities` (8), `shadow_api` | — | NO |
| 46 | Copy Fidelity measured | PASS | 4 | `shadow_evidence` (Copy Fidelity tests), Lab API | Measured on synthetic data only | NO |
| 47 | Shadow Performance calculated | PASS | 4 | `shadow_evidence`, `shadow_lab_api::test_performance_route` | Synthetic data only | NO |
| 48 | Day-1 recovery still works | PASS | 4 | `test_position_backfill_recovery.py`, `test_day1_recovery_final_safety.py` unchanged and passing; `gate::test_state_recovery_keeps_exits_and_never_replays_entries` | No regression. Runtime evidence: see #52 | NO |
| 49 | Restart recovery | PASS | 4 | `gate::test_restart_with_position_mapping_and_pending_entry`, `gate::test_worker_restart_during_the_timer_resolves_once` | — | NO |
| 50 | Database-failure protection | PASS | 4 | `gate::test_database_unavailable_during_the_timer_loses_nothing`, `gate::test_database_failure_blocks_risk_and_resumes_consistently`, `pipeline::test_crash_while_storing_a_batch_stores_none_of_it` | — | NO |
| 51 | No financial execution | PASS | 4 | Section 5 proofs | — | NO |
| 52 | **Day-1 critical controls remain PASS** | **UNVERIFIED** | 4 (regression) | Every Day-1 test still passes: **no regression** | The Day-1 controls were never established as PASS. The Prompt 2 audit returned **NO_GO**, mainly for missing runtime evidence (consent → ACTIVE → kill/restart → PostgreSQL outage → RELEASED on a real public wallet) and missing Base44 UI evidence. Day 2 cannot make them PASS | **YES** |
| 53 | Day-2 evidence confirmed by CI | **UNVERIFIED** | — | CI green on #29 only | #30-#36 have no CI run. Local runs are not yet confirmed by CI | **YES** |

Item 53 is not in the Section 77 list. It is added because Section 75 asks for concrete evidence, and the local runs have
not yet been reproduced by CI.

## 5. Section 79 items not covered above

| Item | Status | Evidence |
|---|---|---|
| Custom units | PASS (4) | `capital::test_custom_eight_units_only_for_100`, `test_unapproved_custom_units_refused` |
| Copyability pending data | PASS (4) | New traders stay `MEASURING`; Shadow evidence never feeds the score |
| Risk-change-during-timer test | PASS (4) | `pending::test_asset_risk_change_cancels` |
| Counterfactual tracking | PASS (4) | `shadow_evidence` (`HYPOTHETICAL`, costs excluded) |
| False-green regression | PASS (4) | `test_global_health_states.py`, `pipeline::test_real_global_health_fails_closed_without_foundation_evidence`; CRITICAL Day-2 alert → Global Health DEGRADED (`shadow_alerts::test_lifecycle_mismatch_is_critical_and_holds_new_risk`) |
| Alert system | PASS (4) | `test_day2_shadow_alerts.py` (13): every severity, dedup, CRITICAL → Day-1 incident |
| Audit journal | PASS (4) | `shadow_alerts::test_audit_journal_covers_section_63` |
| Shadow Lab UI (Base44, 58-60) | DESIGNED_NOT_IMPLEMENTED | API 3.3-3.10 in place; Base44 not modified |

## 6. Proof of Shadow isolation (Section 76)

| Proof | Evidence |
|---|---|
| Shadow decisions and positions exist | `gate::test_full_lifecycle_opens_no_outbound_connection` runs OPEN → INCREASE → REDUCE → FULL_CLOSE (4 fills, position `CLOSED_CONFIRMED`) |
| **No Hyperliquid order submission** | That same test guards every socket connection: zero outbound attempts. The only Hyperliquid URL in `app/` is the public `info` endpoint (`test_only_hyperliquid_info_url_in_app`). No exchange client in the code or the lock file (`test_no_exchange_or_signing_imports_in_app`, `test_no_exchange_client_in_runtime_lock`) |
| **No Agent Wallet signing** | No signing library, no private key setting, no order/signature/key table (`gate` test checks `information_schema`) |
| **No Testnet execution** | `execution_intents.execution_mode` is constrained by the database to `SHADOW` (`intents::test_execution_mode_check_rejects_testnet_and_mainnet`); `policy_versions` refuses a live scope |
| **No Mainnet execution** | Same constraints; `live_eligible` cannot be true in Day 2 (`intents::test_live_eligible_cannot_be_true_in_day2`); the Shadow flags are refused in production |
| **No funds moved** | The system holds no key and has no transfer or withdrawal code. Every fill is labelled `SIMULATED` |

The Section 78 critical NO-GO conditions were each checked. **None is met:**
- the Decision Engine has no mode branches;
- versions persist;
- the fallback is capped;
- an override goes through the Risk Engine;
- RISK_UNKNOWN never counts as normal;
- hard blockers win;
- exits are never blocked;
- the timer is backend-only;
- a stale or canceled timer never executes;
- a restart creates no duplicate;
- attribution is correct and independent;
- FULL_CLOSE confirms zero exposure;
- Day-1 recovery is not regressed;
- there is no false HEALTHY;
- a database failure blocks new risk.

## 7. Failed, partial, unverified and not implemented

- **Failed:** none.
- **Partial:** none.
- **Unverified:** #52 (Day-1 critical controls PASS) and #53 (CI confirmation).
- **Designed, not implemented:** Base44 Shadow Lab screens (Sections 58-60).

## 8. Risks

| Kind | Risk |
|---|---|
| Security | Shadow routes depend on the service token and the v2 owner signature. Not yet exercised against a deployed Base44 client |
| Capital | The fill model (`shadow-fill-v1.1.0`: 5 bps slippage floor, 0.045 % taker fee) is provisional. Simulated P&L is not a promise of Mainnet results |
| Decision | Scoring policy `v1.2.0-provisional` (S8 return = 30-day PnL ÷ account value, S9 ramp 0-25 %) is not calibrated on real traders. Thresholds may reject too much or too little |
| Asset | RISK_NORMAL needs a current signed reviewer certification. Without certified assets, every NEW OPEN is blocked. This is safe, but there is little Shadow activity |
| Data coverage | All Day-2 evidence is synthetic. Nansen discovery is off by default. Copy Fidelity and Shadow performance have no real history yet |

## 9. Recommended fixes

1. Merge #29 → #36 in order, so that CI runs on `main` (clears #53).
2. Run the Prompt 2 runtime campaign on the deployed backend with one real public wallet (clears #52).
3. After those two steps, deploy the backend to a **non-production** environment with the Shadow flags on, and record level 3 evidence: one real follow, one real Shadow decision, one simulated lifecycle.
4. Build the Base44 Shadow Lab screens against contract 3.3-3.10, with screenshots that match backend responses.

## 10. Evidence summary (Section 80)

| Count | Value |
|---|---|
| Total critical controls | 53 (Section 77's 52 items, plus CI confirmation) |
| PASS | 51 |
| PARTIAL | 0 |
| FAIL | 0 |
| UNVERIFIED | 2 |
| DESIGNED_NOT_IMPLEMENTED | 0 among the critical controls (1 outside them: Base44 screens) |
| NOT_APPLICABLE | 0 |
| Level 4 evidence | 52 (51 PASS, plus the regression evidence behind #52) |
| Level 3 evidence | 0 |
| Level 2 evidence | 0 used as sole evidence (the static isolation tests add to level 4) |
| Level 1 evidence | 0 |
| Level 0 claim-only | 0 |

## 11. Final verdict (Section 81)

**DAY-2 COMPLIANCE: 96.2 %**

How it is calculated:
- 51 PASS out of 53 critical controls: 51 ÷ 53 = 96.2 %.
- PARTIAL would count half; there are none.
- UNVERIFIED, FAIL and DESIGNED_NOT_IMPLEMENTED count zero.

**PROMPT 4 READINESS = CONDITIONAL_GO**

Why not GO: GO requires no critical UNVERIFIED control, and two remain.

Why not NO_GO:
- no Section 78 condition is met;
- Shadow isolation is proven;
- no exchange execution or fund movement is possible;
- every Day-2 operational behaviour has level 4 evidence.

**The condition:** Prompt 4 may be planned and built in development. **No Testnet order, no Agent Wallet, no Mainnet action, and no funds** may happen until both blockers below are cleared. This verdict does not lift the Prompt 2 NO_GO for production.

### Blocker 1: Day-1 critical controls not established as PASS

- **Why:** the Prompt 2 audit returned NO_GO. Its operational controls (recovery, restart, PostgreSQL outage, consent and release lifecycle) have no runtime evidence. Its UI controls have no Base44 evidence. Prompt 4 would place real orders on top of them.
- **Exact required correction:** no code change. Run the Prompt 2 runtime campaign on the deployed backend with one real public wallet:
  1. signed v2 consent, then SUBSCRIBING → ACTIVE;
  2. kill and restart the worker;
  3. cut PostgreSQL, then restore it;
  4. restart the backend;
  5. revoke consent, then RELEASING → RELEASED.
- **Required retest:** the Prompt 2 operational tests (2C-01, 2C-03, 2C-11, 2C-12, 2E-07, 2E-08, 2E-10 to 2E-13) and the Base44 UI checks.
- **Required evidence:**
  - timestamped `/health/trading` output at each step;
  - rows of `worker_registry`, `trader_position_monitor_states`, `trader_position_backfills`, `wallet_source_evidence`, `service_incidents` and `audit_events`;
  - no duplicate event, and never HEALTHY before convergence;
  - Base44 screenshots that match backend responses.

### Blocker 2: Day-2 evidence not confirmed by CI

- **Why:** #30-#36 are stacked and have not run CI. The 1326 passing tests were run locally.
- **Exact required correction:** merge #29 → #36 in order, then this report, into `main`.
- **Required retest:** the CI workflow "Ruff, migrations, and pytest" on `main`, which includes the Day-2 and gate steps.
- **Required evidence:** a green CI run on the `main` commit that contains the whole stack.

STOP. Not done, by instruction:
- no automatic repair;
- Prompt 4 not started;
- no Testnet Agent Wallet order;
- Mainnet not enabled;
- no funds moved or withdrawn.

## 12. Rerun after the Prompt 2 runtime campaign (2026-12-20)

Evidence: [Prompt 2 runtime campaign results](prompt2-runtime-campaign-2026-12-20.md). It ran on Railway production with one real public wallet. Steps 2 to 4 are level 4 evidence, and the snapshots are level 3.

### Blocker 2 (CI): cleared

The whole stack (#29 to #39) is on `main`, and CI "Ruff, migrations, and pytest" is green on `main`.

### Blocker 1 (Day-1 controls): partly cleared

- **Operational controls: PASS, with runtime evidence.** This covers 2C-01, 2C-03, 2C-11, 2C-12, 2E-07, 2E-08, 2E-10, 2E-11, 2E-12, 2E-13 and the release lifecycle.
- **Global rules held:**
  - no duplicate source event;
  - `state_version` only moved forward;
  - never `healthy` before a fresh `VERIFIED` reconciliation;
  - trading stayed disabled.
- **Base44 UI checks: PARTIAL.**
  - The Traders and Watchlist screens match the backend at the same moment: followed, ACTIVE, RELEASING, RELEASED, slot counters.
  - The Infrastructure page does not. It shows PostgreSQL and WebSocket as UNAVAILABLE while `/health/trading` reports `CONNECTED` (campaign defect D5), and it does not show the worker state.
  - The "health recovered" screenshots (5 and 7) could therefore not show a correct state.

#52 moves from UNVERIFIED to PARTIAL. #53 moves from UNVERIFIED to PASS.

### Updated evidence summary

| Count | Value |
|---|---|
| Total critical controls | 53 |
| PASS | 52 |
| PARTIAL | 1 (#52, Base44 Infrastructure page) |
| FAIL | 0 |
| UNVERIFIED | 0 |
| Level 3 evidence | Runtime snapshots of the campaign, plus CI on `main` |
| Level 4 evidence | Controlled failure injection on Railway (worker kill, PostgreSQL restart, backend restart) |

**DAY-2 COMPLIANCE: 99.1 %** (52 PASS + 0.5 for 1 PARTIAL, out of 53).

### Updated verdict

**PROMPT 4 READINESS = CONDITIONAL_GO**

- **Met:**
  - no critical FAIL;
  - no critical UNVERIFIED;
  - Shadow isolation proven;
  - no exchange execution and no funds;
  - every operational behaviour has runtime evidence.
- **Not met:** "Base44 screens show the same state as the backend" is still false for the health screen. That is the screen an operator relies on before Testnet. It is not declared GO while that screen is false.

#### Remaining blocker: Base44 Infrastructure page contradicts the backend

- **Why:** an operator who reads the Infrastructure page sees PostgreSQL and WebSocket as UNAVAILABLE while they are CONNECTED, and sees no worker state. A false-status screen is not acceptable before Testnet orders.
- **Exact required correction (Base44, done by the product owner):** in `src/lib/infra-probe.server.js`:
  - compare `database_status` and `websocket_status` case-insensitively, so that `CONNECTED` maps to CONNECTED;
  - show `watchdog_status`, `source_state_status`, `reconciliation_status` and the overall `status` from `/health/trading` as backend-reported rows.
  - No backend change is needed.
- **Required retest:** open the Infrastructure page while `/health/trading` reports `healthy`, then while it reports `degraded` (for example, no monitored wallet).
- **Required evidence:** two timestamped screenshots of the Infrastructure page whose values match the collector snapshot taken in the same minute.

Recommended before the first Testnet order, though not blocking: campaign defect D1. `just-strength` and the position worker should roll back and reconnect on a database disconnect instead of crashing (`PendingRollbackError`).

## 13. Final verdict after the Base44 Infrastructure fix (2026-12-20)

The product owner applied the correction in Base44:

- `deriveDependency` now compares statuses case-insensitively;
- a new read-only "Backend health snapshot" block shows `status`, `watchdog_status`, `source_state_status` and `reconciliation_status` exactly as `/health/trading` reports them.

I read the change back in the Base44 source, read-only. Nothing else was changed.

**Retest.** Three Infrastructure screenshots were checked against the collector snapshots taken at 10:15:28 and 10:20:28 UTC:

| Screenshot (UTC) | Base44 shows | Backend reports |
|---|---|---|
| 10:18:45 | PostgreSQL CONNECTED, WebSocket CONNECTED, trading DISABLED | `database_status` CONNECTED, `websocket_status` CONNECTED, `trading` disabled |
| 10:21:03 | same | same |
| 10:21:03 (same probe, 277 ms latency; Backend health snapshot block) | `status` degraded, `watchdog_status` CONNECTED, `source_state_status` UNVERIFIED, `reconciliation_status` UNVERIFIED | same values |

- Nansen is shown as STALE (last check 1,617,002 s ago, freshness window 82,800 s). That is the backend's own evidence, not a false status.
- The page's overall state is INCOMPLETE, never HEALTHY, which is correct while Nansen is stale.

**Result:**
- Campaign defect D5 is fixed.
- The Base44 UI check passes: the Traders, Watchlist and Infrastructure screens all match the backend.
- #52 moves from PARTIAL to PASS.

| Count | Value |
|---|---|
| Total critical controls | 53 |
| PASS | 53 |
| PARTIAL / FAIL / UNVERIFIED | 0 / 0 / 0 |

**DAY-2 COMPLIANCE: 100 %** (53 ÷ 53).

**PROMPT 4 READINESS = GO**

GO conditions (Section 81):

- no critical FAIL;
- no critical UNVERIFIED;
- no security boundary violation;
- Shadow isolation proven;
- no exchange execution;
- no funds moved;
- every critical operational behaviour supported by runtime evidence (level 3) or controlled failure injection (level 4).

**Carried into Prompt 4 as preconditions for its first Testnet action. They do not block GO.**

- Campaign defect D1: `just-strength` and the position worker must roll back and reconnect on a database disconnect, instead of crashing with `PendingRollbackError`.
- Nansen evidence is stale: rerun the backend Nansen check before relying on fresh discovery.
- Minor defects D2, D3, D4 and D6, listed in the campaign report.
