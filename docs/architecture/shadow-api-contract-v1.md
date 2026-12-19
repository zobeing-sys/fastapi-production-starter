# FomoCopy V1: Shadow API Contract for Base44 (v1)

| Field | Value |
| --- | --- |
| Status | **APPROVED FOR SHADOW ONLY** by the product owner, 2026-12-11. 3.1, 3.2, 3.7 and 3.10 (Section 6), 3.4, 3.5 and 3.6 (Section 7) and 3.8 (Section 8) are implemented for development and local testing; the rest is **not implemented** |
| Scope | Prompt 3 / Day-2 Shadow. No Testnet, no Mainnet, no real orders, no funds movement |
| Related | `docs/specs/PROMPT_1_MASTER.md`, `docs/specs/PROMPT_3_DAY2_FINAL.md`, ADR-001 (Amendment 1) |

**No endpoint is available in production.** Each endpoint below names the implementation batch that delivers it. This contract is for whoever
builds the Base44 Shadow Lab UI. The backend stays authoritative (Master Section 4).

### Approved Shadow-only decisions recorded in this contract (2026-12-11)
| Decision | Value |
| --- | --- |
| Authorized Trading Capital | exactly **$100, $500 or $1,000** |
| Allocation | STANDARD 10 units (default) or CUSTOM 8 units ($100 / 8 = $12.50) |
| Override presets | **Base Unit** and **Fallback Max** |
| Overrides per pending entry | at most **one explicit override** |
| Every override | is audited; passes revalidation and every Risk Engine limit; never uses the Management Reserve automatically; never enables real trading |
| Minimum order | never increased automatically to reach the $10 exchange minimum (strict round-down) |
| Asset risk | RISK_UNKNOWN / RISK_HIGH / RISK_BLOCKED block new risk; RISK_CAUTION only under the caution controls (max one Base Unit, max one CAUTION position, no INCREASE, GOOD entry only, explicit label, separate statistics, never LIVE_AUTHORIZED automatically) |

Spec basis: Prompt 3 §32 (server-side timer), §33 (override), §58 (Shadow Lab), §59 (new opportunity), §60 (timer failure UI),
§61 (system health); Master §4 (Base44 runtime boundary), §30–34 (60-second override, T+60 revalidation, fallback).

## 0. Rules for Base44

1. **Base44 displays, the backend decides.** Base44 never computes eligibility, sizing, risk, countdown expiry or P&L. It
   renders server fields.
2. **The countdown is display only.** `seconds_remaining = max(0, timer_expires_at − server_time)`, using the two values from
   the same response. Show it only while `countdown` is non-null. When a response has `countdown: null`, stop showing a
   countdown immediately and show `display_status`.
3. **Base44 being closed changes nothing.** Timers, revalidation, Shadow execution and reconciliation run on the backend.
4. **Every response is labelled** `"mode": "SHADOW"`, `"simulated": true`, `"trading": "disabled"`. Base44 must show
   **SHADOW** prominently (P3 §59).
5. **Money** is a decimal string in USD (`"12.50"`). **Times** are ISO-8601 UTC from the database clock. **Ids** are UUID strings.
6. **Polling:** every 2 s while the owner has an active pending entry, otherwise every 15 s. No websockets in v1.
7. Base44 stores no secret other than the existing backend bearer token and owner-signing secret, both already used for the
   Watchlist.

## 1. Authentication (same scheme as the existing Watchlist routes)

| Header | Value |
|---|---|
| `Authorization` | `Bearer <BACKEND_SERVICE_TOKEN>` (existing `verify_backend_bearer_token`) |
| `X-Owner-Id` | owner id (max 50 chars, the same id used for Follow / Watchlist) |
| `X-Owner-Timestamp` | Unix seconds; must be within 60 s of server time |
| `X-Owner-Signature-Version` | `v2`. **Required on every Shadow route, including GET.** The legacy v1 is not accepted on `/shadow/*` |
| `X-Owner-Signature` | hex HMAC-SHA256 with the Base44 signing secret over: `v2\nMETHOD\n/raw/path?raw_query\nowner_id\ntimestamp\nsha256_hex(raw_body)`. For GET the body hash is SHA-256 of zero bytes |
| `X-Shadow-Contract` | `1` (optional; the server answers 400 `UNSUPPORTED_CONTRACT` for any other value) |

All data is owner-scoped. Another owner's object returns **404** (never 403), so ids cannot be probed.

## 2. Common response envelope and errors

Success:
```json
{
  "mode": "SHADOW",
  "simulated": true,
  "trading": "disabled",
  "contract": 1,
  "server_time": "2026-12-11T06:30:00.123Z",
  "data": { }
}
```

Error:
```json
{ "mode": "SHADOW", "error": { "code": "TIMER_EXPIRED", "message": "Pending entry timer has expired." } }
```

| HTTP | Codes |
|---|---|
| 400 | `UNSUPPORTED_CONTRACT`, `INVALID_JSON` |
| 401 | missing or invalid bearer token |
| 403 | `INVALID_OWNER_SIGNATURE` (bad, stale or v1 signature) |
| 404 | `NOT_FOUND` |
| 409 | `ENTRY_NOT_PENDING`, `TIMER_EXPIRED`, `OVERRIDE_ALREADY_RECEIVED`, `DUPLICATE_REQUEST_CONFLICT` |
| 422 | `VALIDATION_ERROR`, `UNAPPROVED_CAPITAL_AMOUNT`, `UNAPPROVED_ALLOCATION_UNITS`, `AMOUNT_BELOW_EXCHANGE_MINIMUM`, `AMOUNT_ABOVE_AUTHORIZED_CAPITAL`, `UNKNOWN_PRESET`, `PRESET_NOT_AVAILABLE` |
| 503 | `DATABASE_UNAVAILABLE`. The server fails closed: no write is accepted and Base44 must show "Backend unavailable" |

**Idempotency:** every POST carries `client_request_id` (UUID). Repeating the same id with the same body returns the original
result. The same id with a different body returns 409 `DUPLICATE_REQUEST_CONFLICT`.

