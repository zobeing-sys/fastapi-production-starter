PROMPT 2C/5 — Monitoring + Lifecycle

PROJECT: FomoCopy V1

PARENT PHASE: Prompt 2/6

EXECUTION BLOCK: 2C/5

MODULE:

HYPERLIQUID SOURCE MONITORING

\+ POSITION STATE

\+ LIFECYCLE NORMALIZATION

\+ EVENT DEDUPLICATION

\+ DURABLE CHECKPOINTS

Prompt 1 Master remains authoritative.

Validated 2A and 2B components must remain unchanged.

==================================================

1\. PREREQUISITE

==================================================

Execute ONLY if:

2C READINESS = GO

from Prompt 2B/5.

Otherwise:

STOP.

==================================================

2\. GOAL

==================================================

Build ONLY the real source-wallet monitoring layer.

For each selected Watchlist wallet, FomoCopy must:

connect through the external backend

retrieve current source positions from Hyperliquid

observe relevant fills/events

maintain durable source-position state

classify lifecycle changes as:

OPEN

INCREASE

REDUCE

FULL_CLOSE

REVERSAL

deduplicate repeated events

persist durable recovery checkpoints.

Do NOT copy or simulate trades yet.

==================================================

3\. HARD BOUNDARY

==================================================

2C MAY:

monitor up to 10 selected source wallets

read Hyperliquid public/current state

process WebSocket data

use read-only Info API queries

normalize lifecycle events

store source positions/events/checkpoints

display observed source activity.

2C MUST NOT:

build Asset Risk Engine

build Decision Engine

build Risk Engine

build Shadow trading

run financial 60-second timer

activate Agent Wallet signer

submit Testnet/Mainnet orders

move funds

withdraw funds.

There must remain:

NO ACTIVE ORDER-SUBMISSION PATH.

==================================================

4\. WATCHLIST ACTIVATION

==================================================

Convert selected 2B Watchlist slots from:

ACTIVE_PENDING_MONITORING

to:

ACTIVE

only after actual source monitoring is successfully established.

Maximum:

10 ACTIVE REAL-TIME SOURCE WALLETS.

If monitoring fails:

state = FAILED

or:

DEGRADED.

Do not display:

REAL_TIME_MONITORED

without runtime evidence.

==================================================

5\. HYPERLIQUID SOURCE OF TRUTH

==================================================

Use Hyperliquid as operational truth for:

current source positions

position direction

position size

relevant fills/events

current lifecycle state.

Nansen remains enrichment only.

Nansen top_positions must never replace current Hyperliquid state.

==================================================

6\. SOURCE DATA

==================================================

For each active source wallet use an appropriate combination of:

current position/account snapshot

user fills

user events where useful

read-only Info API state.

Use supported Hyperliquid mechanisms available to the backend.

Do not create unnecessary subscriptions.

==================================================

7\. MARKET DATA

==================================================

Use market feeds selectively:

allMids for broad price freshness

l2Book only for relevant assets

trades only where required

active asset context where required.

Do not subscribe to high-volume feeds for every known asset.

==================================================

8\. SOURCE POSITION STATE

==================================================

Persist at minimum:

source_wallet

asset

direction

size

entry_context where available

last_event_id

last_event_at

last_snapshot_at

state_version

state_hash

monitoring_status

reconciliation_status.

Current source state must survive backend restart.

==================================================

9\. SOURCE EVENT STATE

==================================================

Persist:

source_event_id

source_wallet

asset

direction

normalized_event_type

source_order_id where available

source_fill_id where available

source_timestamp

detection_timestamp

detected_price

position_before

position_after

size_before

size_after

event_fingerprint

source_normalization_version

processing_status.

==================================================

10\. LIFECYCLE RULES

==================================================

Determine lifecycle using:

POSITION BEFORE

EVENT / FILL

POSITION AFTER.

Rules:

No position → same-side position

= OPEN.

Same direction, size increases

= INCREASE.

Same direction, size decreases but remains above zero

= REDUCE.

Position → zero

= FULL_CLOSE.

LONG → SHORT

or

SHORT → LONG

= REVERSAL.

Never classify from BUY/SELL alone.

==================================================

11\. REVERSAL

==================================================

Represent REVERSAL conceptually as:

FULL_CLOSE CURRENT SIDE

then:

POTENTIAL NEW OPEN OPPOSITE SIDE.

In 2C:

observe and record only.

Do not execute either side.

==================================================

12\. EVENT IDEMPOTENCY

==================================================

One source event must create:

ONE SOURCE-STATE EFFECT.

Deduplicate using available:

event ID

fill ID

order ID

wallet

asset

timestamp

event fingerprint

state transition.

Repeated event:

DUPLICATE_IGNORED.

==================================================

13\. SNAPSHOT SAFETY

==================================================

Snapshot/history messages must not automatically become new live events.

