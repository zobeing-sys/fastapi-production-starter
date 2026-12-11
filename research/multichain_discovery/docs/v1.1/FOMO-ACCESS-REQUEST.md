# FOMO data-access request (DRAFT, NOT SENT)

| Field | Value |
|---|---|
| Status | Draft for the product owner to review and send personally. Claude will not send it |
| Recipient (published) | FOMO Labs Inc. The only contact address their [Terms of Service](https://fomo.family/terms) (last updated 2026-10-26) publish is `support@fomo.family`. A partnerships contact was not found |
| Why it is needed | FOMO Terms §16 prohibit automated tools, scrapers or crawlers to extract data "except through functionality we expressly authorize". The only list of FOMO builder addresses comes from a third party (DefiLlama). Without FOMO's written confirmation, FomoCopy cannot verify that any trade was submitted through FOMO |
| Consistency | Same structure and tone as the separate Involio request (INVO thread); the two requests are independent |
| Placeholders | `[…]` to be filled by the owner. No personal data is included in this draft |

---

**Subject:** Request for official builder addresses and authorized read-only access to public trader data

Hello FOMO team,

I am [role] of FomoCopy, an application in development that observes public trading behaviour on Hyperliquid in a simulation-only ("Shadow") mode. FomoCopy does not place orders on behalf of anyone through FOMO, does not hold user funds and does not use FOMO accounts or credentials.

We want to describe correctly which public trades were made through FOMO, and we want to do that only with information you publish or authorize. We have read your Terms of Service, including Section 16, and we do not access fomo.family or the FOMO apps with automated tools. We would like to ask for the following:

1. **Official Hyperliquid builder addresses.** Could you confirm in writing the builder address or addresses FOMO uses on Hyperliquid (for perpetuals, spot, outcome markets and social trading, if they differ), with the dates each was in use, and tell us how you would announce changes? Public analytics list `0xb838e4d1c8bcf71fa8e63299d5aa3258c83d6adb` and `0x2a2b6b093a9813fbd8cddae800c3d17d46460d17`; we treat these as unconfirmed until you confirm them.
2. **Other chains.** If FOMO routes Solana or other-chain trades through identifiable fee, referral or program accounts, would you share those addresses so we can recognise FOMO-routed transactions without guessing?
3. **Authorized access to public trader information.** Is there an official API, data feed or other authorized method for reading public trader profiles, leaderboards and their associated public wallet addresses? If so, we would like to know the terms, rate limits and attribution requirements. If not, would you grant written permission for limited read-only access under conditions you set?
4. **Wallet mapping and consent.** Where a public FOMO profile shows trading activity, is the link between the profile and its on-chain wallet something users have agreed to make public? We would only use mappings that users have made public or that you confirm.
5. **Use restrictions.** Please let us know any restrictions on how we may display FOMO's name, attribution labels or data.

What we commit to:

- Read-only use. No trading, signing or account actions through FOMO.
- No scraping, crawling or reverse engineering of FOMO software.
- Attributing a trade to FOMO only when it matches an address you have confirmed, and labelling everything else as unverified.
- Honouring removal requests and any rate limits or terms you set.
- Not presenting FomoCopy as affiliated with or endorsed by FOMO.

Thank you for considering this. I am happy to discuss it on a call.

Best regards,
[Name]
[Role], FomoCopy
[Contact]

---

## Internal notes (not part of the message)

- Until a written answer arrives: attribution stays `UNVERIFIED_EXECUTION_APPLICATION`; the app registry keeps both addresses as `THIRD_PARTY` (source: DefiLlama `factory/hyperliquid.ts`).
- A written confirmation would be stored as an evidence record (source `PLATFORM_OFFICIAL_STATEMENT`, document hash) and only then change ownership to `OFFICIAL`.
- Hyperliquid's public builder-fills files (`stats-data.hyperliquid.xyz/Mainnet/builder_fills/…`) are published by Hyperliquid, not FOMO, so reading them does not depend on FOMO's terms; they still only prove the builder address, not FOMO ownership.