---

## 3. Endpoints

### 3.1 `GET /shadow/capital-configuration` (B2)
```json
"data": {
  "configuration_id": "uuid",
  "authorized_trading_capital": "100.00",
  "allocation_mode": "STANDARD_10",
  "allocation_units": 10,
  "base_unit": "10.00",
  "management_reserve": "10.00",
  "normal_capacity": "90.00",
  "auto_fallback_maximum": "25.00",
  "max_simultaneous_positions": 3,
  "auto_profile": "BEST_OPPORTUNITIES_ONLY",
  "reserve_auto_use": false,
  "capital_policy_version": "capital-v1.0.0",
  "risk_policy_version": "risk-v1.0.0",
  "effective_from": "2026-12-11T06:00:00Z",
  "allowed_allocation_options": [
    { "allocation_mode": "STANDARD_10", "allocation_units": 10, "default": true },
    { "allocation_mode": "CUSTOM", "allocation_units": 8, "default": false }
  ]
}
```
If no configuration exists: `"data": null`, and Base44 shows the "Set up Shadow capital" screen.

### 3.2 `POST /shadow/capital-configuration` (B2)
An explicit owner action (P3 §7). It creates a new version; existing Shadow positions are not resized (P3 §9).
```json
{
  "client_request_id": "uuid",
  "authorized_trading_capital": "100.00",
  "allocation_mode": "CUSTOM",
  "allocation_units": 8,
  "auto_profile": "BEST_OPPORTUNITIES_ONLY"
}
```
- **201** with the same `data` shape as 3.1.
- Reserve units, fallback %, max positions and risk limits are policy values. They are **not** accepted in the body (422 if sent).
- `allocation_units` other than 10 (STANDARD_10) or 8 (CUSTOM) → 422 `UNAPPROVED_ALLOCATION_UNITS`.
- `authorized_trading_capital` must be exactly `"100.00"`, `"500.00"` or `"1000.00"`. Any other value → 422 `UNAPPROVED_CAPITAL_AMOUNT`.
- The approved combinations are $100 / 10, $100 / 8, $500 / 10 and $1,000 / 10. CUSTOM 8 units is approved for $100 only; $500 or $1,000 with 8 units → 422 `UNAPPROVED_ALLOCATION_UNITS`.

### 3.3 `GET /shadow/lab/summary` (B5; capital block from B2)
P3 §58 and §61, in one call:
```json
"data": {
  "capital": { "...": "same fields as 3.1" },
  "reserve": { "used": "0.00", "available": "10.00", "status": "AVAILABLE" },
  "health": {
    "global_health": "HEALTHY | WATCH | DEGRADED | SAFE_MODE | REQUIRES_REVIEW",
    "backend": "OK", "database": "OK",
    "hyperliquid_websocket": "LIVE", "source_signal": "LIVE",
    "feed_freshness": "FRESH", "watchdog": "OK", "asset_risk_service": "AVAILABLE",
    "clock_health": "VERIFIED", "reconciliation": "CONSISTENT",
    "new_shadow_risk": "ENABLED | BLOCKED_SAFE_MODE | BLOCKED_RECONCILIATION | BLOCKED_STALE_SIGNAL | BLOCKED_RISK_LIMIT | BLOCKED_USER",
    "last_good_sync": "2026-12-11T06:29:58Z"
  },
  "opportunities": {
    "window": "today_utc",
    "detected": 0, "eligible": 0, "would_copy": 0, "rejected": 0,
    "too_late": 0, "signal_unreliable": 0, "asset_risk_blocked": 0,
    "risk_blocked": 0, "concentration_blocked": 0, "unit_too_small": 0
  },
  "positions": {
    "open_shadow_positions": 0, "mapped_traders": 0,
    "asset_exposure": [ { "asset": "BTC", "direction": "LONG", "gross_notional": "20.00" } ],
    "trader_attribution": [ { "trader_wallet": "0x…", "asset": "BTC", "notional": "10.00" } ]
  },
  "performance": {
    "label": "SIMULATED",
    "gross_pnl": "0.00", "estimated_fees": "0.00", "estimated_slippage": "0.00",
    "net_pnl": "0.00", "max_drawdown": "0.00", "copy_fidelity": { "state": "INSUFFICIENT_DATA", "value": null }
  }
}
```
Health values come from the existing Global Health evaluation. Base44 must not recompute them. While `global_health` is `SAFE_MODE` or `REQUIRES_REVIEW`, the UI should show that new Shadow risk is blocked (P3 §61).

### 3.4 `GET /shadow/pending-entries?status=active|terminal|all&limit=20&cursor=` (B3)
Returns a list of 3.5 objects plus `next_cursor`. `active` = PENDING_ENTRY, USER_OVERRIDE_RECEIVED, REVALIDATING, AUTO_FALLBACK_READY.

