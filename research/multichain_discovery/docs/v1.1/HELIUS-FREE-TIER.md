# Helius Free tier: feasibility for V1.1 Discovery (no paid services)

| Field | Value |
|---|---|
| Decision | MC-7: evaluate the Free tier only; do not subscribe to paid services |
| Verdict | **Feasible for research volumes** (≤ 10 research wallets, sampled copy discovery, ≤ 200 risk evaluations/day) at an estimated **≈ 40 % of the monthly credits** with an internal hard cap at 60 %. Not suitable as a production dependency: no SLA, webhook and credit-exhaustion behaviour not fit for an authoritative path |
| Sources (fetched 2026-12-11) | [Plans](https://helius.dev/docs/billing/plans), [Credits](https://helius.dev/docs/billing/credits), [Rate limits](https://helius.dev/docs/billing/rate-limits), [Webhook FAQ](https://www.helius.dev/docs/webhooks/faqs), [Solana public RPC](https://solana.com/docs/references/clusters) |

## 1. Free-tier facts (cited)

| Item | Free tier |
|---|---|
| Price / credits | $0, 1M credits per month |
| Standard RPC | 10 req/s; over limit → HTTP 429 |
| DAS and Enhanced APIs | 2 req/s |
| `getProgramAccounts` | 5 req/s |
| Historical batch | `getTransaction` up to 100 items per request; `getTransactionsForAddress` no batch requests |
| LaserStream WebSocket | Standard Solana methods only (no Helius extensions); 5 concurrent connections, 1,000 subscriptions per connection |
| LaserStream gRPC | Devnet only |
| Parsed Streams | 5 connections, 25 subscriptions per connection, 1 credit per event |
| Webhooks | max 5, up to 100k addresses each; 1 credit per delivered event; sent when a matching tx is **confirmed**; 3 retries 1 s apart, then the event is **lost**; Free webhooks can be auto-disabled after a 24-hour evaluation window; duplicates possible |
| Support | Community only, no SLA |
| Credit costs | standard RPC call 1; `getTransactionsForAddress` 10 per 100 full txs (min 10); Parsed Events 10 per request; DAS 10; WebSocket/LaserStream data 20 credits per MB (2 per 0.1 MB) |
| Not documented | behaviour when the 1M credits are used up; whether a card is needed; API-key count on Free; whether `getTransactionsForAddress` has any plan restriction (it is listed without one) |
| Not used | "Agent" plan (same limits, but needs a one-time $10 USDC payment = paid) |

Fallback without any account: Solana public RPC, 100 req/10 s per IP and "not intended for production applications".

## 2. Workload budget (volumes INFERRED; caps are design values)

| Workload | Method | Volume assumption | Credits / day |
|---|---|---|---|
| W1 Research wallet signals (10 wallets) | LaserStream WSS `logsSubscribe` `mentions:[wallet]`, commitment `finalized`; 1 connection, 10 subscriptions | 50 tx/wallet/day × 4 KB logs ≈ 2 MB | ≈ 40 |
| W2 Fetch those txs | `getTransaction` (finalized, jsonParsed) | 500 | 500 |
| W3 Reconciliation (missed WS messages) | `getSignaturesForAddress` every 10 min per wallet | 1,440 | 1,440 |
| W4 Copy-discovery windows | `getTransactionsForAddress` on the bonding curve, 120 s after a leader buy; **sampled max 100 windows/day** | 10-50 each | ≤ 3,000 |
| W5 Candidate verification | `getTransactionsForAddress` on candidate wallet, ≤ 5 pages; max 20 candidates/day | ≤ 50 each | ≤ 1,000 |
| W6 Memecoin risk evaluations | account reads + 30-60 min curve history; max 200/day | ≤ 36 each | ≤ 7,200 |
| **Total** | | | **≈ 13,200/day ≈ 400k/month (≈ 40 %)** |

Not used on Free: webhooks (need a public HTTPS endpoint = new production ingress; deliver `confirmed`, can drop events), per-curve streaming subscriptions (busy mints produce MB/min: at 300 tx/min × 4 KB ≈ 1.2 MB/min ≈ 34,000 credits/day per mint, INFERRED), Enhanced/Parsed APIs (10 credits/request and 2 req/s; we decode pump.fun ourselves).

## 3. Internal limits (proposed)

| Limit | Value | Behaviour when reached |
|---|---|---|
| Monthly credits | **600,000** (60 % of Free) | stop W4, W5, W6 for the rest of the month; keep W1-W3 |
| Daily credits | **20,000** | stop W4/W5 first, then W6; W1-W3 continue |
| Request rate | **4 req/s** RPC (40 % of 10), 0 Enhanced/DAS | token bucket; 429 → exponential backoff 2 s to 5 min, all workloads pause |
| WS | 1 connection, ≤ 10 subscriptions | reconnect with backoff; W3 covers gaps |
| Credit accounting | every call recorded with its documented credit cost; daily report | budget exceeded → fail closed (risk = UNKNOWN, discovery skipped) |

Priority inside the budget: W3 reconciliation > W2 > W1 > W6 > W5 > W4.

## 4. Risks of relying on Free

1. Unknown behaviour at credit exhaustion → the internal 60 % cap must stop us long before.
2. No SLA, community support → Discovery may be unavailable; nothing in Day-1 or Prompt 3 depends on it (by design).
3. Prices and limits can change → the worker reads its caps from code constants with a version, and the daily report compares actual credits used with the plan page.
4. One API key: it allows `sendTransaction` on Helius's side. The worker cannot sign (no keys, no signing library) and its client allowlists read methods only; a test must assert no send method is reachable.
5. The key is a secret: Railway variable only when (if) deployed; never in the repo or project files.
