"""Scheduled Nansen Top 100 refresh (Prompt 2B sections 3-4).

Runs as its own process, separate from the authoritative position worker,
so Nansen latency or failure can never delay heartbeat, monitoring,
reconciliation or recovery work (Prompt 2E section 23: Nansen refresh is
the lowest priority). Discovery itself never touches watchlist, consent or
position data.

Each tick only calls run_discovery_once(trigger="SCHEDULED"). Whether a
Nansen request is actually sent is decided there, from configuration and
durable PostgreSQL refresh records: enablement, manual budget confirmation,
declared per-request cost, the 30-60 minute refresh interval, the rolling
24-hour credit budget and the single-refresh advisory lock. A tick that is
not due costs one database read and no Nansen credits.

Each tick then runs one automatic trader selection tick (Lot 6) for the
configured owner (``SHADOW_PRIMARY_OWNER_ID``): nothing is evaluated or
selected unless that owner granted the automatic selection authorization.
See app/services/trader_selection.py.

Each tick then reads new Solana swaps of the owner's followed memecoin
wallets (``app.memecoin``), only while ``MEMECOIN_SHADOW_ENABLED=true``.
Each swap seen is also followed on paper (``app.memecoin.paper``) at the
market price readable when it was seen. With ``MEMECOIN_STREAM_ENABLED=true``
two background threads also watch the wallets live (``app.memecoin.stream``)
so swaps are seen within seconds; the poll stays as the safety net.
That is observation only: no Solana key, no transaction.

Start with: python -m app.workers.trader_discovery_worker

OBSERVATION ONLY. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.session import create_engine_from_settings
from app.memecoin import ingest as memecoin_ingest
from app.memecoin import paper, paper_report, rug_check, solana_rpc, stream
from app.memecoin.ingest import ingest_pass
from app.memecoin.market import market_quote
from app.paper_strategy import candidates as candidate_paper
from app.paper_strategy import leader_copy as leader_copy_paper
from app.paper_strategy import trend as trend_paper
from app.services.rate_limit_priority import configure_rate_limit_store
from app.services.trader_discovery import run_discovery_once
from app.services.trader_selection import selection_tick

LOG = logging.getLogger("fomocopy.trader_discovery_worker")

# How often the scheduler checks whether a refresh is due. The refresh
# interval itself is NANSEN_DISCOVERY_REFRESH_MINUTES (default 60).
TICK_SECONDS = 60
# Followed memecoin wallets are read less often than the discovery tick: each
# pass costs one Solana RPC call per wallet, and a few minutes of delay does
# not change what a Shadow report measures.
MEMECOIN_INTERVAL_ENV = "MEMECOIN_INTERVAL_SECONDS"
DEFAULT_MEMECOIN_INTERVAL_SECONDS = 300

STOP = False


def request_stop(_signum: int, _frame: object) -> None:
    global STOP
    STOP = True


def run_scheduler_tick(engine, session_factory, **kwargs) -> dict:
    """Run one scheduled refresh attempt. Never raises."""
    try:
        result = run_discovery_once(
            engine,
            session_factory,
            trigger="SCHEDULED",
            **kwargs,
        )
    except Exception as exc:  # noqa: BLE001 - the scheduler must keep running
        LOG.exception("Scheduled discovery tick failed")
        return {"result": "TICK_FAILED", "error": type(exc).__name__}
    # Results carry counts and statuses only, never the API key.
    LOG.info(
        "Scheduled discovery result=%s saved=%s",
        result.get("result"),
        result.get("records_saved"),
    )
    return result


def run_selection_tick(engine, session_factory, owner_id: str, **kwargs) -> dict:
    """Run one automatic selection tick. Never raises."""
    if not owner_id:
        return {"result": "NO_OWNER"}
    try:
        result = selection_tick(engine, session_factory, owner_id, **kwargs)
    except Exception as exc:  # noqa: BLE001 - the scheduler must keep running
        LOG.exception("Automatic selection tick failed")
        return {"result": "TICK_FAILED", "error": type(exc).__name__}
    if result.evaluated or result.actions or result.stopped_reason:
        LOG.info("Automatic selection evaluated=%s passed=%s actions=%s stopped=%s",
                 result.evaluated, result.passed, ",".join(result.actions) or "-",
                 result.stopped_reason or "-")
    return {"result": "OK", "evaluated": result.evaluated,
            "actions": result.actions, "stopped_reason": result.stopped_reason}


def hyperliquid_sol_price() -> Decimal | None:
    """SOL mid from Hyperliquid's public allMids (read-only)."""
    from app.services.hyperliquid_account_state import post_info_request
    from app.services.rate_limit_priority import MARKET_DATA, request_priority

    with request_priority(MARKET_DATA):
        mids = post_info_request({"type": "allMids"})
    value = (mids or {}).get("SOL")
    return Decimal(str(value)) if value else None


