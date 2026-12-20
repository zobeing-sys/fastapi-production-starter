**PROMPT 4/6 — DAY 3 FINAL**

**Hyperliquid Testnet + Zero-Click + Execution Safety + Failure Recovery**

PROJECT
FomoCopy V1
PROMPT
4 / 6
PHASE
DAY 3
MODULE
HYPERLIQUID TESTNET EXECUTION
+ ZERO-CLICK
+ EXECUTION SAFETY
+ ASSET RISK ENFORCEMENT
+ SIGNAL FAILURE RECOVERY
+ OFFLINE AUTONOMY
+ EVIDENCE GATE

==================================================
0. PREREQUISITE
==================================================
Do NOT execute Prompt 4 unless the Prompt 3 Compliance Audit returned:
PROMPT 4 READINESS = GO.
Prompt 1 Master remains authoritative.
All validated Prompt 2 and Prompt 3 foundations must remain intact.
If Prompt 3 returned:
CONDITIONAL_GO
or:
NO_GO
STOP.
If Prompt 4 requires changing any validated shared logic:
STOP.
Return:
CONFLICT_DETECTED
affected_component
validated_behavior
Testnet_requirement
recommended_resolution.
Do NOT silently patch Testnet.

==================================================
1. PURPOSE
==================================================
Connect the SAME shared FomoCopy Decision Engine validated in Shadow to:
HYPERLIQUID TESTNET.
Prove real exchange-style execution behavior without exposing Mainnet
capital.
DAY 3 must prove:
Testnet environment isolation
Agent Wallet security
Nonce safety
Clock Health
execution locking
order idempotency
unknown-order recovery
actual Testnet OPEN
partial OPEN handling
actual Testnet INCREASE
actual Testnet REDUCE
actual Testnet FULL_CLOSE
partial exit handling
REVERSAL
Asset Risk enforcement
60-second New Open
user override
Auto Fallback
position mapping
attribution ledger
reconciliation
backend autonomy
phone-offline behavior
signal-loss handling
zombie detection
backfill
missed REDUCE recovery
missed FULL_CLOSE recovery
database-failure safety
worker-failure safety
restart recovery
Rate Limit protection
Safe Mode
Emergency Controls
Alerts
Audit evidence.

==================================================
2. HARD SAFETY BOUNDARY
==================================================
Prompt 4 MAY:
connect Hyperliquid Testnet
create/use dedicated Testnet Agent Wallet
submit Testnet orders
receive Testnet fills
maintain Testnet positions
perform Testnet failure tests.
Prompt 4 MUST NOT:
connect financial execution to Mainnet
activate Mainnet Agent Wallet
submit Mainnet order
move real Mainnet trading funds
withdraw real funds
activate production off-ramp.
MAINNET EXECUTION MUST REMAIN:
DISABLED.

==================================================
3. PRESERVE VALIDATED ARCHITECTURE
==================================================
Reuse:
Nansen
Top 100
Follow
My Traders
10-wallet Watchlist
source normalization
Asset Registry
Asset Authorization
Asset Risk
Trader Score
Copyability
Copy Quality
Entry Quality
Opportunity Score
Capital Engine
Risk Engine
Order Normalization
Pending Entry
60-second timer
Signal Continuity
Watchdog
Clock Health
Rate Limit Manager
Position Mapping
Attribution Ledger
Health system
Alerts
Audit system.
Do NOT rebuild these for Testnet.

==================================================
4. DECISION ENGINE IMMUTABILITY
==================================================
There must remain:
ONE shared Decision Engine.
Prompt 4 changes only:
SHADOW EXECUTOR
to:
TESTNET EXECUTOR.
Canonical pipeline remains unchanged.
If Testnet reveals a Decision Engine defect:
fix SHARED logic
→ rerun relevant Prompt-3 Shadow tests
→ rerun Testnet test.
Do not maintain a Testnet-only workaround.

==================================================
5. ENVIRONMENT SEPARATION
==================================================
Create explicit environment identifiers:
SHADOW
TESTNET
MAINNET.
During Prompt 4:
EXECUTION ENVIRONMENT:
TESTNET.
MAINNET:
DISABLED.
Every Testnet Execution Intent, order, fill, mapping and audit event must
contain:
environment = TESTNET.

