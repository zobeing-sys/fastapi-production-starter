# ADR-001: Watchlist Capacity and Wallet Ownership (V1 MVP)

| Field | Value |
| --- | --- |
| Status | **ACCEPTED FOR V1 MVP**, amended 2026-12-11 (Amendment 1, Section 13) |
| Decision | Option A: global cap of 10 distinct wallets, one monitoring owner per wallet |
| Decided by | Product owner |
| Scope | FomoCopy V1 MVP only. Temporary policy. |
| Implemented on | branch `fix/day1-critical-compliance` |
| Supersedes | none |
| Amendments | Amendment 1 (2026-12-11): FOLLOW offers signed monitoring consent |

> **Relationship to the Prompt 1 Master.** This ADR records how the V1 MVP
> implements the Master requirements listed below. It does **not** amend or
> replace the Master. The Master is stored verbatim in
> `docs/specs/PROMPT_1_MASTER.md` (Prompt 2B in `docs/specs/PROMPT_2B.md`).
> Sections are referenced by number. If this ADR and the Master ever
> disagree, the Master prevails until the product owner amends it
> explicitly.
>
> - Section 11: Follow
> - Section 13: Watchlist capacity
> - Section 57: Authoritative worker
> - Section 78: Non-negotiable invariants

---

## 1. Decision status

**ACCEPTED FOR V1 MVP.** This is a deliberately narrow, temporary policy.
Shared-wallet monitoring is **not** implemented and is out of scope for V1.

## 2. Context

FomoCopy observes public Hyperliquid positions of selected source wallets.
Observation is read-only. Real trading, signing, order placement and funds
movement are disabled.

The Day-1 audit found two problems:

1. Capacity was enforced **per owner** (10 slots each), so the system as a
   whole could reserve far more than 10 wallets. The position worker then
   enforced a **global** limit of 10 at runtime by raising an exception,
   which stopped the whole monitoring loop.
2. Behavior for one wallet requested by several owners was implicit. The
   worker refused to activate a wallet already active for another owner
   (`WALLET_ACTIVE_FOR_OTHER_OWNER`), but reservation accepted it. The
   second owner's row was left in `SUBSCRIBING` indefinitely.

A product decision was required on shared wallets. Option A was selected.

## 3. Selected policy

| # | Rule |
| --- | --- |
| P1 | At most **10 distinct monitored wallets** globally, across all owners. |
| P2 | **One monitoring owner per wallet** at any time. |
| P3 | Each owner must give **explicit monitoring consent** for their own row. |
| P4 | **FOLLOW offers signed monitoring consent; it never grants consent, reserves a slot, activates monitoring or authorizes trading by itself** (Master Section 11, as implemented by Amendment 1, Section 13). |
| P5 | **No silent eviction** of a wallet. |
| P6 | **No automatic replacement** of a monitored wallet. |
| P7 | A **RELEASING** wallet keeps its slot until **RELEASED**. |
| P8 | **Revoked consent immediately prevents new observations.** |
| P9 | **Real trading remains disabled.** |

## 4. Security rationale

- **Bounded load.** A hard global cap bounds outbound requests to public
  Hyperliquid endpoints and worker load. That keeps the single authoritative
  worker (Master Section 57) inside a predictable budget.
- **Unambiguous authority.** One owner per wallet means every observation is
  attributable to exactly one consent record. Revocation then has a single,
  provable effect: observation stops for that owner's row. There is no
  "still observed because someone else consented" case to reason about.
- **Fail-safe rejection over mutation.** When capacity or ownership rules
  prevent a request, the request is rejected. No other owner's reservation is
  changed. That protects against one owner degrading another owner's service.
- **Consent is never inferred** from FOLLOW, from a watchlist status, from an
  existing slot, or from another owner (Master Sections 11 and 78).

## 5. Global capacity enforcement

Implementation: `app/services/trader_watchlist_service.py`

- **What counts against capacity.** A wallet counts from the moment a slot
  is reserved (`REQUESTED`) until the worker confirms `RELEASED`. That covers
  `REQUESTED`, `SUBSCRIBING`, `ACTIVE`, `DEGRADED` and `RELEASING`, plus
  `FAILED` rows that still hold a slot. The worker may return those rows to
  `REQUESTED` without a new reservation, so they must keep their capacity.
  Capacity is computed as the number of **distinct, case-normalized wallet
  addresses** with a non-null `slot_number` (`slot_holders()`).