### 3.5 `GET /shadow/pending-entries/{pending_entry_id}` (B3)
P3 §59 fields:
```json
"data": {
  "pending_entry_id": "uuid",
  "execution_intent_id": "uuid",
  "status": "PENDING_ENTRY",
  "display_status": "SHADOW · NEW OPPORTUNITY",
  "countdown": { "timer_started_at": "2026-12-11T06:29:30.000Z", "timer_expires_at": "2026-12-11T06:30:30.000Z" },
  "trader": { "wallet": "0x…", "display_name": "…" },
  "asset": "BTC",
  "direction": "LONG",
  "asset_authorization": { "state": "LIVE_ELIGIBLE", "live_eligible_asset": true },
  "asset_risk": { "state": "RISK_UNKNOWN", "coverage": "RISK_COVERAGE_INCOMPLETE", "evaluated_at": "…" },
  "trader_score": { "state": "PROVISIONAL", "band": "MEDIUM", "value": null },
  "copyability": { "state": "INSUFFICIENT_DATA", "band": null, "pending_data": ["real_execution_slippage"] },
  "copy_quality": "MEDIUM",
  "entry_quality": "GOOD",
  "opportunity_rank": 1,
  "risk_result": { "result": "PASS", "reasons": [] },
  "base_unit": "10.00",
  "auto_fallback_maximum": "25.00",
  "allowed_presets": [ { "preset_id": "BASE_UNIT", "amount": "10.00" }, { "preset_id": "FALLBACK_MAX", "amount": "25.00" } ],
  "user_override": null,
  "live_eligible": false,
  "live_ineligible_reasons": ["ASSET_RISK_UNKNOWN"],
  "cancel_reason": null
}
```
- `countdown` is non-null **only** in PENDING_ENTRY and USER_OVERRIDE_RECEIVED. In every other state it is `null`.
- Scores below ESTABLISHED return `value: null` and a band only (P3 §16, no false precision).
- A RISK_UNKNOWN / RISK_HIGH / RISK_BLOCKED asset never reaches a pending entry; it is rejected at decision time. A RISK_CAUTION entry (once the caution policy is active) has `display_status` `SHADOW · ASSET RISK CAUTION · NEW OPPORTUNITY`, offers only the `BASE_UNIT` preset, and reports `live_eligible: false`.

**`display_status` mapping** (P3 §60). Base44 shows this text verbatim:

| `status` | `display_status` | countdown |
|---|---|---|
| PENDING_ENTRY | `SHADOW · NEW OPPORTUNITY` (CAUTION asset: `SHADOW · ASSET RISK CAUTION · NEW OPPORTUNITY`) | shown |
| USER_OVERRIDE_RECEIVED | `SHADOW · YOUR AMOUNT RECEIVED` | shown |
| REVALIDATING | `SHADOW · REVALIDATING` | hidden |
| AUTO_FALLBACK_READY | `SHADOW · EXECUTING SIMULATION` | hidden |
| EXECUTED_SHADOW | `SHADOW · SIMULATED ENTRY OPENED` | hidden |
| CANCELED_SIGNAL_UNRELIABLE | `ENTRY CANCELED · SIGNAL UNRELIABLE` | hidden |
| CANCELED_ASSET_RISK_CHANGED | `ENTRY CANCELED · ASSET RISK CHANGED` | hidden |
| CANCELED_ASSET_NOT_AUTHORIZED | `ENTRY CANCELED · ASSET NOT AUTHORIZED` | hidden |
| CANCELED_SOURCE_CLOSED | `ENTRY CANCELED · SOURCE CLOSED` | hidden |
| CANCELED_SOURCE_CHANGED | `ENTRY CANCELED · SOURCE CHANGED` | hidden |
| CANCELED_TOO_LATE | `ENTRY CANCELED · TOO LATE` | hidden |
| CANCELED_RISK | `ENTRY CANCELED · RISK LIMIT` | hidden |
| CANCELED_UNIT_TOO_SMALL | `ENTRY CANCELED · BELOW EXCHANGE MINIMUM` | hidden |
| EXPIRED | `ENTRY EXPIRED` | hidden |

### 3.6 `POST /shadow/pending-entries/{pending_entry_id}/override` (B3)
P3 §33. The server **records** the choice only. Execution happens later through the same revalidation and Risk Engine; the override never bypasses them.
```json
{
  "client_request_id": "uuid",
  "sizing_choice": "BASE_UNIT | PRESET | CUSTOM",
  "preset_id": "FALLBACK_MAX",
  "amount": "15.00",
  "execute_now": false
}
```
- `preset_id` only with PRESET (`BASE_UNIT` or `FALLBACK_MAX`); `amount` only with CUSTOM. `FALLBACK_MAX` is the configured Fallback Maximum (25% of capital); the Risk Engine may still reduce it. For a RISK_CAUTION entry only `BASE_UNIT` (or a CUSTOM amount ≤ one Base Unit) is accepted; otherwise 422 `PRESET_NOT_AVAILABLE`.
- **202:** `{"status": "USER_OVERRIDE_RECEIVED", "accepted_amount_requested": "15.00", "final_amount": null}`. The final amount appears in 3.5 after revalidation; it may be lower (risk reduction) or cancelled.
- Accepted only while `status = PENDING_ENTRY` and DB `now() < timer_expires_at`. A 59-second response counts.
  - Otherwise 409 `TIMER_EXPIRED` or `ENTRY_NOT_PENDING`.
  - **At most one explicit override per entry.** A second one → 409 `OVERRIDE_ALREADY_RECEIVED` (a retry with the same `client_request_id` and body is idempotent and returns the original 202).
- CUSTOM `amount` < 10.00 → 422 `AMOUNT_BELOW_EXCHANGE_MINIMUM` (D1; it could never be filled). `amount` > authorized capital → 422 `AMOUNT_ABOVE_AUTHORIZED_CAPITAL`. Amounts above any risk allowance are reduced or blocked by the Risk Engine at revalidation, never silently exceeded.
- `execute_now: true` asks the backend to revalidate immediately instead of waiting for T+60.
- **Every override is auditable:** the backend writes an audit event (`USER_OVERRIDE_RECEIVED`) with owner id, entry id, choice, requested amount, request id and DB time. The final result (`USER_OVERRIDE_SIMULATED` or the cancellation reason) is linked to it.
- **An override never bypasses safety:** it passes Asset Authorization, Asset Risk, signal validation, Entry Quality, Order Normalization and the Risk Engine at revalidation (Prompt 3 §33). It never draws on the Management Reserve and never enables real trading. The result is a SHADOW simulation only.

### 3.7 `GET /shadow/opportunities?outcome=ACCEPTED|REJECTED&reason=&from=&to=&limit=&cursor=` (B2)
The Accepted/Rejected Opportunity Ledger (P3 §53). Each item has `execution_intent_id`, `decision_timestamp`, trader, asset, direction, `outcome`, `reject_reason_code` (§53 codes), sizing (target, final, `szDecimals` rounding record), the five policy versions, `live_eligible` and `live_ineligible_reasons`.