==================================================
6. TESTNET UI
==================================================
Every execution screen must prominently display:
TESTNET
NO REAL MAINNET FUNDS.
Do not allow Testnet data to visually resemble Mainnet without
environment identification.

==================================================
7. TESTNET ACCOUNT IDENTITY
==================================================
For Testnet account reads:
use the actual Testnet master/subaccount public address.
For Testnet signing:
use dedicated Testnet API/Agent Wallet.
Do NOT use Agent Wallet address as account identity.
Persist separately:
testnet_master_address
testnet_agent_address.

==================================================
8. TESTNET AGENT WALLET
==================================================
Create/configure:
DEDICATED TESTNET AGENT WALLET.
Signing occurs:
server-side only.
Base44 must NEVER receive:
private key
seed phrase
Agent private key
raw signing material.
Do not expose secret values in logs/audit.

==================================================
9. TESTNET / MAINNET CREDENTIAL ISOLATION
==================================================
Separate:
Agent Wallet
private signing material
endpoint
environment variables
nonce state
execution locks
database environment identifiers.
Testnet execution must have:
NO TECHNICAL ROUTE
to Mainnet endpoint.

==================================================
10. API WALLET LIFECYCLE
==================================================
Do not reuse:
deregistered
expired
pruned
Agent Wallet address.
If new registration required:
use new Agent Wallet.
Persist lifecycle status without logging private material.

==================================================
11. CLOCK HEALTH
==================================================
Before signing:
verify Clock Health.
Require:
clock_health = HEALTHY
or approved safe state according to policy.
If clock reliability becomes unsafe:
block:
OPEN
INCREASE.
Preserve:
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
only where technically safe and valid.
Enter:
SAFE_MODE
when required.

==================================================
12. NONCE MANAGER
==================================================
Create dedicated:
TESTNET NONCE MANAGER.
Require:
unique nonce generation
signer-specific state
concurrency safety
restart safety
retry safety
duplicate-action protection.
Nonce Manager must not share Mainnet state.

==================================================
13. EXECUTION LOCK
==================================================
Before financially processing an Execution Intent:
acquire durable lock.
Lock using an appropriate combination of:
execution_intent_id
account
asset
copy_relationship.
Prevent two workers from submitting the same financial intent.

==================================================
14. ONE AUTHORITATIVE FINANCIAL WORKER
==================================================
Allow only:
ONE ACTIVE AUTHORITATIVE TESTNET FINANCIAL WORKER
per Testnet account.
Maintain passive Watchdog.
Use durable/distributed lock.

==================================================
15. CLIENT ORDER ID
==================================================
Create stable client-order identity for each financial Execution Intent.
Safe retry of same financial intention must preserve appropriate stable
identity.
Persist:
execution_intent_id
client_order_id
environment
event_type
source_event_id
copy_relationship
created_at.

==================================================
16. UNKNOWN ORDER RESULT
==================================================
If submission result is uncertain because of:
timeout
lost HTTP response
connection reset
worker crash
uncertain exchange response
set:
ORDER_STATUS_UNKNOWN.
DO NOT RESEND BLINDLY.
Query:
order status
fills
actual Testnet account position
client-order reference
Execution Intent.
Only retry if non-execution is confirmed.

==================================================
17. TESTNET EXECUTION INTENT
==================================================
Use exact shared Execution Intent from Prompt 3.
Set:
execution_mode = TESTNET.
Persist:
Decision Engine version
Risk Policy version
Asset Risk Policy version
Capital Policy version
Source Normalization version
environment.

==================================================
18. ASSET AUTHORIZATION ON TESTNET
==================================================
Maintain existing Asset Authorization State.
Initial preferred assets:
BTC
ETH
SOL.
Other assets remain:
SHADOW_ONLY
unless explicitly placed into controlled Testnet-validation status.
Testnet validation does NOT automatically produce:
MAINNET LIVE_AUTHORIZED.

==================================================
19. TESTNET ASSET RISK GATE
==================================================
Every Testnet NEW OPEN must pass current:
Asset Risk Gate.
Immediately before submission refresh:
market status
Asset Risk
risk coverage where critical
market/execution feasibility.
If:
RISK_HIGH
RISK_BLOCKED
or current policy disallows:
DO NOT OPEN.

