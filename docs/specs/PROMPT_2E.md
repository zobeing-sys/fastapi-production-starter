**PROMPT 2E/5 — Watchdog + Recovery + Health**

PROJECT: FomoCopy V1

PARENT PHASE: Prompt 2/6

EXECUTION BLOCK: 2E/5

MODULE:

SIGNAL CONTINUITY

\+ WATCHDOG

\+ CHECKPOINT RECOVERY

\+ BACKFILL

\+ RECONCILIATION

\+ SYSTEM HEALTH

\+ ALERTS

Prompt 1 Master remains authoritative.

Validated 2A, 2B, 2C and 2D components must remain unchanged.

==================================================

1\. PREREQUISITE

==================================================

Execute ONLY if:

2E READINESS = GO

from Prompt 2D/5.

Otherwise:

STOP.

==================================================

2\. GOAL

==================================================

Build ONLY the Day-1 reliability and health layer.

FomoCopy must:

monitor backend and worker health

detect stale feeds

detect WebSocket disconnection

detect zombie connections

recover monitoring after interruption

use durable checkpoints

backfill missing source events

deduplicate recovered events

reconstruct current source state

reconcile internal and current source state

display trustworthy System Health

prevent false-green status

generate deduplicated alerts.

No financial execution is permitted.

==================================================

3\. HARD BOUNDARY

==================================================

2E MAY:

monitor infrastructure

monitor feed freshness

run passive Watchdog

reconnect WebSocket

load checkpoints

retrieve read-only current state

backfill source events

deduplicate

reconstruct source state

reconcile source state

create health incidents

create alerts

audit recovery.

2E MUST NOT:

build Shadow financial execution

build Decision Engine

build Risk Engine

run financial 60-second timer

activate Agent Wallet signer

submit Testnet order

submit Mainnet order

move funds

withdraw funds

activate off-ramp.

There must remain:

NO ACTIVE ORDER-SUBMISSION PATH.

==================================================

4\. WORKER MODEL

==================================================

Use:

ONE ACTIVE AUTHORITATIVE MONITORING WORKER

\+

ONE PASSIVE WATCHDOG.

Prevent two authoritative monitoring workers from simultaneously owning

the same work.

Use durable or distributed locking.

==================================================

5\. WORKER HEARTBEAT

==================================================

The active monitoring worker must write a durable heartbeat.

Initial target:

approximately every 5 seconds.

Persist:

worker_id

role

status

heartbeat_at

started_at

last_error

active_lock_owner.

==================================================

6\. WATCHDOG

==================================================

Run the independent passive Watchdog.

Initial inspection target:

approximately every 10 seconds.

Monitor:

active-worker heartbeat

PostgreSQL

Hyperliquid WebSocket

feed freshness

source-state freshness

Asset Risk worker freshness

reconciliation freshness

Clock Health.

If the active worker becomes stale:

set:

WORKER_STALE.

Global status must NOT remain:

HEALTHY.

==================================================

7\. FEED CLASSES

==================================================

Track separately:

INFRASTRUCTURE_HEARTBEAT

MARKET_DATA_FEED

SOURCE_USER_FEED

RECONCILIATION_JOB

ASSET_RISK_DATA_FEED.

Prepare future:

USER_ACCOUNT_FEED.

For each store:

freshness_target

warning_threshold

critical_threshold

last_update_at

health_status

recovery_condition.

==================================================

8\. FEED-SPECIFIC FRESHNESS

==================================================

Do NOT use one inactivity threshold for all feeds.

A monitored trader with no new trade is not automatically stale if:

infrastructure heartbeat is healthy

market data is fresh

subscription is acknowledged

periodic source-state verification succeeds

reconciliation remains current.

==================================================

9\. INITIAL TRANSPORT THRESHOLDS

==================================================

Use configurable initial transport defaults:

worker heartbeat:

approximately 5 seconds.

Watchdog inspection:

approximately 10 seconds.

SUSPECTED_STALE:

approximately 10 seconds without expected transport/service evidence.

DEGRADED:

approximately 20 seconds.

forced reconnect / SAFE_MODE:

approximately 30 seconds.

These are not trader-activity thresholds.

==================================================

10\. HEALTH STATES

==================================================

Use:

HEALTHY

WATCH

DEGRADED

SAFE_MODE

REQUIRES_REVIEW.

HEALTHY requires at minimum:

