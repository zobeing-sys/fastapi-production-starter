# Withdrawals (Prompt 6): foundation only

Spec: `docs/specs/PROMPT_6_WITHDRAW_ANYTIME.md`.

**Nothing in FomoCopy can move money.** There is no transfer, withdrawal or
payout call anywhere in `app/` (a test fails if one appears). The trading
agent never withdraws; a withdrawal is never autonomous.

## What exists (migration 0036)

| Table | Purpose |
| --- | --- |
| `offramp_providers` | provider and activation state; starts NOT_CONFIGURED |
| `provider_routes` | settlement route registry; starts UNVERIFIED |
| `beneficiaries` | owner-controlled destinations, masked; an owner wallet is a public `0x…` address only |
| `withdrawal_quotes` | provider quotes (guaranteed quotes need an expiry) |
| `withdrawals` | one Withdrawal Intent per row, 19 states |
| `withdrawal_capital_holds` | at most one live hold per intent (unique index) |
| `withdrawal_events` | state history |
| `provider_webhook_events` | one row per provider event, applied at most once |

Rules in `app/withdrawal/`:

- `safe_amount.py`: Safe Withdrawable = min(exchange withdrawable, equity −
  margin × 1.5 − pending order margin − Management Reserve) − holds − fees,
  never negative. Stale or unresolved state gives 0 and
  `WITHDRAWAL_REQUIRES_REVIEW`. A request above it offers the safe amount,
  never a close. `capital_impact` proposes a lower approved capital for
  review when the projected equity cannot support the current one.
- `states.py`: allowed transitions; terminal states never move; money in
  flight cannot be canceled.
- `intents.py`: prepare (moves nothing), confirm (revalidates the live safe
  amount, needs a VERIFIED owner beneficiary and a PRODUCTION_VALIDATED route,
  idempotent, one hold, stops at CAPITAL_HELD), cancel (releases the hold),
  provider events (deduplicated; unauthenticated ones are stored, never
  applied).
- `health.py`: `GET /service/withdrawal/health` is UNAVAILABLE with reasons
  until a route is validated; `GET /service/withdrawal/history` lists intents
  with masked destinations.

## What is left, each with the owner's explicit approval

1. 6A: owner wallet withdrawal from Hyperliquid (USDC, Arbitrum) to a
   verified owner address. Needs Prompt 5 GO and real funds.
2. 6B: an off-ramp provider sandbox account (Cameroon / XAF support is not
   verified for any provider yet).
3. 6C: USDC → XAF to Orange Money / MTN MoMo / bank, after 6B.