==================================================
20. RISK_CAUTION
==================================================
Conservative Testnet behavior may allow controlled testing only when
explicitly intended.
But:
normal unattended Auto Fallback must remain blocked by the V1 caution
policy unless a dedicated Testnet-validation scenario explicitly
overrides it.
Any override must be:
Testnet-only
explicit
audited
never inherited by Mainnet.

==================================================
21. ASSET RISK CHANGE WHILE POSITION OPEN
==================================================
If mapped Testnet position's asset becomes:
RISK_HIGH
or:
RISK_BLOCKED
then:
NEW OPEN:
BLOCKED.
INCREASE:
BLOCKED.
REDUCE:
ENABLED.
FULL_CLOSE:
ENABLED.
RECOVERY_CLOSE:
ENABLED.
RECONCILIATION:
ENABLED.
Do not freeze exit capability.

==================================================
22. NEW OPEN FLOW
==================================================
Eligible source NEW OPEN:
shared Decision Engine
→ Asset Authorization
→ Asset Risk
→ Copy Quality
→ Entry Quality
→ Opportunity Score
→ Capital Allocation
→ Risk
→ Order Normalization
→ PENDING_ENTRY
→ durable 60-second timer.
User may:
select allowed amount
EXECUTE NOW
or:
do nothing.

==================================================
23. T+60 FINAL REVALIDATION
==================================================
At expiry refresh:
source position
source direction
Signal Health
feed freshness
market state
Asset Authorization
Asset Risk
Risk Coverage if relevant
Entry Quality
TOO_LATE
capital availability
asset exposure
portfolio exposure
Risk Engine
Order Normalization
Clock Health
environment.
Only then may Testnet Auto Fallback execute.

==================================================
24. SIGNAL LOSS DURING TIMER
==================================================
Signal becomes unreliable:
CANCELED_SIGNAL_UNRELIABLE.
No Testnet order.
Old timer never automatically revives.

==================================================
25. ASSET RISK CHANGE DURING TIMER
==================================================
Risk deteriorates beyond policy:
CANCELED_ASSET_RISK_CHANGED.
Authorization invalid:
CANCELED_ASSET_NOT_AUTHORIZED.

==================================================
26. SOURCE CHANGE DURING TIMER
==================================================
Source closes:
CANCELED_SOURCE_CLOSED.
Source changes materially/reverses:
CANCELED_SOURCE_CHANGED.
Entry becomes TOO_LATE:
CANCELED_TOO_LATE.
Risk fails:
CANCELED_RISK.

==================================================
27. TESTNET OPEN
==================================================
Before OPEN:
verify environment = TESTNET
acquire execution lock
load current Intent
refresh Risk
refresh Asset Risk
normalize order
verify Clock Health
obtain valid nonce
sign server-side
submit once.
Then:
monitor order
monitor fills
retrieve actual Testnet position
reconcile.
Only then:
OPEN_CONFIRMED.

==================================================
28. PARTIAL OPEN
==================================================
If partially filled:
OPEN_PARTIALLY_FILLED.
Persist:
requested size
filled size
remaining size
average fill
fees
actual resulting position.
Do not blindly chase remaining quantity.
Use conservative deterministic policy.
Ledger must reflect:
actual fill
not theoretical requested amount.

==================================================
29. POST-ENTRY RULE
==================================================
Once OPEN_CONFIRMED:
60-second timer is finished for that mapped position lifecycle.

==================================================
30. TESTNET INCREASE
==================================================
SOURCE INCREASE:
NO timer.
NO Copy Quality.
NO Opportunity Score.
Process:
mapping
actual attribution
desired proportional increase
Asset Risk
capital
Reserve
Risk Engine
Order Normalization
Clock Health
execution lock
nonce
sign
submit
monitor
reconcile.

==================================================
31. TESTNET REDUCE
==================================================
SOURCE REDUCE:
NO timer.
NO user approval.
NO Copy Quality.
NO Opportunity Score.
Use actual mapped attribution.
Submit proportional risk reduction.
Reconcile actual filled reduction.
New-risk blockers must not incorrectly prevent REDUCE.

