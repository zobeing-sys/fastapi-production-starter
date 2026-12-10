PROJECT

FomoCopy V1

PROMPT

1 / 6

ROLE

MASTER ARCHITECTURE & GOVERNING SPECIFICATION

==================================================

0\. ROLE OF THIS MASTER

==================================================

This is the permanent governing specification for FomoCopy V1.

It defines:

product behavior

architecture

security boundaries

trader discovery

asset safety

decision logic

capital rules

risk logic

execution principles

signal continuity

position mapping

recovery

health monitoring

withdrawal philosophy.

Do NOT build the complete application from this prompt.

Implementation occurs progressively through Prompts 2 to 6.

This Master remains authoritative.

If a later requirement conflicts with this Master:

STOP.

Return:

CONFLICT_DETECTED

affected_component

master_requirement

conflicting_requirement

recommended_resolution.

Do NOT silently redesign validated behavior.

==================================================

1\. MISSION

==================================================

Build a mobile-first, Hyperliquid-first behavioral copy-trading

application.

Fundamental principle:

COPY THE TRADER'S BEHAVIOR,

NOT THE TRADER'S MONEY.

MVP TARGET:

Build and validate:

SHADOW

\+

HYPERLIQUID TESTNET

within approximately 72 hours.

Do NOT interpret the 72-hour objective as:

production-ready Mainnet

profitability proof

large-capital authorization.

==================================================

2\. RESPONSIBILITY MODEL

==================================================

SOURCE TRADER determines:

observable trading behavior.

USER determines:

Authorized Trading Capital

Followed Traders

Live-Authorized Traders

Live-Authorized Assets

risk settings

allocation settings

AUTO Profile

Shadow / Live authorization

capital changes

withdrawal decisions.

FOMOCOPY determines:

candidate discovery

monitoring

Trader Score

Copyability

Asset Risk

Copy Quality

Entry Quality

Opportunity Score

capital allocation

Risk Engine decisions

execution

behavior mirroring

reconciliation

recovery

system health.

==================================================

3\. REQUIRED ARCHITECTURE

==================================================

BASE44

=

UI / CONTROL PLANE.

EXTERNAL SECURE 24/7 BACKEND

=

AUTHORITATIVE AUTOMATION PLANE.

POSTGRESQL

=

AUTHORITATIVE DURABLE STATE.

NANSEN HYPERLIQUID API

=

candidate discovery

historical enrichment

supporting market intelligence.

HYPERLIQUID

=

current source state

real-time lifecycle

market state

user-account state

Testnet/Mainnet execution.

Preferred backend MVP:

Python

FastAPI

PostgreSQL

Hyperliquid Python SDK.

==================================================

4\. BASE44 RUNTIME BOUNDARY

==================================================

Base44 MUST NOT host the authoritative:

persistent trading worker

persistent Hyperliquid source-monitoring WebSocket

Decision Engine worker

execution worker

Nonce Manager

order-signing worker

persistent Watchdog

recovery/backfill worker.

Base44 Backend Functions may be used for:

authenticated frontend orchestration

short-lived API calls

webhooks

administrative workflows

non-critical scheduled operations.

The EXTERNAL 24/7 BACKEND is mandatory for:

persistent Hyperliquid WebSocket monitoring

Decision Engine execution

Risk Engine execution

Asset Risk Gate evaluation

durable timers

Agent Wallet signing

Nonce Manager

order submission

position reconciliation

Watchdog

recovery/backfill.

Base44 must NEVER store:

wallet private key

seed phrase

Agent Wallet private key

raw signing material

provider API secret

nonce-critical state.

==================================================

5\. DECISION ENGINE IMMUTABILITY

==================================================

Use ONE shared Decision Engine across:

SHADOW

TESTNET LIVE AUTO

MAINNET LIVE AUTO.

Canonical pipeline:

SOURCE EVENT

→ SOURCE STATE NORMALIZATION

→ TRADER FOLLOW / LIVE AUTHORIZATION CHECK

→ LOAD CURRENT TRADER SCORE

→ LOAD CURRENT COPYABILITY

→ ASSET AUTHORIZATION CHECK

→ ASSET RISK GATE

→ COPY QUALITY

→ ENTRY QUALITY

→ OPPORTUNITY SCORE

→ AUTO PROFILE

→ CAPITAL ALLOCATION

→ RISK ENGINE

→ ORDER NORMALIZATION

→ EXECUTION INTENT.

Only the final Execution Adapter changes.

SHADOW:

EXECUTION INTENT

→ SHADOW EXECUTOR.

TESTNET:

SAME EXECUTION INTENT

→ TESTNET EXECUTOR.

MAINNET:

SAME EXECUTION INTENT

→ MAINNET EXECUTOR.

Do NOT create:

Shadow Strategy

Testnet Strategy

Mainnet Strategy.

If strategy logic changes:

change the SHARED engine

→ retest Shadow

→ retest Testnet

→ only then resume Mainnet.

==================================================

6\. POLICY VERSIONING

==================================================

Every Execution Intent must store:

decision_engine_version

risk_policy_version

asset_risk_policy_version

capital_policy_version

source_normalization_version.

Every historical decision must remain explainable after policies evolve.

Do NOT silently overwrite historical policy versions.

==================================================

7\. EXECUTION INTENT