If a message is identified as a snapshot, including:

isSnapshot = true

where applicable:

compare it with:

durable checkpoint

existing IDs/fingerprints

current source state.

Deduplicate before state mutation.

==================================================

14\. NORMALIZATION VERSIONING

==================================================

Persist:

source_normalization_version

for every normalized source event.

Do not silently rewrite historical classifications after rule changes.

==================================================

15\. DURABLE CHECKPOINTS

==================================================

For each monitored wallet persist:

source_wallet

last_confirmed_event_id

last_confirmed_fill_time

last_snapshot_at

last_known_position

state_version

state_hash

processing_status

last_reconciled_at.

Do not keep critical recovery state only in memory.

==================================================

16\. OBSERVED ACTIVITY UI

==================================================

Create or update:

LIVE ACTIVITY.

Display:

timestamp

trader wallet

asset

normalized event

direction

position delta

monitoring status.

Label clearly:

OBSERVED SOURCE ACTIVITY.

Never label it:

COPIED TRADE.

==================================================

17\. MONITORING CONTINUES OFFLINE

==================================================

Monitoring must continue when:

Base44 closes

browser closes

phone is offline

user logs out.

When Base44 returns:

load current backend truth.

==================================================

18\. REQUIRED TESTS

==================================================

TEST 2C-01

Actual monitoring becomes ACTIVE for a selected wallet.

TEST 2C-02

Maximum 10 active monitored wallets remains enforced.

TEST 2C-03

Current Hyperliquid position state is retrieved.

TEST 2C-04

No position → position is classified OPEN.

TEST 2C-05

Same-side size increase is classified INCREASE.

TEST 2C-06

Same-side size decrease above zero is classified REDUCE.

TEST 2C-07

Position → zero is classified FULL_CLOSE.

TEST 2C-08

LONG ↔ SHORT is classified REVERSAL.

TEST 2C-09

Repeated event creates one state effect and records

DUPLICATE_IGNORED.

TEST 2C-10

Snapshot/live duplicate does not mutate state twice.

TEST 2C-11

Checkpoint persists after backend restart.

TEST 2C-12

Source position state is recovered after backend restart.

TEST 2C-13

Monitoring continues while Base44/browser is closed.

TEST 2C-14

Nansen empty position data does not override Hyperliquid current state.

TEST 2C-15

No exchange order is submitted.

TEST 2C-16

No active signer exists and no funds move.

==================================================

19\. CONCRETE EVIDENCE

==================================================

For each test return:

TEST ID

STATUS:

PASS / FAIL / UNVERIFIED

CONCRETE EVIDENCE

EXPECTED RESULT

ACTUAL RESULT.

Acceptable evidence includes:

redacted WebSocket/subscription record

read-only API response

database source-event record

database source-position record

checkpoint record

state transition

test log

audit event

restart-recovery record.

Do not reveal secrets.

Statements such as:

"implemented"

or:

"working"

are not evidence by themselves.

==================================================

20\. NO-TRADING PROOF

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

NO.

==================================================

21\. COMPLETION REPORT

==================================================

Return only:

2C IMPLEMENTATION STATUS

ACTIVE MONITORING:

PASS / FAIL / UNVERIFIED

ACTIVE WATCHLIST COUNT:

X / 10

HYPERLIQUID CURRENT STATE:

PASS / FAIL / UNVERIFIED

SOURCE EVENT STORAGE:

PASS / FAIL / UNVERIFIED

SOURCE POSITION STORAGE:

PASS / FAIL / UNVERIFIED

OPEN DETECTION:

PASS / FAIL / UNVERIFIED

INCREASE DETECTION:

PASS / FAIL / UNVERIFIED

REDUCE DETECTION:

PASS / FAIL / UNVERIFIED

FULL_CLOSE DETECTION:

PASS / FAIL / UNVERIFIED

REVERSAL DETECTION:

PASS / FAIL / UNVERIFIED

EVENT IDEMPOTENCY:

PASS / FAIL / UNVERIFIED

SNAPSHOT DEDUPLICATION:

PASS / FAIL / UNVERIFIED

NORMALIZATION VERSIONING:

PASS / FAIL / UNVERIFIED

DURABLE CHECKPOINTS:

PASS / FAIL / UNVERIFIED

BACKEND RESTART RECOVERY:

PASS / FAIL / UNVERIFIED

BASE44-OFFLINE MONITORING:

PASS / FAIL / UNVERIFIED

NANSEN/HYPERLIQUID SOURCE-OF-TRUTH:

PASS / FAIL / UNVERIFIED

NO TRADING:

PASS / FAIL / UNVERIFIED

NO FUNDS MOVED:

PASS / FAIL / UNVERIFIED

BLOCKERS:

\[list or NONE\]

Finally:

2D READINESS:

GO / NO_GO

Then STOP.

Do NOT start 2D automatically.