==================================================
32. TESTNET FULL_CLOSE
==================================================
SOURCE FULL_CLOSE:
NO timer.
NO user approval.
HIGHEST PRIORITY.
Process:
mapped relationship
actual residual exposure
execution lock
order normalization
safe signing
submit
monitor
fill
reconcile actual Testnet account.
Use:
EXIT_REQUESTED
EXIT_PARTIALLY_FILLED
EXIT_PENDING
EXIT_RECONCILING
CLOSED_CONFIRMED
EXIT_FAILED_CRITICAL.
Never mark CLOSED because the order was merely submitted.

==================================================
33. PARTIAL EXIT
==================================================
If exit partially filled:
EXIT_PARTIALLY_FILLED.
Determine actual remaining exposure.
Continue according to deterministic safe exit policy.
If unresolved:
EXIT_PENDING
or:
EXIT_FAILED_CRITICAL.
New risk may remain blocked.

==================================================
34. REVERSAL
==================================================
Source changes direction:
first close mapped current direction.
Then:
confirm actual close
reconcile attribution.
Only after:
CLOSED_CONFIRMED
may opposite direction become:
fresh NEW OPEN.
Run complete NEW OPEN pipeline.

==================================================
35. POSITION MAPPING
==================================================
Persist:
source trader
source asset
source position
source event
copy relationship
Testnet attribution
actual Testnet account exposure
orders
fills
last mirrored event
last reconciliation
environment.
Mappings survive:
worker restart
WebSocket reconnect
Base44 closure
phone offline.

==================================================
36. SAME-ASSET ATTRIBUTION
==================================================
Example:
Alpha BTC LONG:
$10 attribution.
Beta BTC LONG:
$10 attribution.
Actual Testnet account may show combined BTC exposure.
Internal ledger remains independent.
Alpha REDUCE affects Alpha attribution.
Alpha FULL_CLOSE removes Alpha attribution.
Beta remains unless Beta changes.

==================================================
37. OPPOSITE-DIRECTION CONFLICT
==================================================
MVP rule:
ONE ACTIVE DIRECTION PER ASSET.
Existing copied BTC LONG
+
candidate BTC SHORT NEW OPEN
=
REJECT.
Reason:
OPPOSITE_DIRECTION_CONFLICT.

==================================================
38. RECONCILIATION
==================================================
After each financial action compare:
Execution Intent
submitted order
fills
actual Testnet account position
Copy Relationship
Internal Attribution Ledger.
Detect:
ORDER_MISMATCH
POSITION_MISMATCH
ATTRIBUTION_MISMATCH
LIFECYCLE_MISMATCH.
Do not silently ignore mismatch.

==================================================
39. SAFE MODE
==================================================
When execution reliability becomes uncertain:
SAFE_MODE.
Block:
NEW OPEN
Pending Auto Fallback
risk-increasing INCREASE.
Continue where technically safe:
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
reconciliation.

==================================================
40. FRONTEND-OFFLINE AUTONOMY
==================================================
MANDATORY TEST.
Activate authorized Testnet AUTO operation.
Then:
close Base44
close browser
disconnect phone.
Backend must continue:
source monitoring
feed health
60-second timers
Auto Fallback
Testnet OPEN
INCREASE
REDUCE
FULL_CLOSE
reconciliation
Watchdog
alerts
audit.
Reopen Base44 later.
UI must reconstruct backend truth.

==================================================
41. PHONE-OFFLINE EXIT SAFETY
==================================================
Phone connectivity must NEVER be required for:
REDUCE
FULL_CLOSE
RECOVERY_CLOSE.
Test explicitly.

==================================================
42. SHORT SIGNAL INTERRUPTION
==================================================
Interrupt relevant Hyperliquid WebSocket approximately:
5 seconds.
Expected:
detected
health changes appropriately
no duplicate execution
reconnect
reconcile
RECOVERED.

==================================================
43. PROLONGED SIGNAL INTERRUPTION
==================================================
Interrupt approximately:
30-60 seconds.
Expected:
SUSPECTED_STALE
→ DEGRADED
→ SAFE_MODE
→ RECONNECTING
→ BACKFILLING
→ RECONCILING
→ RECOVERED.
During uncertainty:
OPEN blocked
INCREASE blocked
Pending Auto Fallback canceled.

