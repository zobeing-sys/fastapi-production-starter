**PROMPT 2D/5 — Asset Registry + Asset Risk**

PROJECT: FomoCopy V1

PARENT PHASE: Prompt 2/6

EXECUTION BLOCK: 2D/5

MODULE:

ASSET REGISTRY

\+ ASSET AUTHORIZATION

+a ASSET RISK

\+ RISK COVERAGE

\+ RISK ALERTS

Prompt 1 Master remains authoritative.

Validated 2A, 2B and 2C components must remain unchanged.

==================================================

1\. PREREQUISITE

==================================================

Execute ONLY if:

2D READINESS = GO

from Prompt 2C/5.

Otherwise:

STOP.

==================================================

2\. GOAL

==================================================

Build ONLY the Asset Safety foundation.

For assets observed from:

followed traders

monitored wallets

Hyperliquid markets

FomoCopy must maintain:

ASSET REGISTRY

ASSET AUTHORIZATION STATE

ASSET RISK STATE

RISK COVERAGE

RISK CATEGORIES

RISK EVIDENCE.

Do NOT build trading execution yet.

==================================================

3\. HARD BOUNDARY

==================================================

2D MAY:

register assets

collect market-risk evidence

calculate/update Asset Risk states

store risk evidence

display Asset Risk

create Asset Risk alerts

deduplicate risk warnings.

2D MUST NOT:

build Shadow trading

build Testnet execution

build Mainnet execution

run financial 60-second timer

sign exchange actions

move funds

withdraw funds.

There must remain:

NO ACTIVE ORDER-SUBMISSION PATH.

==================================================

4\. ASSET REGISTRY

==================================================

Create durable:

ASSET REGISTRY.

Persist at minimum:

asset_symbol

market_identifier

market_status

authorization_state

risk_state

risk_coverage

risk_categories

first_seen_at

last_market_update_at

last_risk_evaluated_at

risk_recheck_at

authorization_changed_at

authorization_changed_by

risk_policy_version.

==================================================

5\. AUTHORIZATION AND RISK ARE SEPARATE

==================================================

Maintain TWO independent state dimensions.

ASSET AUTHORIZATION:

DISCOVERED

SHADOW_ONLY

UNDER_REVIEW

LIVE_ELIGIBLE

LIVE_AUTHORIZED

LIVE_AUTHORIZATION_REVOKED.

ASSET RISK:

RISK_UNKNOWN

RISK_NORMAL

RISK_CAUTION

RISK_HIGH

RISK_BLOCKED.

Never combine them into one status.

Example:

authorization = LIVE_ELIGIBLE

risk = RISK_HIGH

is valid.

==================================================

6\. INITIAL AUTHORIZATION

==================================================

Initial:

BTC = LIVE_ELIGIBLE

ETH = LIVE_ELIGIBLE

SOL = LIVE_ELIGIBLE.

They are NOT:

LIVE_AUTHORIZED.

Other assets default to:

SHADOW_ONLY.

This includes memecoins unless individually validated later.

FOLLOWING a trader must NOT change Asset Authorization.

==================================================

7\. INITIAL RISK STATE

==================================================

At first registration:

risk = RISK_UNKNOWN.

Do NOT automatically classify:

BTC

ETH

SOL

or any other asset as:

RISK_NORMAL.

Only configured completed checks may update Risk State.

==================================================

8\. RISK_NORMAL MEANING

==================================================

RISK_NORMAL means only:

no configured CURRENT check detected a blocking condition.

It does NOT mean:

proven safe

not a scam

impossible to manipulate

all risks checked

future-safe.

Always show:

RISK STATE

and:

RISK COVERAGE.

==================================================

9\. RISK COVERAGE

==================================================

For risk inputs/categories use:

SUPPORTED

PARTIALLY_SUPPORTED

NOT_CONFIGURED

NOT_AVAILABLE.

If important evidence is missing show:

RISK_COVERAGE_INCOMPLETE.

Missing evidence must NOT automatically produce:

RISK_NORMAL.

==================================================

10\. RISK INPUTS

==================================================

Collect where actually available:

market availability

market metadata

market age

liquidity

order-book depth

spread

estimated slippage

volatility

open interest

open-interest concentration

large-position concentration

trader concentration

price-feed consistency

spot/perp divergence where relevant

liquidation behavior

market suspension/delisting

Hyperliquid market data

Nansen market intelligence

configured external security/risk warnings.

Never fabricate unavailable evidence.

==================================================

11\. RISK CATEGORIES

==================================================

Support:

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

Do NOT label an asset:

SCAM

solely because its price falls or volatility increases.

==================================================

12\. HARD BLOCKERS

==================================================

Hard safety conditions must be able to produce:

RISK_HIGH

or:

RISK_BLOCKED.

Examples:

market suspended

asset identity uncertain

critical pricing inconsistency

extreme liquidity failure

credible critical security warning

credible manipulation warning.

Future Trader Score or Opportunity Score must NEVER override a hard

Asset Risk blocker.

==================================================

13\. NANSEN INDEPENDENCE

==================================================

Nansen is supporting evidence, not the sole safety authority.

If Nansen becomes unavailable:

do NOT erase existing critical risk flags

do NOT promote an asset to RISK_NORMAL

reduce Risk Coverage as appropriate.

Hyperliquid current market state remains independently usable.

==================================================

14\. ASSET RISK EVENTS

==================================================

Persist risk events:

risk_event_id

asset

risk_category

severity

source

source_reference

observed_at

expires_at where applicable

evidence_summary

previous_risk_state