### 3.8 `GET /shadow/positions?status=open|closed` and `GET /shadow/positions/{id}` (B4)
Per position:
- `asset`, `direction`, `status` (Master §69 states), `gross_notional`, `simulated_entry_price`, `sizing_source` (BASE_UNIT / USER_OVERRIDE / AUTO_FALLBACK);
- `mappings[]` with trader wallet, attribution size and notional, `mapping_status`, `last_mirrored_event_at`, `deferred_reduction_notional` (D1);
- `fills[]`, each labelled `SIMULATED`, with fee, slippage and `simulated_execution_at` (T3);
- `exit_below_minimum_unverified` flag.

### 3.9 `GET /shadow/performance?window=today_utc|7d|30d|all` (B5)
P3 §56. All values carry `"label": "SIMULATED"`. Copy Fidelity is reported separately from P&L.

### 3.10 `GET /shadow/traders` and `POST /shadow/traders/{wallet}/pause` / `/resume` (B2; follows ADR-001 Amendment 1)
- Per followed trader: `trader_state` (Master §12), `shadow_active` (true when monitored), `new_risk_paused`, `live_authorized` (always false in Day 2).
- Pause/resume body: `{"client_request_id": "uuid"}`. Pause sets `NEW_RISK_PAUSED`: no new OPEN / INCREASE, while REDUCE / FULL_CLOSE keep mirroring.

---

## 4. Decisions previously open in this contract (closed 2026-12-11)
- **A1** Authorized capital: $100, $500 or $1,000 only.
- **A2** Override presets: Base Unit and Fallback Max.
- **A3** One explicit override per pending entry.
- 3.10 follows ADR-001 Amendment 1: Follow defaults the trader to SHADOW and offers signed monitoring consent; it never grants consent, reserves a slot, activates monitoring or authorizes trading.

## 5. Delivery by batch

Batches: B1 decision foundations · B2 Decision Engine · B3 Pending Entry and 60 s timer · B4 Shadow executor and ledger · B5 health, alerts and Shadow Lab API.
| Batch | Endpoints |
|---|---|
| B1 | none (engine + tables only) |
| B2 | 3.1, 3.2, 3.7, 3.10 |
| B3 | 3.4, 3.5, 3.6 |
| B4 | 3.8 |
| B5 | 3.3 (full), 3.9 |

## 6. Addendum: B2 (2026-12-15) — APPROVED by the product owner on 2026-12-19, development only

Built for development and local testing only. The routes are mounted only when `SHADOW_API_ENABLED=true`, and the backend
refuses to start with that flag when `ENVIRONMENT=production`. The Prompt 2 verdict is still NO_GO.

Implemented: 3.1, 3.2, 3.7, 3.10. Decisions use the PROVISIONAL scoring policy (`b2-scoring-policy-proposal.md`). The shapes below fill gaps the approved text left open.

| Topic | Definition |
|---|---|
| List wrapper | `"data": {"items": [...], "next_cursor": null}`. Intended for every list (3.4, 3.7, 3.8, 3.10) |
| Trader item (3.10) | `trader: {wallet, display_name}`, `trader_state`, `shadow_active`, `new_risk_paused`, `live_authorized` (always `false`), `followed_at`. `display_name` may be `null` |
| Opportunity item (3.7) | One per decided OPEN, newest first: `execution_intent_id`, `decision_timestamp`, `trader: {wallet, display_name}`, `asset`, `direction`, `outcome`, `reject_reason_code`, `sizing`, the five versions as separate fields, `live_eligible` (always `false`), `live_ineligible_reasons`. No scores |
| `sizing` (3.7) | `target_notional` and `final_notional` as money strings rounded down (`final_notional` is `"0.00"` when rejected); `rounding: {szDecimals, size, price, direction: "DOWN"}`, or `null` when no order was sized |
| Query (3.7) | `from` inclusive and `to` exclusive, ISO-8601 with an offset; `limit` 1 to 100, default 20; an empty value means no filter; an invalid value answers 422 `VALIDATION_ERROR`. `cursor` is opaque |
| Reject codes (3.7) | `ASSET_NOT_AUTHORIZED`, `ASSET_RISK_BLOCKED`, `ASSET_RISK_HIGH`, `ASSET_RISK_UNKNOWN`, `ASSET_RISK_CAUTION`, `SIGNAL_UNRELIABLE`, `NEW_RISK_PAUSED`, `TOO_LATE`, `DIRECTION_CONFLICT`, `COPY_QUALITY_REJECT`, `OPPORTUNITY_NOT_SELECTED`, `CONCENTRATION_LIMIT`, `CAPITAL_UNAVAILABLE`, `UNIT_TOO_SMALL`, `RISK_BLOCKED` |
| `trader_state` | `NEW_RISK_PAUSED` if paused; else `SHADOW_ACTIVE` if monitored; else `FOLLOWED` |
| `shadow_active` | `true` only with an ACTIVE, consented Watchlist entry and a heartbeat at most 30 s old |
| Pause / resume response | 200 with the trader item as `data`. Repeating the current state is accepted and changes nothing |
| Pause lifetime | A pause survives unfollow and re-follow until the owner resumes. Resume removes only this pause; every other gate still applies |
| 401 code | `UNAUTHORIZED` |
| New 503 code | `OWNER_MAPPING_NOT_CONFIGURED`: the backend does not know which Base44 user owns the follows |
| Idempotency | Only successful results are stored, so a refused request may be corrected and resent with the same id. Bodies are compared by value, not by byte. An id is tied to its route, wallet and action. Stored results do not expire |
| Retry content | A retry returns the original `data`, which can be older than the current state. Read the GET for the current state |

### 6.1 Owner identity

`X-Owner-Id` is the Base44 user id. Capital, Watchlist and pause rows store that id. Day-1 Follow rows store the single V1 owner
`primary` (database CHECK), which contradicts Section 1 ("the same id used for Follow / Watchlist").

`SHADOW_PRIMARY_OWNER_ID` names the one Base44 user id that owns the `primary` follows.

