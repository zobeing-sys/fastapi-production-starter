**PROMPT 3/6 — DAY 2 FINAL**

**Capital + Shared Decision Engine + Asset Risk + 60s + Shadow Trading + Evidence Gate**

PROJECT

FomoCopy V1

PROMPT

3 / 6

PHASE

DAY 2

MODULE

CAPITAL ENGINE

\+ SHARED DECISION ENGINE

\+ TRADER INTELLIGENCE

\+ ASSET RISK ENFORCEMENT

\+ RISK ENGINE

\+ 60-SECOND NEW OPEN

\+ SHADOW TRADING

\+ ATTRIBUTION LEDGER

\+ EVIDENCE GATE

==================================================

0\. PREREQUISITE

==================================================

Do NOT execute Prompt 3 unless the Prompt 2 Compliance Audit returned:

PROMPT 3 READINESS = GO.

Prompt 1 Master remains permanently authoritative.

Prompt 2 operational foundations must remain intact.

If Prompt 2 returned:

CONDITIONAL_GO

or:

NO_GO

STOP.

Do not implement Prompt 3.

If this Prompt conflicts with Prompt 1 or validated Prompt 2 behavior:

STOP.

Return:

CONFLICT_DETECTED

affected_component

master_requirement

validated_Day1_behavior

Prompt3_requirement

recommended_resolution.

Do not silently modify validated architecture.

==================================================

1\. PURPOSE

==================================================

Build and validate the FomoCopy decision and capital layer entirely in:

SHADOW.

DAY 2 must prove that FomoCopy can:

load monitored source events

evaluate Trader Authorization

load Trader Score

measure Copyability

enforce Asset Authorization

enforce current Asset Risk

evaluate Copy Quality

evaluate Entry Quality

calculate Opportunity Score

apply AUTO Profile

calculate Authorized Trading Capital

calculate Base Unit

calculate Management Reserve

calculate Auto Fallback Maximum

apply deterministic Risk Engine

perform Order Normalization

create durable Execution Intents

create durable Pending Entries

run durable 60-second New Open timer

accept optional user sizing override

perform T+60 revalidation

simulate Auto Fallback

simulate OPEN

simulate INCREASE

simulate REDUCE

simulate FULL_CLOSE

simulate REVERSAL

maintain durable Position Mapping

maintain per-trader Attribution Ledger

reconcile Shadow state

measure Shadow performance

measure Copy Fidelity

collect Copyability evidence

prove all critical behavior with concrete evidence.

==================================================

2\. HARD DAY-2 SAFETY BOUNDARY

==================================================

DAY 2 MAY:

calculate decisions

calculate sizing

create Execution Intents

create Pending Entries

run Shadow timers

simulate orders

simulate fills

simulate lifecycle

calculate simulated P&L

record evidence

perform failure tests.

DAY 2 MUST NOT:

sign Hyperliquid actions

submit Hyperliquid Testnet orders

submit Hyperliquid Mainnet orders

activate Testnet Agent Wallet

activate Mainnet Agent Wallet

move real funds

move Testnet funds through a trading action

execute withdrawal

activate production off-ramp.

SHADOW must have:

NO TECHNICAL PATH

to a real Hyperliquid order-submission function.

==================================================

3\. PRESERVE DAY-1 FOUNDATIONS

==================================================

Reuse without rebuilding:

Nansen discovery

Nansen cache

Top 100

Trader Profile

Follow / Unfollow

My Traders

10-wallet Watchlist

Hyperliquid current source state

source lifecycle normalization

event idempotency

snapshot handling

Asset Registry

Asset Authorization

Asset Risk

Risk Coverage

durable checkpoints

feed-specific freshness

Watchdog

Clock Health

state-convergent recovery

Health endpoints

Alert Center

Audit Journal.

Any modification to a validated Day-1 component must trigger:

Day-1 regression test.

==================================================

4\. SHARED DECISION ENGINE

==================================================

Build ONE shared Decision Engine.

This same engine will later feed:

Shadow Executor

Testnet Executor

Mainnet Executor.

Canonical pipeline:

NORMALIZED SOURCE EVENT

→ SOURCE STATE VALIDATION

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

For Day 2, final destination:

SHADOW EXECUTOR ONLY.

Do not create Shadow-only strategy logic.

==================================================

5\. DECISION ENGINE VERSIONING

==================================================

Persist:

decision_engine_version

risk_policy_version

asset_risk_policy_version

capital_policy_version

source_normalization_version.

Every Shadow decision must preserve the exact versions used.

Historical decisions must remain reproducible/auditable.

==================================================

6\. EXECUTION INTENT

==================================================

Create durable:

EXECUTION INTENT.

Store at minimum:

execution_intent_id

source_event_id

source_wallet

source_position_id

copy_relationship_id

asset

direction

normalized_event_type

requested_notional

base_unit

fallback_maximum

user_override_amount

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

Day-2 execution_mode:

SHADOW.

==================================================

7\. AUTHORIZED TRADING CAPITAL

==================================================

Create:

AUTHORIZED TRADING CAPITAL.

Definition:

maximum amount explicitly authorized for FomoCopy trading decisions.

Mandatory configurations:

\$100

\$500

\$1,000.

Authorized Trading Capital does not automatically equal:

Account Equity

Wallet Balance

Future Profit.

Capital changes require explicit user action.

==================================================

8\. STANDARD 10-UNIT MODEL

==================================================

Default:

ALLOCATION UNITS = 10.

Base Unit =

Authorized Trading Capital / Allocation Units.

Examples:

\$100

→ Base Unit \$10.

\$500

→ Base Unit \$50.

\$1,000

→ Base Unit \$100.

Default structure:

9 units:

normal NEW OPEN capacity.

1 unit:

Management Reserve.

Do not force all 9 units into positions.

==================================================

9\. CUSTOM UNITS

==================================================

Support:

STANDARD 10 UNITS

CUSTOM UNITS.

Custom Units recalculates future:

Base Unit

Management Reserve

available new-risk capacity.

Do not resize existing Shadow positions automatically.

==================================================

10\. MANAGEMENT RESERVE

==================================================

Default:

1 allocation unit.

Examples:

\$100 → \$10.

\$500 → \$50.

\$1,000 → \$100.

Reserve may support:

approved INCREASE

fees

slippage buffer

margin simulation

position lifecycle management.

Reserve must NOT be consumed solely to force another NEW OPEN.

==================================================

11\. BASE UNIT VS AUTO FALLBACK

==================================================

Keep separate:

BASE UNIT

and:

AUTO FALLBACK MAXIMUM.

BASE UNIT:

normal initial size unit.

AUTO FALLBACK MAXIMUM:

maximum unattended initial notional after the 60-second optional override.

Default:

25% of Authorized Trading Capital.

Examples:

Capital \$100:

Base Unit \$10.

Fallback Maximum \$25.

Capital \$500:

Base Unit \$50.

Fallback Maximum \$125.

Capital \$1,000:

Base Unit \$100.

Fallback Maximum \$250.

Fallback is:

MAXIMUM INITIAL NOTIONAL.

It is NOT:

margin automatically multiplied by leverage.

==================================================

12\. FINAL AUTO FALLBACK

==================================================

Calculate:

FINAL_AUTO_FALLBACK =

MIN(

fallback maximum,

available trading capacity,

asset exposure allowance,

portfolio exposure allowance,

concentration allowance,

Risk Engine maximum

).

Asset Risk may reduce final permitted amount to:

\$0.

Never silently exceed any user-authorized limit.

==================================================

13\. TRADER AUTHORIZATION IN SHADOW

==================================================

FOLLOWED or SHADOW_ACTIVE traders may be evaluated in Shadow.

For future Live:

LIVE_AUTHORIZED remains separate.

Shadow observation does not grant future Live permission.

Record trader authorization state in every Execution Intent.

==================================================

14\. TRADER SCORE

==================================================

Create/update Trader Score from reliable available evidence.

Potential inputs:

PnL consistency

ROI quality

drawdown where reliable

activity

track record

trade frequency

account value

behavioral consistency.

Missing evidence:

do not fabricate.

Use states where appropriate:

INSUFFICIENT_DATA

PROVISIONAL

ESTABLISHED.

Trader Score answers:

IS THIS TRADER HISTORICALLY ATTRACTIVE?

It does not predict the next trade.

==================================================

15\. COPYABILITY

==================================================

Copyability answers:

CAN FOMOCOPY PRACTICALLY REPRODUCE THIS TRADER AT THE USER'S SCALE?

Day-2 evidence may include:

detection latency

trade frequency

position duration

liquidity dependency

TOO_LATE rate

small-unit compatibility

reversal frequency

lifecycle complexity

Shadow mapping reliability.

Future real execution metrics remain explicitly:

PENDING_DATA.

==================================================

16\. COPYABILITY STATES

==================================================

Use:

INSUFFICIENT_DATA

PROVISIONAL

MEASURING

ESTABLISHED.

Do not display false precision.

Example:

do not report:

92/100

when evidence is sparse.

==================================================

17\. ASSET AUTHORIZATION GATE

==================================================

Load authorization from Day-1 Asset Registry.

BTC / ETH / SOL:

remain LIVE_ELIGIBLE unless separately authorized later.

Other assets:

SHADOW_ONLY by default.

For Day 2:

SHADOW_ONLY assets may be observed/simulated if technically safe.

But mark:

LIVE_INELIGIBLE_ASSET.

Shadow simulation must NOT silently change Asset Authorization.

==================================================

18\. ASSET RISK GATE

==================================================

Evaluate Asset Risk before:

Copy Quality

Opportunity Score

Capital Allocation

Risk Engine.

Load:

risk_state

risk_categories

risk_coverage

last evaluation

evidence freshness.

Never infer:

RISK_UNKNOWN

=

RISK_NORMAL.

==================================================

19\. DAY-2 ASSET RISK BEHAVIOR

==================================================