class CachedPrice:
    """The SOL price, read again at most once a minute; None if unavailable."""

    def __init__(self, read=hyperliquid_sol_price, ttl: float = 60.0,
                 clock=time.monotonic):
        self.read, self.ttl, self.clock = read, ttl, clock
        self.value: Decimal | None = None
        self.at: float | None = None
        self.lock = threading.Lock()

    def __call__(self) -> Decimal | None:
        with self.lock:
            if self.at is None or self.clock() - self.at >= self.ttl:
                self.at = self.clock()
                try:
                    self.value = self.read()
                except Exception:  # noqa: BLE001 - USD left empty, not wrong
                    LOG.warning("SOL price unavailable")
                    self.value = None
            return self.value


def paper_hook(engine, owner_id: str, rpc, sol_price, checker=None):
    """Follow each swap seen on paper, at the market price read then; each
    entry opened is then given to the rug check, which never delays it."""
    def hook(swap, detected_at, via):
        sol_usd = sol_price()

        def quote(mint, at):
            return market_quote(rpc, mint, at, sol_usd=sol_usd)

        done = paper.on_swap(engine, owner_id, swap, detected_at=detected_at,
                             via=via, quote=quote, sol_usd=sol_usd)
        if checker is not None and done == "OPEN":
            checker.submit(swap.wallet, swap.signature, swap.mint)
    return hook


SOL_PRICE = CachedPrice()


def run_memecoin_tick(engine, owner_id: str, checker=None, **kwargs) -> dict:
    """Read new memecoin swaps of followed Solana wallets. Never raises."""
    try:
        sol_price = kwargs.pop("sol_price", SOL_PRICE)
        if "rpc" not in kwargs and "on_swap" not in kwargs:
            kwargs["rpc"] = solana_rpc.http_transport()
            kwargs["on_swap"] = paper_hook(engine, owner_id, kwargs["rpc"],
                                           sol_price, checker)
        result = ingest_pass(engine, owner_id, now=datetime.now(UTC),
                             sol_price=sol_price, **kwargs)
    except Exception as exc:  # noqa: BLE001 - the scheduler must keep running
        LOG.exception("Memecoin Shadow tick failed")
        return {"result": "TICK_FAILED", "error": type(exc).__name__}
    if result is None:
        return {"result": "DISABLED"}
    if result.swaps or result.failed_wallets:
        LOG.info("Memecoin Shadow wallets=%s transactions=%s swaps=%s failed=%s",
                 result.wallets, result.transactions, result.swaps,
                 len(result.failed_wallets))
    return {"result": "OK", "swaps": result.swaps}


PAPER_SUMMARY_SECONDS = 3600
# The trend paper test reads at the lowest priority; when that share of the
# Hyperliquid budget is taken it is tried again 30 minutes later, the same day.
TREND_RETRY_SECONDS = 1800


def log_paper_evidence(engine, owner_id: str) -> dict | None:
    """One line an hour on how far the paper evidence has come. Never raises."""
    if not (owner_id and memecoin_ingest.enabled()):
        return None
    try:
        with engine.connect() as connection:
            summary = paper_report.evidence(connection, owner_id)
    except Exception:  # noqa: BLE001 - a summary must never stop the worker
        LOG.warning("Memecoin paper evidence unavailable")
        return None
    LOG.info("Memecoin paper evidence %s",
             " ".join(f"{k}={v}" for k, v in summary.items()))
    return summary


def trend_info(body, attempts: int = 5, wait=time.sleep):
    """One public market-data read for the trend paper test.

    Candles and funding are market data (P2): the lowest share of the
    Hyperliquid budget is held by trader selection most of the day. A read
    refused by the shared limiter waits and is tried again, a few times.
    """
    from app.services.hyperliquid_account_state import post_info_request
    from app.services.rate_limit_priority import (
        MARKET_DATA,
        RateLimitDenied,
        request_priority,
    )

    for attempt in range(attempts):
        try:
            with request_priority(MARKET_DATA):
                return post_info_request(body)
        except RateLimitDenied as exc:
            if attempt == attempts - 1:
                raise
            wait(min(60.0, exc.retry_after_seconds or 15.0))
    return None