==================================================
44. MISSED REDUCE RECOVERY
==================================================
During outage:
source REDUCE occurs.
After recovery:
snapshot/backfill/current state identifies reduction
current verified source state established
mapped Testnet attribution compared
necessary risk reduction calculated
recovery reduction safely processed if required
reconciled.
Record:
MISSED_REDUCE_RECOVERED.

==================================================
45. MISSED FULL_CLOSE RECOVERY
==================================================
During outage:
source FULL_CLOSE occurs.
After recovery:
current source state = CLOSED.
If mapped Testnet exposure remains:
block new risk
verify source closure
initiate RECOVERY_CLOSE
monitor fill
reconcile
confirm zero mapped exposure.
Generate:
CRITICAL incident.

==================================================
46. MISSED OPEN / INCREASE RECOVERY
==================================================
Do NOT blindly execute missed:
OPEN
INCREASE
after outage.
Recovery is state-convergent.
A currently open source position may create new user exposure only via:
fresh NEW OPEN evaluation.

==================================================
47. ZOMBIE CONNECTION TEST
==================================================
Simulate:
socket technically connected
but expected required data becomes stale.
Expected:
NOT HEALTHY.
Transition according to health policy.

==================================================
48. DUPLICATE BACKFILL TEST
==================================================
Deliver same recovered source event more than once.
Expected:
one source-state effect
at most one financial effect.
Audit duplicate.

==================================================
49. DATABASE FAILURE TEST
==================================================
Temporarily make PostgreSQL unavailable.
Expected:
NEW OPEN blocked
INCREASE blocked
critical durable financial state not trusted only in memory
existing safe exits handled only according to safe deterministic policy
database restored
durable state loaded
account/source reconciled
new risk resumes only after consistency.

==================================================
50. FINANCIAL WORKER FAILURE TEST
==================================================
Stop active Testnet financial worker while:
Watchdog remains operational
Base44/API may remain reachable.
Expected:
Watchdog detects worker stale
Global Status != HEALTHY
new risk blocked
controlled recovery.

==================================================
51. FALSE-GREEN TEST
==================================================
Force:
frontend reachable
while:
signal stale
or worker failed
or database unavailable
or reconciliation stale
or Clock Health unsafe.
Expected:
GLOBAL STATUS != HEALTHY.

==================================================
52. BACKEND RESTART WITH OPEN POSITION
==================================================
Restart backend while mapped Testnet position open.
Expected:
load mappings
load ledger
retrieve source state
retrieve actual Testnet account state
backfill gap
deduplicate
reconcile
no duplicate trade
resume only when consistent.

==================================================
53. BACKEND RESTART DURING PENDING ENTRY
==================================================
Restart worker during timer.
Expected:
load durable Pending Entry
load timestamps
evaluate current time
validate source
validate signal
validate Asset Risk
validate health.
If timer still valid:
continue safely.
If expired:
fresh final revalidation.
If uncertain:
cancel.

==================================================
54. DUPLICATE EXECUTION INTENT TEST
==================================================
Process same financial Execution Intent twice.
Expected:
execution lock / idempotency blocks second financial action.
Record:
DUPLICATE_EXECUTION_BLOCKED.

==================================================
55. UNKNOWN ORDER TEST
==================================================
Simulate order received by exchange but response lost.
Expected:
ORDER_STATUS_UNKNOWN
NO blind retry
query order
query fills
query actual position
reconcile.
If original executed:
no second order.

==================================================
56. NONCE CONCURRENCY TEST
==================================================
Trigger two legitimate Testnet actions close together.
Expected:
unique safe nonce handling
no collision
no duplicate financial action
reconcilable state.

==================================================
57. CLOCK FAILURE TEST
==================================================
Simulate clock state becoming unreliable.
Expected:
OPEN blocked
INCREASE blocked
SAFE_MODE if applicable
no unsafe signing.
Verify safe-exit behavior according to current technical feasibility.

==================================================
58. ORDER REJECTION TEST
==================================================
Force technically invalid Testnet order where safely possible.
Expected:
exchange rejection
ledger not falsely mutated
position not falsely created
error audited
system remains reconcilable.