- Unset: 3.10 answers 503.
- Any other signed user: an empty list, and 404 on pause and resume.
- The mapping is never inferred from a request, and Follow data is not rewritten.

If FomoCopy ever has more than one owner, Follow needs its own per-owner migration; this mapping does not cover that.

### 6.2 Restart-safe decisions

- **Identity:** one primary decision per `(source_event_id, normalized_event_type)`, enforced by a unique index (migration 0025).
  Capital and scores are not part of the identity, so a restart after a change never decides the same event again.
- **Reversal:** two decisions, `FULL_CLOSE` then `OPEN`. The `OPEN` must not be evaluated before the close is recorded.
- **Re-evaluation (B3, T+60):** a child row with `parent_intent_id`, outside the unique index.
- **Atomicity:** decision and audit event commit together. `persist_decision_once()` serializes per event and returns the first
  decision on any repeat.
- **Consumer:** `app/workers/shadow_decision_worker.py`, not deployed. No separate checkpoint. Pending work is every source event without a primary decision, oldest first, so
  a crash cannot skip or repeat one. After downtime, OPEN and INCREASE events older than 15 s are recorded as `TOO_LATE`.
  REDUCE and FULL_CLOSE are still processed.
- **Ranking:** all waiting OPENs are ranked and stored in one transaction, so a crash cannot produce two top picks.
- **Start:** events recorded before the owner's first capital configuration are never decided.
- **Assumption:** the identity assumes one owner per monitored wallet, which the current Watchlist policy guarantees.

## 7. Addendum: B3 (2026-12-19) — APPROVED by the product owner on 2026-12-19, development only

Implemented for development and local testing: 3.4, 3.5, 3.6 (migration `0027_shadow_pending_entries`). Same flags and
production refusal as Section 6. The Prompt 2 verdict is still NO_GO. The definitions below fill gaps the approved text left open.

| Topic | Definition |
|---|---|
| Acceptance | An accepted NEW OPEN no longer opens a position directly: it creates one Pending Entry, durable and owner-scoped, with `timer_expires_at = timer_started_at + 60 s` (database CHECK). In 3.7, `ACCEPTED` now means "accepted into a Pending Entry" |
| Reservation | The entry reserves the sized Base Unit and occupies one position slot from creation to its terminal status, so the Risk Engine counts it for asset gross, portfolio gross and max positions. A second OPEN on the same wallet and asset is rejected `PENDING_ENTRY_EXISTS` while it is active |
| Stored statuses | `PENDING_ENTRY`, `USER_OVERRIDE_RECEIVED` and the terminal statuses. `REVALIDATING` is never stored: it is reported for an entry whose timer is due (or with `execute_now`) and not yet resolved. `AUTO_FALLBACK_READY` is never stored or reported |
| During the timer | Each worker pass re-checks the entry at its reserved size. Any failure (signal, health, pause, authorization, asset risk, source closed or changed direction, risk limits) cancels it with the matching terminal status. Without market data the check is skipped, never treated as a failure |
| T+60 revalidation | Uses the current capital and every current gate, the stored decision event age (so an on-time entry is not `TOO_LATE` because of the timer), and does not re-score or re-rank. It writes a child decision (`parent_intent_id`, stage `T60_REVALIDATION`) and then exactly one terminal event |
| Sizing at T+60 | Without override: `AUTO_FALLBACK` (Fallback Maximum). Override Base Unit (choice or preset): `BASE_UNIT`. Override Fallback Max or a custom amount: `USER_OVERRIDE`. The Risk Engine may still reduce it (`PASS_WITH_REDUCED_SIZE`); it is never raised |
| `EXPIRED` | The entry was not revalidated within 30 s of its due time, or market data was still missing at the end of those 30 s |
| Override (3.6) | 202 with `{status: "USER_OVERRIDE_RECEIVED", accepted_amount_requested, final_amount: null}`. Only the server-side revalidation decides the final amount. `amount` is a money string with two decimals. `execute_now: true` makes the entry due immediately. Idempotent on `client_request_id` like Section 6 |
| Override refusals | 409 `ENTRY_NOT_PENDING`, `OVERRIDE_ALREADY_RECEIVED`, `TIMER_EXPIRED`, `DUPLICATE_REQUEST_CONFLICT`; 422 `AMOUNT_BELOW_EXCHANGE_MINIMUM`, `AMOUNT_ABOVE_AUTHORIZED_CAPITAL`, `PRESET_NOT_AVAILABLE` (Fallback Max on a RISK_CAUTION asset), `VALIDATION_ERROR`. A refused override is not stored and does not use up the single override |
| Item (3.5) additions | `sizing_source` (`AUTO_FALLBACK`, `BASE_UNIT` or `USER_OVERRIDE`, `null` until resolved), `final_amount` (money string, `null` unless `EXECUTED_SHADOW`), `result_execution_intent_id`, `cancel_reason` (the detailed reason code, `null` unless canceled) |
| Countdown | Non-null only in `PENDING_ENTRY` and `USER_OVERRIDE_RECEIVED` |
| List (3.4) | `status` = `active` (default), `terminal` or `all`; `limit` 1 to 100, default 20; opaque `cursor`; newest first; Section 6 list wrapper. Another owner's entry answers 404 |
| Concurrency | The runtime role cannot `UPDATE`, so entries are serialized with PostgreSQL advisory locks (owner pipeline lock, then one lock per entry). Two workers resolve an entry once |
| Append-only | `shadow_pending_entries` and `shadow_pending_entry_events`. Partial unique indexes allow one override and one terminal event per entry; `EXECUTED_SHADOW` must name its result decision |
| Audit | `USER_OVERRIDE_RECEIVED`, then `USER_OVERRIDE_SIMULATED` (executed with an override) or `SHADOW_PENDING_ENTRY_RESOLVED` |

## 8. Addendum: B4 (2026-12-19) — APPROVED by the product owner on 2026-12-19, development only