- **Where it is enforced.** In `request_monitoring()`, the only code path
  that reserves a slot. The check runs before the slot is written, under the
  global capacity lock (Section 9).
- **When full.** The request fails with `WatchlistGlobalCapacityReached`
  (HTTP 409, `code: WATCHLIST_LIMIT_REACHED`, `scope: "global"`). The owner's
  own limit, which can never exceed the global limit, still reports
  `scope: "owner"`. `list_watchlist()` reports `remaining_slots` as the
  smaller of the owner's and the global remainder, plus
  `global_reserved_wallets` and `global_remaining_wallets`.
- **Worker defense in depth.** `activate_one()` re-checks the count of
  distinct ACTIVE wallets before activation and returns
  `CAPACITY_EXHAUSTED` instead of exceeding it.

## 6. Owner-specific consent

- Consent lives on the owner's own `trader_watchlist` row
  (`monitoring_authorized`, `consent_granted_at`, `consent_revoked_at`). A
  database check constraint (`ck_watchlist_monitoring_consent`) allows the
  flag to be true only when a grant is recorded and no revocation is
  recorded.
- The API records consent only after a verified v2 owner signature and an
  explicit authorization flag. It records consent and reserves the slot in
  **one transaction**. If the reservation is rejected (capacity or
  ownership), no consent row is persisted.
- One owner's grant, revocation or release never reads or writes another
  owner's row.
- FOLLOW creates no watchlist row and grants no consent. It only offers the
  owner the signed consent step (Amendment 1, Section 13).

## 7. Duplicate-wallet handling

- **At reservation.** If another owner already holds a slot for the wallet
  (in any slot-holding state, including `RELEASING`), the request fails with
  `WatchlistWalletUnavailable` (HTTP 409, `code: WALLET_ALREADY_MONITORED`).
  The existing holder is untouched. No queue or automatic hand-over exists
  (P6).
- **Legacy or bypassed data in the worker.** Rows can violate the policy if
  they were created before this ADR or written outside the service. The
  worker must not crash because of them:
  - malformed owner or wallet values are skipped and logged;
  - a wallet authorized for more than one owner is observed **once**, under
    the earliest-activated authorized owner, and logged;
  - more than 10 distinct authorized wallets: only the first 10 (by
    activation time, then request time, then owner, slot and id) are
    observed. The rest are logged and **left unchanged**.

  The worker never changes the state of such rows (P5).
- **Visibility.** Global Health reports `REQUIRES_REVIEW` whenever stored
  data exceeds the cap or any wallet has slots for more than one owner
  (`capacity_evidence()`), so a human resolves it. Nothing is resolved
  automatically.

## 8. Release and slot reuse

1. The owner revokes. `release_monitoring()` sets
   `monitoring_authorized = false`, stamps `consent_revoked_at` and moves the
   row to `RELEASING` in one transaction. **The slot is kept** (P7).
2. From that commit on, the worker's authorization predicates (which check
   `ACTIVE`, a slot, the flag, a grant and no revocation) fail. No new
   observation is fetched or persisted (P8). Persistence re-checks
   authorization under the owner advisory lock and a row lock, so an
   in-flight observation cannot commit after a revocation.
3. The authoritative worker confirms `RELEASING → RELEASED`
   (`release_one()`, Master Section 57). This happens only while consent is
   revoked and the worker's own advisory lock is verifiably held.
   `RELEASED` clears `slot_number` and stamps `released_at`.
4. Only then does the wallet stop counting against capacity. Another owner,
   or the same owner with **new** explicit consent, may reserve it.
5. Consent cannot be re-granted while the row is `RELEASING`. A revocation
   can never be undone mid-release.

## 9. Concurrency protection

- **Global capacity lock.** `pg_advisory_xact_lock(hashtext(
  'fomocopy_watchlist_capacity_v1'), hashtext('global'))` serializes every
  slot reservation across all owners. It is transaction-scoped and released
  at commit or rollback. Capacity and ownership are read under it, so two
  concurrent requests cannot both see free capacity, and two owners cannot
  both reserve the same wallet.