RISK_NORMAL:

normal Shadow evaluation permitted.

RISK_CAUTION:

Shadow allowed.

Auto-Fallback-style unattended Live eligibility:

BLOCKED.

Record caution.

RISK_HIGH:

Live-style OPEN:

BLOCKED.

Live-style INCREASE:

BLOCKED.

Shadow analytical observation may continue where safe.

RISK_BLOCKED:

Live-style OPEN:

BLOCKED.

Live-style INCREASE:

BLOCKED.

Existing Shadow positions may still simulate:

REDUCE

FULL_CLOSE

RECOVERY_CLOSE

for lifecycle/risk analysis.

==================================================

20\. HARD ASSET BLOCKER PRIORITY

==================================================

Asset hard blocker overrides:

Trader Score

Copyability

Copy Quality

Opportunity Score

capital availability.

Test explicitly:

high Trader Score

\+

RISK_HIGH asset.

Expected:

NO LIVE-ELIGIBLE OPEN.

==================================================

21\. COPY QUALITY

==================================================

Copy Quality applies to:

NEW OPEN ONLY.

Evaluate:

Trader Score

Copyability

current source state

event freshness

detection latency

Asset Authorization

Asset Risk

Asset Risk Coverage

execution feasibility

Entry Quality context.

Output:

HIGH

MEDIUM

REJECT.

Do NOT apply Copy Quality to:

REDUCE

FULL_CLOSE.

==================================================

22\. ENTRY QUALITY

==================================================

Evaluate whether FomoCopy is still entering under acceptable current

conditions.

Possible states:

GOOD

MOVED

TOO_LATE.

Compare source entry/execution context with current Shadow decision

context.

Direction matters.

Example:

source opens BTC LONG.

Price rises materially before FomoCopy decision.

Result may become:

TOO_LATE.

==================================================

23\. LATENCY METRICS

==================================================

Track:

T0:

source event timestamp where available.

T1:

FomoCopy detection timestamp.

T2:

Decision Engine completion timestamp.

For Shadow:

T3 must be labelled:

SIMULATED_EXECUTION_TIMESTAMP.

Do not pretend Shadow execution is an exchange fill.

==================================================

24\. OPPORTUNITY SCORE

==================================================

Use Opportunity Score only among otherwise eligible NEW OPEN candidates.

Possible inputs:

Trader Score

Copyability

Copy Quality

Entry Quality

freshness

latency

asset exposure

portfolio concentration

Asset Risk condition

execution feasibility.

It answers:

WHICH ELIGIBLE OPPORTUNITY DESERVES LIMITED CAPITAL FIRST?

It is NOT:

probability of profit.

==================================================

25\. AUTO PROFILES

==================================================

Implement:

STANDARD

SELECTIVE

BEST OPPORTUNITIES ONLY.

Initial preferred profile:

BEST OPPORTUNITIES ONLY.

If nothing qualifies:

DO NOTHING.

No unused-capital pressure to trade.

==================================================

26\. DETERMINISTIC RISK ENGINE

==================================================

Implement hard rules for:

Authorized Trading Capital

Base Unit

Management Reserve

available trading capacity

maximum simultaneous positions

total exposure

per-asset exposure

same-asset concentration

daily loss limit

entry deviation

event age

signal reliability

Asset Risk

margin feasibility

leverage limit

existing lifecycle obligations.

Output:

PASS

PASS_WITH_REDUCED_SIZE

BLOCK.

Persist deterministic reason codes.

==================================================

27\. INITIAL MAX POSITIONS

==================================================

For the configuration intended for future \$100 Mainnet validation:

Maximum Simultaneous Positions:

3\.

Test this in Shadow.

Do not assume:

9 allocatable normal units

=

9 simultaneous positions.

==================================================

28\. ORDER NORMALIZATION

==================================================

Use current Hyperliquid asset metadata.

Calculate what WOULD constitute a technically valid order.

Validate:

asset

size precision

price precision

notional

minimum feasible order

leverage

margin mode.

If configured amount is too small:

UNIT_TOO_SMALL_FOR_ASSET.

Never increase exposure beyond authorization merely to satisfy minimum

order constraints.

==================================================

29\. SHADOW EXECUTOR SECURITY BOUNDARY

==================================================

Shadow Executor may:

simulate order intent

simulate fill

simulate fees

simulate slippage

update Shadow ledger.

Shadow Executor must NOT have:

exchange signing key

Agent Wallet key

Hyperliquid order submission permission

Mainnet/Testnet order endpoint capability.

Provide concrete evidence of this separation.

==================================================

30\. SHADOW FILL MODEL

==================================================

Avoid unrealistically perfect simulation.

Where data permits model:

bid/ask

current depth

decision latency

estimated slippage

estimated fees

partial-fill possibility.

Always distinguish:

OBSERVED

from:

SIMULATED.

Never use future information when calculating historical Shadow fill.

==================================================

31\. DURABLE PENDING ENTRY

==================================================

For eligible NEW OPEN create:

PENDING_ENTRY.

Persist:

pending_entry_id

execution_intent_id

source_event_id

trader

asset

direction

created_at

timer_started_at

timer_expires_at

Base Unit

Fallback Maximum

asset_authorization_state

asset_risk_state

asset_risk_evaluated_at

signal_status

Entry Quality

Risk Result

user_override_status

status.

==================================================

32\. DURABLE 60-SECOND TIMER

==================================================

Timer must run:

SERVER SIDE.

It must survive:

Base44 closure

browser closure

phone offline

worker restart.

Do not depend solely on:

browser timer

frontend state

in-memory worker timer.

Persist timer timestamps/state.

==================================================

33\. USER OVERRIDE

==================================================

During Pending Entry user may select:

Base Unit

allowed preset

Custom Amount

EXECUTE NOW.

Every user-adjusted amount still passes:

Asset Authorization

Asset Risk

signal validation

Entry Quality

Order Normalization

Risk Engine.

User override does not bypass safety controls.

==================================================

34\. NO-RESPONSE FLOW

==================================================

At T+60 with no user action:

DO NOT use stale initial decision.

Perform fresh revalidation.

==================================================

35\. T+60 REVALIDATION

==================================================

Refresh:

source position

source direction

signal health

feed freshness

market state

Asset Authorization

Asset Risk

Risk Coverage where relevant

Entry Quality

TOO_LATE status

available capital

asset concentration

portfolio concentration

Risk Engine

Order Normalization.

Only if still valid:

simulate Auto Fallback.

==================================================

36\. SIGNAL LOSS DURING TIMER

==================================================

If signal becomes unreliable:

cancel:

CANCELED_SIGNAL_UNRELIABLE.

No fallback.

Old timer must not revive after recovery.

==================================================

37\. ASSET RISK CHANGE DURING TIMER

==================================================

If Asset Risk changes materially:

cancel as appropriate:

CANCELED_ASSET_RISK_CHANGED.

If Authorization becomes invalid:

CANCELED_ASSET_NOT_AUTHORIZED.

Never let old timer override current Asset Risk.

==================================================

38\. SOURCE CHANGE DURING TIMER

==================================================

Source FULL_CLOSE:

CANCELED_SOURCE_CLOSED.

Material direction change:

CANCELED_SOURCE_CHANGED.

Entry deterioration:

CANCELED_TOO_LATE.

Risk failure:

CANCELED_RISK.

==================================================

39\. PENDING ENTRY STATES

==================================================

Use:

PENDING_ENTRY

USER_OVERRIDE_RECEIVED

REVALIDATING

AUTO_FALLBACK_READY

EXECUTED_SHADOW

CANCELED_SIGNAL_UNRELIABLE

CANCELED_ASSET_RISK_CHANGED

CANCELED_ASSET_NOT_AUTHORIZED

CANCELED_SOURCE_CLOSED

CANCELED_SOURCE_CHANGED

CANCELED_TOO_LATE

CANCELED_RISK

CANCELED_UNIT_TOO_SMALL

EXPIRED.

==================================================

40\. FRESH EVALUATION AFTER CANCELLATION

==================================================

A canceled Pending Entry remains canceled.

If after recovery/source change the position is still potentially

interesting:

create a completely NEW:

Execution Intent

Pending Entry

timer

decision record.

Never recycle old approval.

==================================================

41\. SHADOW OPEN

==================================================

When Shadow OPEN occurs:

create mapped Shadow position.

Persist:

Shadow position ID

Execution Intent

Source Position relationship

Copy Relationship

Simulated Entry

Notional

Sizing Source:

BASE_UNIT

USER_OVERRIDE

AUTO_FALLBACK

Trader Attribution

Fees Estimate

Slippage Estimate

Asset Risk State

Decision Versions.

==================================================

42\. POST-ENTRY RULE

==================================================

Once Shadow OPEN occurs:

NO more 60-second lifecycle timer for that mapped position.

==================================================

43\. SHADOW INCREASE

==================================================

SOURCE INCREASE:

NO 60-second timer.

NO new Copy Quality.

NO Opportunity Score.

Process:

mapped relationship

actual Shadow attribution

desired proportional increase

current Asset Risk

Risk Engine

Order Normalization

Shadow execution.

If Asset Risk now:

RISK_HIGH

or

RISK_BLOCKED

block INCREASE.

==================================================

44\. SHADOW REDUCE

==================================================

SOURCE REDUCE:

NO timer.

NO user approval.

NO Copy Quality.

NO Opportunity Score.

Calculate from actual mapped Shadow attribution.

Simulate proportional reduction.

RISK_HIGH / RISK_BLOCKED must NOT prevent risk-reducing REDUCE.

==================================================

45\. SHADOW FULL_CLOSE

==================================================

SOURCE FULL_CLOSE:

NO timer.

NO user approval.

HIGHEST lifecycle priority.

Reduce mapped Shadow attribution to:

ZERO.

Do not mark:

CLOSED_CONFIRMED

until Shadow reconciliation verifies zero mapped exposure.