Implemented for development and local testing: the Shadow executor and Attribution Ledger (Prompt 3 Sections 29-30, 41-52)
and 3.8 (migration `0028_shadow_executor_ledger`). Same flags and production refusal as Section 6. The Prompt 2 verdict is
still NO_GO. Sections 54-57 (counterfactuals, Copy Fidelity, performance, Copyability evidence) are in Section 9 (B4b).

| Topic | Definition |
|---|---|
| Executor | Every accepted fill (T+60 `EXECUTED_SHADOW`, INCREASE, REDUCE, FULL_CLOSE) is simulated in the transaction that stores its decision: one fill per decision (unique index), so a restart can neither lose nor repeat one. No exchange key, Agent Wallet key or order endpoint; the executor imports no network client (test-enforced) |
| Fill model `shadow-fill-v1.1.0` (PROVISIONAL; v1.1.0 amends v1.0.0, see Section 9) | Reference price = the observed mark price the order was sized at. Slippage = the larger of 5 bps and the half spread between mid and the impact price on the order's side (`impactPxs`); the simulated price moves against the order by it. Fee = taker 0.045 % of the executed value, and slippage in USD is charged on the same value: an entry's notional, an exit's closed size at the reference price (`detail.cost_basis_usd`). Partial fills and depth beyond the impact notional are not modelled (`partial_fill_modeled: false`). A snapshot taken after the decision is never used (database CHECK) |
| Exit without a price | Still mirrored (exits are never blocked): `price_status: UNKNOWN`, no fee, slippage or P&L |
| Amounts | `gross_notional`, attribution and fill `notional` are entry value at the reference price, as the Risk Engine counts them. Fees and slippage are separate estimated costs (Section 56: gross, fees, slippage, net) |
| Daily loss | The Risk Engine's daily loss now includes the day's simulated fees and slippage |
| Position | Account-style: one per owner, asset and direction, from the first mapped OPEN until `CLOSED_CONFIRMED`. Several traders share it with independent attribution (Sections 48-49). Opposite directions stay blocked (`DIRECTION_CONFLICT`); Shadow does not simulate them separately |
| Statuses used | `OPEN`, `REDUCE_PENDING` (a reduction below the asset minimum is deferred, D1), `EXIT_RECONCILING`, `CLOSED_CONFIRMED`, `EXIT_FAILED_CRITICAL`. The other Master §69 states need real order latency and are not used in Shadow |
| Mapping status | `ACTIVE`, `REDUCE_DEFERRED`, `CLOSED` |
| Reconciliation (Section 51) | After every mutation: the ledger before the change must equal the decision's projected attribution (`ATTRIBUTION_MISMATCH`); mapped size must equal net filled size (`SHADOW_POSITION_MISMATCH`); the change must match the source event, including a REDUCE of unknown size (`LIFECYCLE_MISMATCH`). A mismatch is stored and audited (`SHADOW_RECONCILIATION_MISMATCH`), never repaired |
| FULL_CLOSE | `EXIT_RECONCILING` then `CLOSED_CONFIRMED` only if reconciliation matched and no mapping remains; otherwise `EXIT_FAILED_CRITICAL` |
| Management Reserve (Section 52) | Usage = simulated fees and slippage since a given time. `AVAILABLE` (none), `PARTIALLY_USED`, `HIGH_USAGE` (from 50 %), `EXHAUSTED` (100 %). Computed in B4, displayed in B5 |
| 3.8 query | `status` = `open` (default; not `CLOSED_CONFIRMED`), `closed` or `all`; `limit` 1 to 100, default 20; opaque `cursor`; newest first; Section 6 list wrapper. Another owner's position answers 404 |
| 3.8 additions | `position_id`, `opened_at`, `closed_at`, `reconciliation {result, mismatch_codes, checked_at}`, `live_eligible` (always `false`), `live_ineligible_reasons`; per mapping `sizing_source`; per fill `fill_id`, `trader_wallet`, `action`, `side`, `size`, `notional`, `price_status`, `reference_price`, `simulated_price`, `slippage_bps`, `realized_pnl_gross`, `fill_model_version`. Money is rounded down to cents; prices and sizes are exact decimal strings |
| Append-only | `shadow_positions`, `shadow_position_events`, `shadow_position_mappings`, `shadow_fills`, `shadow_mapping_events`, `shadow_reconciliations` |

## 9. Addendum: B4b (2026-12-19) — APPROVED by the product owner on 2026-12-19, development only

Implemented for development and local testing: Shadow evidence (Prompt 3 Sections 54-57) in `app/decision/shadow_evidence.py`.
These are read-only computations over stored rows. They add no migration and no route. The performance route (3.9) and
the display of the Shadow Lab and the Management Reserve come in B5. Same flags and production refusal as Section 6. The
Prompt 2 verdict is still NO_GO.