==================================================
59. PARTIAL FILL TEST
==================================================
Produce/test partial fill scenario where possible.
Verify actual fill quantity controls:
position
attribution
P&L basis
future lifecycle.

==================================================
60. RATE LIMIT PRESSURE TEST
==================================================
Simulate elevated request pressure.
Protect:
P0:
FULL_CLOSE
REDUCE
reconciliation
execution confirmation.
P3 analytics yield first.

==================================================
61. STOP NEW RISK
==================================================
Implement:
STOP NEW RISK.
Blocks:
NEW OPEN
INCREASE.
Does NOT intentionally block:
source monitoring
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
reconciliation.

==================================================
62. CLOSE & STOP TRADER
==================================================
Implement Testnet:
CLOSE & STOP TRADER.
Process:
block trader new risk
identify mapped exposure
close
monitor fills
reconcile
only then mark trader stopped.

==================================================
63. CLOSE ALL COPIED POSITIONS
==================================================
Implement Testnet emergency control:
CLOSE ALL COPIED POSITIONS.
Require elevated user confirmation.
Use:
actual account state
execution locks
idempotency
fill monitoring
reconciliation.
Button press does NOT equal closed positions.

==================================================
64. TESTNET CAPITAL PROFILE
==================================================
Use intended first-Mainnet baseline:
Authorized Trading Capital equivalent:
$100.
Allocation Units:
10.
Base Unit:
$10.
Management Reserve:
$10.
Fallback Maximum:
$25.
Maximum Simultaneous Positions:
3.
AUTO Profile:
BEST OPPORTUNITIES ONLY.
This validates the exact future starting configuration.

==================================================
65. TESTNET COST/EVIDENCE METRICS
==================================================
Track where available:
actual Testnet fill price
fees represented by Testnet
funding represented by Testnet
entry latency
exit latency
slippage versus intended entry
Copy Fidelity
source/copy divergence.
Label:
TESTNET EVIDENCE.
Do not present as Mainnet evidence.

==================================================
66. SHADOW VS TESTNET COMPARISON
==================================================
Compare SAME Decision Engine.
Measure:
selected opportunities
rejections
intended size
actual Testnet size
Shadow estimated fill
Testnet actual fill
entry divergence
exit divergence
fees
slippage
lifecycle synchronization
Copy Fidelity.
Any strategy-decision difference must be investigated.

==================================================
67. TESTNET SYSTEM HEALTH
==================================================
Display:
GLOBAL STATUS
ENVIRONMENT:
TESTNET
Backend
Database
Hyperliquid WebSocket
Hyperliquid Testnet Account
Worker
Watchdog
Clock Health
Asset Risk
Feed Freshness
Reconciliation
New Risk
Last Good Sync
Watchlist X/10
Pending Entries
Open Testnet Positions
Pending Exits
Position Mismatches
Critical Incidents.

==================================================
68. TESTNET ALERTS
==================================================
CRITICAL:
EXIT_FAILED
UNRESOLVED_POSITION_MISMATCH
DUPLICATE_EXECUTION
DATABASE_FAILURE_WITH_OPEN_POSITION
MISSED_SOURCE_EXIT_WITH_OPEN_EXPOSURE
NONCE_STATE_UNRELIABLE
SECURITY_EVENT.
HIGH:
SIGNAL_LOST
SAFE_MODE_ENABLED
RECONNECT_FAILED
BACKFILL_REQUIRED
PARTIAL_EXIT
EXIT_PENDING
ASSET_RISK_HIGH.
WARNING:
TOO_LATE
UNIT_TOO_SMALL
RISK_BLOCKED
CONCENTRATION_LIMIT
RESERVE_PRESSURE
RISK_COVERAGE_INCOMPLETE.
INFO:
TESTNET_OPEN_CONFIRMED
AUTO_FALLBACK_USED
USER_OVERRIDE_USED
INCREASE_MIRRORED
REDUCE_MIRRORED
FULL_CLOSE_CONFIRMED
RECOVERY_COMPLETE.
Deduplicate incidents.

