
PROMPT 5/6 — SMALL MAINNET FINAL
$100 Real-Capital Validation + Zero-Click + Capital Protection + Evidence Gate
PROJECT
FomoCopy V1
PROMPT
5 / 6
PHASE
SMALL MAINNET VALIDATION
MODULE
$100 REAL-CAPITAL VALIDATION
+ MAINNET ENVIRONMENT
+ ZERO-CLICK EXECUTION
+ CAPITAL PROTECTION
+ ASSET RISK
+ SIGNAL RECOVERY
+ EXIT SAFETY
+ TRADING STABILITY
+ PROMPT-6 READINESS
+ EVIDENCE GATE
==================================================
0. HARD PREREQUISITE
==================================================
Do NOT execute Prompt 5 unless the independent Prompt-4 Audit returned:
PROMPT 5 READINESS = GO.
CONDITIONAL_GO is NOT sufficient.
Before any real-money action verify:
CRITICAL FAIL = 0
CRITICAL UNVERIFIED = 0
MAINNET SIGNER ACTIVE from Prompt 4 = NO
MAINNET ORDER COUNT from Prompt 4 = 0
MAINNET FILL COUNT from Prompt 4 = 0
REAL FUNDS MOVED during Prompt 4 = NO
USER'S $100 TOUCHED during Prompt 4 = NO.
Prompt 1 Master remains authoritative.
==================================================
1. PURPOSE
==================================================
Validate FomoCopy with SMALL REAL CAPITAL.
INITIAL USER INTENDED CAPITAL:
$100.
The objective is NOT:
maximize profits
maximize frequency
recover infrastructure costs
increase leverage
scale capital quickly.
The objectives are:
protect capital
validate real execution
validate real fills
validate real fees
validate real slippage
validate real latency
validate exits
validate signal recovery
validate idempotency
validate actual account reconciliation
validate attribution
validate human emergency controls
prepare safe withdrawal testing.
==================================================
2. IMPORTANT CAPITAL RULE
==================================================
Prompt 5 must NOT automatically transfer or assume custody of the
user's $100 merely because Prompt 5 started.
Keep separate:
MAINNET INFRASTRUCTURE READY
MAINNET ACCOUNT FUNDED
MAINNET LIVE AUTHORIZED.
These are THREE separate states.
Funding occurs only through explicit user action.
Live Auto authorization occurs only through a separate explicit user
action after funding and readiness verification.
==================================================
3. MAINNET ACTIVATION STATES
==================================================
Use:
MAINNET_DISABLED
MAINNET_INFRASTRUCTURE_READY
AWAITING_USER_FUNDING
MAINNET_FUNDED
AWAITING_LIVE_AUTHORIZATION
MAINNET_LIVE_AUTHORIZED
MAINNET_NEW_RISK_PAUSED
MAINNET_SAFE_MODE
MAINNET_STOPPED.
Do not skip states silently.
==================================================
4. CROSS-PROMPT CONSISTENCY
==================================================
Reuse all validated architecture from Prompts 1-4.
Do NOT rebuild:
Nansen Discovery
Top 100
Follow
Watchlist
source normalization
Decision Engine
Trader Score
Copyability
Asset Registry
Asset Authorization
Asset Risk
Copy Quality
Entry Quality
Opportunity Score
Capital Engine
Risk Engine
Order Normalization
60-second timer
Signal Continuity
Watchdog
Rate Limit Manager
Position Mapping
Attribution Ledger
Idempotency
Exit State Machine
Health System
Alert System
Audit System.
If Mainnet reveals a shared-engine defect:
STOP NEW RISK.
Fix the SHARED component.
Then rerun:
Shadow regression
Testnet regression
before Mainnet resumes.
==================================================
5. SAME DECISION ENGINE
==================================================
Do NOT create:
MAINNET STRATEGY.
Reuse:
SOURCE EVENT
→ SOURCE STATE NORMALIZATION
→ TRADER AUTHORIZATION
→ TRADER SCORE
→ COPYABILITY
→ ASSET AUTHORIZATION
→ ASSET RISK
→ COPY QUALITY
→ ENTRY QUALITY
→ OPPORTUNITY SCORE
→ AUTO PROFILE
→ CAPITAL ALLOCATION
→ RISK ENGINE
→ ORDER NORMALIZATION
→ EXECUTION INTENT.
Only Execution Adapter changes:
TESTNET
→ MAINNET.
==================================================
6. MAINNET ENVIRONMENT ISOLATION
==================================================
Create explicit:
environment = MAINNET.
Use separate:
endpoint configuration
Agent Wallet
private signing material
Nonce state
execution locks
database execution environment
order records
fill records
audit identity.
Never reuse Testnet credentials.
==================================================
7. MAINNET UI WARNING
==================================================
All real-money execution screens prominently display:
MAINNET
REAL MONEY.
Do not permit ambiguity with Shadow or Testnet.
==================================================
8. MAINNET ACCOUNT IDENTITY
==================================================
Account reads use:
actual Mainnet master/subaccount public address.
Signing uses:
dedicated Mainnet API/Agent Wallet.
Never use Agent Wallet address as account identity.
==================================================
9. MAINNET AGENT WALLET
==================================================
Create dedicated Mainnet Agent Wallet only after:
Mainnet infrastructure readiness has passed required checks.
Private signing material:
server-side only.
Never expose to:
Base44
browser
client logs
audit payload
frontend storage.
==================================================
10. TESTNET / MAINNET ISOLATION
==================================================
Prove separate:
Agent Wallet
endpoint
environment variables
Nonce state
execution lock namespace
order IDs
database environment identifiers.
A TESTNET intent must never route MAINNET.
A MAINNET intent must never route TESTNET.
==================================================
11. WITHDRAWAL PERMISSION SEPARATION
==================================================
Mainnet Trading Agent may perform authorized:
OPEN
INCREASE
REDUCE
FULL_CLOSE.
Trading Agent must not autonomously:
withdraw
change owner wallet
change beneficiary
send arbitrary crypto transfer
initiate off-ramp.
Prompt 6 owns withdrawal workflows.
==================================================
12. CLOCK HEALTH
==================================================
Before every signed Mainnet action:
verify Clock Health.
Unsafe Clock Health:
block:
OPEN
INCREASE.
Preserve risk-reducing execution only where technically safe.
Enter SAFE_MODE when required.
==================================================
13. MAINNET NONCE MANAGER
==================================================
Use dedicated:
MAINNET NONCE MANAGER.
Never share Testnet nonce state.
Require:
unique nonce behavior
concurrency safety
restart safety
retry safety
duplicate-action protection.
==================================================
14. EXECUTION LOCK
==================================================
Use durable Mainnet execution lock.
At most one financial worker may process one Execution Intent.
Prevent duplicate financial effects.
==================================================
15. CLIENT ORDER ID
==================================================
Use stable client-order identity tied to:
Execution Intent
environment
event
copy relationship.
Safe retry does not create a fresh financial intention.
==================================================
16. UNKNOWN MAINNET ORDER RESULT
==================================================
If:
timeout
lost response
connection failure
backend crash
uncertain exchange response
then:
ORDER_STATUS_UNKNOWN.
DO NOT RESEND BLINDLY.
Query:
order
fills
actual Mainnet account state
client order identity
Execution Intent.
Retry only after non-execution is established.
==================================================
17. JURISDICTION / ELIGIBILITY GATE
==================================================
Before enabling Mainnet trading:
verify current user/platform eligibility under current applicable
conditions.
Do NOT:
bypass geofencing
mask user location
use VPN/proxy to circumvent restrictions
use backend location to circumvent eligibility.
If eligibility cannot be established:
MAINNET_LIVE_AUTHORIZED = BLOCKED.
Return:
JURISDICTION_GATE_UNRESOLVED.
==================================================
18. INITIAL AUTHORIZED TRADING CAPITAL
==================================================
After explicit user funding and authorization:
AUTHORIZED TRADING CAPITAL:
$100.
This does NOT authorize:
more than $100
future profits automatically
future deposits automatically.
==================================================
19. INITIAL CAPITAL PROFILE
==================================================
Use:
Authorized Trading Capital:
$100.
Allocation Units:
10.
Base Unit:
$10.
Management Reserve:
$10.
Auto Fallback Maximum:
$25.
Maximum Simultaneous Positions:
3.
AUTO Profile:
BEST OPPORTUNITIES ONLY.
Initial Leverage:
prefer low leverage, 1x where technically practical.
Do not automatically increase leverage.
==================================================
20. $100 PURPOSE
==================================================
Treat $100 as:
VALIDATION CAPITAL.
Priority:
correctness
capital protection
measured execution
safe exits
reconciliation.
Do not optimize for:
maximum ROI
trade volume
infrastructure cost recovery.
==================================================
21. FUNDING READINESS SCREEN
==================================================
Before the user moves any money display:
MAINNET FUNDING READINESS.
Show:
Mainnet Environment
Jurisdiction Gate
Backend
Database
Hyperliquid Connectivity
Watchdog
Clock Health
Nonce Manager
Asset Risk Service
Reconciliation
Emergency Controls
Critical Incidents.
Only if all mandatory conditions pass:
FUNDING READINESS = READY.
Provide:
[ I WILL FUND MAINNET ].
This action does not authorize trading.
==================================================
22. POST-FUNDING VERIFICATION
==================================================
After user funding:
detect actual account balance.
Reconcile:
expected funding
actual Mainnet account equity
available balance
account state.
Do not infer funding success from frontend input.
Set:
MAINNET_FUNDED
only after actual account verification.
==================================================
23. LIVE AUTHORIZATION SCREEN
==================================================
After Mainnet funding verification display:
MAINNET
REAL MONEY
Account Equity
Authorized Trading Capital
Base Unit
Management Reserve
Auto Fallback Max
Max Positions
AUTO Profile
Leverage Policy
Live Traders
Live Assets
Global Health
Signal Health
Asset Risk
Watchdog
Clock Health
Reconciliation
Emergency Controls.
Provide:
[ KEEP MAINNET PAUSED ]
[ AUTHORIZE MAINNET LIVE AUTO ].
Require explicit user action.
==================================================
24. LIVE AUTHORIZATION BLOCKERS
==================================================
Do NOT permit Live Auto authorization while:
Global Health != HEALTHY
SAFE_MODE
REQUIRES_REVIEW
signal unreliable
database unhealthy
Watchdog unhealthy
Clock Health unsafe
reconciliation incomplete
ledger inconsistent
critical incident open
jurisdiction unresolved
Asset Risk Service critically unavailable
emergency controls unavailable.
==================================================
25. TRADER LIVE AUTHORIZATION
==================================================
FOLLOW remains insufficient.
Trader requires:
LIVE_ELIGIBLE
then explicit:
LIVE_AUTHORIZED.
Before approval show:
Trader Score
Copyability
Shadow Evidence
Testnet Evidence
main assets
current monitoring health
Risk flags.
==================================================
26. ASSET LIVE AUTHORIZATION
==================================================
Initial candidates:
BTC
ETH
SOL.
They are not automatically Live-authorized.
Before first Mainnet trading:
user explicitly authorizes desired asset(s).
Mainnet NEW OPEN requires:
Trader LIVE_AUTHORIZED
AND
Asset LIVE_AUTHORIZED
AND
Asset Risk = RISK_NORMAL.
==================================================
27. ALL OTHER ASSETS
==================================================
Default:
SHADOW_ONLY.
A Live-authorized trader trading another coin does NOT authorize a
Mainnet trade.
Example:
Alpha = LIVE_AUTHORIZED.
Alpha opens XYZ.
XYZ = SHADOW_ONLY.
Result:
NO Mainnet NEW OPEN.
==================================================
28. MAINNET ASSET RISK
==================================================
Immediately before every NEW OPEN:
refresh Asset Risk.
If:
RISK_UNKNOWN
RISK_CAUTION
RISK_HIGH
RISK_BLOCKED
then normal unattended Mainnet OPEN is:
BLOCKED
under conservative V1 policy.
RISK_NORMAL is required.
==================================================
29. ASSET RISK DETERIORATION
==================================================
If existing position's asset becomes:
RISK_HIGH
or:
RISK_BLOCKED
then:
NEW OPEN BLOCKED
INCREASE BLOCKED
REDUCE ENABLED
FULL_CLOSE ENABLED
RECOVERY_CLOSE ENABLED
RECONCILIATION ENABLED.
Do NOT automatically freeze the existing position.
==================================================
30. MAINNET NEW OPEN
==================================================
Eligible NEW OPEN:
Shared Decision Engine
→ PENDING_ENTRY
→ durable 60-second optional sizing window.
User may:
select Base Unit
select allowed Custom Amount
EXECUTE NOW
or:
do nothing.
==================================================
31. T+60 FINAL REVALIDATION
==================================================
Before real Auto Fallback refresh:
source position
source direction
signal
feed freshness
market state
Asset Authorization
Asset Risk
Risk Coverage if relevant
Entry Quality
TOO_LATE condition
available capital
asset exposure
portfolio exposure
Risk Engine
Order Normalization
Clock Health
Mainnet environment
account state.
Only if ALL required controls pass:
execute Mainnet Auto Fallback.
==================================================
32. AUTO FALLBACK LIMIT
==================================================
For $100 capital:
absolute default unattended maximum:
$25 notional.
Actual:
MIN(
$25,
available trading capacity,
asset exposure allowance,
portfolio allowance,
concentration allowance,
Risk Engine maximum
).
May use less.
Never automatically use more.
==================================================
33. SIGNAL LOSS DURING TIMER
==================================================
Cancel:
CANCELED_SIGNAL_UNRELIABLE.
No Mainnet OPEN.
Old timer does not revive.
==================================================
34. ASSET CHANGE DURING TIMER
==================================================
Asset Risk deterioration:
CANCELED_ASSET_RISK_CHANGED.
Asset authorization invalid:
CANCELED_ASSET_NOT_AUTHORIZED.
==================================================
35. SOURCE CHANGE DURING TIMER
==================================================
Source closed:
CANCELED_SOURCE_CLOSED.
Source reversed/materially changed:
CANCELED_SOURCE_CHANGED.
TOO_LATE:
CANCELED_TOO_LATE.
Risk block:
CANCELED_RISK.
==================================================
36. MAINNET OPEN
==================================================
Before signed OPEN:
environment = MAINNET
execution lock acquired
Intent current
account state fresh
Asset Risk current
Risk current
order normalized
Clock Health safe
Nonce valid.
Then:
sign server-side
submit once
monitor
retrieve fills
retrieve actual position
reconcile.
Only then:
OPEN_CONFIRMED.
==================================================
37. PARTIAL OPEN
==================================================
If partial:
OPEN_PARTIALLY_FILLED.
Ledger uses:
actual fill.
Do not blindly chase remaining quantity.
Apply conservative deterministic policy.
==================================================
38. POST-ENTRY RULE
==================================================
After OPEN_CONFIRMED:
NO 60-second delay on mapped lifecycle.
==================================================
39. MAINNET INCREASE
==================================================
SOURCE INCREASE:
NO timer
NO Copy Quality
NO Opportunity Score.
Require:
mapping
Asset Risk permits increase
capital
Reserve
Risk
Order Normalization
Clock Health
execution lock
Nonce
submission
fills
reconciliation.
==================================================
40. MAINNET REDUCE
==================================================
SOURCE REDUCE:
NO timer
NO user approval
NO Copy Quality
NO Opportunity Score.
Use actual mapped attribution.
Risk-reducing reduction receives execution priority.
==================================================
41. MAINNET FULL_CLOSE
==================================================
SOURCE FULL_CLOSE:
NO timer
NO user approval
highest execution priority.
Use actual residual mapped exposure.
States:
EXIT_REQUESTED
EXIT_PARTIALLY_FILLED
EXIT_PENDING
EXIT_RECONCILING
CLOSED_CONFIRMED
EXIT_FAILED_CRITICAL.
Never show CLOSED before actual reconciliation.
==================================================
42. PARTIAL EXIT
==================================================
If exit partially filled:
identify actual residual exposure.
Continue according to deterministic exit policy.
If unresolved:
EXIT_PENDING
or:
EXIT_FAILED_CRITICAL.
Block new risk where required.
==================================================
43. REVERSAL
==================================================
Source reversal:
FULL_CLOSE current side first.
Then:
confirm actual close
reconcile.
Only then:
opposite side becomes fresh NEW OPEN.
Full current Decision Engine applies.
==================================================
44. SAME-ASSET ATTRIBUTION
==================================================
Support independent attribution for same-direction sources.
Example:
Alpha BTC LONG
Beta BTC LONG.
Actual account position may aggregate exposure.
Ledger remains independently attributed.
==================================================
45. OPPOSITE-DIRECTION CONFLICT
==================================================
MVP:
ONE ACTIVE DIRECTION PER ASSET.
Existing copied BTC LONG
+
new BTC SHORT candidate
=
BLOCK Mainnet New Open.
==================================================
46. MAINNET RECONCILIATION
==================================================
After each financial action compare:
Execution Intent
order
fills
actual account position
Copy Relationship
Attribution Ledger.
Detect:
ORDER_MISMATCH
POSITION_MISMATCH
ATTRIBUTION_MISMATCH
LIFECYCLE_MISMATCH.
No silent mismatch.
==================================================
47. SIGNAL CONTINUITY
==================================================
Use exact validated Testnet health/recovery architecture.
Mainnet must NOT use looser rules.
Monitor:
Hyperliquid feed freshness
source state
market state
user account state
database
worker heartbeat
Watchdog
Clock Health
reconciliation.
==================================================
48. SIGNAL FAILURE
==================================================
On reliability loss:
BLOCK:
NEW OPEN
Pending Auto Fallback
INCREASE.
Preserve where safe:
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
reconciliation.
==================================================
49. MISSED REDUCE RECOVERY
==================================================
After backfill/current-state reconstruction:
if source reduced during outage:
determine current verified source state
determine mapped actual exposure
calculate state-convergent risk reduction
execute required reduction
reconcile.
==================================================
50. MISSED FULL_CLOSE RECOVERY
==================================================
If:
SOURCE CURRENT STATE = CLOSED
and:
MAPPED MAINNET EXPOSURE = OPEN
then:
block new risk
verify source closure
initiate RECOVERY_CLOSE
monitor fill
reconcile
confirm zero mapped exposure.
Generate CRITICAL alert.
==================================================
51. MISSED OPEN / INCREASE
==================================================
Never blindly replay missed:
OPEN
INCREASE.
Current source exposure may create new exposure only through a fresh
NEW OPEN evaluation.
==================================================
52. ZOMBIE CONNECTION
==================================================
Socket technically open
+
required data stale
!=
HEALTHY.
Apply validated health transitions.
==================================================
53. WATCHDOG
==================================================
Use:
ONE ACTIVE MAINNET FINANCIAL WORKER
+
PASSIVE WATCHDOG.
No duplicate authoritative workers.
==================================================
54. DATABASE FAILURE
==================================================
PostgreSQL unavailable:
block new risk.
Do not continue unsafe memory-only financial state mutation.
Restore:
database
→ durable state
→ actual account state
→ source state
→ reconciliation
→ resume only after consistency.
==================================================
55. BACKEND RESTART
==================================================
On restart load:
Execution Intents
mappings
ledger
pending orders
pending exits
Pending Entries
checkpoints.
Then:
retrieve actual account
retrieve source state
backfill
reconcile.
New risk resumes only after consistency.
==================================================
56. RATE LIMIT PROTECTION
==================================================
Maintain:
P0:
FULL_CLOSE
REDUCE
reconciliation
execution confirmation.
P1:
OPEN
INCREASE
source events.
P2:
market/account/Asset Risk current data.
P3:
analytics
Nansen refresh
charts.
Exit safety has priority over analytics.
==================================================
57. STOP NEW RISK
==================================================
Provide prominent:
STOP NEW RISK.
Blocks:
OPEN
INCREASE.
Continues:
monitoring
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
reconciliation.
==================================================
58. CLOSE & STOP TRADER
==================================================
Provide:
CLOSE & STOP TRADER.
Process:
block trader new risk
identify actual mapped exposure
close
monitor
reconcile
then mark stopped.
==================================================
59. CLOSE ALL COPIED POSITIONS
==================================================
Provide:
CLOSE ALL COPIED POSITIONS.
Require elevated confirmation.
Execute using:
actual account state
locks
idempotency
fill monitoring
reconciliation.
Button press does NOT equal completion.
==================================================
60. MAINNET DASHBOARD
==================================================
Display:
MAINNET
REAL MONEY
GLOBAL STATUS
LIVE AUTO STATUS
Authorized Trading Capital
Account Equity
Available Trading Capacity
Base Unit
Fallback Max
Management Reserve
Reserve Usage
Open Exposure
Open Positions
Realized P&L
Unrealized P&L
Trading Fees
Funding
Measured Slippage
Signal
Backend
Database
Watchdog
Clock Health
Asset Risk
Reconciliation
New Risk
Last Good Sync
Critical Alerts.
==================================================
61. REAL COST TRACKING
==================================================
Measure:
real trading fees
funding where applicable
real execution slippage.
Keep separate:
TRADING P&L
from:
SYSTEM OPERATING COST.
Infrastructure such as Base44/Nansen/backend is not an individual trade
fee.
==================================================
62. MAINNET EVIDENCE
==================================================
Collect:
real entry latency
real exit latency
real fill quality
real slippage
real fees
order rejection
position-size feasibility
source/copy divergence
exit synchronization
Copy Fidelity.
Label:
MAINNET_EVIDENCE.
Do not overwrite Shadow/Testnet evidence.
==================================================
63. CAPITAL DOES NOT AUTO-SCALE
==================================================
Example:
Account Equity grows to:
$150.
Authorized Trading Capital remains:
$100
until explicit user change.
No automatic compounding authorization.
==================================================
64. CAPITAL SCALE-UP
==================================================
Future capital change requires explicit action.
Before change show:
current authorized capital
proposed authorized capital
current Base Unit
future Base Unit
current Reserve
future Reserve
current exposure
open positions.
Never resize existing positions automatically.
==================================================
65. WITHDRAWAL PREPARATION
==================================================
Expose required account state for Prompt 6:
Account Equity
Authorized Trading Capital
Available Trading Capacity
Available Balance
Open Exposure
Used Margin
Management Reserve
Pending Orders
Position obligations
Reconciliation Status.
Do NOT execute withdrawal during Prompt 5.
==================================================
66. WITHDRAWAL READINESS PRINCIPLE
==================================================
Prompt 6A real owner-wallet withdrawal does NOT need months of trading.
It requires:
reliable account state
verified owner wallet
reliable Safe Withdrawable calculation
no unresolved balance-affecting order
current reconciliation
consistent ledger.
==================================================
67. TRADING STABILITY
==================================================
Do NOT label Mainnet:
STABLE
after one successful trade.
Require enough real evidence to determine:
OPEN reliability
INCREASE behavior where observed/tested
REDUCE reliability
FULL_CLOSE reliability
mapping
ledger
fees
slippage
signal stability
recovery reliability
no duplicate execution
no unresolved mismatch.
If insufficient evidence:
CONDITIONALLY_STABLE
or:
UNSTABLE.
Do not fabricate market activity to produce evidence.
==================================================
68. MAINNET ALERTS
==================================================
CRITICAL:
EXIT_FAILED
MISSED_SOURCE_EXIT_WITH_OPEN_EXPOSURE
UNRESOLVED_POSITION_MISMATCH
DUPLICATE_EXECUTION
DATABASE_FAILURE_WITH_OPEN_POSITION
NONCE_STATE_UNRELIABLE
SECURITY_EVENT.
HIGH:
SIGNAL_LOST
SAFE_MODE
RECONNECT_FAILED
PARTIAL_EXIT
EXIT_PENDING
ASSET_RISK_HIGH.
WARNING:
TOO_LATE
UNIT_TOO_SMALL
RISK_BLOCK
CONCENTRATION_LIMIT
RESERVE_PRESSURE
RISK_COVERAGE_INCOMPLETE.
INFO:
MAINNET_OPEN_CONFIRMED
AUTO_FALLBACK_USED
USER_OVERRIDE_USED
INCREASE_MIRRORED
REDUCE_MIRRORED
FULL_CLOSE_CONFIRMED
RECOVERY_COMPLETE.
==================================================
69. OFFLINE SESSION REPORT
==================================================
After user returns show:
offline duration
real opportunities
Auto Fallback entries
custom entries
skipped entries
INCREASE
REDUCE
FULL_CLOSE
recovery actions
Safe Mode events
signal interruptions
Asset Risk events
Realized P&L
Unrealized P&L
unresolved incidents.
==================================================
70. FIRST MAINNET CAPITAL PROTECTION
==================================================
For initial $100 validation:
do NOT widen rules because too few trades occur.
If no eligible:
authorized trader
+
authorized asset
+
RISK_NORMAL
+
Best Opportunity
exists:
DO NOTHING.
No-trade is a valid result.
==================================================
71. EVIDENCE-FIRST REQUIREMENT
==================================================
For every critical real-money requirement use:
PASS
PARTIAL
FAIL
UNVERIFIED
NOT_APPLICABLE.
Evidence levels:
LEVEL 0 claim
LEVEL 1 design/config
LEVEL 2 implementation
LEVEL 3 runtime
LEVEL 4 controlled test/failure evidence.
Critical Mainnet functions normally require:
LEVEL 3
and where safely possible:
LEVEL 4.
Do NOT expose secret material.
==================================================
72. MAINNET SAFETY REGRESSION
==================================================
If Mainnet requires material changes to:
Decision Engine
Risk Engine
Asset Risk
Order Normalization
Signal Recovery
Mapping
Ledger
Nonce Manager
Idempotency
Exit Engine
then:
STOP NEW RISK
rerun relevant Shadow tests
rerun relevant Testnet tests.
Resume only after PASS.
==================================================
73. PROMPT 5 ACCEPTANCE
==================================================
Mainnet validation requires evidence that:
$100 authorization respected
$10 Base Unit respected
$10 Reserve respected
$25 fallback cap respected
3-position limit respected
Best Opportunities Only respected
Trader authorization enforced
Asset authorization enforced
Asset Risk enforced
60-second timer works
T+60 revalidation works
OPEN works
partial OPEN safe
INCREASE works
REDUCE works
FULL_CLOSE works
partial exit safe
REVERSAL safe
mapping correct
ledger correct
fees measured
slippage measured
signal recovery works
missed REDUCE recovery works
missed FULL_CLOSE recovery works
Watchdog works
Clock safety works
Nonce Manager works
idempotency works
unknown orders reconcile
Safe Mode works
STOP NEW RISK works
CLOSE & STOP works
CLOSE ALL works
no critical unresolved mismatch.
==================================================
74. MAINNET STOP CONDITIONS
==================================================
Set:
MAINNET_STATUS = STOPPED
or preserve safe exit/recovery-only state if:
duplicate financial execution
unknown order blindly retried
FULL_CLOSE unreliable
missed exit recovery fails
signal outage creates new exposure
stale Pending Entry executes
database failure allows uncontrolled execution
worker failure remains HEALTHY
zombie socket remains HEALTHY
ledger cannot reconcile actual account
Nonce Manager unreliable
Clock Health ignored
signing secret exposed
Trading Agent can withdraw
Asset hard blocker overridden
critical security incident unresolved.
Block new risk immediately.
Do NOT intentionally block necessary safe exits/reconciliation.
==================================================
75. PROMPT 6A READINESS
==================================================
Prompt 6A owner-wallet withdrawal test can become GO only when:
Mainnet account state reliable
Owner Wallet verified
Safe Withdrawable calculation available
no unresolved critical exit
no unknown balance-affecting order
Attribution Ledger consistent
Reconciliation current
Withdrawal/Trading permission separation intact.
==================================================
76. PROMPT 6B READINESS
==================================================
Provider qualification/sandbox may occur independently where:
no real funds move.
Prompt 6B does not require accumulated profit.
==================================================
77. FULL MONEY LOOP
==================================================
Remain:
NOT_YET_VALIDATED.
Prompt 5 proves:
REAL TRADING LOOP.
Prompt 6 proves:
REAL MONEY EXIT LOOP.
==================================================
78. MAINNET REPORT
==================================================
Return:
IMPLEMENTATION STATUS
MAINNET STATUS
MAINNET ACTIVATION STATE
FUNDING READINESS
FUNDING VERIFIED
LIVE AUTO AUTHORIZATION
JURISDICTION GATE
ENVIRONMENT ISOLATION
SECRET BOUNDARY
MAINNET AGENT WALLET
CLOCK HEALTH
NONCE MANAGER
EXECUTION LOCK
ORDER IDEMPOTENCY
UNKNOWN ORDER RECOVERY
AUTHORIZED TRADING CAPITAL
ACCOUNT EQUITY
AVAILABLE TRADING CAPACITY
BASE UNIT
MANAGEMENT RESERVE
AUTO FALLBACK MAX
MAX POSITIONS
AUTO PROFILE
LEVERAGE POLICY
LIVE_AUTHORIZED TRADERS
LIVE_AUTHORIZED ASSETS
ASSET RISK STATUS
REAL TRADES COMPLETED
OPEN POSITIONS
GROSS REALIZED P&L
UNREALIZED P&L
TRADING FEES
FUNDING
MEASURED SLIPPAGE
NET TRADING P&L
REAL ENTRY LATENCY
REAL EXIT LATENCY
COPY FIDELITY
MAINNET COPYABILITY EVIDENCE
OPEN STATUS
PARTIAL OPEN STATUS
INCREASE STATUS
REDUCE STATUS
FULL_CLOSE STATUS
PARTIAL EXIT STATUS
REVERSAL STATUS
POSITION MAPPING
ATTRIBUTION LEDGER
RECONCILIATION
SIGNAL INTERRUPTIONS
RECOVERY TIME
SAFE MODE EVENTS
MISSED REDUCE RECOVERIES
MISSED FULL_CLOSE RECOVERIES
WATCHDOG
ZOMBIE DETECTION
FALSE-GREEN PROTECTION
DATABASE HEALTH
BACKEND HEALTH
STOP NEW RISK
CLOSE & STOP TRADER
CLOSE ALL
CRITICAL ALERTS
HIGH ALERTS
UNRESOLVED INCIDENTS
FAILED ITEMS
PARTIAL ITEMS
UNVERIFIED ITEMS
BLOCKERS
SECURITY RISKS
CAPITAL RISKS
EXECUTION RISKS
SIGNAL RISKS
ASSET RISKS.
==================================================
79. TRADING STABILITY VERDICT
==================================================
Return exactly one:
TRADING STABILITY = STABLE
TRADING STABILITY = CONDITIONALLY_STABLE
TRADING STABILITY = UNSTABLE.
Explain evidence.
==================================================
80. PROMPT 6 READINESS
==================================================
Return separately:
PROMPT 6A OWNER-WALLET READINESS =
GO / CONDITIONAL_GO / NO_GO.
PROMPT 6B PROVIDER-SANDBOX READINESS =
GO / CONDITIONAL_GO / NO_GO.
PROMPT 6C REAL-XAF READINESS =
NOT_YET_READY
until Prompt 6A and 6B complete successfully.
==================================================
81. FINAL STOP
==================================================
After report:
STOP.
Do NOT:
automatically increase capital
automatically withdraw
start Prompt 6
change owner wallet
activate off-ramp
send XAF payout.