new_risk_state

review_status

event_fingerprint.

Duplicate warning:

ONE effective incident/state effect.

==================================================

15\. FUTURE BEHAVIOR MATRIX

==================================================

Prepare these rules for later phases.

RISK_NORMAL:

may proceed to later decision checks.

RISK_CAUTION:

future unattended Mainnet OPEN blocked by conservative V1 policy.

RISK_HIGH:

future OPEN = BLOCKED

future INCREASE = BLOCKED

REDUCE = PRESERVED

FULL_CLOSE = PRESERVED.

RISK_BLOCKED:

future OPEN = BLOCKED

future INCREASE = BLOCKED

REDUCE = PRESERVED

FULL_CLOSE = PRESERVED.

Do NOT implement actual trading now.

==================================================

16\. MEMECOIN SAFETY

==================================================

Memecoins are NOT globally prohibited.

But every memecoin defaults to:

SHADOW_ONLY

until separately validated.

A successful/popular trader using a memecoin does NOT make that asset

Live eligible.

Future promotion path:

SHADOW_ONLY

→ UNDER_REVIEW

→ LIVE_ELIGIBLE

→ explicit user authorization

→ LIVE_AUTHORIZED.

Risk evaluation remains independent throughout.

==================================================

17\. ASSET RISK UI

==================================================

Create a simple:

ASSET RISK

view/panel.

Display:

Asset

Authorization

Risk State

Risk Coverage

Main Risk Categories

Last Evaluation

Mainnet Eligibility.

At minimum show:

BTC

ETH

SOL

plus assets observed among followed traders.

==================================================

18\. EXAMPLE DISPLAY

==================================================

Example only:

BTC

Authorization:

LIVE_ELIGIBLE

Risk:

RISK_NORMAL

Coverage:

PARTIALLY_SUPPORTED

Mainnet:

NOT YET AUTHORIZED.

MEMECOIN_X

Authorization:

SHADOW_ONLY

Risk:

RISK_CAUTION

Coverage:

RISK_COVERAGE_INCOMPLETE

Mainnet:

BLOCKED.

Do not use fabricated values in actual UI.

==================================================

19\. REQUIRED TESTS

==================================================

TEST 2D-01

BTC starts LIVE_ELIGIBLE and not LIVE_AUTHORIZED.

TEST 2D-02

ETH starts LIVE_ELIGIBLE and not LIVE_AUTHORIZED.

TEST 2D-03

SOL starts LIVE_ELIGIBLE and not LIVE_AUTHORIZED.

TEST 2D-04

New non-approved asset defaults SHADOW_ONLY.

TEST 2D-05

New asset Risk initially RISK_UNKNOWN.

TEST 2D-06

Missing critical evidence does not automatically become RISK_NORMAL.

TEST 2D-07

Authorization and Risk can hold different simultaneous states.

TEST 2D-08

FOLLOWING a trader does not authorize their assets.

TEST 2D-09

Simulated market suspension produces RISK_HIGH or RISK_BLOCKED.

TEST 2D-10

Hard risk blocker cannot be overridden by hypothetical high Trader

Score.

TEST 2D-11

Nansen outage does not erase an existing critical risk flag.

TEST 2D-12

Duplicate risk warning produces one effective incident.

TEST 2D-13

Memecoin defaults SHADOW_ONLY.

TEST 2D-14

Risk Coverage is visible separately from Risk State.

TEST 2D-15

No trading is executed.

TEST 2D-16

No funds move.

==================================================

20\. EVIDENCE

==================================================

For each TEST 2D-01 through 2D-16 return:

STATUS:

PASS / FAIL / UNVERIFIED

CONCRETE EVIDENCE

EXPECTED RESULT

ACTUAL RESULT.

Evidence may include:

Asset Registry record

risk event record

state transition

UI status backed by database/backend

controlled risk-warning test

audit event

Nansen-outage result.

Do not expose credentials.

==================================================

21\. NO-TRADING PROOF

==================================================

Confirm:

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

22\. COMPLETION REPORT

==================================================

Return only:

2D IMPLEMENTATION STATUS

ASSET REGISTRY:

PASS / FAIL / UNVERIFIED

AUTHORIZATION/RISK SEPARATION:

PASS / FAIL / UNVERIFIED

BTC INITIAL STATE:

PASS / FAIL / UNVERIFIED

ETH INITIAL STATE:

PASS / FAIL / UNVERIFIED

SOL INITIAL STATE:

PASS / FAIL / UNVERIFIED

UNKNOWN-ASSET DEFAULT:

PASS / FAIL / UNVERIFIED

INITIAL RISK_UNKNOWN:

PASS / FAIL / UNVERIFIED

RISK COVERAGE:

PASS / FAIL / UNVERIFIED

RISK_NORMAL SEMANTICS:

PASS / FAIL / UNVERIFIED

HARD BLOCKERS:

PASS / FAIL / UNVERIFIED

NANSEN INDEPENDENCE:

PASS / FAIL / UNVERIFIED

RISK WARNING DEDUPLICATION:

PASS / FAIL / UNVERIFIED

MEMECOIN SHADOW_ONLY DEFAULT:

PASS / FAIL / UNVERIFIED

ASSET RISK UI:

PASS / FAIL / UNVERIFIED

NO TRADING:

PASS / FAIL / UNVERIFIED

NO FUNDS MOVED:

PASS / FAIL / UNVERIFIED

BLOCKERS:

\[list or NONE\]

Finally:

2E READINESS:

GO / NO_GO

Then STOP.

Do NOT start 2E automatically.
