**PROMPT 2A/5 — Infrastructure Foundation**

**Version courte à copier dans Base44**

PROJECT: FomoCopy V1

PARENT PHASE: Prompt 2/6

EXECUTION BLOCK: 2A/5

GOAL:

Build ONLY the technical infrastructure foundation required for the

later Day-1 blocks.

Prompt 1 Master remains authoritative.

==================================================

1\. BUILD ONLY THIS

==================================================

Set up the architecture:

BASE44

= UI / Control Plane only.

EXTERNAL 24/7 BACKEND

= authoritative backend.

POSTGRESQL

= durable state.

Prepare secure server-side connectivity for:

Nansen

Hyperliquid Info API

Hyperliquid WebSocket.

==================================================

2\. BASE44 BOUNDARY

==================================================

Base44 must NOT host the authoritative:

persistent WebSocket worker

trading worker

Watchdog

recovery worker

Nonce Manager

signer.

Base44 may only call the external backend through authenticated APIs.

==================================================

3\. SECRETS

==================================================

Keep server-side only:

NANSEN_API_KEY

PostgreSQL credentials

backend authentication secrets.

Never expose secret values to Base44/frontend.

Do NOT configure any active Testnet/Mainnet trading key in this block.

==================================================

4\. POSTGRESQL

==================================================

Create the minimum durable infrastructure foundation required now.

Include at least:

system_connections

service_health

infrastructure_events

audit_events

worker_registry

runtime_configuration_metadata.

Do not create unnecessary later-phase financial tables yet.

==================================================

5\. CONNECTION STATUS

==================================================

For:

External Backend

PostgreSQL

Nansen

Hyperliquid Info

Hyperliquid WebSocket capability

Base44-to-Backend

use:

NOT_CONFIGURED

CONNECTING

CONNECTED

DEGRADED

UNAVAILABLE

FAILED.

Never show mock/placeholder connectivity as CONNECTED.

==================================================

6\. SAFE CONNECTIVITY TESTS

==================================================

Verify:

A. external backend responds.

B. PostgreSQL connects.

C. PostgreSQL data survives backend restart/reconnect.

D. Base44 can securely read backend status.

E. frontend cannot access raw secrets.

F. Nansen server-side connectivity works,

   otherwise report NOT_CONFIGURED/UNVERIFIED honestly.

G. Hyperliquid Info read-only connectivity works.

H. external backend can establish a Hyperliquid WebSocket and receive

   safe public/non-financial data.

I. WebSocket can disconnect cleanly.

J. Base44 accessible + backend unavailable must NOT appear HEALTHY.

==================================================

7\. MINIMAL STATUS UI

==================================================

Create only a small:

INFRASTRUCTURE STATUS

view showing:

Backend

PostgreSQL

Nansen

Hyperliquid Info

Hyperliquid WebSocket

Base44-to-Backend

Clock Health.

Display prominently:

MODE: INFRASTRUCTURE SETUP

TRADING: DISABLED.

==================================================

8\. DO NOT BUILD YET

==================================================

Do NOT build:

Top 100

Trader Profile

Follow / Unfollow

My Traders

10-wallet Watchlist

real trader monitoring

OPEN/INCREASE/REDUCE/CLOSE detection

Asset Registry

Asset Risk Engine

Decision Engine

Risk Engine

Shadow Trading

60-second timer

Testnet execution

Mainnet execution

withdrawal

off-ramp.

==================================================

9\. ABSOLUTE SAFETY RULE

==================================================

There must be:

NO ACTIVE ORDER-SUBMISSION PATH.

NO ACTIVE AGENT WALLET SIGNER.

NO TESTNET ORDER.

NO MAINNET ORDER.

NO FUND MOVEMENT.

==================================================

10\. COMPLETION EVIDENCE

==================================================

For each test A-J return:

STATUS:

PASS / FAIL / UNVERIFIED

CONCRETE EVIDENCE

ACTUAL RESULT.

Do not mark PASS based only on a statement such as:

"implemented"

or

"working".

Do not reveal secret values.

==================================================

11\. FINAL REPORT

==================================================

Return only:

2A IMPLEMENTATION STATUS

Backend: PASS/FAIL/UNVERIFIED

PostgreSQL: PASS/FAIL/UNVERIFIED

Database Persistence: PASS/FAIL/UNVERIFIED

Base44-to-Backend: PASS/FAIL/UNVERIFIED

Secret Isolation: PASS/FAIL/UNVERIFIED

Nansen: PASS/FAIL/UNVERIFIED

Hyperliquid Info: PASS/FAIL/UNVERIFIED

Hyperliquid WebSocket Capability: PASS/FAIL/UNVERIFIED

False-Green Test: PASS/FAIL/UNVERIFIED

Clock Health: PASS/FAIL/UNVERIFIED

Active Signer: YES/NO

Testnet Orders: 0 expected

Mainnet Orders: 0 expected

Funds Moved: NO expected

BLOCKERS:

\[list or NONE\]

2B READINESS:

GO / NO_GO

Then STOP.

Do NOT start 2B automatically.