- **Owner lock.** `pg_advisory_xact_lock(hashtext('fomocopy_watchlist_v1'),
  hashtext(owner_id))` serializes all changes to one owner's rows, including
  worker activation, observation persistence and release confirmation.
- **Lock order.** It is always **capacity → owner**.
  `grant_monitoring_consent()` and `request_monitoring()` take both locks in
  that order; the API runs them in one transaction. All other paths
  (release, transition, heartbeat, worker) take only the owner lock. That
  rules out a lock-order deadlock between the API and a direct reservation.
- **Row locks.** The worker takes `SELECT ... FOR UPDATE` on the row before
  activation, persistence and release.
- **Tests** (PostgreSQL 16): `tests/test_watchlist_global_capacity.py`
  covers concurrent owners racing for the last slot, owners racing for the
  same wallet, release lifecycle and slot reuse, and lock-order deadlock
  freedom. Also see `tests/test_trader_watchlist_integration.py`,
  `tests/test_watchlist_api_bridge.py`, `tests/test_position_monitor_worker.py`,
  `tests/test_position_worker_activation.py` and
  `tests/test_position_worker_release.py`.

## 10. Known limitations

- **No database-level constraint.** The cap and one-owner rule are enforced
  in the service under advisory locks, not by a schema constraint. A direct
  SQL write can bypass them. Such data is detected (Global Health
  `REQUIRES_REVIEW`) and tolerated by the worker, but not prevented. A
  partial unique index (`UNIQUE (lower(wallet_address)) WHERE slot_number IS
  NOT NULL`) would prevent duplicates. It was not added because any existing
  duplicate rows would make the migration fail at deploy time.
- **Global serialization.** All reservations and consent grants serialize on
  one lock. That is acceptable at 10 wallets. It is not a design for large
  scale.
- **A second owner is rejected, not queued.** A popular wallet is available
  to one owner only until it is released.
- **Revealing that a wallet is taken.** The 409 tells a requester that some
  other owner monitors the wallet. It does not say who. The wallet itself is
  a public trader address.
- **Legacy over-capacity rows** stay `ACTIVE` but unobserved until reviewed.
  The API does not claim real-time monitoring for them, because
  `real_time_monitored` requires a fresh per-wallet worker heartbeat.
- **`FAILED` rows that still hold a slot** consume capacity until the owner
  releases them.

## 11. Future shared-wallet architecture (not implemented)

A later version may observe one wallet for several owners. Minimum design
requirements:

- **One observation stream, many authorizations.** The wallet is observed
  once and counts once against capacity. Each owner keeps an independent
  consent row.
- **Per-owner attribution.** Snapshots and events are delivered or recorded
  per authorized owner. One owner's revocation stops delivery to that owner
  immediately, even while observation continues for others.
- **Reference-counted release.** Capacity is freed only when the last
  authorized owner's row reaches `RELEASED`. Each owner's release still
  follows `RELEASING → RELEASED` under the authoritative worker.
- **Isolation.** No owner can observe, infer or affect another owner's
  consent, release or delivery.
- **Migration.** Requires a schema change (an owner-to-wallet authorization
  table separate from the observed-wallet table), new worker attribution, and
  a revision of this ADR. Nothing in the V1 design should be read as partial
  support.

## 12. Conditions for revisiting this decision

Revisit this ADR when any of these occur:

- The product owner requests shared-wallet monitoring, or more than 10
  monitored wallets.
- Measured demand shows owners being blocked by `WALLET_ALREADY_MONITORED`
  or `WATCHLIST_LIMIT_REACHED` often enough to matter.
- A database-level capacity or uniqueness constraint is introduced.
- Monitoring moves away from a single authoritative worker (Master
  Section 57), or more than one worker instance may observe at once.
- Real trading or copy-trading is enabled. Capacity and ownership then
  affect execution, not just observation, and must be re-reviewed against
  Master Section 78.
- The Prompt 1 Master is amended in Sections 11, 13, 57 or 78.

## 13. Amendment 1 (2026-12-11): FOLLOW offers signed monitoring consent

