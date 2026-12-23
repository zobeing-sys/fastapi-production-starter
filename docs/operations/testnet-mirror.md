# Testnet mirror: activation runbook (Prompt 4 lot 5a)

The mirror turns each new Shadow fill into one real **Testnet** order. It
never touches Mainnet. Everything is off until all the switches below are on.

## What must be true

| Switch | Where | Value |
| --- | --- | --- |
| `SHADOW_DECISION_ENGINE_ENABLED` | Shadow worker service | `true` |
| `SHADOW_PRODUCTION_APPROVED` | Shadow worker service (and API if `SHADOW_API_ENABLED`) | `true` (owner approval) |
| `SHADOW_PRIMARY_OWNER_ID` | Shadow worker service | the Base44 owner id (same as the API) |
| `SHADOW_BOOTSTRAP_CAPITAL` | Shadow worker service | `500.00` (recorded once if the owner has no capital) |
| `TESTNET_MIRROR_ENABLED` | Shadow worker service | `true` |
| `TESTNET_ORDER_SUBMISSION_ENABLED` | Shadow worker service | `true` |
| `HL_TESTNET_AGENT_PRIVATE_KEY` | Shadow worker service | the **Testnet** API Wallet key, typed by the owner in Railway |
| TESTNET execution switch | database | enabled |
| Agent Wallet | database | ACTIVE + APPROVED, address = key address |

The Shadow worker is `python -m app.workers.shadow_decision_worker`. It is a
separate Railway service; only one may run (advisory lock).

## Stop

Any one of these stops new Testnet orders at the next pass (2 s):

- set `TESTNET_MIRROR_ENABLED` to anything but `true` (stops the mirror only);
- set `TESTNET_ORDER_SUBMISSION_ENABLED` off (stops manual orders too);
- disable the TESTNET execution switch in the database.

Open Testnet positions stay open: close them from Base44 (manual FULL_CLOSE),
or with the emergency controls below.

## Reconciliation (blocker B3)

Once a minute, before mirroring, the Shadow worker compares the Testnet
account (`clearinghouseState`) with FomoCopy's ledger of it: the signed sum,
per asset, of the fills of the account's own `execution_orders` (matched by
client order id). Results go to `testnet_reconciliations`:

- `MATCH`: every asset agrees;
- `MISMATCH`: a position FomoCopy did not open, or a missed or extra fill. A
  HIGH incident `backend:TESTNET_LEDGER_MISMATCH` opens (global health goes to
  WATCH, Shadow keeps running) and closes at the next MATCH;
- `UNVERIFIED`: the account could not be read, or an order is in flight.

New Testnet entries are sent only while Global Health is HEALTHY (read again
just before the order: SAFE_MODE, REQUIRES_REVIEW, DEGRADED or WATCH skip the
entry as `global_health_<state>`) and while the latest result is a MATCH less than
5 minutes old; otherwise they are SKIPPED (`reconciliation_not_current`,
`reconciliation_mismatch`, `reconciliation_unverified`). Exits always go.

## Emergency controls (blocker B5)

Service-token routes under `/service/testnet/accounts/{account_id}`:

| Route | Effect |
| --- | --- |
| `GET /evidence?hours=24` | what happened over the window (B6): mirrored fills, orders by event type and status, unknown results, reconciliations, incidents, emergency controls, and the copy actions still without a filled Testnet order |
| `GET /safety` | latest reconciliation, STOP NEW RISK, stopped traders |
| `POST /stop-new-risk` `{"stopped": true}` | no new entry is mirrored (`new_risk_stopped`); `false` lifts it |
| `POST /traders/close-and-stop` `{"wallet_address": ...}` | the trader's entries are skipped (`trader_stopped`) and the Testnet size its copies opened is closed |
| `POST /traders/resume` | the trader is copied again |
| `POST /close-all` | STOP NEW RISK, then every open Testnet position is closed |

Closes are reduce-only IOC orders 5 % through the mid, never capped by the
entry notional, through the ordinary order gates (flag, key, agent, lease,
clock). A gate that refuses is reported per asset; call the route again.
Nothing here waits for a risk gate, and nothing reaches Mainnet.

## Evidence

- `testnet_mirror_records`: one row per Shadow fill looked at, with the
  outcome (`SUBMITTED`, `SKIPPED`, `REFUSED`) and the reason.
- `execution_orders`: the Testnet order, its status and exchange evidence.
- Worker logs: `Testnet mirror submitted=… skipped=… refused=…` and
  `Testnet mirror paused: <gate>`.

## Rules

- Entries older than 90 s are skipped, never sent late.
- Entries are cut down to 100 USD (Testnet cap). Exits are never refused for
  their value and are cut down to the open Testnet position.
- An exit that cannot be sent (no market or position data, a closed gate)
  waits; later fills wait behind it.
- Leverage and margin mode follow the copied trader (lot 5b, owner decision):
  before each entry the trader's current setting on the asset is read from
  the public Mainnet `clearinghouseState` (P1, shared budget: the service
  needs `HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE`), then an `updateLeverage`
  action is signed by the Testnet agent under the order gates (audit
  `TESTNET_LEVERAGE_SUBMITTED` / `TESTNET_LEVERAGE_RESULT`). The entry is
  never sent with another setting:
  - setting unreadable (no trader position, bad answer, budget): SKIPPED
    `trader_leverage_unavailable`;
  - above the Testnet asset's `maxLeverage`: REFUSED
    `leverage_above_testnet_max` (never lowered);
  - a Testnet position on the asset is open with another setting (another
    copied trader): REFUSED `leverage_conflict_open_position`;
  - the exchange refuses the change, or its answer is lost: REFUSED
    `leverage_update_refused` / `leverage_update_unknown`, no order.
  Exits never change the setting.
