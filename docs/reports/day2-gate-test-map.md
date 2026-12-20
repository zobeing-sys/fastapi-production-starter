# Day-2 gate: test map for Prompt 3 Sections 64-76

SHADOW ONLY, development and synthetic testing only. This map links each item of Sections 64-76 to the test that checks it.
All tests listed run on PostgreSQL 16, with injected prices and health. That makes them **level 4 evidence** (controlled
test) in the Section 75 scale. Nothing here is runtime evidence from a deployed system (level 3), because nothing is
deployed. The verdict (PASS, PARTIAL, FAIL, UNVERIFIED …) is given in the Day-2 report (Sections 77-79), not here.

`gate` = `tests/test_day2_gate.py`, `exec` = `tests/test_day2_shadow_executor.py`, `pend` =
`tests/test_day2_pending_entries.py`, `pipe` = `tests/test_day2_decision_pipeline.py`, `risk` =
`tests/test_day2_asset_risk_shadow_gate.py`, `cap` = `tests/test_day2_capital.py`.

## Sections 64-66: capital configurations

| Item | Test |
|---|---|
| $100: base $10, reserve $10, fallback max $25, 3 positions, BEST OPPORTUNITIES ONLY; every workflow | `gate::test_capital_configuration_runs_every_day2_workflow[100.00…]`, `cap::test_capital_derivation`, `pipe::test_best_profile_takes_only_the_top_ranked_open_of_a_pass`, `pipe::test_hundred_dollar_units_respect_the_exchange_minimum` |
| $500: base $50, reserve $50, fallback max $125 | `gate::test_capital_configuration_runs_every_day2_workflow[500.00…]` |
| $1,000: base $100, reserve $100, fallback max $250 | `gate::test_capital_configuration_runs_every_day2_workflow[1000.00…]` and the B2-B5 suites (default World) |

Each configuration runs: OPEN at T+60 with Auto Fallback at the final fallback amount; INCREASE rejected at the 25 % cap;
REDUCE; FULL_CLOSE confirmed; a user override of one Base Unit; a mirrored INCREASE; every reconciliation MATCHED.

## Section 67: timer matrix

| Item | Test |
|---|---|
| User responds at 10 s / 59 s | `gate::test_user_response_inside_the_timer_executes_once[10]`, `[59]` |
| No user response | `pend::test_no_response_revalidates_at_t60_with_auto_fallback` |
| Source closes at 20 s | `pend::test_source_full_close_cancels` |
| Source reverses | `pend::test_source_direction_change_cancels`, `exec::test_reversal_closes_then_opens_a_fresh_pending_entry` |
| Signal lost at 30 s | `pend::test_signal_loss_cancels_and_recovery_never_revives` |
| Asset Risk changes during the timer | `pend::test_asset_risk_change_cancels` |
| Asset Authorization changes | `pend::test_revoked_authorization_cancels` |
| Database temporarily unavailable | `gate::test_database_unavailable_during_the_timer_loses_nothing` |
| Worker restart during the timer | `gate::test_worker_restart_during_the_timer_resolves_once` |
| Timer expires while stale | `pend::test_an_old_timer_never_executes_late`, `pend::test_no_market_data_waits_then_expires` |
| Entry Quality becomes TOO_LATE | `pend::test_entry_deterioration_cancels_too_late` |
| No duplicate execution | `pend::test_concurrent_processors_resolve_an_entry_once`, `pend::test_entries_are_append_only_and_resolve_once` |
| Correct cancellation reason | `pend::test_cancel_status_priority` |

## Section 68: Asset Risk matrix

| Item | Test |
|---|---|
| LIVE_ELIGIBLE / SHADOW_ONLY + RISK_NORMAL: Shadow proceeds, future Live ineligible | `pipe::test_good_open_is_accepted_and_fully_recorded` (`LIVE_INELIGIBLE_ASSET`, `LIVE_NOT_AUTHORIZED_DAY2`) |
| RISK_CAUTION: observation allowed, unattended fallback blocked | `risk::test_shadow_new_open_per_risk_state`, `risk::test_caution_limits`, `cap::test_final_auto_fallback_zero_for_hard_asset_risk` |
| High Trader Score + RISK_HIGH / highest Opportunity Score + RISK_BLOCKED: OPEN blocked | `pipe::test_perfect_scores_never_override_asset_risk` |
| Existing position turns RISK_HIGH: INCREASE blocked, REDUCE and FULL_CLOSE allowed | `gate::test_position_turning_risk_high_blocks_increase_keeps_exits`, `risk::test_existing_actions_are_unchanged_per_risk_state` |
| Duplicate Asset Risk warning: one effective incident | `tests/test_asset_risk_service.py::test_warning_deduplication`, `tests/test_asset_risk_integration.py::test_duplicate_warning_is_not_inserted` |

## Section 69: post-entry matrix

| Item | Test |
|---|---|
| INCREASE / REDUCE / FULL_CLOSE / REVERSAL with no 60 s timer | `gate::test_post_entry_actions_start_no_timer`, `exec::test_increase_mirrors_without_a_timer`, `exec::test_reversal_closes_then_opens_a_fresh_pending_entry` |
| Asset Risk treatment | `gate::test_position_turning_risk_high_blocks_increase_keeps_exits`, `pipe::test_exits_pass_every_blocker_and_work_without_prices` |
| Attribution and reconciliation | `exec::test_reduce_is_proportional_and_full_close_confirms_zero`, `exec::test_unknown_reduce_size_is_a_lifecycle_mismatch_and_audited`, `exec::test_ledger_drift_is_detected_and_blocks_a_confirmed_close` |