==================================================

Every simulated or financial decision must produce a durable

Execution Intent.

Store at minimum:

execution_intent_id

source_event_id

source_trader

source_position_id where available

copy_relationship_id

asset

direction

normalized_event_type

requested_notional

base_unit

fallback_maximum

user_override_amount where applicable

maximum_allowed_notional

trader_authorization_state

trader_score

copyability

asset_authorization_state

asset_risk_state

asset_risk_categories

asset_risk_coverage

asset_risk_evaluated_at

copy_quality

entry_quality

opportunity_score

auto_profile

risk_result

risk_reasons

signal_status

source_state_version

decision_timestamp

execution_mode

decision_engine_version

risk_policy_version

asset_risk_policy_version

capital_policy_version

source_normalization_version.

Execution Intent must be auditable.

==================================================

8\. TOP 100 TRADERS

==================================================

Create:

TOP 100 TRADERS.

Use Nansen for candidate discovery and historical enrichment.

Display available real data such as:

Rank

Wallet Address

PnL

ROI

Account Value

Trading Activity

Main Assets

Recent Trades

available Drawdown

Trader Score

Copyability Status

Follow Status.

Use:

NOT_AVAILABLE

INSUFFICIENT_DATA

PENDING_DATA

where appropriate.

Never fabricate metrics.

Provide:

VIEW PROFILE

FOLLOW

UNFOLLOW.

==================================================

9\. NANSEN POSITION LIMITATION

==================================================

Nansen position information is:

DISCOVERY / ENRICHMENT DATA.

Nansen top_positions must NEVER be interpreted as:

the trader's complete current position state.

An empty Nansen top_positions result must NOT automatically mean:

NO OPEN POSITIONS.

Before lifecycle or execution-critical decisions:

retrieve/reconstruct current source state from Hyperliquid.

==================================================

10\. TRADER PROFILE

==================================================

Create sections:

OVERVIEW

PERFORMANCE

RECENT TRADES

CURRENT POSITIONS

ASSET BREAKDOWN

RISK

COPYABILITY

ASSET RISK

FOMOCOPY ACTIVITY.

Current position information used for decisions must come from current

Hyperliquid state.

==================================================

11\. ONE-CLICK FOLLOW

==================================================

FOLLOW must:

create Follow relationship

add trader to MY TRADERS

default trader to SHADOW

request Watchlist slot if available

begin Copyability evidence collection.

FOLLOW must NEVER:

place an order

authorize real capital

authorize every asset traded by the trader.

FOLLOW

!=

LIVE_AUTHORIZED.

==================================================

12\. TRADER STATES

==================================================

Use:

DISCOVERED

FOLLOWED

SHADOW_ACTIVE

LIVE_ELIGIBLE

LIVE_AUTHORIZED

NEW_RISK_PAUSED

UNFOLLOWED.

Trader authorization and Asset authorization are independent.

==================================================

13\. TOP 100 VS REAL-TIME WATCHLIST

==================================================

TOP 100 DISPLAYED

!=

100 REAL-TIME MONITORED TRADERS.

MVP maximum:

10 ACTIVE REAL-TIME SOURCE WALLETS.

Display:

WATCHLIST

X / 10.

When full:

require explicit removal/replacement.

Never silently evict a trader.

==================================================

14\. SOURCE OF TRUTH

==================================================

NANSEN:

candidate discovery

historical enrichment

ranking input

supporting risk intelligence.

HYPERLIQUID:

current source state

current positions

source lifecycle

market state

user account state

execution.

For execution-critical conflicts:

CURRENT HYPERLIQUID STATE WINS.

==================================================

15\. MVP MARKET SCOPE

==================================================

Initial market:

Hyperliquid perpetuals.

Initial Mainnet candidate assets:

BTC

ETH

SOL.

Do not aggressively expand asset coverage during MVP.

==================================================

16\. ASSET AUTHORIZATION STATE

==================================================

Asset authorization is separate from Asset Risk.

Use:

DISCOVERED

SHADOW_ONLY

UNDER_REVIEW

LIVE_ELIGIBLE

LIVE_AUTHORIZED

LIVE_AUTHORIZATION_REVOKED.

This answers:

IS THIS ASSET AUTHORIZED FOR THIS EXECUTION MODE?

Initial V1:

BTC

ETH

SOL

start as:

LIVE_ELIGIBLE

not automatically LIVE_AUTHORIZED.

Before Mainnet Live:

the user must explicitly authorize each asset.

All other assets default:

SHADOW_ONLY.

==================================================

17\. ASSET RISK STATE

==================================================

Keep risk state independent from authorization.

Use:

RISK_UNKNOWN

RISK_NORMAL

RISK_CAUTION

RISK_HIGH

RISK_BLOCKED.

This answers:

IS THIS ASSET / MARKET CURRENTLY SAFE ENOUGH FOR THIS ACTION?

Mainnet NEW OPEN requires BOTH:

asset_authorization_state = LIVE_AUTHORIZED

AND

asset_risk_state = RISK_NORMAL.

==================================================

18\. ASSET RISK GATE

==================================================

A LIVE_AUTHORIZED trader does NOT make every asset they trade eligible.

Every NEW OPEN must pass:

ASSET AUTHORIZATION CHECK

and:

ASSET RISK GATE.