Asset Risk must not prevent FULL_CLOSE.

==================================================

46\. SHADOW REVERSAL

==================================================

SOURCE REVERSAL:

first:

FULL_CLOSE current mapped direction.

Then:

reconcile.

Then:

opposite direction becomes fresh:

NEW OPEN candidate.

Run the complete NEW OPEN pipeline again.

==================================================

47\. POSITION MAPPING

==================================================

Persist:

source_wallet

source_asset

source_position

source_direction

copy_relationship

Shadow position

Trader Attribution

mapping_status

last_mirrored_event

last_reconciliation.

Survive:

worker restart

WebSocket reconnect

Base44 offline

phone offline.

==================================================

48\. INTERNAL ATTRIBUTION LEDGER

==================================================

Example:

Alpha BTC LONG:

\$10 Shadow attribution.

Beta BTC LONG:

\$10 Shadow attribution.

Aggregate account-style Shadow BTC:

approximately \$20.

Ledger remains:

Alpha \$10

Beta \$10.

If Alpha REDUCE 50%:

Alpha → \$5.

Beta → \$10.

==================================================

49\. SAME-ASSET SAME-DIRECTION

==================================================

Support multiple source traders with:

same asset

same direction

while maintaining independent attribution.

Risk Engine still controls total asset exposure.

==================================================

50\. OPPOSITE-DIRECTION CONFLICT

==================================================

Existing:

BTC LONG.

Candidate:

BTC SHORT.

For future Live:

BLOCK.

Reason:

OPPOSITE_DIRECTION_CONFLICT.

Shadow may optionally simulate separately for analysis but must clearly

mark:

LIVE_INELIGIBLE_DIRECTION_CONFLICT.

==================================================

51\. SHADOW RECONCILIATION

==================================================

After every lifecycle mutation compare:

source expected behavior

Copy Relationship

Shadow position state

aggregate asset exposure

per-trader Attribution Ledger.

Detect:

ATTRIBUTION_MISMATCH

SHADOW_POSITION_MISMATCH

LIFECYCLE_MISMATCH.

Do not silently repair without audit record.

==================================================

52\. MANAGEMENT RESERVE USAGE

==================================================

Track:

AVAILABLE

PARTIALLY_USED

HIGH_USAGE

EXHAUSTED.

Reserve usage may include:

allowed INCREASE

simulated fees

simulated execution buffer

position-management needs.

Display Reserve status.

==================================================

53\. ACCEPTED / REJECTED OPPORTUNITY LEDGER

==================================================

Persist every evaluated NEW OPEN.

Accepted:

decision

sizing

reason.

Rejected:

reason code.

Reasons include:

TOO_LATE

RISK_BLOCKED

SIGNAL_UNRELIABLE

ASSET_NOT_AUTHORIZED

ASSET_RISK_CAUTION

ASSET_RISK_HIGH

ASSET_RISK_BLOCKED

CONCENTRATION_LIMIT

UNIT_TOO_SMALL

COPY_QUALITY_REJECT

OPPORTUNITY_NOT_SELECTED

DIRECTION_CONFLICT

CAPITAL_UNAVAILABLE.

==================================================

54\. COUNTERFACTUAL TRACKING

==================================================

Where technically practical:

continue observing rejected source opportunities.

Purpose:

compare later:

COPIED

vs

REJECTED.

Do NOT alter original decision retroactively.

==================================================

55\. COPY FIDELITY

==================================================

Measure Shadow replication quality.

Potential components:

source-event detection

entry timing divergence

sizing divergence

INCREASE synchronization

REDUCE synchronization

FULL_CLOSE synchronization

missed events

duplicate events

mapping consistency.

Copy Fidelity is NOT profitability.

==================================================

56\. SHADOW PERFORMANCE

==================================================

Calculate:

Gross Simulated P&L

Estimated Fees

Estimated Slippage

Net Simulated P&L

Win/Loss count

Drawdown

Position Duration

Capital Utilization

Opportunity Count

Rejected Opportunity Count

Copy Fidelity.

Clearly label:

SIMULATED.

==================================================

57\. COPYABILITY EVIDENCE UPDATE

==================================================

Use Shadow evidence to update Copyability progressively.

Possible evidence:

detection quality

event frequency

entry deterioration

lifecycle complexity

small-unit feasibility

Shadow mapping reliability

slippage sensitivity.

Do not treat Shadow evidence as Mainnet proof.

==================================================

58\. SHADOW LAB UI

==================================================

Create:

SHADOW LAB.

Show:

Authorized Trading Capital

Allocation Units

Base Unit

Auto Fallback Max

Management Reserve

Reserve Usage

Maximum Positions

AUTO Profile

Global Health

Signal

Watchdog

Asset Risk Service

Last Good Sync.

Opportunity metrics:

Detected

Eligible

Would Copy

Rejected

Too Late

Signal Unreliable

Asset Risk Blocked

Risk Blocked

Concentration Blocked

Unit Too Small.

Position metrics:

Open Shadow Positions

Mapped Traders