| Topic | Definition |
|---|---|
| Counterfactuals (Section 54) | Label `HYPOTHETICAL`, `costs_included: false`. Covered: primary NEW OPENs that were rejected, and pending entries that ended without `EXECUTED_SHADOW` (canceled, expired, revalidation rejected). Hypothetical entry = the decision's observed price, else the source price; size = the Base Unit. Exit = the source trader's next FULL_CLOSE or REVERSAL price (`CLOSED_OBSERVED`), else the current mark while the trader stays in (`OPEN_MARKED`). With no price it is `CLOSED_PRICE_UNKNOWN` or `OPEN_PRICE_UNKNOWN` and is left out of the totals, never guessed. Compared with what was copied (gross realized and unrealized P&L of mapped positions). A stored decision is never changed |
| Copy Fidelity (Section 55) | Label `COPY_FIDELITY_NOT_PROFITABILITY`. Source-event detection (decided events, events still undecided 30 s after storage = `missed_events`, average and maximum detection delay t1 − t0). Entry timing divergence (fill time − source event time for executed OPENs). Sizing divergence (\|filled − requested\| / requested for INCREASE and REDUCE; a deferred reduction counts 1). INCREASE, REDUCE and FULL_CLOSE sync: the share of mapped events the engine decided to mirror (a rejected one is not expected) that changed the ledger. Duplicates (decisions or fills twice for one event). Mapping consistency (matched reconciliations / all). Optional per trader |
| Performance (Section 56) | Label `SIMULATED`. Gross realized, unrealized (null if any open position has no price), gross simulated, estimated fees, estimated slippage, net realized, net simulated (null when unrealized is null), exits without a price, wins, losses, flat and `outcome_unknown` per closed mapping (net of its costs), maximum drawdown of the cumulative net realized curve (amount and share of authorized capital), average position duration, closed positions, capital utilization (open gross notional / authorized capital), opportunities, rejected opportunities, executed and canceled entries, Copy Fidelity |
| Copyability evidence (Section 57) | Label `SHADOW_EVIDENCE_NOT_MAINNET_PROOF`, `applied_to_score: false`. Per trader over a window: detection quality, event frequency per day, entry deterioration (adverse bps between source and observed price), lifecycle complexity (size changes per position), small-unit feasibility (share of Base-Unit-executable OPENs), Shadow mapping reliability, slippage sensitivity. Stored in each NEW OPEN decision's `decision_detail.shadow_evidence`. It does not change the Copyability score until the product owner approves a weighting |
| Fill model v1.1.0 (amends Section 8) | B4a charged an exit's fee and slippage on the entry value of the closed size. v1.1.0 charges them on the value executed (closed size × reference price), so a winning exit is no longer under-costed and a losing exit no longer over-costed. Entries are unchanged. Fills record `fill_model_version` and `detail.cost_basis_usd` |
| Missing data | Null or an explicit count, never a favourable value (Prompt 3: never fabricate missing metrics) |

## 10. Addendum: B5a (2026-12-19) — APPROVED by the product owner on 2026-12-19, development only

Implemented for development and local testing: 3.3 (full) and 3.9, in `app/services/shadow_lab.py` (Prompt 3 Sections 52, 56,
58, 61). The routes are read-only. No migration. Same flags and production refusal as Section 6. The Prompt 2 verdict is still
NO_GO. Day-2 alerts (Section 62) and the audit-journal coverage check (Section 63) follow in B5b.

| Topic | Definition |
|---|---|
| Health source | The same Global Health evaluation that gates new Shadow risk in the Decision Engine (`default_health`). Base44 shows the values; it never recomputes them |
| Health values | `global_health`: Global Health state (`HEALTHY`, `WATCH`, `DEGRADED`, `REQUIRES_REVIEW`, `SAFE_MODE`, `UNAVAILABLE`). `backend`: `OK` (the backend answered). `database`: `OK` or the Day-1 status. `hyperliquid_websocket` (market feed), `source_signal` (source state) and `asset_risk_service`: `LIVE`, `LIVE` and `AVAILABLE` when the Day-1 evidence is `VERIFIED`, otherwise the evidence value (for example `UNVERIFIED`, `STALE`). `feed_freshness`: `FRESH` when every Day-1 feed class is `FRESH`, otherwise the first non-fresh status. `watchdog`: `OK` when connected, otherwise the status. `clock_health`: the clock evidence. `reconciliation`: the Day-1 reconciliation vocabulary. `last_good_sync`: only when the source state is `VERIFIED`, else `null`. `reasons`: the Global Health reasons |
| `new_shadow_risk` | First match: `SAFE_MODE` or `UNAVAILABLE` → `BLOCKED_SAFE_MODE`; `REQUIRES_REVIEW` → `BLOCKED_RECONCILIATION`; any other state where the new-risk gate is closed → `BLOCKED_STALE_SIGNAL`; no capital configuration → `BLOCKED_USER`; the day's simulated loss known and at least the daily limit (10 % of capital) → `BLOCKED_RISK_LIMIT`; else `ENABLED`. An unknown daily loss is not reported as a block here: the Risk Engine already rejects with `DAILY_LOSS_UNKNOWN` |
| Reserve (Section 52) | `used` = simulated fees and slippage since the current capital configuration (`since`); `available` = Management Reserve − used, never below 0; `status` as Section 8. `null` without a configuration |
| Opportunities (`today_utc`) | Primary NEW OPEN decisions since 00:00 UTC. `detected` = all; `would_copy` = accepted; `rejected` = rejected; `eligible` = accepted or rejected only at selection or sizing (`OPPORTUNITY_NOT_SELECTED`, `CONCENTRATION_LIMIT`, `CAPITAL_UNAVAILABLE`, `UNIT_TOO_SMALL`, `RISK_BLOCKED`); `asset_risk_blocked` = `ASSET_RISK_*`; `risk_blocked` = `RISK_BLOCKED` or `CAPITAL_UNAVAILABLE`; the others by their code |
| Positions | From the B4 ledger: positions not `CLOSED_CONFIRMED` or `EXIT_FAILED_CRITICAL`; `mapped_traders` = distinct wallets with a mapping not `CLOSED`; `asset_exposure` per position; `trader_attribution` per active mapping |
| 3.3 performance | Since the first capital configuration (`window: all`). `gross_pnl` and `net_pnl` include unrealized P&L and are `null` when any open position has no price (`unrealized_pnl_status: PRICE_UNAVAILABLE`). `copy_fidelity.value` = share of ledger mutations whose reconciliation matched; `INSUFFICIENT_DATA` with none |
| 3.9 query | `window` = `today_utc`, `7d`, `30d` or `all` (default `all`); any other value or a repeat → 422 `VALIDATION_ERROR` |
| 3.9 data | `label: SIMULATED`, `window`, `from` (`null` for `all`), `to`, `pnl` (gross realized, unrealized, gross simulated, fees, slippage, net realized, net simulated, max drawdown, `unrealized_pnl_status`, `exits_without_price`), `outcomes`, `max_drawdown_share`, `avg_position_duration_seconds`, `capital_utilization`, `opportunities`, `copy_fidelity` (Section 9, apart from P&L), `counterfactuals` totals (Section 9, without items), `live_eligible: false` |
| Money | Cents. A gain is rounded down and a loss away from zero, so a figure is never more favourable than the ledger |
| Market prices | One public Hyperliquid snapshot, cached 15 s and shared with the rate budget. A failure gives `null` unrealized values, never a guess |