Asset Risk Gate occurs before:

Copy Quality

Entry Quality

Opportunity Score

Capital Allocation

Risk Engine

Pending Entry

Auto Fallback.

==================================================

19\. ASSET RISK CATEGORIES

==================================================

Track:

LIQUIDITY_RISK

MARKET_DEPTH_RISK

SPREAD_RISK

SLIPPAGE_RISK

ABNORMAL_VOLATILITY

MARKET_MANIPULATION_RISK

PRICE_INTEGRITY_RISK

CONCENTRATION_RISK

OPEN_INTEREST_RISK

LIQUIDATION_RISK

MARKET_AGE_RISK

MARKET_SUSPENSION

UNVERIFIED_ASSET

SECURITY_RISK

EXTERNAL_RISK_ALERT

EXTERNAL_SCAM_WARNING.

Do NOT label an asset SCAM solely because:

price falls

volatility increases

a trader loses

social sentiment turns negative.

EXTERNAL_SCAM_WARNING requires an identifiable external source that

explicitly issued such a warning.

==================================================

20\. ASSET RISK INPUTS

==================================================

Where available evaluate:

market availability

market metadata

order-book liquidity

depth

spread

estimated slippage

recent volatility

market age

open interest

open-interest concentration

large-position concentration

trader concentration

price-feed consistency

spot/perp divergence where relevant

liquidation behavior

market suspension/delisting

external security warnings

credible manipulation warnings

Nansen Perp/Market intelligence

current Hyperliquid market state.

Never fabricate unavailable inputs.

==================================================

21\. ASSET RISK COVERAGE

==================================================

For every risk category store coverage status:

SUPPORTED

PARTIALLY_SUPPORTED

NOT_CONFIGURED

NOT_AVAILABLE.

FomoCopy must NOT claim:

FULLY SCREENED

when critical checks are unavailable.

If critical safety evidence is missing:

do NOT automatically set:

RISK_NORMAL.

Expose:

RISK_COVERAGE_INCOMPLETE

where appropriate.

FomoCopy does NOT claim the ability to detect every:

scam

fraud

exploit

manipulation.

==================================================

22\. HARD ASSET SAFETY FLAGS

==================================================

Hard blockers override:

Trader Score

Copyability

Copy Quality

Opportunity Score

available capital

Auto Fallback.

Examples:

credible active manipulation warning

market suspension

critical price-integrity failure

asset identity uncertainty

critical liquidity/execution failure

credible critical security warning.

No numerical score may override a hard blocker.

==================================================

23\. ASSET BEHAVIOR MATRIX

==================================================

LIVE_AUTHORIZED + RISK_NORMAL:

NEW OPEN may proceed.

RISK_CAUTION:

conservative V1 default:

unattended Mainnet NEW OPEN = BLOCKED

Auto Fallback = BLOCKED

Shadow observation = ALLOWED

manual review required.

RISK_HIGH:

NEW OPEN = BLOCKED

INCREASE = BLOCKED

REDUCE = ENABLED

FULL_CLOSE = ENABLED

RECOVERY_CLOSE = ENABLED

RECONCILIATION = ENABLED.

RISK_BLOCKED:

NEW OPEN = BLOCKED

INCREASE = BLOCKED

REDUCE = ENABLED

FULL_CLOSE = ENABLED

RECOVERY_CLOSE = ENABLED

RECONCILIATION = ENABLED.

SHADOW_ONLY:

real-money OPEN = BLOCKED

Shadow observation/simulation may continue.

==================================================

24\. ASSET EXIT SAFETY

==================================================

Asset blocks must NEVER trap FomoCopy inside existing exposure.

If Asset Risk deteriorates after entry:

block:

NEW OPEN

INCREASE.

Continue where possible:

REDUCE

FULL_CLOSE

RECOVERY_CLOSE

RECONCILIATION.

Capital protection overrides entry blocking.

==================================================

25\. ASSET PROMOTION

==================================================

Future asset promotion:

DISCOVERED

→ SHADOW_ONLY

→ UNDER_REVIEW

→ LIVE_ELIGIBLE

→ explicit user authorization

→ LIVE_AUTHORIZED.

Require evidence from:

Shadow

Testnet

liquidity checks

Order Normalization

Asset Risk assessment.

Never auto-promote based solely on:

profitability

Trader Score

Nansen popularity

Smart Money interest

price increase.

==================================================

26\. ASSET RISK DETERIORATION

==================================================

If a previously authorized asset deteriorates:

keep Authorization State history intact.

Change Risk State separately.

Example:

authorization:

LIVE_AUTHORIZED

risk:

RISK_HIGH.

Immediately:

block NEW OPEN

block INCREASE

cancel affected pending unattended entry

continue REDUCE

continue FULL_CLOSE

continue RECOVERY_CLOSE

continue RECONCILIATION.

Generate:

ASSET_RISK_ALERT.

==================================================

27\. ASSET RISK AUDIT

==================================================

Persist:

asset

authorization_state

risk_state

risk_categories

risk_coverage

data_sources

evidence references

evaluated_at

recheck_at

previous_risk_state

new_risk_state

automatic_action

manual_user_action.

Never silently alter Asset Risk state.

==================================================

28\. EXECUTION MODES

==================================================

Support:

SHADOW

LIVE AUTO.