backend healthy

PostgreSQL healthy

required feeds fresh

worker heartbeat current

source state sufficiently current

reconciliation current

no unresolved critical incident.

Base44 availability alone never means:

HEALTHY.

==================================================

11\. SIGNAL STATES

==================================================

Use:

LIVE

SUSPECTED_STALE

DEGRADED

DISCONNECTED

RECONNECTING

BACKFILLING

RECONCILING

RECOVERED.

Do not mark:

RECOVERED

before reconciliation passes.

==================================================

12\. ZOMBIE CONNECTION

==================================================

A WebSocket can be technically open while useful expected data or

service evidence is stale.

Therefore:

SOCKET OPEN

!=

HEALTHY.

Detect zombie state using:

transport/service evidence

feed freshness

subscription state

periodic source-state verification.

When zombie behavior is detected:

mark stale/degraded

create one incident

reconnect where required

begin recovery.

==================================================

13\. RECOVERY DATA SOURCES

==================================================

Recovery may combine:

PostgreSQL durable checkpoint

WebSocket reconnect snapshot

Hyperliquid read-only Info/current-state query

historical fills/events where supported.

Reconnect alone does not prove that no event was missed.

==================================================

14\. STATE-CONVERGENT RECOVERY

==================================================

Recovery must answer:

WHAT IS THE VERIFIED SOURCE STATE NOW?

Reconstruct missed history for:

audit

behavior reconstruction

state derivation.

Do NOT design recovery around blindly replaying every missed future

financial action.

Day 1 contains no financial action.

==================================================

15\. RECOVERY PIPELINE

==================================================

On signal interruption:

1\. mark affected feed stale

2\. create one incident

3\. keep unrelated feed states separate

4\. reconnect

5\. load durable checkpoint

6\. process reconnect snapshot

7\. query Hyperliquid current state where needed

8\. backfill missing events

9\. deduplicate

10\. reconstruct lifecycle chronologically

11\. determine current verified source state

12\. compare internal source state

13\. reconcile

14\. verify convergence

15\. mark RECOVERED

16\. update Last Good Sync.

==================================================

16\. SNAPSHOT AND BACKFILL SAFETY

==================================================

Snapshot/history events must pass the same deduplication rules as live

events.

The same source event received through:

live stream

snapshot

backfill

must create:

ONE source-state effect.

Duplicate:

DUPLICATE_IGNORED.

==================================================

17\. BACKFILL RECORD

==================================================

Persist:

backfill_id

source_wallet

started_at

from_checkpoint

to_time

events_recovered

snapshots_processed

duplicates_ignored

state_before

state_after

reconciliation_result

completed_at

status.

==================================================

18\. RECONCILIATION

==================================================

Compare:

durable internal source state

with:

current verified Hyperliquid source state.

Use:

CONSISTENT

MISMATCH_DETECTED

RECONCILING

RECONCILED

REQUIRES_REVIEW.

If convergence cannot be established:

Global Status must be:

REQUIRES_REVIEW

or:

SAFE_MODE.

==================================================

19\. DATABASE FAILURE

==================================================

If PostgreSQL becomes unavailable:

Global Status must NOT remain HEALTHY.

Use:

DEGRADED

or:

SAFE_MODE.

Do not claim durable continuity while checkpoints cannot be persisted.

After restoration:

reload durable state

retrieve current source state

backfill

deduplicate

reconcile

then restore health.

==================================================

20\. BACKEND RESTART

==================================================

After backend restart:

load durable checkpoints

restore selected monitored wallets

re-establish subscriptions

retrieve current state

backfill the gap

deduplicate

reconcile

restore service health only after convergence.

Do not lose or duplicate source state.

==================================================

21\. BASE44-OFFLINE AUTONOMY

==================================================

Monitoring must continue when:

Base44 closes

browser closes

phone is offline

user logs out.

When Base44 returns:

the UI retrieves current backend state.

No authoritative health or monitoring state may depend on browser

memory.

==================================================

22\. FALSE-GREEN PROTECTION

==================================================

Test scenarios where Base44 remains reachable but one critical backend

component fails.

Examples:

monitoring worker stopped

PostgreSQL unavailable

WebSocket stale

reconciliation stale.

Expected:

GLOBAL STATUS != HEALTHY.

==================================================

23\. RATE-LIMIT PRIORITY

==================================================

