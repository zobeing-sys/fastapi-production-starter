"""Real-money trend trial on Hyperliquid, executed only on the owner's click.

The owner decided on 2026-12-25 to try the daily trend strategy (20/50-day
moving averages) with real money: BTC and ETH only, 25 USD each, 1x isolated
margin. FomoCopy computes the signal once a day and raises an alert when a
coin's side changes; nothing is sent until the owner presses "Execute" in the
app. Copy trading on Mainnet stays locked (``app.mainnet``); this package is a
separate, narrowly capped path:

- one alert, one click, at most one close and one open on one coin;
- hard caps in code (coins, 25 USD per order, 1x isolated, IOC only);
- new risk refused below 35 USD of account value, and the trial paused;
- an emergency "close all" that only reduces;
- the Agent Wallet key (``HL_TREND_MAINNET_AGENT_KEY``) can trade but never
  withdraw, and is read only by ``signer.py``;
- sending is off unless ``TREND_TRIAL_MAINNET_ENABLED=true``; a preflight
  builds and signs the orders without sending them.
"""