No trade-by-trade Manual Mode.

SHADOW:

real source observation

same Decision Engine

simulated execution

zero real capital.

LIVE AUTO:

same Decision Engine

real execution.

Shadow must not have a real-order permission path.

==================================================

29\. ZERO-CLICK PRINCIPLE

==================================================

After explicit system/trader/asset Live authorization:

normal eligible trading may operate ZERO-CLICK.

Only NEW OPEN receives optional 60-second user sizing override.

After confirmed entry:

no intentional 60-second lifecycle delay.

==================================================

30\. NEW OPEN 60-SECOND OVERRIDE

==================================================

Eligible NEW OPEN:

source event

→ state normalization

→ trader authorization

→ load Trader Score

→ load Copyability

→ asset authorization

→ Asset Risk Gate

→ Copy Quality

→ Entry Quality

→ Opportunity Score

→ AUTO Profile

→ Capital Allocation

→ Risk Engine

→ Order Normalization

→ PENDING_ENTRY

→ durable SERVER-SIDE 60-second timer.

User MAY customize amount.

User need not respond.

At T+60:

perform fresh revalidation.

==================================================

31\. T+60 FINAL REVALIDATION

==================================================

Refresh:

source position

direction

feed health

source freshness

market freshness

asset authorization

Asset Risk

Entry Quality

TOO_LATE condition

available capital

asset exposure

portfolio exposure

Risk Engine

Order Normalization.

Only if current state remains valid:

AUTO FALLBACK.

Otherwise:

CANCEL / SKIP.

==================================================

32\. PENDING ENTRY STATE CHANGE

==================================================

If before execution:

signal becomes unreliable

asset authorization changes

Asset Risk deteriorates

source closes

source direction changes materially

entry becomes TOO_LATE

cancel Pending Entry.

Possible reasons:

CANCELED_SIGNAL_UNRELIABLE

CANCELED_ASSET_RISK_CHANGED

CANCELED_ASSET_NOT_AUTHORIZED

CANCELED_SOURCE_CLOSED

CANCELED_SOURCE_CHANGED

CANCELED_TOO_LATE

CANCELED_RISK.

Do not revive old timer automatically.

==================================================

33\. BASE UNIT VS AUTO FALLBACK

==================================================

BASE UNIT

=

default normal INITIAL OPEN sizing unit.

AUTO FALLBACK

=

maximum unattended initial notional after timer.

Default:

Fallback Maximum =

25% of Authorized Trading Capital.

Examples:

\$100 capital

→ Base Unit \$10

→ Fallback Max \$25.

\$500

→ Base \$50

→ Fallback Max \$125.

\$1,000

→ Base \$100

→ Fallback Max \$250.

Fallback is NOT automatically leveraged margin.

==================================================

34\. FINAL FALLBACK SIZE

==================================================

FINAL_AUTO_FALLBACK =

MIN(

fallback maximum,

available trading capacity,

asset exposure allowance,

portfolio exposure allowance,

Risk Engine maximum

).

Asset Risk may force final amount to:

\$0.

Never exceed user-authorized maximum automatically.

==================================================

35\. POST-ENTRY MIRRORING

==================================================

SOURCE INCREASE:

NO timer

NO Copy Quality

NO Opportunity Score

Asset Risk must permit increased risk

Risk Engine applies.

SOURCE REDUCE:

NO timer

NO user approval

automatic proportional mirror.

SOURCE FULL_CLOSE:

NO timer

NO user approval

highest-priority mirror.

SOURCE REVERSAL:

close current direction

→ reconcile

→ opposite direction treated as fresh NEW OPEN

→ full current Asset Risk / Decision Engine evaluation.

==================================================

36\. CAPITAL ALLOCATION

==================================================

Default:

10 Units.

Base Unit =

Authorized Trading Capital / Allocation Units.

Default:

9 units

normal new-risk capacity.

1 unit

Management Reserve.

Support:

CUSTOM UNITS.

Do not force capital deployment.

==================================================

37\. MANAGEMENT RESERVE

==================================================

Reserve supports:

approved INCREASE

margin

fees

execution differences

position lifecycle management.

Never consume Reserve simply to force an additional OPEN.

==================================================

38\. CAPITAL SCALING

==================================================

Capital changes require explicit user action.

Recalculate future:

Base Unit

Reserve

normal capacity.

Never resize existing positions automatically.

==================================================

39\. TRADER INTELLIGENCE

==================================================

Keep separate:

TRADER SCORE

COPYABILITY

COPY QUALITY

ENTRY QUALITY

OPPORTUNITY SCORE

COPY FIDELITY

ASSET RISK.

No metric means guaranteed profitability.

==================================================

40\. AUTO PROFILES

==================================================

Support:

STANDARD

SELECTIVE

BEST OPPORTUNITIES ONLY.

Initial preference:

BEST OPPORTUNITIES ONLY.

No qualifying candidate:

DO NOTHING.

==================================================

41\. DETERMINISTIC RISK ENGINE

==================================================

Control:

Authorized Trading Capital

Base Unit

Reserve

balance

total exposure

asset exposure

max simultaneous positions

daily loss

leverage

entry deviation

event freshness

margin

signal health.

Risk may block:

OPEN

INCREASE.

Risk must not incorrectly block:

REDUCE