def log_trend_paper(now: datetime | None = None, info=None,
                    pause=None) -> dict | None:
    """Daily forward paper result of the trend strategy. Never raises."""
    trend = trend_paper

    if os.environ.get("TREND_PAPER_ENABLED", "true").lower() != "true":
        return None
    now = now or datetime.now(UTC)
    if info is None:
        info = trend_info
    try:
        result = (trend.evaluate(info, now, pause) if pause
                  else trend.evaluate(info, now))
    except Exception as exc:  # noqa: BLE001 - must never stop the worker
        LOG.warning("Trend paper unavailable: %s", type(exc).__name__)
        return None
    positions = ",".join(f"{k}:{v}" for k, v in result["positions"].items())
    LOG.info("Trend paper start=%s days=%s return=%s max_drawdown=%s "
             "buy_and_hold=%s trades=%s positions=%s", result["start"],
             result["days"], result["return"], result["max_drawdown"],
             result["buy_and_hold_return"], result["trades"], positions or "-")
    return result


def log_candidate_paper(now: datetime | None = None, info=None,
                        pause=None) -> dict | None:
    """Daily forward paper result of the two candidate strategies (ensemble
    with volatility target, funding carry). Never raises."""
    if os.environ.get("TREND_PAPER_ENABLED", "true").lower() != "true":
        return None
    now = now or datetime.now(UTC)
    if info is None:
        info = trend_info
    try:
        result = (candidate_paper.evaluate(info, now, pause) if pause
                  else candidate_paper.evaluate(info, now))
    except Exception as exc:  # noqa: BLE001 - must never stop the worker
        LOG.warning("Candidate paper unavailable: %s", type(exc).__name__)
        return None
    ens, carry = result["ensemble"], result["carry"]
    weights = ",".join(f"{k}:{v}" for k, v in ens["weights"].items())
    LOG.info("Candidate paper start=%s ensemble_days=%s ensemble_return=%s "
             "ensemble_max_drawdown=%s ensemble_changes=%s weights=%s "
             "carry_days=%s carry_return=%s carry_max_drawdown=%s",
             result["start"], ens["days"], ens["return"], ens["max_drawdown"],
             ens["changes"], weights or "-", carry["days"], carry["return"],
             carry["max_drawdown"])
    return result


def log_leader_copy_paper(now: datetime | None = None, info=None,
                          pause=None) -> dict | None:
    """Daily forward paper copy of each group of Hyperliquid leaders: the
    leaders' own return beside a copier's (2 min late, fees, funding).
    One line per group already started. Never raises; None means retry."""
    if os.environ.get("TREND_PAPER_ENABLED", "true").lower() != "true":
        return None
    now = now or datetime.now(UTC)
    if info is None:
        info = trend_info
    kwargs = {"pause": pause} if pause else {}
    results = {}
    for name, users, start in leader_copy_paper.GROUPS:
        if now < start:
            continue
        try:
            result = leader_copy_paper.evaluate(info, now, users=users,
                                                start=start, **kwargs)
        except Exception as exc:  # noqa: BLE001 - must never stop the worker
            LOG.warning("%s unavailable: %s", name, type(exc).__name__)
            return None
        detail = ",".join(
            f"{k}:{round(v['trader'], 4)}/{round(v['copy'], 4)}/{v['trades']}"
            for k, v in result["detail"].items())
        LOG.info("%s start=%s days=%s leaders=%s trader=%s "
                 "copy=%s copy_positive=%s detail=%s", name, result["start"],
                 result["days"], result["leaders"], result["trader"],
                 result["copy"], result["copy_positive"], detail or "-")
        results[name] = result
    return results


def record_trend_trial_signals(engine, result: dict, now: datetime):
    """Store BTC/ETH sides for the trend trial; an alert is raised when a
    side changes. Never raises."""
    from app.trend_trial import service as trend_trial

    try:
        raised = trend_trial.record_signals(
            engine, trend_trial.signal_day(now), result.get("positions") or {})
    except Exception as exc:  # noqa: BLE001 - must never stop the worker
        LOG.warning("Trend trial signals unavailable: %s", type(exc).__name__)
        return None
    LOG.info("Trend trial signals positions=%s alerts_raised=%s",
             ",".join(f"{k}:{v}" for k, v in (result.get("positions") or {})
                      .items() if k in trend_trial.COINS), len(raised))
    return raised