==================================================
69. AUDIT JOURNAL
==================================================
Persist:
Execution Intent
Decision versions
Risk outcome
Asset Risk
Order Normalization
user override
timer expiry
Auto Fallback
signing event without secret
nonce event
order submission
order result
partial fill
actual fill
mapping change
INCREASE
REDUCE
FULL_CLOSE
recovery action
Safe Mode
signal incident
reconciliation
emergency-control action
critical incident.

==================================================
70. SECURITY PROOF
==================================================
Prove:
Base44 has no signing key
Testnet private material remains server-side
Testnet signer cannot route Mainnet
Mainnet signer not active
Trading Agent has no withdrawal permission.

==================================================
71. MAINNET NON-EXECUTION PROOF
==================================================
Provide concrete evidence:
MAINNET SIGNER ACTIVE:
NO.
MAINNET ORDER COUNT DURING PROMPT 4:
0.
MAINNET FILLS:
0.
MAINNET FUNDS MOVED:
0.
If any cannot be proven:
UNVERIFIED.

==================================================
72. DAY-2 REGRESSION
==================================================
After Testnet implementation:
rerun critical Prompt-3 Shadow tests.
Shared Decision Engine changes require:
Shadow regression.
Critical regression failure:
Prompt 5 = NO_GO.

==================================================
73. EVIDENCE-FIRST REQUIREMENT
==================================================
Allowed statuses:
PASS
PARTIAL
FAIL
UNVERIFIED
DESIGNED_NOT_IMPLEMENTED
NOT_APPLICABLE.
Evidence levels:
LEVEL 0:
claim.
LEVEL 1:
design/config.
LEVEL 2:
implementation.
LEVEL 3:
runtime.
LEVEL 4:
controlled test/failure injection.
Critical Testnet operational PASS should normally require:
LEVEL 3
or:
LEVEL 4.
For each critical test record:
CONTROL / TEST
STATUS
EVIDENCE LEVEL
CONCRETE EVIDENCE
COMPONENT
EXPECTED
ACTUAL
GAP
RISK
BLOCKS PROMPT 5:
YES / NO.

==================================================
74. TESTNET ACCEPTANCE GATE
==================================================
Prompt 5 cannot receive GO because one order worked.
GO requires concrete evidence of:
environment isolation
shared Decision Engine unchanged
Agent Wallet security
Clock Health
Nonce Manager
execution locks
Client Order ID
unknown-order recovery
OPEN
partial OPEN handling
INCREASE
REDUCE
FULL_CLOSE
partial exit handling
REVERSAL
Asset Risk enforcement
60-second timer
T+60 revalidation
user override
Auto Fallback
signal-aware cancellation
Asset-Risk cancellation
position mapping
attribution ledger
same-asset attribution
opposite-direction protection
reconciliation
Safe Mode
frontend-offline autonomy
phone-offline exits
short signal recovery
prolonged signal recovery
zombie detection
backfill
missed REDUCE recovery
missed FULL_CLOSE recovery
no blind missed OPEN/INCREASE replay
duplicate backfill protection
database-failure protection
financial-worker failure detection
false-green protection
backend restart
Pending Entry restart
duplicate Execution Intent protection
unknown-order reconciliation
Nonce concurrency
Clock failure protection
order rejection handling
partial-fill handling
Rate Limit priorities
STOP NEW RISK
CLOSE & STOP TRADER
CLOSE ALL
Alerts
Audit Journal
Shadow regression
proof of zero Mainnet execution.

==================================================
75. CRITICAL NO-GO CONDITIONS
==================================================
PROMPT 5 READINESS = NO_GO
if:
Testnet can route to Mainnet
Base44 can access signing secret
Mainnet signer is active
Mainnet order submitted
real Mainnet funds moved
same Execution Intent executes twice
unknown result causes blind retry
Nonce Manager unreliable
Clock Health ignored
FULL_CLOSE unreliable
partial exit silently treated as closed
missed source close not recovered
signal outage creates new risk
missed OPEN/INCREASE blindly replayed
database failure allows unsafe new execution
worker failure stays HEALTHY
zombie connection stays HEALTHY
stale Pending Entry executes
Asset Risk hard blocker overridden
RISK_HIGH blocks necessary exit
ledger cannot match actual Testnet account
backend restart creates duplicate trade
phone/browser required for exits
STOP NEW RISK blocks exits
critical Shadow regression occurs
unresolved position mismatch remains.