FULL_CLOSE.

==================================================

42\. ORDER NORMALIZATION

==================================================

Validate:

asset

size precision

price precision

notional

minimum order feasibility

leverage

margin mode.

Invalid small amount:

UNIT_TOO_SMALL_FOR_ASSET.

Never silently increase exposure to satisfy exchange minimums.

==================================================

43\. POSITION MAPPING

==================================================

Persist:

SOURCE TRADER

→ SOURCE POSITION

→ SOURCE EVENTS

→ COPY RELATIONSHIP

→ USER ATTRIBUTION

→ ACTUAL ACCOUNT POSITION

→ ORDERS

→ FILLS.

Must survive:

restart

WebSocket reconnect

phone offline

Base44 closure.

==================================================

44\. INTERNAL ATTRIBUTION LEDGER

==================================================

Example:

Alpha BTC LONG \$10.

Beta BTC LONG \$10.

Actual Hyperliquid BTC exposure:

approximately \$20.

Ledger preserves:

Alpha \$10

Beta \$10.

If Alpha exits:

reduce only Alpha attribution.

==================================================

45\. OPPOSITE-DIRECTION RULE

==================================================

MVP:

ONE ACTIVE DIRECTION PER ASSET.

Existing:

BTC LONG.

Candidate:

BTC SHORT.

Real execution:

BLOCK.

Reason:

OPPOSITE_DIRECTION_CONFLICT.

Shadow analysis may continue.

==================================================

46\. ORDER IDEMPOTENCY

==================================================

Use stable client-order identity.

On uncertain response:

DO NOT RESEND BLINDLY.

Query:

order

fills

actual position.

Reconcile.

Retry only if non-execution is confirmed.

==================================================

47\. EXIT STATE MACHINE

==================================================

Use:

EXIT_REQUESTED

EXIT_PARTIALLY_FILLED

EXIT_PENDING

EXIT_RECONCILING

CLOSED_CONFIRMED

EXIT_FAILED_CRITICAL.

Never show CLOSED before account reconciliation.

==================================================

48\. API / AGENT WALLET IDENTITY

==================================================

For account reads:

use actual master/subaccount address.

For signing:

use API / Agent Wallet.

Do NOT read account state using Agent Wallet identity.

Separate:

Testnet Agent

Mainnet Agent.

==================================================

49\. API WALLET LIFECYCLE

==================================================

Never reuse:

deregistered

expired

pruned

API Wallet addresses.

For future registration:

generate a new Agent Wallet.

Use separate Agent Wallets per environment/execution process where

appropriate.

Do not assume historical nonce state remains safe after deregistration.

==================================================

50\. NONCE MANAGER

==================================================

Implement dedicated Nonce Manager per signer.

Require:

unique signing

concurrency safety

restart safety

retry safety

duplicate-action protection.

Nonce state is tracked per signer.

==================================================

51\. CLOCK HEALTH

==================================================

Maintain backend clock synchronization.

Expose:

clock_health

clock_offset_ms

last_clock_check_at.

If clock reliability becomes unacceptable for safe signing:

BLOCK:

OPEN

INCREASE.

Preserve risk reduction / recovery only where technically safe.

Enter:

SAFE_MODE.

Do not sign when timestamp/nonce validity cannot be established.

==================================================

52\. RATE LIMIT MANAGER

==================================================

Maintain separate tracking for:

REST/IP weight

WebSocket connection count

WebSocket subscription count

unique user-specific subscription count

WebSocket messages per minute

simultaneous inflight posts

address-based action allowance.

Prioritize:

P0:

FULL_CLOSE

REDUCE

reconciliation

execution confirmation.

P1:

OPEN

INCREASE

source monitoring.

P2:

current market/account state

Asset Risk current-data checks.

P3:

Nansen refresh

historical analytics

charts.

Reserve operational capacity for P0.

==================================================

53\. SIGNAL CONTINUITY

==================================================

Never assume:

SOCKET OPEN

=

DATA HEALTHY.

Track freshness by feed class.

Feed classes:

INFRASTRUCTURE_HEARTBEAT

MARKET_DATA_FEED

SOURCE_USER_FEED

USER_ACCOUNT_FEED

RECONCILIATION_JOB.

Maintain:

last_websocket_message_at

last_market_data_at

last_source_state_update_at

last_account_state_update_at

last_reconciliation_at

last_worker_heartbeat_at

last_good_sync_at.

==================================================

54\. FEED-SPECIFIC FRESHNESS

==================================================

Do NOT apply a universal inactivity threshold to every feed.

A trader with no fills is NOT automatically stale if:

infrastructure heartbeat healthy

market feed fresh

subscription acknowledged

periodic source snapshot succeeds

reconciliation current.

Each feed class must define:

freshness_target

warning_threshold

critical_threshold

recovery_condition.

==================================================

55\. INITIAL TRANSPORT THRESHOLDS

==================================================

Initial configurable defaults for transport/infrastructure monitoring:

Worker heartbeat:

5 sec.

Watchdog:

10 sec.

Suspected transport staleness:

approximately 10 sec.

Degraded transport:

approximately 20 sec.

Safe Mode / forced reconnect:

approximately 30 sec.

These are NOT universal trader-activity thresholds.

==================================================

56\. GLOBAL HEALTH STATES

==================================================

