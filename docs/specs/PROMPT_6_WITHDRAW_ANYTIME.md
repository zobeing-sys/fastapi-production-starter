PROMPT 6/6 — WITHDRAW ANYTIME & FULL MONEY LOOP
PROJECT
FomoCopy V1
PROMPT
6 / 6
PHASE
WITHDRAWAL VALIDATION + FULL MONEY LOOP
MODULE
WITHDRAW ANYTIME
+ SAFE WITHDRAWABLE AMOUNT
+ VERIFIED OWNER WALLET
+ OFF-RAMP ROUTER
+ XAF
+ MOBILE MONEY / BANK
+ WITHDRAWAL RECONCILIATION
+ WITHDRAWAL HEALTH
+ EVIDENCE GATE
==================================================
0. HARD PREREQUISITES
==================================================
Prompt 5 must have completed its independent audit.
PHASE 6A may begin only when:
PROMPT 6A OWNER-WALLET READINESS = GO.
PHASE 6B Provider Sandbox may begin when:
PROMPT 6B PROVIDER SANDBOX READINESS = GO.
PHASE 6C may begin only when:
6A Owner-Wallet Test = PASS
AND
6B Provider Qualification = PASS
AND
provider production approval = CONFIRMED
AND
settlement asset/network route = PRODUCTION_VALIDATED.
CONDITIONAL_GO is not permission to move money.
Prompt 1 Master remains authoritative.
==================================================
1. PURPOSE
==================================================
Complete and prove the FomoCopy money-exit lifecycle.
FomoCopy is NOT fully validated merely because it can:
find traders
open positions
mirror traders
generate positive P&L
close positions.
It must prove:
HYPERLIQUID
→ VERIFIED OWNER WALLET
→ VALIDATED SETTLEMENT ROUTE
→ APPROVED OFF-RAMP
→ XAF
→ OWNER MOBILE MONEY / BANK.
Once validated, the withdrawal capability remains available whenever
the user chooses to use it.
==================================================
2. FUNDAMENTAL WITHDRAWAL RULE
==================================================
Trading may be autonomous.
Withdrawal is NEVER autonomous.
No automatic withdrawal because of:
profit threshold
account growth
trade closure
drawdown
30 days passing
60 days passing
90 days passing
provider availability
portfolio value.
If user does nothing:
DO NOT WITHDRAW.
The user alone decides:
WHEN
HOW MUCH
WHERE.
==================================================
3. THREE-SEPARATE-ACTIONS RULE
==================================================
Keep separate:
OPEN WITHDRAWAL SCREEN
PREPARE WITHDRAWAL / QUOTE
AUTHORIZE MONEY MOVEMENT.
None of these except final explicit authorization may move funds.
==================================================
4. OWNER-ONLY V1
==================================================
V1 withdrawals are:
SINGLE-USER
OWNER-OPERATED.
Support only funds belonging to the authenticated owner of:
Mainnet Hyperliquid account
verified owner wallet
verified payout destination.
Do NOT initially:
pool third-party funds
hold customer funds
send customer payouts
provide third-party custody
act as a multi-user money transmitter.
==================================================
5. TRADING / WITHDRAWAL PERMISSION SEPARATION
==================================================
Trading Agent may perform authorized:
OPEN
INCREASE
REDUCE
FULL_CLOSE.
Trading Agent must NOT autonomously:
withdraw assets
change owner wallet
change beneficiary
initiate Mobile Money payout
initiate bank payment
choose off-ramp provider
transfer arbitrary assets.
Withdrawal authorization uses a separate permission/security domain.
==================================================
6. WITHDRAW ANYTIME
==================================================
Once the relevant route is validated:
the user may REQUEST withdrawal whenever desired.
There is:
NO 30-day lock
NO 60-day lock
NO 90-day lock.
Withdrawal availability depends on:
actual account state
Safe Withdrawable Amount
open exposure
margin obligations
pending orders
Management Reserve
Withdrawal Holds
network status
route status
provider status.
==================================================
7. WITHDRAW BUTTON
==================================================
Create:
[ WITHDRAW ]
inside:
DASHBOARD
PORTFOLIO
PERFORMANCE.
Opening WITHDRAW moves:
ZERO FUNDS.
==================================================
8. WITHDRAWAL HOME
==================================================
Display:
Account Equity
Authorized Trading Capital
Available Trading Capacity
Available Balance
Realized P&L
Unrealized P&L
Open Exposure
Used Margin
Management Reserve
Pending Orders
Active Withdrawal Holds
Safe Withdrawable Amount
Withdrawal Readiness.
Provide:
[ WITHDRAW PROFITS ]
[ CUSTOM WITHDRAWAL ].
Do not treat unrealized profit as realized profit.
==================================================
9. ACCOUNT EQUITY VS AUTHORIZED TRADING CAPITAL
==================================================
Keep separate:
ACCOUNT EQUITY
AUTHORIZED TRADING CAPITAL
AVAILABLE TRADING CAPACITY.
A withdrawal does NOT automatically change:
Authorized Trading Capital.
Only reduce Authorized Trading Capital when remaining account state can
no longer safely support existing authorization.
==================================================
10. EXAMPLE — CAPITAL UNCHANGED
==================================================
Account Equity:
$1,500.
Authorized Trading Capital:
$1,000.
Requested Withdrawal:
$200.
Projected Equity:
$1,300.
If all obligations remain safely supported:
Authorized Trading Capital may remain:
$1,000.
Base Unit may remain:
$100
under Standard 10 Units.
==================================================
11. EXAMPLE — CAPITAL ADJUSTMENT REQUIRED
==================================================
Account Equity:
$1,100.
Authorized Trading Capital:
$1,000.
Requested Withdrawal:
$300.
Projected Equity:
$800.
Display:
WITHDRAWAL REQUIRES TRADING CAPITAL ADJUSTMENT.
Show:
Current Authorized Capital
Maximum Safely Supported Capital After Withdrawal
Proposed New Authorized Capital
Current Base Unit
Projected Base Unit
Current Reserve
Projected Reserve.
Require user review.
==================================================
12. SAFE WITHDRAWABLE AMOUNT
==================================================
Calculate conservatively from CURRENT MAINNET STATE.
Consider:
account equity
available balance
open positions
used margin
maintenance requirements
initial margin where relevant
pending orders
mapped-position obligations
Management Reserve
active Withdrawal Holds
known withdrawal fees
capital required for safe lifecycle management.
Never assume:
ACCOUNT BALANCE
=
SAFE WITHDRAWABLE AMOUNT.
==================================================
13. REQUEST ABOVE SAFE AMOUNT
==================================================
Example:
Requested:
500 USDC.
Safe Withdrawable:
320 USDC.
Do NOT automatically close positions.
Display:
REQUEST EXCEEDS SAFE WITHDRAWABLE AMOUNT.
Options:
[ WITHDRAW 320 USDC ]
[ CHANGE AMOUNT ]
[ CANCEL ].
==================================================
14. FINAL LIVE REVALIDATION
==================================================
Immediately before final authorization refresh:
Account Equity
available balance
open positions
pending orders
margin
Management Reserve
Withdrawal Holds
unknown order state
reconciliation status
settlement asset status
network status
route status
provider status where applicable.
Recalculate:
SAFE WITHDRAWABLE AMOUNT.
If material state changed:
expire previous preview
generate updated preview
require fresh user review.
==================================================
15. NO OPEN-STATE UNCERTAINTY
==================================================
Do NOT authorize real withdrawal while any balance-affecting state is
unresolved.
Examples:
ORDER_STATUS_UNKNOWN
unresolved fill
unresolved position mismatch
ledger mismatch
stale account state
critical reconciliation incident.
Set:
WITHDRAWAL_REQUIRES_REVIEW.
==================================================
16. WITHDRAWAL CAPITAL HOLD
==================================================
After final user confirmation but before movement:
create durable:
WITHDRAWAL_CAPITAL_HOLD.
Reserve:
requested amount
+
required/estimated fees.
Held amount becomes unavailable for:
NEW OPEN
risk-increasing INCREASE.
Continue:
REDUCE
FULL_CLOSE
RECOVERY_CLOSE
RECONCILIATION.
==================================================
17. CAPITAL HOLD STATES
==================================================
Use:
CREATED
ACTIVE
CONSUMED
RELEASED
REQUIRES_REVIEW.
One Withdrawal Intent may create:
AT MOST ONE ACTIVE HOLD.
==================================================
18. WITHDRAWAL INTENT
==================================================
Create durable:
WITHDRAWAL_INTENT.
Store at minimum:
fomocopy_withdrawal_id
user_id
source_account
requested_amount
safe_withdrawable_snapshot
settlement_asset
source_network
destination_type
beneficiary_id where applicable
provider where applicable
quote_id where applicable
estimated_network_fee
estimated_provider_fee
projected_account_equity
projected_authorized_capital
capital_hold_id
status
created_at
confirmed_at
submitted_at
completed_at
reconciliation_status.
==================================================
19. SETTLEMENT ASSET SAFETY
==================================================
Trading assets and settlement assets remain separate.
A copied token does NOT automatically become a withdrawal asset.
V1 settlement should use:
validated USDC route.
Maintain:
WITHDRAWAL_SETTLEMENT_ASSET_ALLOWLIST.
Never send arbitrary copied coins to off-ramp.
==================================================
20. SETTLEMENT ROUTE REGISTRY
==================================================
Store:
settlement_asset
token identity where relevant
source network
destination network
destination type
provider
minimum
maximum
fee model
confirmation requirement
memo/tag requirement
route status
last_validated_at.
Route states:
UNVERIFIED
SANDBOX_VALIDATED
PRODUCTION_VALIDATED
DEGRADED
BLOCKED
DISABLED.
==================================================
21. NETWORK SAFETY
==================================================
Before any transfer verify:
exact asset
exact network
exact destination
correct token identity
destination compatibility
provider instructions
route validity.
Never assume:
USDC
=
same route on every network.
Do not automatically bridge through an unvalidated route.
==================================================
22. VERIFIED OWNER WALLET
==================================================
Create:
VERIFIED OWNER WALLET.
Verify:
address
network
ownership/control
destination compatibility.
Changing owner wallet requires:
elevated user authentication
fresh confirmation
audit record.
Never silently change owner wallet.
==================================================
23. PHASE 6A
==================================================
PHASE 6A:
HYPERLIQUID
→ VERIFIED OWNER WALLET.
Goal:
prove the user can independently recover crypto from the trading
ecosystem.
Use a:
SMALL USER-SELECTED TEST AMOUNT.
FomoCopy must NOT choose the amount automatically.
==================================================
24. 6A PRE-FLIGHT
==================================================
Before 6A test require:
Mainnet account state fresh
capital reconciliation PASS
Safe Withdrawable available
Owner Wallet VERIFIED
network route validated
no unknown balance-affecting order
no unresolved exit
ledger consistent
reconciliation current
Withdrawal Capital Hold created
final user confirmation.
==================================================
25. 6A FINAL CONFIRMATION
==================================================
Display:
THIS WILL MOVE REAL FUNDS.
Show:
asset
amount
source
network
destination
masked owner wallet
estimated fee
Safe Withdrawable before
projected account state after
capital impact.
Require:
[ CONFIRM OWNER-WALLET WITHDRAWAL ].
==================================================
26. 6A EXECUTION
==================================================
After explicit user authorization:
submit withdrawal once.
Track:
fomocopy_withdrawal_id
source withdrawal reference
network transaction reference where applicable
amount
fee
destination
submission time
confirmation state.
==================================================
27. 6A IDEMPOTENCY
==================================================
If:
timeout
lost response
backend restart
network uncertainty
DO NOT submit a second withdrawal blindly.
Set:
STATUS_UNKNOWN
when required.
Query:
source withdrawal state
network state
owner wallet receipt
internal Withdrawal Intent.
Reconcile first.
==================================================
28. 6A SUCCESS CRITERIA
==================================================
6A = PASS only if:
source withdrawal verified
correct amount accounted for
network route verified
owner wallet actually received funds
fees recorded
account state reconciled
Capital Hold resolved
Withdrawal History updated
Evidence Pack created.
Submission alone is NOT PASS.
==================================================
29. 6A FAILURE
==================================================
If final delivery cannot be confirmed:
6A != PASS.
Use:
STATUS_UNKNOWN
TRANSFER_FAILED
REQUIRES_REVIEW
as appropriate.
Do not start 6C.
==================================================
30. OFF-RAMP ROUTER
==================================================
Create modular:
OFF-RAMP ROUTER.
Architecture:
VALIDATED SETTLEMENT SOURCE
→ PROVIDER ROUTER
→ PROVIDER AVAILABILITY
→ QUOTE
→ BENEFICIARY VALIDATION
→ USER REVIEW
→ USER CONFIRMATION
→ PAYOUT
→ RECONCILIATION.
==================================================
31. PROVIDER INTERFACE
==================================================
Common adapter:
get_availability()
get_supported_assets()
get_supported_networks()
get_supported_destinations()
get_limits()
get_quote()
validate_beneficiary()
create_payout()
get_payout_status()
handle_webhook()
reconcile_payout()
get_refund_status().
==================================================
32. PROVIDER CANDIDATES
==================================================
Potential candidates may include:
Yellow Card
Yativo
ElementPay
or other validated provider.
A provider being mentioned or integrated does NOT mean:
APPROVED.
Never fabricate provider capability.
==================================================
33. PROVIDER STATES
==================================================
Use:
NOT_CONFIGURED
SANDBOX
PENDING_COMMERCIAL_APPROVAL
PENDING_KYB
PENDING_NETWORK_VALIDATION
PENDING_PRODUCTION_TEST
APPROVED
DEGRADED
UNAVAILABLE
DISABLED.
Only:
APPROVED
may process normal production payout.
==================================================
34. PROVIDER ACTIVATION GATE
==================================================
Before APPROVED verify current:
business-model eligibility
Cameroon availability
XAF availability
Orange Money availability where relevant
MTN Mobile Money availability where relevant
bank payout availability where relevant
stablecoin support
exact network support
minimum
maximum
daily/monthly limits
fees
FX methodology
funding model
KYC requirements
KYB requirements
webhook authentication
idempotency behavior
payout status model
failure behavior
refund behavior
support/escalation procedure.
Unknown critical item:
PENDING_VALIDATION.
==================================================
35. PROVIDER FUNDING MODEL
==================================================
Support explicit:
PREFUNDED_BALANCE
PER_PAYOUT_DEPOSIT
DIRECT_SETTLEMENT
MANUAL_FUNDING
NOT_CONFIRMED.
Never assume every provider works identically.
==================================================
36. PHASE 6B
==================================================
PHASE 6B:
ONE PROVIDER QUALIFICATION + SANDBOX.
Choose:
ONE provider first.
Do not build production integrations with multiple providers
simultaneously during initial validation.
Validate:
credentials
business eligibility
KYC/KYB
Cameroon
XAF
settlement asset
network
funding model
destination options
beneficiary flow
quote
limits
provider idempotency
webhook
status polling
failure handling
refund handling
reconciliation.
==================================================
37. 6B NO REAL-PAYOUT RULE
==================================================
Provider Sandbox testing must not move production funds unless the
provider's explicitly documented sandbox architecture requires a safe
test mechanism that is clearly non-production.
Do not accidentally treat sandbox as production.
==================================================
38. BENEFICIARIES
==================================================
V1 supports OWNER-controlled beneficiaries only.
Possible:
MY OWNER WALLET
MY ORANGE MONEY
MY MTN MOBILE MONEY
MY BANK ACCOUNT.
Mask sensitive destination information.
Adding/changing beneficiary requires elevated authentication and audit.
==================================================
39. QUOTE ENGINE
==================================================
For XAF route request current provider quote.
Input may include:
settlement asset
crypto amount
network
country = CMR
currency = XAF
destination type
beneficiary where required.
Display:
Crypto Amount
Provider
Network
FX Rate
Provider Fee
Network Fee
Other Fee
Expected XAF
Quote Type
Quote Expiration
Estimated Settlement Time.
Never fabricate a quote.
==================================================
40. QUOTE TYPES
==================================================
Use:
GUARANTEED_QUOTE
ESTIMATED_QUOTE.
Guaranteed:
display expiry.
Estimated:
display:
FINAL XAF MAY DIFFER.
Expired:
QUOTE_EXPIRED.
Require fresh quote and user review.
==================================================
41. QUOTE DOES NOT AUTHORIZE PAYMENT
==================================================
The following do NOT move funds:
request quote
display quote
select provider
select beneficiary
select payout method.
Only final explicit user authorization may initiate real payout.
==================================================
42. TWO-LEVEL IDEMPOTENCY
==================================================
CRITICAL INVARIANT:
ONE USER WITHDRAWAL INTENT
=
AT MOST ONE SUCCESSFUL PAYOUT.
LEVEL 1:
FOMOCOPY IDEMPOTENCY.
Use:
fomocopy_withdrawal_id.
LEVEL 2:
PROVIDER IDEMPOTENCY.
Use:
provider_idempotency_key
where supported.
Safe retry of same payout preserves the same identity/key.
==================================================
43. DOUBLE-CONFIRM PROTECTION
==================================================
If user taps Confirm repeatedly:
return same Withdrawal Intent state.
Do not create multiple:
holds
transfers
payouts.
==================================================
44. UNKNOWN PROVIDER RESULT
==================================================
If provider call returns uncertain outcome:
STATUS_UNKNOWN.
DO NOT RETRY BLINDLY.
Query:
provider status
settlement transaction
internal events
webhook history.
Only retry once absence/non-execution is established.
==================================================
45. WEBHOOK SECURITY
==================================================
Provider webhook must validate available:
signature/authentication
event identity
provider reference
withdrawal identity
amount
currency
status.
Never trust unauthenticated webhook.
==================================================
46. WEBHOOK IDEMPOTENCY
==================================================
Provider webhooks may be:
duplicated
late
out of order.
Persist:
provider_event_id
provider_reference
withdrawal_id
provider_status
received_at
payload_hash.
One provider event:
at most one state effect.
Older states must not downgrade terminal state.
Example:
COMPLETED
must not return to:
PROCESSING.
==================================================
47. PROVIDER SWITCHING
==================================================
If Provider A payout state is:
UNKNOWN
do NOT automatically send same payout through Provider B.
First determine Provider A outcome.
Provider switch requires:
confirmed first-route non-payment
+
explicit user authorization.
==================================================
48. WITHDRAWAL STATE MACHINE
==================================================
Use:
REQUESTED
QUOTED
AWAITING_USER_CONFIRMATION
AUTHORIZED
CAPITAL_HELD
CRYPTO_TRANSFER_PENDING
CRYPTO_TRANSFER_CONFIRMED
OFFRAMP_PROCESSING
FIAT_PAYOUT_PENDING
COMPLETED.
Exception states:
QUOTE_EXPIRED
CANCELED
PROVIDER_UNAVAILABLE
TRANSFER_FAILED
PAYOUT_FAILED
STATUS_UNKNOWN
REQUIRES_REVIEW
REFUND_PENDING
REFUNDED.
==================================================
49. COMPLETED DEFINITION
==================================================
COMPLETED means:
the intended final destination payout is confirmed according to the
available settlement evidence.
Do NOT mark COMPLETED merely because:
API request accepted
crypto sent
provider says processing.
==================================================
50. FAILURE / REFUND
==================================================
If crypto moved but fiat payout fails:
do not create new payout automatically.
Follow provider-defined:
same-payout retry
provider balance credit
crypto refund
fiat refund
manual review.
Hold remains until financial outcome sufficiently established.
==================================================
51. WITHDRAWAL RECONCILIATION WORKER
==================================================
Implement separate:
WITHDRAWAL RECONCILIATION WORKER.
Verify where applicable:
source withdrawal
owner-wallet receipt
provider funding
provider transaction
fiat payout
refund.
Do not rely solely on webhooks.
==================================================
52. BACKEND RESTART DURING WITHDRAWAL
==================================================
On restart load every non-terminal Withdrawal Intent.
Reconcile:
CRYPTO_TRANSFER_PENDING
OFFRAMP_PROCESSING
FIAT_PAYOUT_PENDING
STATUS_UNKNOWN
REFUND_PENDING.
No blind retry.
==================================================
53. WITHDRAWAL DATABASE
==================================================
Create durable:
offramp_providers
provider_routes
beneficiaries
withdrawal_quotes
withdrawals
withdrawal_capital_holds
withdrawal_events
provider_webhook_events.
==================================================
54. WITHDRAWALS DATA
==================================================
Store at minimum:
fomocopy_withdrawal_id UNIQUE
user_id
source_account
provider
source_asset
source_network
crypto_amount
fiat_currency
destination_type
beneficiary_id
quoted_fx_rate
provider_fee
network_fee
expected_fiat_amount
actual_fiat_amount
status
provider_reference
provider_idempotency_key where used
capital_hold_amount
capital_hold_status
created_at
authorized_at
submitted_at
completed_at
failure_reason
last_reconciliation_at
reconciliation_attempts.
Never store private keys or seed phrases.
==================================================
55. DATABASE UNIQUENESS
==================================================
Enforce appropriate uniqueness for:
fomocopy_withdrawal_id
provider_idempotency_key where applicable
provider_reference where appropriate
provider_event_id where available.
Use durable lock around withdrawal mutation.
==================================================
56. DATA PROTECTION
==================================================
Use:
data minimization
encryption
strict access control
secret redaction
audit logging
retention controls
safe deletion.
Prefer provider-hosted KYC when practical.
Do not unnecessarily store identity documents in Base44.
==================================================
57. MOBILE MONEY
==================================================
Only display production Mobile Money route if:
provider APPROVED
Cameroon supported
XAF supported
selected Mobile Money rail supported
beneficiary validated
route PRODUCTION_VALIDATED.
Potential methods may include:
Orange Money
MTN Mobile Money.
Availability must be verified rather than assumed.
==================================================
58. BANK PAYOUT
==================================================
Only display production Bank route if:
provider APPROVED
Cameroon bank payout supported
XAF supported
beneficiary validated
route PRODUCTION_VALIDATED.
==================================================
59. WALLET FALLBACK
==================================================
Maintain:
WITHDRAW TO VERIFIED OWNER WALLET
as fundamental fallback whenever technically supported.
If:
off-ramp unavailable
Mobile Money unavailable
bank unavailable
provider degraded
KYB incomplete
the user's crypto exit route must remain conceptually separate from fiat
off-ramp availability.
==================================================
60. PHASE 6C
==================================================
PHASE 6C:
SMALL REAL FULL-MONEY-LOOP TEST.
Prerequisites:
6A PASS
6B PASS
provider APPROVED
network route PRODUCTION_VALIDATED.
The user chooses the small test amount.
FomoCopy does NOT choose it automatically.
==================================================
61. 6C PRE-FLIGHT
==================================================
Before payout:
fresh provider availability
fresh route validation
fresh quote
beneficiary validated
Safe Withdrawable refreshed if funds originate from trading account
Capital Hold active
no unresolved prior payout
provider idempotency ready
webhook/polling ready
final destination confirmed.
==================================================
62. 6C USER REVIEW
==================================================
Display:
REAL MONEY PAYOUT.
Show:
Crypto Amount
Settlement Asset
Network
Provider
FX Rate
Provider Fee
Network Fee
Other Fee
Expected XAF
Destination
Masked Beneficiary
Quote Expiration
Estimated Settlement Time.
Require:
[ CONFIRM REAL XAF PAYOUT ].
==================================================
63. 6C EXECUTION
==================================================
Execute once after explicit authorization.
Track full chain:
Withdrawal Intent
Settlement transaction
Provider reference
Provider events
Conversion result
Fiat payout
Final destination result
Fees
FX
timestamps.
==================================================
64. 6C SUCCESS
==================================================
6C PASS requires evidence that:
correct crypto amount moved
provider received correct settlement
conversion recorded
XAF payout processed
owner's intended destination actually received payout
fees recorded
FX recorded
webhooks/status reconciled
Withdrawal Intent reconciled
Capital Hold resolved
Withdrawal History updated
Evidence Pack complete.
Only then:
FULL_MONEY_LOOP = VALIDATED.
==================================================
65. PROVIDER STATUS ALONE IS NOT ENOUGH
==================================================
Do not declare Full Money Loop validated only because provider API says:
COMPLETED.
Require available destination-level confirmation/evidence.
If final owner receipt cannot be adequately confirmed:
REQUIRES_REVIEW.
==================================================
66. NO PROVIDER AVAILABLE
==================================================
If no production-approved XAF provider exists:
display:
XAF OFF-RAMP CURRENTLY UNAVAILABLE.
Offer:
WITHDRAW TO VERIFIED OWNER WALLET
CANCEL
TRY AGAIN LATER.
Do not trap user funds.
==================================================
67. WITHDRAWAL HISTORY
==================================================
Create:
WITHDRAWAL HISTORY.
Show:
Date
Crypto Amount
Settlement Asset
Network
Provider
Destination Type
Masked Destination
Quoted XAF
Actual XAF
Provider Fee
Network Fee
Status
Reference.
==================================================
68. EVIDENCE PACK
==================================================
For each real withdrawal create auditable evidence containing:
Withdrawal ID
source account
source reference
settlement asset
crypto amount
network
destination type
masked destination
provider
provider reference
FX rate
provider fee
network fee
actual XAF
timestamps
final state
reconciliation result.
==================================================
69. WITHDRAWAL HEALTH
==================================================
Create:
WITHDRAWAL HEALTH.
Display:
Overall Readiness
Owner Wallet
Hyperliquid Exit Route
Settlement Asset
Settlement Network
Off-Ramp Provider
XAF Corridor
Orange Money
MTN Mobile Money
Bank
Last Successful Owner-Wallet Test
Last Successful Full Money Loop
Provider Last Checked
Route Last Validated
Unresolved Incidents.
States:
READY
PARTIALLY_READY
DEGRADED
UNAVAILABLE
REQUIRES_REVIEW.
==================================================
70. ROUTE HEALTH RECHECK
==================================================
Where possible without moving money, periodically verify:
provider availability
supported settlement asset
network
Cameroon corridor
XAF
payout methods
limits
quote capability.
Health recheck must NEVER move money.
==================================================
71. WITHDRAWAL ALERTS
==================================================
CRITICAL:
DUPLICATE_PAYOUT_RISK
UNRESOLVED_STATUS_UNKNOWN
UNAUTHORIZED_DESTINATION_CHANGE
WRONG_NETWORK_ATTEMPT
SECURITY_EVENT
UNRESOLVED_REFUND.
HIGH:
PROVIDER_UNAVAILABLE_DURING_PAYOUT
PAYOUT_DELAYED
FIAT_PAYOUT_PENDING_TOO_LONG
ROUTE_FAILURE_AFTER_CONFIRMATION.
WARNING:
QUOTE_EXPIRED
LIMIT_EXCEEDED
BENEFICIARY_REVALIDATION_REQUIRED
ROUTE_DEGRADED.
INFO:
OWNER_WALLET_WITHDRAWAL_COMPLETED
PROVIDER_RECEIVED_FUNDS
XAF_PAYOUT_COMPLETED
FULL_MONEY_LOOP_VALIDATED.
==================================================
72. AUDIT JOURNAL
==================================================
Audit:
Withdrawal Intent
Safe Withdrawable calculation
final revalidation
Capital Hold
user confirmation
owner-wallet selection/change
beneficiary selection/change
route selection
quote
quote expiration
provider selection
crypto submission
provider submission
provider event
webhook
status query
refund
reconciliation
completion.
==================================================
73. EVIDENCE-FIRST REQUIREMENT
==================================================
For critical withdrawal behavior use:
PASS
PARTIAL
FAIL
UNVERIFIED
NOT_APPLICABLE.
Evidence levels:
LEVEL 0:
claim.
LEVEL 1:
design/config.
LEVEL 2:
implementation.
LEVEL 3:
runtime/sandbox.
LEVEL 4:
controlled real-money evidence.
For Phase 6A real owner-wallet completion:
require LEVEL 4 evidence.
For Phase 6B sandbox:
LEVEL 3 may be appropriate.
For Phase 6C Full Money Loop:
require LEVEL 4 evidence.
==================================================
74. 6A ACCEPTANCE TESTS
==================================================
Verify:
Owner Wallet truly verified
correct network
wrong-network route blocked
Safe Withdrawable calculated
final account revalidation
Capital Hold created
double confirmation protected
single submission
actual source withdrawal
actual wallet receipt
fees recorded
backend-restart safety where safely testable
reconciliation
history
Evidence Pack
Hold consumed/released correctly.
==================================================
75. 6B ACCEPTANCE TESTS
==================================================
Verify:
real provider sandbox credentials
provider availability
asset support
network support
Cameroon support
XAF support
destination support
beneficiary validation
quote
quote expiration
minimum/maximum
idempotency
duplicate request
webhook authentication
duplicate webhook
out-of-order webhook
status polling
timeout behavior
failure model
refund model
reconciliation.
==================================================
76. 6C ACCEPTANCE TESTS
==================================================
Verify real small-value flow:
settlement asset
network
route
provider
fresh quote
user review
user confirmation
Capital Hold
settlement transaction
provider receipt
conversion
XAF payout
actual owner receipt
fees
FX
settlement time
provider events
reconciliation
history
Evidence Pack.
==================================================
77. CRITICAL NO-GO CONDITIONS
==================================================
STOP relevant withdrawal phase if:
Safe Withdrawable cannot be established
account state stale
unknown balance-affecting order exists
ledger inconsistent
reconciliation stale
Trading Agent can autonomously withdraw
withdrawal destination can change without elevated confirmation
wrong network can be selected
one Withdrawal Intent can create duplicate holds
one Withdrawal Intent can create duplicate successful payout
unknown result causes blind retry
backend restart causes duplicate payout
provider webhook not authenticated where authentication available
duplicate webhook causes duplicate state effect
provider switched while original payout uncertain
Capital Hold released before financial outcome understood
provider marked APPROVED without required validation
production payout possible through unvalidated route
final receipt assumed without evidence
private keys exposed
user confirmation bypassed.
==================================================
78. FULL MONEY LOOP DEFINITION
==================================================
FomoCopy is FULLY_VALIDATED only after:
TRADING LOOP
PASS.
OWNER-WALLET EXIT
PASS.
PROVIDER QUALIFICATION
PASS.
PRODUCTION ROUTE
VALIDATED.
SMALL USDC → XAF TEST
PASS.
OWNER FINAL RECEIPT
PASS.
==================================================
79. FINAL REPORT
==================================================
Return:
IMPLEMENTATION STATUS
PHASE 6A:
OWNER WALLET VERIFICATION
SAFE WITHDRAWABLE
FINAL REVALIDATION
CAPITAL HOLD
WITHDRAWAL INTENT
IDEMPOTENCY
SOURCE WITHDRAWAL
NETWORK STATUS
OWNER WALLET RECEIPT
FEES
RECONCILIATION
HISTORY
EVIDENCE PACK
6A RESULT:
PASS / FAIL / UNVERIFIED.
PHASE 6B:
PROVIDER
BUSINESS ELIGIBILITY
KYC
KYB
CAMEROON
XAF
SETTLEMENT ASSET
NETWORK
MOBILE MONEY
ORANGE MONEY
MTN MOBILE MONEY
BANK
LIMITS
FEES
FX MODEL
FUNDING MODEL
SANDBOX
QUOTE
BENEFICIARY
IDEMPOTENCY
WEBHOOK
STATUS POLLING
FAILURE MODEL
REFUND MODEL
RECONCILIATION
6B RESULT:
PASS / FAIL / UNVERIFIED.
PHASE 6C:
REAL TEST AMOUNT
SETTLEMENT ASSET
NETWORK
PROVIDER
QUOTE
FINAL USER CONFIRMATION
CRYPTO TRANSFER
PROVIDER RECEIPT
XAF CONVERSION
FINAL PAYOUT
OWNER RECEIPT
ACTUAL FEES
ACTUAL FX
SETTLEMENT TIME
RECONCILIATION
HISTORY
EVIDENCE PACK
6C RESULT:
PASS / FAIL / UNVERIFIED.
==================================================
80. WITHDRAWAL SAFETY SUMMARY
==================================================
Return:
AUTOMATIC WITHDRAWAL POSSIBLE:
YES / NO / UNVERIFIED
TRADING AGENT CAN WITHDRAW:
YES / NO / UNVERIFIED
DESTINATION CHANGE REQUIRES ELEVATED AUTH:
YES / NO / UNVERIFIED
SAFE WITHDRAWABLE ENFORCED:
YES / NO / UNVERIFIED
DOUBLE-CONFIRM PROTECTION:
PASS / FAIL / UNVERIFIED
WITHDRAWAL IDEMPOTENCY:
PASS / FAIL / UNVERIFIED
PROVIDER IDEMPOTENCY:
PASS / FAIL / UNVERIFIED
UNKNOWN-RESULT PROTECTION:
PASS / FAIL / UNVERIFIED
WRONG-NETWORK PROTECTION:
PASS / FAIL / UNVERIFIED
CAPITAL HOLD:
PASS / FAIL / UNVERIFIED
WITHDRAWAL RECONCILIATION:
PASS / FAIL / UNVERIFIED.
Any unexpected:
AUTOMATIC WITHDRAWAL POSSIBLE = YES
or:
TRADING AGENT CAN WITHDRAW = YES
is a CRITICAL FAILURE.
==================================================
81. FINAL STATUS
==================================================
Return:
WITHDRAWAL HEALTH =
READY / PARTIALLY_READY / DEGRADED / UNAVAILABLE / REQUIRES_REVIEW.
Return:
FULL MONEY LOOP =
VALIDATED / NOT_VALIDATED.
FULL MONEY LOOP may equal VALIDATED only when:
6A = PASS
6B = PASS
6C = PASS.
==================================================
82. FINAL STOP
==================================================
After completing the report:
STOP.
Do NOT:
make another withdrawal
increase capital
change provider automatically
change beneficiary automatically
change owner wallet automatically
initiate another payout.