==================================================
76. TESTNET REPORT
==================================================
Return:
IMPLEMENTATION STATUS
TEST STATUS
MASTER CONSISTENCY
PROMPT-3 REGRESSION
ENVIRONMENT ISOLATION
TESTNET ACCOUNT
TESTNET AGENT WALLET
SECRET BOUNDARY
CLOCK HEALTH
NONCE MANAGER
EXECUTION LOCK
CLIENT ORDER ID
UNKNOWN ORDER RESULT
ASSET AUTHORIZATION
ASSET RISK GATE
RISK_CAUTION BEHAVIOR
RISK_HIGH BEHAVIOR
RISK_BLOCKED BEHAVIOR
60-SECOND TIMER
T+60 REVALIDATION
USER OVERRIDE
AUTO FALLBACK
SIGNAL-LOSS CANCELLATION
ASSET-RISK CANCELLATION
OPEN
PARTIAL OPEN
INCREASE
REDUCE
FULL_CLOSE
PARTIAL EXIT
REVERSAL
POSITION MAPPING
ATTRIBUTION LEDGER
SAME-ASSET ATTRIBUTION
OPPOSITE-DIRECTION CONFLICT
RECONCILIATION
FRONTEND-OFFLINE TEST
PHONE-OFFLINE EXIT TEST
SHORT SIGNAL INTERRUPTION
PROLONGED SIGNAL INTERRUPTION
ZOMBIE TEST
BACKFILL
MISSED REDUCE RECOVERY
MISSED FULL_CLOSE RECOVERY
MISSED OPEN/INCREASE PROTECTION
DUPLICATE BACKFILL
DATABASE FAILURE
WORKER FAILURE
FALSE-GREEN TEST
BACKEND RESTART
PENDING ENTRY RESTART
DUPLICATE INTENT TEST
UNKNOWN ORDER TEST
NONCE CONCURRENCY
CLOCK FAILURE
ORDER REJECTION
PARTIAL FILL
RATE LIMIT PRESSURE
STOP NEW RISK
CLOSE & STOP TRADER
CLOSE ALL
SHADOW VS TESTNET
TESTNET EVIDENCE
COPY FIDELITY
ALERT SYSTEM
AUDIT JOURNAL
SECURITY PROOF
MAINNET SIGNER ACTIVE
MAINNET ORDER COUNT
MAINNET FILL COUNT
MAINNET FUNDS MOVED
FAILED ITEMS
PARTIAL ITEMS
UNVERIFIED ITEMS
BLOCKERS
SECURITY RISKS
EXECUTION RISKS
RECOVERY RISKS
ASSET RISKS
RECOMMENDED FIXES.

==================================================
77. EVIDENCE SUMMARY
==================================================
Return:
CRITICAL CONTROLS
PASS
PARTIAL
FAIL
UNVERIFIED.
Also:
LEVEL 4 EVIDENCE COUNT
LEVEL 3 EVIDENCE COUNT
LEVEL 2 EVIDENCE COUNT
LEVEL 1 EVIDENCE COUNT
LEVEL 0 COUNT.

==================================================
78. FINAL VERDICT
==================================================
Return:
DAY-3 TESTNET COMPLIANCE:
XX%.
Explain calculation.
Then exactly one:
PROMPT 5 READINESS = GO
PROMPT 5 READINESS = CONDITIONAL_GO
PROMPT 5 READINESS = NO_GO.
GO requires:
NO critical FAIL
NO critical UNVERIFIED
Testnet/Mainnet isolation proven
signing boundary proven
execution idempotency proven
exit safety proven
signal recovery proven
state reconciliation proven
emergency controls proven
no Mainnet execution
no real funds moved.
If not GO:
for every blocker provide:
BLOCKER
WHY
EXACT REQUIRED CORRECTION
REQUIRED RETEST
REQUIRED EVIDENCE.
Then STOP.
DO NOT:
start Prompt 5
activate Mainnet signer
move the user's $100
execute real withdrawal
activate production off-ramp.