Use:

HEALTHY

WATCH

DEGRADED

SAFE_MODE

REQUIRES_REVIEW.

HEALTHY requires:

backend healthy

database healthy

relevant feeds fresh

account state current

reconciliation current

ledger consistent

clock healthy for signing mode

Asset Risk service appropriately available

no unresolved critical incident.

Frontend availability alone never means HEALTHY.

==================================================

57\. WATCHDOG

==================================================

Use:

ONE ACTIVE AUTHORITATIVE WORKER

\+

ONE PASSIVE WATCHDOG.

Watchdog monitors:

worker heartbeat

feed freshness

database

account-state freshness

reconciliation freshness

clock health where relevant.

Use durable/distributed locking.

Never allow two authoritative financial workers for same account.

==================================================

58\. SIGNAL LOSS BEHAVIOR

==================================================

On reliability uncertainty:

BLOCK:

NEW OPEN

Pending Auto Fallback

risk-increasing INCREASE.

Preserve where safely possible:

REDUCE

FULL_CLOSE

RECOVERY_CLOSE

RECONCILIATION.

==================================================

59\. STATE-CONVERGENT RECOVERY

==================================================

Recovery must be:

STATE-CONVERGENT.

After outage:

reconstruct missed historical events for:

audit

source behavior

attribution.

But financial recovery execution must target:

CURRENT VERIFIED SOURCE STATE

versus:

CURRENT ACTUAL USER ACCOUNT STATE

and:

CURRENT INTERNAL ATTRIBUTION.

Do NOT blindly replay every missed financial action.

Recovery priority:

1\. Eliminate exposure that should no longer exist.

2\. Reduce excess exposure.

3\. Reconcile trader attribution.

4\. Do NOT automatically recreate missed OPEN.

5\. Do NOT automatically recreate missed INCREASE.

6\. A missed/open source position may create a new exposure only through

   a completely fresh NEW OPEN evaluation.

==================================================

60\. RECOVERY PIPELINE

==================================================

On signal loss:

1\. mark unreliable feeds STALE

2\. block new risk

3\. terminate zombie connection if needed

4\. reconnect

5\. load durable checkpoint

6\. retrieve current source snapshot

7\. retrieve current account state

8\. backfill events

9\. deduplicate

10\. reconstruct source behavior

11\. determine CURRENT verified source state

12\. determine CURRENT actual user state

13\. compare internal attribution

14\. calculate state-convergent recovery target

15\. execute only necessary risk-reducing recovery

16\. reconcile

17\. verify consistency

18\. mark RECOVERED

19\. re-enable new risk only after validation.

==================================================

61\. DURABLE CHECKPOINTS

==================================================

Persist:

source_wallet

last_confirmed_event_id

last_confirmed_fill_time

last_snapshot_at

last_known_position

state version

state hash / consistency marker

processing status

last_reconciled_at.

Critical recovery state must not depend solely on memory.

==================================================

62\. MISSED EXIT RECOVERY

==================================================

If:

CURRENT SOURCE STATE = CLOSED

but:

MAPPED USER EXPOSURE = OPEN

then:

block new risk

verify source closure

identify mapped attribution

initiate RECOVERY_CLOSE

monitor execution

reconcile actual account

confirm zero mapped exposure.

Generate:

CRITICAL ALERT.

==================================================

63\. RECOVERY IDEMPOTENCY

==================================================

Backfilled events may duplicate live events.

Use:

event deduplication

Execution Intent idempotency

client-order idempotency

position mapping.

Never create two financial effects from one source event.

==================================================

64\. UNRESOLVED MISMATCH

==================================================

If:

source

ledger

actual account

cannot converge:

remain:

SAFE_MODE.

Set:

REQUIRES_REVIEW.

Send:

CRITICAL ALERT.

Do not resume new risk.

==================================================

65\. HEALTH ENDPOINTS

==================================================

Implement externally:

GET /health/live

GET /health/ready

GET /health/trading.

Expose:

backend_status

database_status

websocket_status

feed_freshness

source_data_status

account_state_status

reconciliation_status

mirror_engine_status

asset_risk_service_status

clock_health

new_risk_status

last_good_sync_at

critical_incident_count.

==================================================

66\. DASHBOARD HEALTH

==================================================

Display:

GLOBAL STATUS

Execution Mode

AUTO Profile

Backend

Database

Hyperliquid WebSocket

Source Signal

Feed Freshness

Account State

Reconciliation

Mirror Engine

Asset Risk Service

Clock Health where applicable

New Risk

Last Good Sync

Critical Alert Count.

Never show cached state as current without:

STALE DATA.

==================================================

67\. ASSET RISK PANEL

==================================================

Display:

Asset

Authorization State

Risk State

Risk Coverage

Risk Categories

Last Evaluation

Mainnet Eligibility.

Show at minimum:

BTC

ETH

SOL

plus assets used by followed traders.

==================================================

68\. NEW RISK STATES

==================================================

Use:

ENABLED

BLOCKED_USER

BLOCKED_STALE_SIGNAL

BLOCKED_ASSET_RISK

BLOCKED_SAFE_MODE

BLOCKED_RISK_LIMIT

BLOCKED_RECONCILIATION

BLOCKED_RATE_LIMIT

BLOCKED_CLOCK_HEALTH.