Reuse the rate-limit foundation.

Day-1 priority:

P0:

current-state confirmation

reconciliation

recovery.

P1:

source monitoring

Watchlist subscriptions.

P2:

market data

Asset Risk refresh.

P3:

Nansen refresh

charts

analytics.

Low-priority work must yield before recovery/current-state work.

==================================================

24\. EXECUTION READINESS

==================================================

During Day 1 display:

EXECUTION READINESS.

Use:

NOT_APPLICABLE_DAY_1

FOUNDATION_READY

BLOCKED_STALE_SIGNAL

BLOCKED_ASSET_RISK

BLOCKED_SAFE_MODE

BLOCKED_RECONCILIATION

BLOCKED_RATE_LIMIT

BLOCKED_CLOCK_HEALTH.

Do NOT display:

TRADING ENABLED

or:

NEW RISK ENABLED.

==================================================

25\. HEALTH ENDPOINTS

==================================================

Complete:

GET /health/live

GET /health/ready

GET /health/trading.

During Day 1:

/health/trading

means:

FOUNDATION RELIABILITY FOR FUTURE TRADING.

It does not mean:

trading is active.

Expose at minimum:

backend_status

database_status

websocket_status

feed_freshness

source_state_status

reconciliation_status

watchdog_status

asset_risk_service_status

clock_health

execution_readiness

last_good_sync_at

critical_incident_count.

==================================================

26\. SYSTEM HEALTH UI

==================================================

Create/complete:

SYSTEM HEALTH.

Display:

Global Status

Backend

PostgreSQL

Hyperliquid WebSocket

Hyperliquid Info

Nansen

Worker Heartbeat

Watchdog

Clock Health

Feed Freshness by class

Source-State Freshness

Asset Risk Service

Reconciliation

Last Good Sync

Watchlist X/10

Execution Readiness

Critical Incidents.

Never show cached status as current without:

STALE DATA.

==================================================

27\. ALERT CENTER

==================================================

Use exactly:

CRITICAL

HIGH

WARNING

INFO.

Examples:

CRITICAL:

BACKEND_DOWN

DATABASE_UNAVAILABLE

UNRESOLVED_SOURCE_STATE

RECOVERY_FAILED.

HIGH:

SIGNAL_LOST

RECONNECT_FAILED

BACKFILL_REQUIRED

SAFE_MODE_ENABLED

ASSET_RISK_HIGH.

WARNING:

NANSEN_UNAVAILABLE

WATCHLIST_SUBSCRIPTION_FAILED

RATE_LIMIT_PRESSURE

ASSET_RISK_CAUTION

RISK_COVERAGE_INCOMPLETE.

INFO:

WEBSOCKET_RECONNECTED

BACKFILL_COMPLETE

RECONCILIATION_COMPLETE

ASSET_RISK_RECHECKED.

==================================================

28\. ALERT DEDUPLICATION

==================================================

One incident must have:

ONE incident identity.

Use lifecycle:

OPEN

ACKNOWLEDGED

RESOLVED

REQUIRES_REVIEW.

Do not create a new identical alert every Watchdog cycle.

==================================================

29\. AUDIT JOURNAL

==================================================

Audit:

worker heartbeat state change

Watchdog action

feed-health transition

signal loss

zombie detection

reconnect

snapshot handling

backfill

duplicate ignored

reconciliation

database failure/recovery

backend restart/recovery

Global Health change

Last Good Sync update.

Never log secrets.

==================================================

30\. REQUIRED TESTS

==================================================

TEST 2E-01

Worker heartbeat updates durably.

TEST 2E-02

Watchdog detects stopped/stale worker.

TEST 2E-03

Second authoritative worker cannot take ownership simultaneously.

TEST 2E-04

Trader inactivity alone does not create false disconnect.

TEST 2E-05

WebSocket disconnect changes signal/health state.

TEST 2E-06

Zombie socket does not remain HEALTHY.

TEST 2E-07

Reconnect uses checkpoint and current-state verification.

TEST 2E-08

Backfill recovers missing source event(s).

TEST 2E-09

Live/snapshot/backfill duplicate creates one state effect.

TEST 2E-10

RECOVERED occurs only after reconciliation.

TEST 2E-11

PostgreSQL failure changes Global Health from HEALTHY.

TEST 2E-12

PostgreSQL restoration reloads and reconciles before HEALTHY.

