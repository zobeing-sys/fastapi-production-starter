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

## Owner withdrawal wallet (migration 0039)

The owner records the single address that withdrawals may go to. It is a
public Arbitrum One address: a self-custody wallet, or the USDC deposit
address of an exchange account in the owner's own name (Binance, network
"Arbitrum One"). Recording it moves no money.

Routes (service bearer token plus the owner's Base44 signature, v2 over the
exact body for POST, as for the automatic-selection consent):

| Route | Effect |
| --- | --- |
| `GET /service/withdrawal/wallet?owner_id=` | the owner's wallets, masked (`0x1234…abcd`) |
| `POST /service/withdrawal/wallet` | `{owner_id, address, network: "arbitrum", custody: "EXCHANGE_ACCOUNT" or "SELF_CUSTODY", label, confirm_last4, replace_existing, explicitly_authorized}` → 201 UNVERIFIED (200 if the same address is already recorded) |
| `POST /service/withdrawal/wallet/{id}/verify` | `{owner_id, tx_hash, received_in_destination_account, explicitly_authorized}` → VERIFIED |
| `POST /service/withdrawal/wallet/{id}/disable` | `{owner_id, explicitly_authorized}` |

Rules:

- The address must be a public `0x` address. A mixed-case address must
  have a valid checksum, and the owner retypes its last 4 characters, so a
  typo is refused instead of stored.
- One live wallet per owner and network, also enforced by the database. A
  different address is refused (409) unless `replace_existing` is true; the
  old one is then DISABLED, never silently replaced. A wallet with an open
  withdrawal cannot be replaced or disabled.
- VERIFIED needs both: the owner sends a small USDC test deposit to the
  address themself, and FomoCopy reads its receipt on Arbitrum One
  (`ARBITRUM_RPC_URL`, default the public RPC; only `eth_chainId` and
  `eth_getTransactionReceipt` can be called) and finds a successful transfer
  of native USDC (`0xaf88…5831`) to exactly this address; and the owner
  confirms it was credited to their account. A receipt can verify only one
  wallet.
- Every change is in `audit_events` (`OWNER_WALLET_REGISTERED`,
  `OWNER_WALLET_VERIFIED`, `OWNER_WALLET_DISABLED`).
- The route USDC Hyperliquid → Arbitrum is registered UNVERIFIED. It turns
  PRODUCTION_VALIDATED only after the 6A test, which is not built.

## What is left, each with the owner's explicit approval

1. 6A: owner wallet withdrawal from Hyperliquid (USDC, Arbitrum) to a
   verified owner address. Needs Prompt 5 GO and real funds.
2. 6B: an off-ramp provider sandbox account (Cameroon / XAF support is not
   verified for any provider yet).
3. 6C: USDC → XAF to Orange Money / MTN MoMo / bank, after 6B.