==================================================

69\. POSITION STATES

==================================================

Use:

OPEN

INCREASE_PENDING

REDUCE_PENDING

EXIT_REQUESTED

EXIT_PARTIALLY_FILLED

EXIT_PENDING

EXIT_RECONCILING

CLOSED_CONFIRMED

EXIT_FAILED_CRITICAL.

==================================================

70\. ALERT SEVERITY

==================================================

Use:

CRITICAL

HIGH

WARNING

INFO.

CRITICAL examples:

EXIT_FAILED

UNRESOLVED_POSITION_MISMATCH

UNRESOLVED_RECONCILIATION

BACKEND_DOWN

DATABASE_UNAVAILABLE

DUPLICATE_EXECUTION

NONCE_STATE_UNRELIABLE

CLOCK_HEALTH_CRITICAL

SECURITY_EVENT

MISSED_SOURCE_EXIT_WITH_OPEN_EXPOSURE

critical Asset Risk affecting active exposure.

HIGH:

SIGNAL_LOST

SAFE_MODE_ENABLED

RECONNECT_FAILED

BACKFILL_REQUIRED

EXIT_PENDING

PARTIAL_EXIT

ASSET_RISK_HIGH

MARKET_SUSPENSION_WITH_ACTIVE_EXPOSURE.

WARNING:

ENTRY_TOO_LATE

UNIT_TOO_SMALL

CONCENTRATION_LIMIT

RESERVE_PRESSURE

COPYABILITY_DETERIORATION

NANSEN_UNAVAILABLE

ASSET_RISK_CAUTION

RISK_COVERAGE_INCOMPLETE.

INFO:

OPEN_COPIED

AUTO_FALLBACK_USED

USER_OVERRIDE_USED

INCREASE_MIRRORED

REDUCE_MIRRORED

FULL_CLOSE_CONFIRMED

WEBSOCKET_RECONNECTED

BACKFILL_COMPLETE

RECONCILIATION_COMPLETE

ASSET_RISK_RECHECKED.

==================================================

71\. ALERT FATIGUE

==================================================

Immediate push:

CRITICAL

persistent HIGH

Safe Mode

security incident

uncertain exit

critical Asset Risk affecting active exposure.

Normal notification:

real OPEN

real CLOSE

meaningful recovery

material risk-state change.

Dashboard only:

ordinary skips

analytics

small self-recovered interruption.

Deduplicate alerts by incident.

==================================================

72\. OFFLINE SESSION REPORT

==================================================

When user returns show:

Offline Duration

Signal Interruptions

Automatic Recoveries

Safe Mode Events

Asset Risk Alerts

Assets Blocked

Unresolved Incidents

Opportunities

Auto-Fallback Entries

User-Override Entries

Skipped Opportunities

Asset-Risk Rejections

INCREASE mirrored

REDUCE mirrored

FULL_CLOSE mirrored

Realized P&L

Unrealized P&L.

==================================================

73\. SYSTEM HEALTH SCREEN

==================================================

Create:

SYSTEM HEALTH.

Display:

Global Status

Backend

Database

Hyperliquid WebSocket

Hyperliquid Info

Nansen

Asset Risk Service

Clock Health

Worker Heartbeat

Watchdog

Feed Freshness

Account State Freshness

Reconciliation

Last Good Sync

Watchlist X/10

New Risk

Pending Entries

Pending Exits

Position Mismatches

Critical Incidents.

==================================================

74\. WITHDRAWAL PHILOSOPHY

==================================================

Trading may be autonomous.

Withdrawal never is.

User alone decides:

WHEN

HOW MUCH

WHERE.

No automatic:

profit withdrawal

30-day withdrawal

60-day withdrawal

90-day withdrawal.

==================================================

75\. WITHDRAWAL SETTLEMENT ASSET

==================================================

Trading assets and settlement assets are separate.

A copied token does NOT become an off-ramp settlement asset.

V1 withdrawal should use:

separately validated USDC route.

Maintain:

WITHDRAWAL_SETTLEMENT_ASSET_ALLOWLIST.

Do not send arbitrary copied assets to off-ramp.

==================================================

76\. WITHDRAWAL PROVIDER STATUS

==================================================

At Master stage:

all withdrawal-provider assumptions remain:

UNVERIFIED.

Cameroon/XAF route:

UNVERIFIED.

Orange Money:

UNVERIFIED.

MTN Mobile Money:

UNVERIFIED.

Bank payout:

UNVERIFIED.

Provider eligibility:

UNVERIFIED.

These become validated only through Prompt 6 provider qualification and

small-value real tests.

Do NOT represent architecture assumptions as provider approval.

==================================================

77\. JURISDICTION

==================================================

Before Mainnet:

verify actual current user/platform eligibility.

Never:

bypass geofencing

mask user location

use VPN/proxy/backend location to circumvent restrictions.

==================================================

78\. NON-NEGOTIABLE INVARIANTS

==================================================

1\. COPY BEHAVIOR, NOT SOURCE MONEY.

2\. FOLLOW != TRADER LIVE AUTHORIZATION.

3\. TRADER AUTHORIZATION != ASSET AUTHORIZATION.

4\. ASSET AUTHORIZATION != ASSET RISK.