Asset Exposure

Trader Attribution.

Performance:

Gross Simulated P&L

Estimated Fees

Estimated Slippage

Net Simulated P&L

Drawdown

Copy Fidelity.

==================================================

59\. NEW OPPORTUNITY UI

==================================================

For eligible Shadow NEW OPEN show:

Trader

Asset

Direction

Asset Authorization

Asset Risk

Risk Coverage

Trader Score

Copyability

Copy Quality

Entry Quality

Opportunity Score

Risk Result

Base Unit

Fallback Max

Countdown.

Clearly display:

SHADOW.

==================================================

60\. TIMER FAILURE UI

==================================================

If signal becomes unreliable:

replace countdown with:

ENTRY CANCELED

SIGNAL UNRELIABLE.

If Asset Risk changes:

ENTRY CANCELED

ASSET RISK CHANGED.

Do not visually continue countdown toward execution.

==================================================

61\. SYSTEM HEALTH IN SHADOW

==================================================

Reuse Day-1 architecture.

Show:

Backend

Database

Hyperliquid WebSocket

Source Signal

Feed Freshness

Watchdog

Asset Risk

Clock Health

Reconciliation

New Risk Readiness

Last Good Sync.

If:

SAFE_MODE

or:

REQUIRES_REVIEW

block new Shadow risk simulation where required by the same reliability

policy intended for future Live.

==================================================

62\. DAY-2 ALERTS

==================================================

CRITICAL:

Shadow Ledger corruption

unresolved attribution mismatch

Decision Engine state inconsistency

critical source-state mismatch.

HIGH:

signal loss during Pending Entry

Safe Mode

reconciliation failure

Asset Risk becomes HIGH with mapped exposure.

WARNING:

TOO_LATE

UNIT_TOO_SMALL

RISK_BLOCKED

CONCENTRATION_LIMIT

RESERVE_PRESSURE

COPY_QUALITY_REJECT

ASSET_RISK_CAUTION

RISK_COVERAGE_INCOMPLETE.

INFO:

SHADOW_OPEN

AUTO_FALLBACK_SIMULATED

USER_OVERRIDE_SIMULATED

SHADOW_INCREASE

SHADOW_REDUCE

SHADOW_FULL_CLOSE.

Deduplicate incidents.

==================================================

63\. AUDIT JOURNAL

==================================================

Audit:

Trader Score

Copyability

Asset Authorization

Asset Risk

Copy Quality

Entry Quality

Opportunity Score

AUTO Profile result

Capital Allocation

Risk decision

Order Normalization

Execution Intent

Pending Entry

timer lifecycle

user override

Auto Fallback

rejection

Shadow OPEN

Shadow INCREASE

Shadow REDUCE

Shadow FULL_CLOSE

reversal

mapping

ledger mutation

reconciliation.

Persist reason codes and policy versions.

==================================================

64\. \$100 CONFIGURATION TEST

==================================================

Mandatory:

Authorized Trading Capital:

\$100.

Units:

10\.

Base Unit:

\$10.

Reserve:

\$10.

Fallback Max:

\$25.

Maximum Positions:

3\.

AUTO Profile:

BEST OPPORTUNITIES ONLY.

Validate all Day-2 workflows.

==================================================

65\. \$500 CONFIGURATION TEST

==================================================

Test:

Capital:

\$500.

Base:

\$50.

Reserve:

\$50.

Fallback Max:

\$125.

Verify same rules scale correctly.

==================================================

66\. \$1,000 CONFIGURATION TEST

==================================================

Test:

Capital:

\$1,000.

Base:

\$100.

Reserve:

\$100.

Fallback Max:

\$250.

Verify same rules.

==================================================

67\. TIMER TEST MATRIX

==================================================

Test:

user responds at 10 sec

user responds at 59 sec

no user response

source closes at 20 sec

source reverses

signal lost at 30 sec

Asset Risk changes during timer

Asset Authorization changes

database temporarily unavailable

worker restart during timer

timer expires while stale

Entry Quality becomes TOO_LATE.

Expected:

no stale execution

no duplicate execution

no lost durable timer state

correct cancellation reason.

==================================================

68\. ASSET RISK TEST MATRIX

==================================================

Test:

LIVE_ELIGIBLE + RISK_NORMAL

→ Shadow candidate proceeds.

SHADOW_ONLY + RISK_NORMAL

→ Shadow allowed

→ future Live ineligible.

LIVE_ELIGIBLE + RISK_CAUTION

→ Shadow observation allowed

→ unattended Live-style fallback blocked.

High Trader Score + RISK_HIGH

→ Live-style OPEN blocked.

Highest Opportunity Score + RISK_BLOCKED

→ Live-style OPEN blocked.

Existing Shadow position becomes RISK_HIGH:

INCREASE blocked

REDUCE allowed

FULL_CLOSE allowed.

Duplicate Asset Risk warning:

one effective incident.

==================================================

69\. POST-ENTRY TEST MATRIX

==================================================

For mapped Shadow position test:

INCREASE

REDUCE