def memecoin_interval_seconds(environ=None) -> int:
    raw = (environ if environ is not None else os.environ).get(
        MEMECOIN_INTERVAL_ENV)
    try:
        value = int(raw) if raw else DEFAULT_MEMECOIN_INTERVAL_SECONDS
    except ValueError:
        return DEFAULT_MEMECOIN_INTERVAL_SECONDS
    return max(TICK_SECONDS, value)


def memecoin_due(last_run: float | None, now: float, interval: int) -> bool:
    return last_run is None or now - last_run >= interval


def start_memecoin_stream(engine, owner_id: str,
                          stop: threading.Event,
                          checker=None) -> list[threading.Thread]:
    """Watch the followed wallets live, in two daemon threads."""
    if not (owner_id and memecoin_ingest.enabled() and stream.enabled()):
        return []
    rpc = solana_rpc.http_transport()
    hook = paper_hook(engine, owner_id, rpc, SOL_PRICE, checker)

    def handle(wallet, signature, seen_at):
        memecoin_ingest.read_notice(engine, wallet, signature, seen_at,
                                    rpc=rpc, sol_usd=SOL_PRICE(), on_swap=hook)

    notices = stream.NoticeQueue(handle)
    watcher = stream.WalletStream(
        stream.ws_url(),
        lambda: memecoin_ingest.live_wallets(engine, owner_id,
                                             datetime.now(UTC)),
        notices.notice)
    threads = [threading.Thread(target=watcher.run, args=(stop,),
                                name="memecoin-stream", daemon=True),
               threading.Thread(target=notices.run, args=(stop,),
                                name="memecoin-notices", daemon=True)]
    for thread in threads:
        thread.start()
    LOG.info("Memecoin live stream started")
    return threads


def run() -> None:
    global STOP
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    settings = get_settings()
    engine = create_engine_from_settings(settings)
    configure_rate_limit_store(engine, producer="trader-discovery")
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    memecoin_interval = memecoin_interval_seconds()
    memecoin_last: float | None = None
    summary_last: float | None = None
    trend_last_day = None
    trend_last_try: float | None = None
    leader_last_day = None
    leader_last_try: float | None = None
    stream_stop = threading.Event()
    checker = None
    if settings.shadow_primary_owner_id and memecoin_ingest.enabled():
        checker = rug_check.start(engine, settings.shadow_primary_owner_id,
                                  stream_stop)
    start_memecoin_stream(engine, settings.shadow_primary_owner_id,
                          stream_stop, checker)
    try:
        while not STOP:
            run_scheduler_tick(engine, session_factory)
            run_selection_tick(engine, session_factory,
                               settings.shadow_primary_owner_id)
            if memecoin_due(memecoin_last, time.monotonic(), memecoin_interval):
                memecoin_last = time.monotonic()
                run_memecoin_tick(engine, settings.shadow_primary_owner_id,
                                  checker)
            if memecoin_due(summary_last, time.monotonic(),
                            PAPER_SUMMARY_SECONDS):
                summary_last = time.monotonic()
                log_paper_evidence(engine, settings.shadow_primary_owner_id)
            now_utc = datetime.now(UTC)
            if (trend_paper.due(now_utc, trend_last_day)
                    and memecoin_due(trend_last_try, time.monotonic(),
                                     TREND_RETRY_SECONDS)):
                trend_last_try = time.monotonic()
                trend = log_trend_paper(now_utc)
                if trend is not None:
                    trend_last_day = (now_utc - timedelta(minutes=10)).date()
                    record_trend_trial_signals(engine, trend, now_utc)
                    log_candidate_paper(now_utc)
            if (trend_last_day is not None and leader_last_day != trend_last_day
                    and memecoin_due(leader_last_try, time.monotonic(),
                                     TREND_RETRY_SECONDS)):
                leader_last_try = time.monotonic()
                if log_leader_copy_paper(now_utc) is not None:
                    leader_last_day = trend_last_day
            deadline = time.monotonic() + TICK_SECONDS
            while not STOP and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    finally:
        stream_stop.set()
        engine.dispose()
        STOP = False


if __name__ == "__main__":
    run()