TEST 2E-13

Backend restart restores monitoring without duplicate source state.

TEST 2E-14

Base44/browser offline does not stop backend monitoring.

TEST 2E-15

Base44 reachable + worker failed does not show HEALTHY.

TEST 2E-16

One incident across multiple Watchdog cycles creates one alert identity.

TEST 2E-17

Health endpoints reflect actual backend state.

TEST 2E-18

Day-1 UI does not claim trading is enabled.

TEST 2E-19

No Testnet/Mainnet order submitted.

TEST 2E-20

No signer active and no funds moved.

==================================================

31\. EVIDENCE

==================================================

For each TEST 2E-01 through 2E-20 return:

STATUS:

PASS / FAIL / UNVERIFIED

EVIDENCE LEVEL:

LEVEL 1 / LEVEL 2 / LEVEL 3 / LEVEL 4

CONCRETE EVIDENCE

EXPECTED RESULT

ACTUAL RESULT.

Critical operational PASS should normally use:

LEVEL 3

or:

LEVEL 4.

Acceptable evidence includes:

worker heartbeat record

Watchdog incident

distributed-lock result

health endpoint output

feed-state transition

WebSocket incident

backfill record

deduplication record

reconciliation record

database-failure record

restart-recovery record

audit event.

Do not expose secrets.

==================================================

32\. NO-TRADING PROOF

==================================================

Confirm with evidence:

Shadow financial execution:

NO

Active Agent Wallet signer:

NO

Testnet orders:

0

Mainnet orders:

0

Funds moved:

NO

Withdrawal:

NO

Off-ramp payout:

NO.

==================================================

33\. DAY-1 REGRESSION CHECK

==================================================

Confirm that validated components from 2A-2D still work:

Infrastructure Foundation

Top 100

Trader Profile

Follow / Unfollow

My Traders

Watchlist limit

Hyperliquid source monitoring

Lifecycle normalization

Event idempotency

Durable checkpoints

Asset Registry

Asset Authorization/Risk separation

Risk warning deduplication.

Any critical regression:

PROMPT 3 READINESS = NO_GO.

==================================================

34\. COMPLETION REPORT

==================================================

Return only:

2E IMPLEMENTATION STATUS

WORKER HEARTBEAT:

PASS / FAIL / UNVERIFIED

WATCHDOG:

PASS / FAIL / UNVERIFIED

SINGLE WORKER LOCK:

PASS / FAIL / UNVERIFIED

FEED-SPECIFIC FRESHNESS:

PASS / FAIL / UNVERIFIED

WEBSOCKET DISCONNECT:

PASS / FAIL / UNVERIFIED

ZOMBIE DETECTION:

PASS / FAIL / UNVERIFIED

CHECKPOINT RECOVERY:

PASS / FAIL / UNVERIFIED

BACKFILL:

PASS / FAIL / UNVERIFIED

RECOVERY DEDUPLICATION:

PASS / FAIL / UNVERIFIED

STATE-CONVERGENT RECOVERY:

PASS / FAIL / UNVERIFIED

RECONCILIATION:

PASS / FAIL / UNVERIFIED

DATABASE FAILURE:

PASS / FAIL / UNVERIFIED

BACKEND RESTART:

PASS / FAIL / UNVERIFIED

BASE44-OFFLINE AUTONOMY:

PASS / FAIL / UNVERIFIED

FALSE-GREEN PROTECTION:

PASS / FAIL / UNVERIFIED

RATE-LIMIT PRIORITY:

PASS / FAIL / UNVERIFIED

HEALTH ENDPOINTS:

PASS / FAIL / UNVERIFIED

SYSTEM HEALTH UI:

PASS / FAIL / UNVERIFIED

ALERT CENTER:

PASS / FAIL / UNVERIFIED

ALERT DEDUPLICATION:

PASS / FAIL / UNVERIFIED

AUDIT JOURNAL:

PASS / FAIL / UNVERIFIED

2A-2D REGRESSION:

PASS / FAIL / UNVERIFIED

NO TRADING:

PASS / FAIL / UNVERIFIED

NO FUNDS MOVED:

PASS / FAIL / UNVERIFIED

BLOCKERS:

\[list or NONE\]

Finally:

PROMPT 3 READINESS:

GO / NO_GO

Then STOP.

Do NOT start Prompt 3 automatically.
