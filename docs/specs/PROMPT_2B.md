**PROMPT 2B/5 — Discovery + Top 100 + Follow**

**À utiliser uniquement si Base44 a retourné 2B READINESS = GO après 2A.**

PROJECT: FomoCopy V1

PARENT PHASE: Prompt 2/6

EXECUTION BLOCK: 2B/5

MODULE:

TRADER DISCOVERY

\+ TOP 100

\+ TRADER PROFILE

\+ FOLLOW / UNFOLLOW

\+ MY TRADERS

\+ WATCHLIST MANAGEMENT

Prompt 1 Master remains authoritative.

Validated 2A infrastructure must remain unchanged.

==================================================

1\. PREREQUISITE

==================================================

Execute this block ONLY if:

2B READINESS = GO

from completed Prompt 2A/5.

If not:

STOP.

Do NOT rebuild or replace validated 2A infrastructure.

==================================================

2\. GOAL

==================================================

Build ONLY the trader-discovery and trader-management layer.

At completion the user must be able to:

view real candidate traders

open Trader Profiles

Follow a trader

Unfollow a trader

view My Traders

request/release a real-time Watchlist slot

see Watchlist usage up to 10 slots.

Do NOT yet implement actual persistent source-trader trade monitoring.

That belongs to:

2C/5.

==================================================

3\. NANSEN DATA FLOW

==================================================

Use:

NANSEN

→ EXTERNAL BACKEND

→ POSTGRESQL CACHE

→ BASE44.

Base44 must NOT call Nansen directly.

Use real Nansen data only where available.

Never fabricate:

PnL

ROI

Account Value

Drawdown

Activity

Trader Score

Copyability

positions.

Use:

NOT_AVAILABLE

INSUFFICIENT_DATA

PENDING_DATA

when appropriate.

==================================================

4\. NANSEN COST CONTROL

==================================================

Use the validated 2A Nansen cache architecture.

Do NOT refresh Nansen every time a user opens or refreshes the page.

Initial configurable refresh target:

approximately 30-60 minutes.

Keep:

premium_labels = false

by default.

Do not consume premium enrichment solely for cosmetic display.

==================================================

5\. NANSEN POSITION SAFETY

==================================================

Nansen top_positions is:

ENRICHMENT ONLY.

It must NOT be interpreted as:

the complete current trader position state.

An empty Nansen position result must NOT be displayed as proof of:

NO OPEN POSITIONS.

Where current Hyperliquid verification does not yet exist, clearly label

position information appropriately.

Actual current-state monitoring belongs to 2C.

==================================================

6\. TOP 100 TRADERS

==================================================

Create:

TOP 100 TRADERS.

Display up to 100 real/cached candidate wallets.

Where real data exists show:

Rank

Wallet

PnL

ROI

Account Value

Activity

Main Assets

available Drawdown

Trader Score Status

Copyability Status

Follow Status

Watchlist Status.

Do NOT invent unavailable values.

==================================================

7\. TRADER SCORE / COPYABILITY DAY-1 DISPLAY

==================================================

Do NOT create false precision yet.

Trader Score may display:

INSUFFICIENT_DATA

PROVISIONAL.

Copyability may display:

PENDING_DATA

MEASURING.

The full intelligence calculations belong to Prompt 3.

Do NOT display fabricated values such as:

Trader Score = 94/100

Copyability = 97/100

unless supported by real implemented evidence.

==================================================

8\. TOP 100 FILTERS

==================================================

Implement only filters supported by actual available data.

Possible filters:

PnL

ROI

Account Value

Activity

Main Asset

Follow Status.

Use time periods only when supported by the actual source data:

7D

30D

90D

ALL AVAILABLE.

Do not fabricate missing historical periods.

==================================================

9\. TRADER PROFILE

==================================================

Create:

TRADER PROFILE.

Include:

OVERVIEW

PERFORMANCE

RECENT TRADES

CURRENT POSITION INFORMATION

ASSET BREAKDOWN

TRADER RISK

COPYABILITY

FOMOCOPY ACTIVITY.

For fields not currently verified:

show appropriate:

PENDING_DATA

NOT_AVAILABLE

or:

ENRICHMENT.

Do not represent Nansen enrichment as complete Hyperliquid current

state.

==================================================

10\. FOLLOW

==================================================

Implement:

\[ FOLLOW \]

FOLLOW must:

create a durable Follow relationship

add trader to MY TRADERS

set trader state:

FOLLOWED

allow/request future Watchlist monitoring slot

start appropriate non-financial evidence collection.

FOLLOW must NOT:

create an order

authorize trading capital

set trader LIVE_AUTHORIZED

authorize any asset

activate Mainnet

activate Testnet.

==================================================

11\. UNFOLLOW

==================================================

Implement:

\[ UNFOLLOW \]

During this phase:

release Watchlist reservation/slot if applicable

stop future monitoring request

retain historical relationship/audit records.

Do not delete historical evidence silently.

==================================================

12\. MY TRADERS

==================================================

Create:

MY TRADERS.

Show:

Trader / Wallet

Follow State

Watchlist State

Trader Score Status

Copyability Status

Main Assets

available Asset Risk summary

Last Available Activity.

Actions:

VIEW

UNFOLLOW

MANAGE WATCHLIST.

Do NOT provide working:

AUTHORIZE LIVE

yet.

If shown as future UI:

label:

NOT_AVAILABLE_UNTIL_LATER_PHASE.

==================================================

13\. WATCHLIST

==================================================

Create:

REAL-TIME WATCHLIST MANAGEMENT.

Maximum MVP capacity:

10 SOURCE WALLETS.

Display:

WATCHLIST X / 10.

Keep separate:

FOLLOWED

and:

REAL_TIME_MONITORED.

In 2B, a Watchlist slot represents the user's monitoring selection/state.

Actual persistent Hyperliquid wallet monitoring is activated in:

2C/5.

==================================================

14\. WATCHLIST STATES

==================================================

Use:

AVAILABLE

REQUESTED

ACTIVE_PENDING_MONITORING

RELEASING

RELEASED

FAILED.

Do NOT falsely display:

REAL_TIME_MONITORED

before 2C has successfully established the actual Hyperliquid monitoring

subscription.

==================================================

15\. WATCHLIST FULL BEHAVIOR

==================================================

Test:

10 selected Watchlist wallets.

Then attempt an 11th.

Expected:

WATCHLIST FULL

10 / 10.

Require explicit user removal/replacement.

Never silently evict existing trader.

==================================================

16\. TRADER STATES

==================================================

Use relevant Master states:

DISCOVERED

FOLLOWED

SHADOW_ACTIVE

LIVE_ELIGIBLE

LIVE_AUTHORIZED

NEW_RISK_PAUSED

UNFOLLOWED.

During 2B do NOT automatically assign:

SHADOW_ACTIVE

LIVE_ELIGIBLE

LIVE_AUTHORIZED.

Actual monitoring/evidence determines later states.

==================================================

17\. ASSET AUTHORIZATION SAFETY

==================================================

FOLLOWING a trader must NOT authorize the assets they trade.

At this stage preserve Master rules:

BTC

ETH

SOL

are only initial LIVE_ELIGIBLE candidates.

Other assets default to:

SHADOW_ONLY.

Full Asset Registry/Risk implementation belongs to:

2D/5.

==================================================

18\. MINIMAL UI

==================================================

Build only:

TOP 100 TRADERS

TRADER PROFILE

MY TRADERS

WATCHLIST MANAGEMENT.

Reuse the existing Infrastructure Status from 2A.

Do NOT build:

Shadow Lab

Testnet UI

Mainnet UI

withdrawal UI

off-ramp UI.

==================================================

19\. AUDIT EVENTS

==================================================

Record:

TRADER_DISCOVERED

TRADER_PROFILE_VIEWED where useful

TRADER_FOLLOWED

TRADER_UNFOLLOWED

WATCHLIST_SLOT_REQUESTED

WATCHLIST_SLOT_RELEASED

WATCHLIST_FULL_ATTEMPT.

Never log secrets.

==================================================

20\. REQUIRED TESTS

==================================================

TEST 2B-01

Top 100 loads from real/cached backend data.

TEST 2B-02

Base44 refresh does NOT directly trigger unnecessary Nansen call.

TEST 2B-03

Unavailable metric displays:

NOT_AVAILABLE / INSUFFICIENT_DATA / PENDING_DATA

instead of invented number.

TEST 2B-04

Nansen empty top_positions is NOT interpreted as proof of no open

positions.

TEST 2B-05

FOLLOW creates durable relationship.

TEST 2B-06

FOLLOW does NOT authorize Live trading.

TEST 2B-07

FOLLOW does NOT authorize assets.

TEST 2B-08

UNFOLLOW retains audit/history.

TEST 2B-09

My Traders updates correctly.

TEST 2B-10

Watchlist reaches 10 / 10.

TEST 2B-11

11th Watchlist request is blocked pending explicit replacement.

TEST 2B-12

No existing trader is silently evicted.

TEST 2B-13

2B does NOT claim REAL_TIME_MONITORED before 2C monitoring exists.

TEST 2B-14

No exchange order submitted.

TEST 2B-15

No funds moved.

==================================================

21\. EVIDENCE

==================================================

For each TEST 2B-01 through 2B-15 return:

STATUS:

PASS / FAIL / UNVERIFIED

CONCRETE EVIDENCE

ACTUAL RESULT.

Do not use:

"implemented"

or:

"working"

as evidence by themselves.

Do not expose credentials.

==================================================

22\. NO TRADING PROOF

==================================================

Confirm with evidence:

Active Agent Wallet signer:

NO

Shadow financial execution:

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

23\. 2B COMPLETION REPORT

==================================================

Return only:

2B IMPLEMENTATION STATUS

TOP 100:

PASS / FAIL / UNVERIFIED

REAL/CACHED DATA:

PASS / FAIL / UNVERIFIED

NANSEN CACHE COMPLIANCE:

PASS / FAIL / UNVERIFIED

NANSEN POSITION LIMITATION:

PASS / FAIL / UNVERIFIED

TRADER PROFILE:

PASS / FAIL / UNVERIFIED

FOLLOW:

PASS / FAIL / UNVERIFIED

UNFOLLOW:

PASS / FAIL / UNVERIFIED

MY TRADERS:

PASS / FAIL / UNVERIFIED

WATCHLIST:

PASS / FAIL / UNVERIFIED

10-WALLET LIMIT:

PASS / FAIL / UNVERIFIED

11TH-WALLET BLOCK TEST:

PASS / FAIL / UNVERIFIED

NO SILENT EVICTION:

PASS / FAIL / UNVERIFIED

FOLLOW != LIVE:

PASS / FAIL / UNVERIFIED

FOLLOW != ASSET AUTHORIZATION:

PASS / FAIL / UNVERIFIED

NO FALSE REAL-TIME MONITORING CLAIM:

PASS / FAIL / UNVERIFIED

NO TRADING:

PASS / FAIL / UNVERIFIED

NO FUNDS MOVED:

PASS / FAIL / UNVERIFIED

BLOCKERS:

\[list or NONE\]

Finally:

2C READINESS:

GO / NO_GO

Then STOP.

Do NOT start 2C automatically.