## Section 70: same-asset attribution

| Item | Test |
|---|---|
| Alpha and Beta BTC LONG, independent attribution; Alpha REDUCE 50 % leaves Beta; Alpha FULL_CLOSE leaves Beta | `gate::test_same_asset_attribution_then_opposite_direction`, `exec::test_two_traders_share_a_position_with_independent_attribution` |
| Gamma BTC SHORT: `OPPOSITE_DIRECTION_CONFLICT` for future Live | Same tests. The code is `DIRECTION_CONFLICT`, with `LIVE_INELIGIBLE_DIRECTION_CONFLICT` recorded; `pipe::test_conflict_concentration_and_asset_exposure` |

## Section 71: state recovery

| Item | Test |
|---|---|
| Pending Entry canceled, new risk blocked, mapped REDUCE kept, missed OPEN/INCREASE not replayed | `gate::test_state_recovery_keeps_exits_and_never_replays_entries`, `pipe::test_events_after_downtime_expire_but_exits_are_kept`, `pend::test_signal_loss_cancels_and_recovery_never_revives` |
| Day-1 recovery and backfill | `tests/test_position_backfill_recovery.py`, `tests/test_day1_recovery_final_safety.py`, `tests/test_day1_rate_limit_backfill.py` |

## Section 72: worker restart

| Item | Test |
|---|---|
| Restart with open position, active mapping and active Pending Entry: durable state loaded, no duplicate, timer re-evaluated | `gate::test_restart_with_position_mapping_and_pending_entry`, `gate::test_worker_restart_during_the_timer_resolves_once`, `pipe::test_crash_between_the_reversal_parts_resumes_with_the_open`, `exec::test_repeated_passes_never_fill_twice` |

## Section 73: database failure

| Item | Test |
|---|---|
| PostgreSQL lost during a Pending Entry or an open lifecycle: nothing trusted in memory, reload, reconcile, resume | `gate::test_database_unavailable_during_the_timer_loses_nothing`, `gate::test_database_failure_blocks_risk_and_resumes_consistently`, `pipe::test_crash_while_storing_a_batch_stores_none_of_it`, `tests/test_service_incidents.py::test_database_outage_is_not_reported_as_healthy` |

## Section 74: Day-1 regression

The full suite runs every Day-1 test unchanged. Key files per control:

| Control | Tests |
|---|---|
| Top 100 (discovery) | `tests/test_day1_discovery_lifecycle_audit.py` (`test_discovery_is_disabled_by_default_and_never_calls_nansen`, `test_nansen_discovery_fails_closed_and_preserves_credit_budget`, `test_pagination_stops_at_the_api_last_page`) |
| Follow / Unfollow / Watchlist | `tests/test_trader_watchlist_service.py`, `tests/test_trader_watchlist_integration.py`, `tests/test_watchlist_api_bridge.py`, `tests/test_watchlist_signature.py`, `tests/test_watchlist_global_capacity.py`, `tests/test_day1_discovery_lifecycle_audit.py` |
| Source lifecycle | `tests/test_position_event_detector.py`, `tests/test_position_monitor_worker.py`, `tests/test_position_worker_*.py` |
| Asset Registry / Asset Risk | `tests/test_asset_api.py`, `tests/test_asset_risk_service.py`, `tests/test_asset_risk_integration.py`, `tests/test_day1_asset_risk_*.py` |
| Feed freshness / Watchdog | `tests/test_position_worker_watchdog.py`, `tests/test_day1_reliability_compliance.py`, `tests/test_clock_reference.py` |
| Recovery | `tests/test_position_backfill_recovery.py`, `tests/test_day1_recovery_final_safety.py` |
| False-green protection | `tests/test_global_health_states.py`, `tests/test_critical_evidence_producers.py` |
| Health endpoints | `tests/test_health.py`, `tests/test_health_readiness.py`, `tests/test_health_endpoint_compatibility.py` |
| Alert deduplication | `tests/test_day1_reliability_compliance.py::test_duplicate_incidents_suppressed_and_transitions_deduplicated`, `tests/test_service_incidents.py::test_concurrent_watchdog_cycles_create_one_incident` |
| Day-1 final compliance | `tests/test_day1_final_compliance.py` |

## Section 76: proof of Shadow isolation

| Item | Test |
|---|---|
| Shadow decisions and positions exist, with no outbound connection during a full lifecycle | `gate::test_full_lifecycle_opens_no_outbound_connection` (every socket connection is guarded: only the local database answers) |
| No exchange / order endpoint, no signing, no key | `tests/test_day2_shadow_isolation.py` (`test_no_exchange_or_signing_imports_in_app`, `test_only_hyperliquid_info_url_in_app`, `test_no_exchange_client_in_runtime_lock`), `exec::test_shadow_executor_cannot_reach_an_exchange_or_a_key` |
| No Testnet or Mainnet order, no funds moved | No order, signature or key table exists (`gate::test_full_lifecycle_opens_no_outbound_connection`); every fill is labelled `SIMULATED`; the only Hyperliquid URL in the code is the public `info` endpoint |