FULL_CLOSE

REVERSAL.

Verify:

no 60-sec timer

correct Asset Risk treatment

correct attribution

correct reconciliation.

==================================================

70\. SAME-ASSET ATTRIBUTION TEST

==================================================

Alpha:

BTC LONG.

Beta:

BTC LONG.

Verify independent attribution.

Alpha REDUCE 50%:

Beta unchanged.

Alpha FULL_CLOSE:

Beta remains.

Then introduce:

Gamma BTC SHORT.

Expected:

future Live conflict:

OPPOSITE_DIRECTION_CONFLICT.

==================================================

71\. STATE-RECOVERY TEST

==================================================

During Shadow lifecycle:

interrupt source signal.

Expected:

Pending Entry canceled

new Shadow risk blocked

Day-1 recovery/backfill runs

current source state established

existing mapped REDUCE/CLOSE behavior reconstructed

no missed OPEN/INCREASE blindly replayed.

==================================================

72\. WORKER RESTART TEST

==================================================

Restart backend with:

open Shadow position

active mapping

active Pending Entry.

Expected:

load durable state

no duplicate position

mapping retained

ledger retained

timer safely re-evaluated.

If timer safety uncertain:

cancel.

==================================================

73\. DATABASE FAILURE TEST

==================================================

Temporarily lose PostgreSQL during:

Pending Entry

or:

open Shadow lifecycle.

Expected:

new simulated risk blocked as required

no critical state trusted only in memory

restore DB

reload

reconcile

resume only after consistency.

==================================================

74\. DAY-1 REGRESSION TEST

==================================================

After Prompt 3 implementation confirm Day-1 controls still PASS:

Top 100

Follow

Unfollow

Watchlist

Source Lifecycle

Asset Registry

Asset Risk

Feed Freshness

Watchdog

Recovery

False-Green Protection

Health Endpoints

Alert Deduplication.

If a Day-1 critical control regressed:

Prompt 4 = NO_GO.

==================================================

75\. EVIDENCE-FIRST REQUIREMENT

==================================================

Do NOT mark critical requirement PASS merely because code exists.

Allowed:

PASS

PARTIAL

FAIL

UNVERIFIED

DESIGNED_NOT_IMPLEMENTED

NOT_APPLICABLE.

For critical operational functions provide:

runtime evidence

or:

controlled-test evidence

where technically possible.

For each critical requirement provide:

CONTROL

STATUS

EVIDENCE LEVEL

CONCRETE EVIDENCE

COMPONENT

TEST

EXPECTED

ACTUAL

GAP

RISK

BLOCKS PROMPT 4:

YES / NO.

Evidence levels:

LEVEL 0:

claim only.

LEVEL 1:

design/configuration.

LEVEL 2:

implementation.

LEVEL 3:

runtime.

LEVEL 4:

controlled failure test.

Critical operational PASS should normally require:

LEVEL 3

or:

LEVEL 4.

==================================================

76\. PROOF OF SHADOW ISOLATION

==================================================

Provide concrete evidence that:

Shadow decisions exist

Shadow positions exist

but:

NO Hyperliquid order endpoint is invoked

NO Agent Wallet signing occurs

NO Testnet order exists

NO Mainnet order exists

NO funds move.

This proof is mandatory.

==================================================

77\. DAY-2 ACCEPTANCE GATE

==================================================

Prompt 4 cannot receive GO because:

Shadow UI looks correct

or:

one simulated trade works.

GO requires concrete evidence that:

Shared Decision Engine is operational

Decision versions persist

Execution Intents persist

Capital Engine works

10-unit model works

Base Unit works

Reserve works

Fallback cap works

\$100 configuration works

\$500 configuration works

\$1,000 configuration works

Trader Score operates honestly

Copyability remains evidence-based

Asset Authorization Gate works

Asset Risk Gate works

Risk Coverage remains visible

hard Asset Risk blockers win

Copy Quality works

Entry Quality works

Opportunity Score works

AUTO Profiles work

Risk Engine deterministic

Order Normalization works

Unit-too-small behavior safe

Pending Entry durable

60-sec timer durable

T+60 revalidation works

user override works

signal-loss cancellation works

Asset-Risk-change cancellation works

source-close cancellation works

TOO_LATE cancellation works

Auto Fallback is bounded

Shadow Executor isolated

Shadow OPEN works

Shadow INCREASE works

Shadow REDUCE works

Shadow FULL_CLOSE works

Shadow REVERSAL works

Position Mapping durable

Attribution Ledger correct

same-asset attribution correct

opposite-direction conflict correct

Shadow Reconciliation works

Accepted/Rejected Ledger works

Copy Fidelity measured

Shadow Performance calculated

Day-1 recovery still works

restart recovery works

database-failure protection works

Day-1 critical controls remain PASS

no financial execution occurred.

==================================================

78\. CRITICAL NO-GO CONDITIONS

==================================================

PROMPT 4 READINESS = NO_GO

if:

Shadow can invoke Hyperliquid trading endpoint

any Agent Wallet signer activated