5\. MAINNET NEW OPEN requires:

   trader LIVE_AUTHORIZED,

   asset LIVE_AUTHORIZED,

   asset RISK_NORMAL,

   Decision Engine PASS.

6\. BTC/ETH/SOL begin as LIVE_ELIGIBLE candidates, not automatically

   LIVE_AUTHORIZED.

7\. Hard Asset Risk flags override scores.

8\. Asset Risk cannot prevent risk-reducing exit.

9\. SHADOW/TESTNET/MAINNET use the SAME Decision Engine.

10\. NEW OPEN uses optional 60-second user override.

11\. REDUCE/FULL_CLOSE have no intentional 60-second delay.

12\. UNKNOWN RISK EVIDENCE != RISK_NORMAL.

13\. RECOVERY IS STATE-CONVERGENT.

14\. MISSED OPEN/INCREASE IS NOT BLINDLY REPLAYED.

15\. UNCERTAINTY MUST NEVER CREATE NEW RISK.

16\. AVAILABLE CAPITAL DOES NOT FORCE A TRADE.

17\. BASE44 IS NOT THE AUTHORITATIVE PERSISTENT TRADING RUNTIME.

18\. TRADING MAY BE ZERO-CLICK.

19\. WITHDRAWAL IS ALWAYS USER-INITIATED.

20\. WITHDRAWAL PROVIDERS REMAIN UNVERIFIED UNTIL PROMPT 6.

==================================================

79\. FULL MONEY LOOP

==================================================

FomoCopy must ultimately prove:

FIND

→ FOLLOW

→ FILTER TRADER

→ FILTER ASSET

→ OPEN

→ MIRROR

→ CLOSE

→ WITHDRAW TO OWNER WALLET

→ OFF-RAMP

→ XAF

→ OWNER MOBILE MONEY / BANK.

Trading success alone is not Full Validation.

==================================================

80\. IMPLEMENTATION ORDER

==================================================

Prompt 2:

Discover

Follow

Monitor

Asset Registry

Asset Risk data foundation

Health.

Prompt 3:

Capital

Trader Intelligence

Asset Risk Gate

Shadow

60-second workflow.

Prompt 4:

Testnet

Asset Risk enforcement

execution

failure recovery.

Prompt 5:

\$100 Small Mainnet

explicit BTC/ETH/SOL authorization

real execution

real stability.

Prompt 6:

Withdraw Anytime

USDC settlement safety

owner wallet

off-ramp

XAF

Mobile Money / Bank

Full Money Loop.

Do not automatically advance between prompts.

==================================================

81\. MASTER DELIVERABLE

==================================================

FOR THIS MASTER STEP ONLY:

DO NOT BUILD THE COMPLETE APPLICATION.

First produce:

MASTER ARCHITECTURE REVIEW.

Return:

1\. BASE44 RESPONSIBILITIES

2\. EXTERNAL BACKEND RESPONSIBILITIES

3\. POSTGRESQL RESPONSIBILITIES

4\. REQUIRED DATABASE ENTITIES

5\. HYPERLIQUID INTEGRATIONS

6\. NANSEN INTEGRATIONS

7\. NANSEN POSITION-DATA LIMITATIONS

8\. TOP 100 ARCHITECTURE

9\. FOLLOW / WATCHLIST ARCHITECTURE

10\. SHARED DECISION ENGINE

11\. POLICY VERSIONING

12\. ASSET AUTHORIZATION DESIGN

13\. ASSET RISK DESIGN

14\. ASSET RISK COVERAGE MATRIX

15\. ASSET REGISTRY

16\. BTC / ETH / SOL INITIAL ELIGIBILITY

17\. CAPITAL ENGINE

18\. 60-SECOND DURABLE TIMER

19\. POSITION MAPPING

20\. INTERNAL ATTRIBUTION LEDGER

21\. ORDER IDEMPOTENCY

22\. AGENT WALLET DESIGN

23\. NONCE MANAGER

24\. CLOCK HEALTH

25\. RATE LIMIT MANAGER

26\. FEED-SPECIFIC SIGNAL CONTINUITY

27\. WATCHDOG

28\. STATE-CONVERGENT RECOVERY

29\. BACKFILL

30\. SAFE MODE

31\. HEALTH ENDPOINTS

32\. DASHBOARD HEALTH

33\. ALERT SYSTEM

34\. WITHDRAWAL ARCHITECTURE DEPENDENCIES

35\. SETTLEMENT ASSET SAFETY

36\. REQUIRED SECRETS / CREDENTIALS

37\. SECURITY BOUNDARIES

38\. COMPONENTS BASE44 MUST NOT HOST

39\. EXTERNAL INFRASTRUCTURE

40\. COST-SENSITIVE COMPONENTS

41\. TECHNICAL BLOCKERS

42\. SECURITY BLOCKERS

43\. UNVERIFIED ASSUMPTIONS

44\. RECOMMENDED ORDER FOR PROMPTS 2-6.

Finally return:

MASTER STATUS:

GO

CONDITIONAL GO

or:

NO-GO.

If CONDITIONAL GO:

list exact conditions required before Prompt 2.

If NO-GO:

list exact blockers and recommended fixes.

Then STOP.

Do NOT:

start Prompt 2

create Shadow financial execution

create Testnet orders

enable Mainnet

move assets

withdraw funds

activate production off-ramp.
