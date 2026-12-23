"""Lot 6: automatic trader selection (owner consent, rule, rotation, API)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.routes.auto_selection import router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.selection import rule
from app.services import trader_selection as ts
from app.services.rate_limit_priority import RateLimitDenied
from tests.test_watchlist_api_bridge import (
    TEST_SIGNING_SECRET,
    encode_body,
    signed_headers,
)

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
DAY = rule.DAY_MS
OWNER = "auto-owner-0001"


# --- synthetic Hyperliquid data --------------------------------------------


def portfolio(*, days=200, value=100_000, pnl_total=20_000, month_pnl=3_000,
              dip=0, deposit_at=None):
    """allTime: a point every 5 days; PnL rises linearly (a dip can be added).
    ``deposit_at`` adds a transfer to the account value only (not PnL)."""
    values, pnls = [], []
    start = NOW_MS - days * DAY
    steps = days // 5
    for i in range(steps + 1):
        ts_ = start + i * 5 * DAY
        pnl = pnl_total * i / steps
        if dip and i == steps - 3:
            pnl -= dip
        extra = 50_000 if deposit_at is not None and i >= deposit_at else 0
        values.append([ts_, str(value + pnl + extra)])
        pnls.append([ts_, str(pnl)])
    month = [[NOW_MS - 30 * DAY + i * DAY, str(month_pnl * i / 30)] for i in range(31)]
    return [
        ["month", {"accountValueHistory": [], "pnlHistory": month}],
        ["allTime", {"accountValueHistory": values, "pnlHistory": pnls}],
    ]


def fills(n=50, pnl="10", big=None):
    out = [{"raw": {"closedPnl": pnl, "oid": i, "time": NOW_MS - i * 1000}}
           for i in range(n)]
    if big is not None:
        out.append({"raw": {"closedPnl": big, "oid": 10_000, "time": NOW_MS}})
    return out


# --- pure rule ---------------------------------------------------------------


def test_portfolio_metrics_measure_history_pnl_and_drawdown():
    m = rule.portfolio_metrics(portfolio(), now_ms=NOW_MS)
    assert m.history_days == 200
    assert m.pnl_30d == D(3000)
    assert D(8000) < m.pnl_90d < D(10_000)
    assert m.return_90d_pct > 0
    assert m.max_drawdown_pct == 0
    assert rule.portfolio_failures(m) == []


def test_transfers_do_not_count_as_pnl_or_drawdown():
    with_deposit = rule.portfolio_metrics(portfolio(deposit_at=30), now_ms=NOW_MS)
    assert with_deposit.max_drawdown_pct == 0
    assert with_deposit.pnl_90d == rule.portfolio_metrics(
        portfolio(), now_ms=NOW_MS).pnl_90d


def test_a_deep_dip_fails_the_drawdown_filter():
    m = rule.portfolio_metrics(portfolio(dip=60_000), now_ms=NOW_MS)
    assert m.max_drawdown_pct > rule.MAX_DRAWDOWN_PCT
    assert "drawdown_over_35_pct" in rule.portfolio_failures(m)


def test_a_tiny_starting_account_gives_no_percentage():
    """Seen on 2026-12-23: a few cents 90 days ago, then $1.7M of PnL, read
    as a 10^14 % return and overflowed the evaluation table."""
    payload = portfolio()
    start = NOW_MS - 100 * DAY
    payload[1][1]["accountValueHistory"] = [[start, "0.01"],
                                            [NOW_MS, "1700000.01"]]
    payload[1][1]["pnlHistory"] = [[start, "0"], [NOW_MS - DAY, "-300"],
                                   [NOW_MS, "1700000"]]
    m = rule.portfolio_metrics(payload, now_ms=NOW_MS)
    assert m.pnl_90d > 0
    assert m.return_90d_pct is None and m.max_drawdown_pct is None
    assert {"return_90d_unmeasurable", "drawdown_over_35_pct"} <= set(
        rule.portfolio_failures(m))


def test_missing_data_fails_every_filter_it_feeds():
    m = rule.portfolio_metrics([], now_ms=NOW_MS)
    assert set(rule.portfolio_failures(m)) == {
        "history_under_90_days", "pnl_30d_not_positive", "pnl_90d_not_positive",
        "drawdown_over_35_pct", "return_90d_unmeasurable"}
    young = rule.portfolio_metrics(portfolio(days=60), now_ms=NOW_MS)
    assert "history_under_90_days" in rule.portfolio_failures(young)
    losing = rule.portfolio_metrics(portfolio(pnl_total=-5000, month_pnl=-1),
                                    now_ms=NOW_MS)
    assert {"pnl_30d_not_positive", "pnl_90d_not_positive"} <= set(
        rule.portfolio_failures(losing))


def test_fill_metrics_group_one_order_and_catch_concentration():
    spread = rule.fill_metrics(fills(), truncated=False)
    assert spread.top_trade_share_pct == 2
    assert rule.fill_failures(spread) == []
    one_big = rule.fill_metrics(fills(big="1000"), truncated=False)
    assert one_big.top_trade_share_pct > rule.MAX_TOP_TRADE_SHARE_PCT
    assert rule.fill_failures(one_big) == ["gains_concentrated"]
    split = [{"raw": {"closedPnl": "500", "oid": 7}} for _ in range(3)] + fills(10)
    assert rule.fill_metrics(split, truncated=False).top_trade_share_pct > 90


def test_too_many_fills_is_not_copyable():
    assert "rhythm_not_copyable" in rule.fill_failures(
        rule.fill_metrics(fills(10_000), truncated=False))
    assert "rhythm_not_copyable" in rule.fill_failures(
        rule.fill_metrics(fills(5), truncated=True))


def test_verdict_and_ranking_bonus():
    m = rule.portfolio_metrics(portfolio(), now_ms=NOW_MS)
    passed = rule.verdict(m, rule.fill_metrics(fills(), truncated=False))
    assert passed.passed and passed.score == m.return_90d_pct
    assert not rule.verdict(m, None).passed
    assert rule.rank_key(D(5), owner_follows=True, is_member=False) > \
        rule.rank_key(D(14), owner_follows=False, is_member=False)


def test_leverage_is_not_a_filter():
    assert "leverage" not in " ".join(rule.portfolio_failures(
        rule.portfolio_metrics([], now_ms=NOW_MS)))


# --- database ---------------------------------------------------------------


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("auto_selection_members", "trader_selection_evaluations",
                      "auto_selection_consents", "trader_watchlist",
                      "shadow_trader_pause_events"):
            c.execute(text(f"DELETE FROM {table}"))
        c.execute(text("UPDATE trader_follows SET status = 'UNFOLLOWED', "
                       "unfollowed_at = now() WHERE status = 'FOLLOWED'"))
        c.execute(text("UPDATE trader_candidates SET last_seen_at = :old "
                       "WHERE source = 'nansen'"),
                  {"old": NOW - timedelta(days=30)})
    try:
        yield engine, factory
    finally:
        engine.dispose()


def add_candidates(engine, n, *, source="nansen"):
    wallets = ["0x" + uuid4().hex + uuid4().hex[:8] for _ in range(n)]
    with engine.begin() as c:
        for w in wallets:
            c.execute(text("""
                INSERT INTO trader_candidates
                    (id, wallet_address, source, first_seen_at, last_seen_at)
                VALUES (gen_random_uuid(), :w, :s, :now, :now)
            """), {"w": w, "s": source, "now": NOW})
    return wallets


class Fake:
    """Hyperliquid stand-in: per-wallet portfolio and fills."""

    def __init__(self, good=(), deny=False):
        self.good = set(good)
        self.calls = []
        self.deny = deny

    def info(self, body):
        self.calls.append(body["user"])
        if self.deny:
            raise RateLimitDenied("hyperliquid_info", "TRADER_SELECTION",
                                  "priority_ceiling_reached")
        if body["user"] in self.good:
            return portfolio()
        return portfolio(pnl_total=-5000, month_pnl=-10)

    def fill_reader(self, wallet, cursor):
        return fills()


def tick(engine, factory, fake, now=NOW):
    return ts.selection_tick(engine, factory, OWNER, now=now, info=fake.info,
                             fill_reader=fake.fill_reader)


def grant(engine, granted=True):
    with engine.begin() as c:
        return ts.record_consent(c, OWNER, granted=granted, actor="test")


def members(engine):
    with engine.connect() as c:
        return {r.wallet_address: r for r in c.execute(text(
            "SELECT * FROM auto_selection_members WHERE owner_id = :o"),
            {"o": OWNER})}


def watch(engine, wallet):
    with engine.connect() as c:
        return c.execute(text(
            "SELECT status, monitoring_authorized, slot_number "
            "FROM trader_watchlist WHERE owner_id = :o AND wallet_address = :w"),
            {"o": OWNER, "w": wallet}).one_or_none()


def follow_status(engine, wallet):
    with engine.connect() as c:
        return c.execute(text(
            "SELECT f.status FROM trader_follows f JOIN trader_candidates c "
            "ON c.id = f.trader_candidate_id WHERE c.wallet_address = :w"),
            {"w": wallet}).scalar_one_or_none()


def test_without_consent_nothing_is_read_or_selected(db):
    engine, factory = db
    add_candidates(engine, 3)
    fake = Fake()
    result = tick(engine, factory, fake)
    assert fake.calls == [] and result.evaluated == 0 and result.actions == []
    assert members(engine) == {}


def test_consent_selects_only_traders_that_pass(db):
    engine, factory = db
    good, bad = add_candidates(engine, 2)
    fake = Fake(good={good})
    assert grant(engine)
    assert not grant(engine)  # unchanged state appends nothing
    result = tick(engine, factory, fake)
    assert result.evaluated == 2 and result.passed == 1
    assert list(members(engine)) == [good]
    member = members(engine)[good]
    assert member.origin == "AUTO" and member.status == "SELECTED"
    entry = watch(engine, good)
    assert entry.status == "SUBSCRIBING" and entry.monitoring_authorized
    assert entry.slot_number is not None
    assert follow_status(engine, good) == "FOLLOWED"
    assert watch(engine, bad) is None
    with engine.connect() as c:
        reasons = c.execute(text(
            "SELECT fail_reasons FROM trader_selection_evaluations "
            "WHERE wallet_address = :w"), {"w": bad}).scalar_one()
        audit = c.execute(text(
            "SELECT count(*) FROM audit_events "
            "WHERE action = 'AUTO_SELECTION_TRADER_SELECTED' AND target = :w"),
            {"w": good}).scalar_one()
    assert "pnl_90d_not_positive" in reasons and audit == 1
    # Evaluated today: the next tick reads nothing more.
    fake.calls.clear()
    tick(engine, factory, fake, now=NOW + timedelta(minutes=1))
    assert fake.calls == []


def test_evaluation_is_paced_and_daily(db):
    engine, factory = db
    add_candidates(engine, 5)
    grant(engine)
    fake = Fake()
    assert tick(engine, factory, fake).evaluated == ts.EVALUATIONS_PER_TICK
    tick(engine, factory, fake)
    tick(engine, factory, fake)
    assert len(fake.calls) == 5
    fake.calls.clear()
    tick(engine, factory, fake, now=NOW + timedelta(hours=25))
    assert len(fake.calls) == ts.EVALUATIONS_PER_TICK


def test_rate_limit_stops_the_tick_without_a_record(db):
    engine, factory = db
    add_candidates(engine, 2)
    grant(engine)
    result = tick(engine, factory, Fake(deny=True))
    assert result.evaluated == 0
    assert result.stopped_reason == "rate_limited:priority_ceiling_reached"
    with engine.connect() as c:
        assert c.execute(text(
            "SELECT count(*) FROM trader_selection_evaluations")).scalar_one() == 0


def test_a_row_that_cannot_be_stored_never_blocks_the_others(db, monkeypatch):
    engine, factory = db
    bad, good = add_candidates(engine, 2)
    grant(engine)
    real = ts.record_evaluation

    def record(connection, candidate_id, wallet, evaluation, *, now):
        if wallet == bad:
            raise ValueError("numeric field overflow")
        return real(connection, candidate_id, wallet, evaluation, now=now)

    monkeypatch.setattr(ts, "record_evaluation", record)
    result = tick(engine, factory, Fake(good=[good]))
    assert result.evaluated == 1
    with engine.connect() as c:
        stored = c.execute(text(
            "SELECT wallet_address FROM trader_selection_evaluations")).scalars()
        assert list(stored) == [good]


def test_unreadable_data_fails_and_is_retried_sooner(db):
    engine, factory = db
    [wallet] = add_candidates(engine, 1)
    grant(engine)

    class Broken(Fake):
        def info(self, body):
            self.calls.append(body["user"])
            raise RuntimeError("Hyperliquid public info unavailable")

    broken = Broken()
    tick(engine, factory, broken)
    with engine.connect() as c:
        assert c.execute(text(
            "SELECT fail_reasons FROM trader_selection_evaluations")).scalar_one() \
            == ["data_unavailable"]
    tick(engine, factory, broken, now=NOW + timedelta(hours=7))
    assert broken.calls == [wallet, wallet]


def test_revocation_winds_down_then_releases(db, monkeypatch):
    engine, factory = db
    [good] = add_candidates(engine, 1)
    grant(engine)
    tick(engine, factory, Fake(good={good}))
    assert members(engine)[good].status == "SELECTED"

    grant(engine, False)
    monkeypatch.setattr(ts, "_has_open_shadow_position", lambda *a: True)
    fake = Fake(good={good})
    tick(engine, factory, fake, now=NOW + timedelta(minutes=5))
    assert fake.calls == []  # no evaluation without consent
    member = members(engine)[good]
    assert member.status == "WINDING_DOWN"
    assert member.retire_reason == "authorization_revoked"
    assert watch(engine, good).monitoring_authorized  # exits still followed
    with engine.connect() as c:
        paused = c.execute(text(
            "SELECT new_risk_paused FROM shadow_trader_pause_events "
            "WHERE owner_id = :o ORDER BY sequence DESC LIMIT 1"),
            {"o": OWNER}).scalar_one()
    assert paused is True

    monkeypatch.setattr(ts, "_has_open_shadow_position", lambda *a: False)
    tick(engine, factory, fake, now=NOW + timedelta(minutes=10))
    assert members(engine)[good].status == "RETIRED"
    assert follow_status(engine, good) == "UNFOLLOWED"
    entry = watch(engine, good)
    assert entry.monitoring_authorized is False and entry.status == "RELEASING"


def test_a_failing_member_is_rotated_out(db, monkeypatch):
    engine, factory = db
    [wallet] = add_candidates(engine, 1)
    grant(engine)
    tick(engine, factory, Fake(good={wallet}))
    monkeypatch.setattr(ts, "_has_open_shadow_position", lambda *a: False)
    tick(engine, factory, Fake(good=set()), now=NOW + timedelta(hours=25))
    member = members(engine)[wallet]
    assert member.status == "RETIRED"
    assert member.retire_reason == "no_longer_selected"


def test_owner_follow_is_kept_as_a_follow_when_released(db, monkeypatch):
    engine, factory = db
    [wallet] = add_candidates(engine, 1, source="owner_follow_test")
    from app.services.trader_follow import follow_trader
    with factory.begin() as session:
        follow_trader(session, wallet)
    grant(engine)
    tick(engine, factory, Fake(good={wallet}))
    assert members(engine)[wallet].origin == "OWNER_FOLLOW"
    grant(engine, False)
    monkeypatch.setattr(ts, "_has_open_shadow_position", lambda *a: False)
    tick(engine, factory, Fake(), now=NOW + timedelta(minutes=5))
    assert members(engine)[wallet].status == "RETIRED"
    assert follow_status(engine, wallet) == "FOLLOWED"
    assert watch(engine, wallet).monitoring_authorized is False


def test_owner_follows_rank_first_and_manual_monitoring_is_left_alone(db):
    engine, factory = db
    auto, owned, manual = add_candidates(engine, 3)
    from app.services.trader_follow import follow_trader
    from app.services.trader_watchlist_service import (
        grant_monitoring_consent,
        request_monitoring,
    )
    with factory.begin() as session:
        follow_trader(session, owned)
        follow_trader(session, manual)
        grant_monitoring_consent(session, owner_id=OWNER, wallet=manual)
        request_monitoring(session, owner_id=OWNER, wallet=manual)
    grant(engine)

    class Scores(Fake):
        def info(self, body):
            self.calls.append(body["user"])
            return portfolio(pnl_total=40_000 if body["user"] == auto else 20_000)

    fake = Scores()
    for _ in range(2):
        tick(engine, factory, fake)
    with factory.begin() as session:
        live = {m.trader_candidate_id: m for m in ts._members(session, OWNER)}
        ranking = ts._ranking(session, OWNER, now=NOW, members=live)
    order = [r.wallet_address for r in ranking]
    assert order.index(owned) < order.index(auto)  # bonus beats a higher score
    assert manual not in members(engine)  # owner's own monitoring untouched
    assert set(members(engine)) == {auto, owned} and len(live) == 2


def test_no_trading_operations_in_selection_modules():
    import inspect

    forbidden = {"order", "orders", "sign", "withdraw", "transfer", "trade",
                 "execute", "buy", "sell", "submit"}
    for module in (rule, ts):
        for name, member in inspect.getmembers(module, inspect.isfunction):
            if member.__module__ == module.__name__:
                assert not forbidden & set(name.lower().split("_")), name


# --- API ---------------------------------------------------------------------


@pytest.fixture
def api(db):
    engine, factory = db
    token = "auto-selection-test-token-1234567890"
    app = FastAPI()
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.settings = get_settings().model_copy(update={
        "backend_service_token": token,
        "watchlist_signing_secret": TEST_SIGNING_SECRET})
    app.include_router(router)
    with TestClient(app) as client:
        yield client, token, engine


def post(client, token, body):
    raw = encode_body(body)
    headers = signed_headers(token, body["owner_id"], "POST",
                             "/service/auto-selection", body_bytes=raw)
    headers["Content-Type"] = "application/json"
    return client.post("/service/auto-selection", content=raw, headers=headers)


def test_api_turns_selection_on_and_off_with_a_signed_request(api):
    client, token, engine = api
    headers = signed_headers(token, OWNER, "GET", "/service/auto-selection",
                             {"owner_id": OWNER})
    view = client.get("/service/auto-selection", params={"owner_id": OWNER},
                      headers=headers).json()
    assert view["authorized"] is False and view["trading"] == "disabled"
    assert view["thresholds"]["max_drawdown_pct"] == "35"

    on = post(client, token, {"owner_id": OWNER, "enabled": True,
                              "explicitly_authorized": True})
    assert on.status_code == 200 and on.json()["authorized"] and on.json()["changed"]
    again = post(client, token, {"owner_id": OWNER, "enabled": True,
                                 "explicitly_authorized": True})
    assert again.json()["changed"] is False
    off = post(client, token, {"owner_id": OWNER, "enabled": False,
                               "explicitly_authorized": True})
    assert off.json()["authorized"] is False
    with engine.connect() as c:
        actions = [r.action for r in c.execute(text(
            "SELECT action FROM audit_events WHERE target = :t ORDER BY id"),
            {"t": f"owner:{OWNER}"})]
    assert actions[-2:] == ["AUTO_SELECTION_GRANTED", "AUTO_SELECTION_REVOKED"]


def test_api_refuses_unsigned_or_unconfirmed_changes(api):
    client, token, _ = api
    body = {"owner_id": OWNER, "enabled": True, "explicitly_authorized": False}
    assert post(client, token, body).status_code == 403
    raw = encode_body({**body, "explicitly_authorized": True})
    bad = client.post("/service/auto-selection", content=raw, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    assert bad.status_code in (401, 403)
    tampered = signed_headers(token, OWNER, "POST", "/service/auto-selection",
                              body_bytes=encode_body(body))
    tampered["Content-Type"] = "application/json"
    assert client.post("/service/auto-selection", content=raw,
                       headers=tampered).status_code in (401, 403)
    assert json.loads(raw)["enabled"] is True


# --- rate-limit fit (production finding: a 120-weight fills page never fit
# under the P3 ceiling beside the monitoring baseline) ----------------------


def test_fills_are_read_under_their_own_p2_class_and_portfolio_stays_p3():
    from app.services.rate_limit_priority import (
        P2,
        P3,
        WORK_CLASS_PRIORITY,
        current_work_class,
    )

    seen = {}

    def info(body):
        seen["portfolio"] = current_work_class()
        return portfolio()

    def reader(wallet, cursor):
        seen["fills"] = current_work_class()
        return fills()

    from app.services.rate_limit_priority import request_priority
    with request_priority(ts.TRADER_SELECTION):
        ts.evaluate_wallet("0x" + "1" * 40, now_ms=NOW_MS, info=info,
                           fill_reader=reader, sleep=lambda s: None)
    assert seen == {"portfolio": "TRADER_SELECTION",
                    "fills": "TRADER_SELECTION_FILLS"}
    assert WORK_CLASS_PRIORITY["TRADER_SELECTION"] == P3
    assert WORK_CLASS_PRIORITY["TRADER_SELECTION_FILLS"] == P2


def test_full_window_on_fills_waits_and_retries_instead_of_losing_the_portfolio():
    pauses, attempts = [], []

    def reader(wallet, cursor):
        attempts.append(cursor)
        if len(attempts) < 3:
            raise RateLimitDenied("hyperliquid_info", "TRADER_SELECTION_FILLS",
                                  "priority_ceiling_reached")
        return fills()

    portfolio_calls = []

    def info(body):
        portfolio_calls.append(body)
        return portfolio()

    evaluation = ts.evaluate_wallet("0x" + "2" * 40, now_ms=NOW_MS, info=info,
                                    fill_reader=reader, sleep=pauses.append)
    assert evaluation.verdict.passed
    assert len(portfolio_calls) == 1
    assert pauses == [ts.FILL_RETRY_PAUSE_SECONDS] * 2


def test_other_refusals_and_exhausted_retries_still_stop():
    def paused(wallet, cursor):
        raise RateLimitDenied("hyperliquid_info", "TRADER_SELECTION_FILLS",
                              "paused_for_recovery")

    pauses = []
    with pytest.raises(RateLimitDenied):
        ts.evaluate_wallet("0x" + "3" * 40, now_ms=NOW_MS,
                           info=lambda b: portfolio(), fill_reader=paused,
                           sleep=pauses.append)
    assert pauses == []

    def full(wallet, cursor):
        raise RateLimitDenied("hyperliquid_info", "TRADER_SELECTION_FILLS",
                              "priority_ceiling_reached")

    with pytest.raises(RateLimitDenied):
        ts.evaluate_wallet("0x" + "4" * 40, now_ms=NOW_MS,
                           info=lambda b: portfolio(), fill_reader=full,
                           sleep=pauses.append)
    assert len(pauses) == ts.FILL_RETRY_ATTEMPTS - 1


def test_a_fills_page_fits_beside_the_monitoring_baseline():
    """With the recommended 600 budget and about 50 of monitoring weight in
    the window, portfolio (20, P3) and one fills page (120, P2) both fit;
    the fills page would not fit under the P3 ceiling."""
    import math

    from app.services.rate_limit_priority import (
        P2,
        P3,
        PRIORITY_CEILINGS,
        RECOMMENDED_HYPERLIQUID_WEIGHT_BUDGET,
        hyperliquid_request_weight,
    )

    budget = RECOMMENDED_HYPERLIQUID_WEIGHT_BUDGET
    page = hyperliquid_request_weight(
        {"type": "userFillsByTime", "user": "0x" + "5" * 40,
         "startTime": 0}, environ={}).reserve_weight
    used = 50 + 20
    assert used + page > math.floor(budget * PRIORITY_CEILINGS[P3])
    assert used + page <= math.floor(budget * PRIORITY_CEILINGS[P2])


def test_selection_fills_leave_room_for_the_asset_risk_refresh():
    """Production finding (night of 2026-12-22): selection fills at P2 filled
    the P2 ceiling and the asset-risk refresh was refused. Fills now stop at
    40 % of the window; asset risk keeps the room up to the P2 ceiling."""
    from app.services.rate_limit_priority import (
        ASSET_RISK_REFRESH,
        P2,
        TRADER_SELECTION_FILLS,
        ProviderRateLimiter,
    )

    limiter = ProviderRateLimiter("hyperliquid_info", 600, clock=lambda: 0.0)
    assert limiter.try_acquire(TRADER_SELECTION_FILLS, 120).allowed
    assert limiter.try_acquire(TRADER_SELECTION_FILLS, 120).allowed
    denied = limiter.try_acquire(TRADER_SELECTION_FILLS, 120)
    assert not denied.allowed and denied.reason == "priority_ceiling_reached"
    assert limiter.try_acquire(ASSET_RISK_REFRESH, 20).allowed
    assert P2 == 2
