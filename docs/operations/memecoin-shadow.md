# Memecoin Shadow (Solana spot): observation only

Fomo Tokens and pump.fun traders trade memecoins **on Solana, at spot**. This is not Hyperliquid, so the FomoCopy engine cannot copy those trades.

This module only **watches** them and computes what a copy would have returned. FomoCopy holds no Solana key, signs nothing and sends no Solana transaction.

## How it works

- **Wallets.** The owner follows public Solana addresses: `POST /service/memecoin/wallets` with `owner_id`, `wallet_address`, `source` (FOMO, PUMPFUN or MANUAL), `label` and `actor`. `POST /service/memecoin/wallets/{address}/state` with `active` pauses or resumes a wallet.
- **Reading.** The trader-discovery worker reads every minute, but only while `MEMECOIN_SHADOW_ENABLED=true`.
  - For each active wallet, it reads the newest signatures (at most 50 per pass), then each transaction. This uses only `getSignaturesForAddress` and `getTransaction` on `SOLANA_RPC_URL` (default: the public `https://api.mainnet-beta.solana.com`).
  - Only a clear swap is recorded: one token in exchange for SOL (native or wrapped) or USDC. Failed transactions, transfers, token-to-token swaps and airdrops give nothing.
  - On the first pass of a wallet, only its last 50 signatures are read. History before that is not backfilled.
- **SOL price.** It is the Hyperliquid SOL mid, read once per pass. It is stored only with a swap that happened less than 5 minutes earlier; an older swap keeps no USD price.
- **Report.** `GET /service/memecoin/ranking?owner_id=…` gives, per wallet:
  - closed and open entries;
  - win rate;
  - the trader's average return and the average copy return;
  - the trader's realized PnL in SOL;
  - the median hold time;
  - the excluded trades.
- **How the report counts.**
  - Lots are matched first in, first out. An entry counts only once it is fully sold.
  - The copy return applies **an assumed 2% per side** (slippage and fees of a follower who comes after the trader). That is an assumption, not a measurement.
  - A wallet counts as having enough evidence only from 10 closed entries.
- A wallet whose median hold is under 1 minute is marked `too_fast_to_copy`. A follower cannot buy and sell in time behind a sniper bot. Such wallets are ranked last.

## First real check (2026-12-23)

- The parser was tested on recent pump.fun transactions:
  - 10 swaps were recognized;
  - SOL-to-USDC conversions were rightly ignored;
  - bot and relay transactions gave nothing.
- One real wallet, over its last 40 signatures:
  - 32 swaps and 15 closed entries;
  - a 27% win rate;
  - an average copy return of -5.5% after the assumed friction;
  - a median hold of 6 seconds, which marks it `too_fast_to_copy`.
- Two fixes came out of this check:
  - the reader now accepts transaction version 1;
  - transaction reads are paced, because the public RPC answers 429 when called too fast.

## Limits

- A trader active enough to make more than 50 transactions within one minute can leave a gap: only the newest 50 are read.
- The cost of a first buy includes the token account rent (about 0.002 SOL) and any platform fee, because that is what the wallet really paid.
- The public RPC is rate limited. Use a private RPC via `SOLANA_RPC_URL` if there are many wallets.

## Rug check and decision journal

- **Rug check.** Each paper entry opened is checked once, in a separate thread: mint and freeze authority, Token-2022 rules that can block, tax or take tokens, and the share of the ten largest holders (30% at most, pools and other program-held accounts left out). It uses `getAccountInfo`, `getTokenLargestAccounts` and `getMultipleAccounts`.
- **It blocks nothing.** The verdict is stored with the entry, and the strategy lab compares `RUG_PASS` with `RUG_BLOCK`. A check made more than 5 minutes after the entry is ignored.
- **Not checked:** locked liquidity, the creator's past tokens, multisig holders. A PASS is not a proof of safety.
- **Journal.** `GET /service/memecoin/journal?owner_id=…&limit=100` lists each simulated buy, skip and sell, newest first, with its reason.
- `MEMECOIN_RUG_CHECK_ENABLED=false` turns the check off. Everything else works before migration 0042 is applied.
