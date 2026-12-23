# Mainnet (Prompt 5): foundation, locked

Status on 2026-12-23: **MAINNET_DISABLED. Nothing can trade on Mainnet.**

## What exists

- **States** (`app/mainnet/states.py`).
  - The nine states of Section 3, with transitions that never skip one of the three separate steps: infrastructure ready, then funded, then live authorized.
  - Every state can go to MAINNET_STOPPED.
- **Database lock.** The `ck_mainnet_activation_locked` constraint accepts only `MAINNET_DISABLED` and `MAINNET_STOPPED`.
  - Any other state needs a new migration, which needs the owner's explicit approval.
  - The `MAINNET` row of `execution_environments` is still locked off by its own constraint.
- **Section 0 prerequisite.** `mainnet_prerequisites.prompt4_verdict` is `NO_GO`, from the 2026-12-22 report. Only an independent re-audit can record `GO`.
- **Section 17 jurisdiction.** `jurisdiction_assessments` has no row, so the gate is `JURISDICTION_GATE_UNRESOLVED`.
  - Eligibility is never inferred from the server's location, a VPN or a proxy.
- **Capital profile** (`app/mainnet/capital.py`):
  - $100 of validation capital, in 10 units of $10;
  - $10 management reserve;
  - Auto Fallback of at most $25;
  - at most 3 positions;
  - the capital never grows on its own.
  - Leverage follows the owner decision: it mirrors the trader's leverage and margin mode.
- **Live authorization** (`app/mainnet/authorization.py`). A Mainnet NEW OPEN needs all three:
  - the trader is LIVE_AUTHORIZED;
  - the asset is LIVE_AUTHORIZED;
  - Asset Risk is RISK_NORMAL.

  BTC, ETH and SOL are seeded as candidates, all SHADOW_ONLY.
- **Gates** (`app/mainnet/readiness.py`):
  - the funding readiness checks of Section 21;
  - the live authorization blockers of Section 24;
  - `request_transition`, which records every request and applies one only when nothing blocks it.

  A Mainnet component that is not built yet is reported `NOT_BUILT`, never PASS.

## Route

`GET /service/mainnet/status?owner_id=…` (header `X-Service-Token`) shows:
- the state and the banner `MAINNET - REAL MONEY - DISABLED`;
- every check, and why it is closed;
- the capital profile;
- the trader and asset authorizations;
- the Mainnet order count, which must be 0.

## Not built (next lot, each step after explicit approval)

- Mainnet adapter.
- Agent Wallet.
- Nonce manager.
- Watchdog.
- Asset Risk wiring.
- Reconciliation.
- Emergency controls.
- Funding verification from the actual account (Section 22).

Before any of these, the Prompt 4 re-audit must return GO.