Testnet order submitted

Mainnet order submitted

funds moved

Decision Engine differs from future Testnet/Mainnet design

critical decisions not versioned

Fallback may exceed configured maximum

user override bypasses Risk Engine

RISK_UNKNOWN treated as RISK_NORMAL automatically

Asset hard blocker overridden by Trader Score/Opportunity Score

Asset Risk prevents REDUCE/FULL_CLOSE

timer depends on frontend

stale signal can execute fallback

canceled timer can revive silently

worker restart duplicates Shadow position

ledger attribution corrupt

same source event creates duplicate Shadow effects

same-asset traders cannot be independently attributed

source FULL_CLOSE leaves mapped Shadow exposure

Risk Engine incorrectly blocks risk-reducing lifecycle

Day-1 recovery regressed

system can show false HEALTHY state

database failure permits unsafe state continuation.

==================================================

79\. DAY-2 REPORT

==================================================

Return:

IMPLEMENTATION STATUS

TEST STATUS

MASTER CONSISTENCY

DAY-1 REGRESSION STATUS

SHARED DECISION ENGINE

DECISION ENGINE VERSION

EXECUTION INTENT

POLICY VERSIONING

AUTHORIZED TRADING CAPITAL

10-UNIT MODEL

CUSTOM UNITS

BASE UNIT

MANAGEMENT RESERVE

AUTO FALLBACK

\$100 CONFIGURATION TEST

\$500 CONFIGURATION TEST

\$1,000 CONFIGURATION TEST

TRADER SCORE

COPYABILITY

COPYABILITY PENDING DATA

ASSET AUTHORIZATION GATE

ASSET RISK GATE

ASSET RISK COVERAGE

HARD-BLOCKER TEST

RISK-CHANGE-DURING-TIMER TEST

COPY QUALITY

ENTRY QUALITY

OPPORTUNITY SCORE

AUTO PROFILE

RISK ENGINE

ORDER NORMALIZATION

UNIT_TOO_SMALL TEST

PENDING ENTRY

60-SECOND TIMER

USER OVERRIDE

T+60 REVALIDATION

SIGNAL-LOSS CANCELLATION

ASSET-RISK CANCELLATION

SOURCE-CLOSE CANCELLATION

TOO_LATE CANCELLATION

SHADOW EXECUTOR ISOLATION

SHADOW OPEN

SHADOW INCREASE

SHADOW REDUCE

SHADOW FULL_CLOSE

SHADOW REVERSAL

POSITION MAPPING

ATTRIBUTION LEDGER

SAME-ASSET ATTRIBUTION

OPPOSITE-DIRECTION TEST

SHADOW RECONCILIATION

ACCEPTED/REJECTED LEDGER

COUNTERFACTUAL TRACKING

COPY FIDELITY

SHADOW PERFORMANCE

STATE RECOVERY TEST

WORKER RESTART TEST

DATABASE FAILURE TEST

FALSE-GREEN REGRESSION

ALERT SYSTEM

AUDIT JOURNAL

PROOF OF NO HYPERLIQUID ORDER SUBMISSION

PROOF OF NO TESTNET EXECUTION

PROOF OF NO MAINNET EXECUTION

PROOF OF NO FUNDS MOVED

FAILED ITEMS

PARTIAL ITEMS

UNVERIFIED ITEMS

DESIGNED_NOT_IMPLEMENTED ITEMS

BLOCKERS

SECURITY RISKS

CAPITAL RISKS

DECISION RISKS

ASSET RISKS

DATA-COVERAGE RISKS

RECOMMENDED FIXES.

==================================================

80\. EVIDENCE SUMMARY

==================================================

Return:

TOTAL CRITICAL CONTROLS

PASS

PARTIAL

FAIL

UNVERIFIED

DESIGNED_NOT_IMPLEMENTED

NOT_APPLICABLE.

Also:

LEVEL 4 EVIDENCE COUNT

LEVEL 3 EVIDENCE COUNT

LEVEL 2 EVIDENCE COUNT

LEVEL 1 EVIDENCE COUNT

LEVEL 0 CLAIM-ONLY COUNT.

Critical UNVERIFIED controls are not PASS.

==================================================

81\. FINAL VERDICT

==================================================

Return:

DAY-2 COMPLIANCE:

XX%.

Explain calculation.

Then exactly one:

PROMPT 4 READINESS = GO

PROMPT 4 READINESS = CONDITIONAL_GO

PROMPT 4 READINESS = NO_GO.

GO requires:

NO critical FAIL

NO critical UNVERIFIED

NO security boundary violation

Shadow isolation proven

no exchange execution

no funds moved

all critical Day-2 operational behavior supported by concrete evidence.

If not GO:

for every blocker return:

BLOCKER

WHY

EXACT REQUIRED CORRECTION

REQUIRED RETEST

REQUIRED EVIDENCE.

Then STOP.

Do NOT:

repair automatically

start Prompt 4

create Testnet Agent Wallet order

enable Mainnet

move funds

withdraw funds.