## 11. Addendum: B5b (2026-12-19) — APPROVED by the product owner on 2026-12-19, development only

Implemented for development and local testing: Day-2 alerts (Prompt 3 Section 62) and the audit-journal coverage check
(Section 63). Migration `0029_shadow_alerts` adds one append-only table, `shadow_alerts`. There is no new route: the 3.3
summary gains an `alerts` block. Same flags and production refusal as Section 6. The Prompt 2 verdict is still NO_GO.

| Topic | Definition |
|---|---|
| Storage | `shadow_alerts`: one row per occurrence (`alert_code`, `severity`, `dedup_key` unique, `subject`, `detail`, `execution_mode = SHADOW`). Append-only and not truncatable, like the other Day-2 tables. No alert is sent outside the backend in Day 2 |
| CRITICAL | `SHADOW_LEDGER_CORRUPTION` (reconciliation `SHADOW_POSITION_MISMATCH`), `ATTRIBUTION_MISMATCH_UNRESOLVED` (`ATTRIBUTION_MISMATCH`), `DECISION_ENGINE_STATE_INCONSISTENCY` (`LIFECYCLE_MISMATCH`), `CRITICAL_SOURCE_STATE_MISMATCH` (Global Health `REQUIRES_REVIEW` while a decision is held) |
| HIGH | `SIGNAL_LOSS_DURING_PENDING_ENTRY` (Pending Entry canceled with `CANCELED_SIGNAL_UNRELIABLE`), `SAFE_MODE` (Global Health `SAFE_MODE` while a decision is held), `RECONCILIATION_FAILURE` (any reconciliation mismatch), `ASSET_RISK_HIGH_WITH_EXPOSURE` (a decision rejected `ASSET_RISK_HIGH` or `ASSET_RISK_BLOCKED` while a Shadow position on that asset is open) |
| WARNING | Rejected decisions coded `TOO_LATE`, `UNIT_TOO_SMALL`, `RISK_BLOCKED`, `CONCENTRATION_LIMIT`, `COPY_QUALITY_REJECT`, `ASSET_RISK_CAUTION`; `ASSET_RISK_UNKNOWN` raises `RISK_COVERAGE_INCOMPLETE`. `RESERVE_PRESSURE` when the Management Reserve status after a fill is `HIGH_USAGE` or `EXHAUSTED` |
| INFO | `SHADOW_OPEN`, `SHADOW_INCREASE`, `SHADOW_REDUCE`, `SHADOW_FULL_CLOSE` (one per ledger mutation), `AUTO_FALLBACK_SIMULATED` and `USER_OVERRIDE_SIMULATED` (Pending Entry executed without or with a user override) |
| Deduplication | The stored key is `code:key`; a repeated occurrence is not stored again. Key: the execution intent for decision and mutation alerts (one per mismatch code), the Pending Entry for its alerts, owner + UTC hour for `SAFE_MODE` and `CRITICAL_SOURCE_STATE_MISMATCH`, capital configuration + reserve status for `RESERVE_PRESSURE` |
| CRITICAL → incident | A newly stored CRITICAL alert opens (or observes) a Day-1 service incident: service `backend`, type `DAY2_<code>`, severity `CRITICAL`. Global Health then reports `DEGRADED` and closes the new-risk gate, so **new Shadow risk stops until the incident is resolved** through the Day-1 incident process (Section 61). `CRITICAL_SOURCE_STATE_MISMATCH` opens none: the Day-1 incident that caused `REQUIRES_REVIEW` already exists. HIGH, WARNING and INFO never block by themselves |
| 3.3 `alerts` | `window: today_utc`, `counts` {`critical`, `high`, `warning`, `info`} since 00:00 UTC, `items` (at most 20) grouped by code: `alert_code`, `severity`, `occurrences`, `first_at`, `last_at`, `latest_subject`; most severe first, then most recent |
| Audit rename | The terminal Pending Entry audit is now `AUTO_FALLBACK_SIMULATED` (executed without override) or `USER_OVERRIDE_SIMULATED` (executed with one); other terminal states keep `SHADOW_PENDING_ENTRY_RESOLVED`. New audit `SHADOW_PENDING_ENTRY_CREATED` (timer start, Base Unit, fallback maximum) |

Section 63 coverage map (each item is an append-only record with its reason codes and versions):

| Section 63 item | Evidence |
|---|---|
| Trader Score, Copyability, asset authorization, Asset Risk, Copy Quality, Entry Quality, Opportunity Score, AUTO Profile | `execution_intents` columns (`trader_score`, `copyability`, `asset_authorization_state`, `asset_risk_state`, `asset_risk_coverage`, `copy_quality`, `entry_quality`, `opportunity_score` with `profile_misses`) and the `EXECUTION_INTENT_RECORDED` audit with the five policy versions |
| Capital allocation, Risk Engine, order normalization | `capital_configuration_id`, `base_unit`, `risk_result`, `sizing`, `order_sizing_policy_version`, input and output hashes; reject code on rejection |
| Pending Entry, timer, override, Auto Fallback | `SHADOW_PENDING_ENTRY_CREATED`, `USER_OVERRIDE_SIMULATED`, `AUTO_FALLBACK_SIMULATED`, `SHADOW_PENDING_ENTRY_RESOLVED`, plus the Pending Entry event rows |
| Shadow OPEN / INCREASE / REDUCE / FULL_CLOSE, reversal, mapping, ledger mutation, reconciliation | `SHADOW_OPEN`, `SHADOW_INCREASE`, `SHADOW_REDUCE`, `SHADOW_FULL_CLOSE` audits on `shadow_position:<id>` with mapping, fill, source event, `reversal`, attribution before and after, reconciliation `MATCHED`/`MISMATCH`, mismatch codes and `fill_model_version` |