| Field | Value |
| --- | --- |
| Status | **ACCEPTED** by the product owner, 2026-12-11 |
| Scope | V1 MVP. Documentation of existing behavior; no code change. |
| Resolves | Master consistency item "Follow vs explicit monitoring consent" |

### 13.1 Requirement being implemented

- **Master Section 11.** FOLLOW must: create a Follow relationship, add the trader to MY TRADERS, default the trader to SHADOW, "request Watchlist slot if available", and begin Copyability evidence collection. FOLLOW must never place an order, authorize real capital or authorize every asset. FOLLOW != LIVE_AUTHORIZED.
- **Prompt 2B Section 10.** FOLLOW must "allow/request future Watchlist monitoring slot". FOLLOW must not create an order, authorize trading capital, set LIVE_AUTHORIZED, authorize any asset, or activate Testnet or Mainnet.
- **Prompt 2B Section 13.** Keep FOLLOWED and REAL_TIME_MONITORED separate.
- **Master Section 78.** Invariant 2 (FOLLOW != TRADER LIVE AUTHORIZATION) and invariant 15 (uncertainty must never create new risk).

### 13.2 Decision

The Master's "request Watchlist slot if available" is implemented as follows:

1. **FOLLOW** creates the Follow relationship (`INTENT_ONLY`), adds the trader to MY TRADERS and sets the trader state to FOLLOWED. For Prompt 3, the trader's copy mode defaults to SHADOW: simulation only, no real capital.
2. **FOLLOW offers signed monitoring consent.** If capacity is available, the client presents the owner with the explicit monitoring-consent step immediately after Follow. If the Watchlist is full (global 10-wallet cap), the client shows `WATCHLIST X / 10` and offers explicit removal or replacement. It never evicts anyone silently.
3. **Only the owner's signed v2 consent request** (`POST /watchlist/{wallet}/request` with `monitoring_authorized: true`) records consent and reserves a slot, in one transaction, under the global capacity lock (Sections 5, 6 and 9).
4. **Activation stays worker-only.** The authoritative worker moves `REQUESTED → SUBSCRIBING → ACTIVE` (Master Section 57).

FOLLOW must **not** automatically:

- grant monitoring consent;
- reserve a monitoring slot;
- activate monitoring;
- authorize trading (capital, LIVE_AUTHORIZED trader state, asset authorization, Testnet or Mainnet).

UNFOLLOW keeps its existing behavior: it revokes only the identified owner's consent and moves that owner's entry to `RELEASING`. The slot is freed only at `RELEASED` (Section 8, Prompt 2B Section 11).

### 13.3 Policies preserved

The temporary global policy (P1 to P9) is unchanged:

- at most 10 distinct monitored wallets;
- one monitoring owner per wallet;
- explicit owner consent;
- no silent eviction and no automatic replacement;
- RELEASING keeps its slot until RELEASED;
- revocation stops new observations;
- real trading disabled.

### 13.4 Rationale

- "Request" is satisfied by an immediate, explicit consent offer. Treating Follow itself as consent would infer consent from an unrelated action. That would contradict Section 4 ("consent is never inferred") and Master invariant 15.
- Keeping FOLLOWED and REAL_TIME_MONITORED separate follows Prompt 2B Section 13.
- SHADOW as the default copy mode follows Master Section 11 and Prompt 3 Section 13 ("FOLLOWED or SHADOW_ACTIVE traders may be evaluated in Shadow"). It has no financial effect. Shadow evaluation needs real-time events, so a trader becomes SHADOW_ACTIVE only once its wallet is monitored.

### 13.5 Evidence required to close the Master item

- Backend (existing tests): `test_follow_does_not_activate_monitoring` (`tests/test_trader_watchlist_integration.py`), `test_follow_without_watchlist_entry_never_activates_monitoring` (`tests/test_position_monitor_worker.py`), `test_unfollow_never_restores_consent_and_follow_never_grants_it` and `test_follow_and_slot_request_are_audited_without_secrets` (`tests/test_day1_discovery_lifecycle_audit.py`), plus the Section 9 consent and reservation tests.
- Client: a recording or log of Follow → consent prompt → `REQUESTED` (owner consents), and Follow → prompt declined → no watchlist row.

