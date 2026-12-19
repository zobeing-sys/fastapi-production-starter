"""B4 Shadow executor and Attribution Ledger on PostgreSQL. Synthetic data.

Prompt 3 Sections 29-30 and 41-52. SHADOW ONLY: prices and health are
injected, nothing reaches a network, an exchange or a signer.
"""

from __future__ import annotations

import ast
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.decision import shadow_fill as F
from app.decision import shadow_ledger as L
from app.decision.evidence import MarketSnapshot
from app.services.asset_risk_market_evidence import parse_meta_and_asset_ctxs
from tests.asset_risk_review_helpers import fixture_meta
from tests.day2_pipeline_helpers import MARK, World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)

pytestmark = pytest.mark.integration
D = Decimal
FLOOR = D("0.0005")  # 5 bps
FEE = D("0.00045")


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    yield world
    world.purge()


def rows(world, sql, **params):
    with world.engine.connect() as connection:
        return connection.execute(text(sql), {"o": world.owner, **params}).all()


def positions(world):
    return rows(world, """
        SELECT p.*, (SELECT status FROM shadow_position_events e
                     WHERE e.position_id = p.position_id
                     ORDER BY e.sequence DESC LIMIT 1) AS status
        FROM shadow_positions p WHERE owner_id = :o ORDER BY sequence""")


def mappings(world):
    return rows(world, """
        SELECT m.source_wallet, m.sizing_source, m.copy_relationship, m.position_id,
               e.mapping_status, e.attribution_size, e.attribution_notional,
               e.deferred_notional
        FROM shadow_position_mappings m
        JOIN LATERAL (SELECT * FROM shadow_mapping_events e
                      WHERE e.mapping_id = m.mapping_id
                      ORDER BY e.sequence DESC LIMIT 1) e ON true
        WHERE m.owner_id = :o ORDER BY m.sequence""")


def fills(world):
    return rows(world, "SELECT * FROM shadow_fills WHERE owner_id = :o "
                       "ORDER BY sequence")


def reconciliations(world):
    return rows(world, "SELECT * FROM shadow_reconciliations WHERE owner_id = :o "
                       "ORDER BY sequence")


def position_states(world, position_id):
    return [r.status for r in rows(
        world, "SELECT status FROM shadow_position_events WHERE position_id = :p "
               "ORDER BY sequence", p=position_id)]


def executed(world, wallet=None, side="LONG", **override):
    """A NEW OPEN executed at T+60 (Auto Fallback unless overridden)."""
    wallet = wallet or world.wallet
    event_id = world.event(wallet, world.coin, "OPEN", side=side)
    world.run()
    if override:
        world.override(event_id, **override)
    else:
        world.expire_timer(event_id)
    world.pending()
    assert world.entry_status(event_id) == "EXECUTED_SHADOW"
    return event_id


# --- Section 41: Shadow OPEN ------------------------------------------------


def test_t60_open_creates_a_mapped_position_with_a_simulated_fill(world):
    executed(world)
    [position] = positions(world)
    assert (position.asset, position.direction, position.status) == (
        world.coin, "LONG", "OPEN")
    [mapping] = mappings(world)
    assert (mapping.source_wallet, mapping.sizing_source, mapping.mapping_status) == (
        world.wallet, "AUTO_FALLBACK", "ACTIVE")
    assert mapping.attribution_notional == D("250")
    [fill] = fills(world)
    assert (fill.action, fill.side, fill.label, fill.price_status) == (
        "OPEN", "BUY", "SIMULATED", "KNOWN")
    assert fill.notional == D("250") and fill.size == mapping.attribution_size
    assert fill.reference_price == MARK  # OBSERVED
    assert fill.simulated_price == MARK * (1 + FLOOR)  # SIMULATED, adverse
    assert (fill.slippage_bps, fill.slippage_usd) == (D("5"), D("0.125"))
    assert (fill.fee_rate, fill.fee_usd) == (FEE, D("0.1125"))
    assert fill.market_observed_at <= fill.simulated_execution_at
    assert fill.decision_latency_seconds > 0
    assert fill.fill_model_version == F.FILL_MODEL_VERSION
    assert fill.detail["partial_fill_modeled"] is False
    [check] = reconciliations(world)
    assert (check.result, check.mismatch_codes) == ("MATCHED", [])


def test_accepted_open_without_t60_fills_nothing(world):
    world.event(world.wallet, world.coin, "OPEN")
    world.run()
    assert positions(world) == [] and fills(world) == []


def test_owner_choice_sets_the_sizing_source(world):
    executed(world, choice="BASE_UNIT")
    other = world.trader()
    executed(world, other, choice="CUSTOM", amount="40.00")
    by_wallet = {m.source_wallet: m for m in mappings(world)}
    assert (by_wallet[world.wallet].sizing_source,
            by_wallet[world.wallet].attribution_notional) == ("BASE_UNIT", D("100"))
    assert (by_wallet[other].sizing_source, by_wallet[other].attribution_notional) == (
        "USER_OVERRIDE", D("40"))


def test_short_open_sells_and_its_exit_buys(world):
    executed(world, side="SHORT")
    world.event(world.wallet, world.coin, "FULL_CLOSE", side="SHORT")
    world.run()
    opening, closing = fills(world)
    assert (opening.side, closing.side) == ("SELL", "BUY")
    assert opening.simulated_price == MARK * (1 - FLOOR)
    assert closing.simulated_price == MARK * (1 + FLOOR)


# --- Sections 42-46: lifecycle ----------------------------------------------


def test_increase_mirrors_without_a_timer(world):
    executed(world, choice="BASE_UNIT")
    event_id = world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    assert world.decision(event_id).decision_outcome == "ACCEPTED"
    assert world.entry(event_id) is None  # no 60-second timer after entry
    opening, increase = fills(world)
    assert (increase.action, increase.side, increase.notional) == (
        "INCREASE", "BUY", D("50"))
    [mapping] = mappings(world)
    assert mapping.attribution_notional == D("150")
    assert positions(world)[0].status == "OPEN"


def test_reduce_is_proportional_and_full_close_confirms_zero(world):
    executed(world)
    world.prices[world.coin] = MARK * D("1.1")
    world.event(world.wallet, world.coin, "REDUCE")  # half
    world.run()
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    opening, reduce, close = fills(world)
    assert (reduce.action, reduce.side, reduce.notional) == ("REDUCE", "SELL", D("125"))
    assert reduce.realized_pnl_gross == D("12.5")  # +10 % on $125, before costs
    assert (close.action, close.notional) == ("FULL_CLOSE", D("125"))
    assert opening.size - reduce.size - close.size == 0
    [mapping] = mappings(world)
    assert (mapping.mapping_status, mapping.attribution_notional) == ("CLOSED", 0)
    [position] = positions(world)
    assert position_states(world, position.position_id) == [
        "OPEN", "EXIT_RECONCILING", "CLOSED_CONFIRMED"]
    assert all(r.result == "MATCHED" for r in reconciliations(world))


def test_exit_without_market_data_is_still_mirrored(world):
    executed(world)
    world.prices.pop(world.coin)  # no price for the asset
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    close = fills(world)[-1]
    assert (close.price_status, close.reference_price, close.fee_usd) == (
        "UNKNOWN", None, None)
    assert positions(world)[0].status == "CLOSED_CONFIRMED"


def test_reversal_closes_then_opens_a_fresh_pending_entry(world):
    executed(world)
    event_id = world.event(world.wallet, world.coin, "REVERSAL", side="SHORT")
    world.run()
    [old] = positions(world)
    assert old.status == "CLOSED_CONFIRMED"
    assert world.entry(event_id).direction == "SHORT"  # the full NEW OPEN pipeline
    world.override(event_id)
    world.pending()
    new = positions(world)[-1]
    assert (new.direction, new.status) == ("SHORT", "OPEN")
    assert new.position_id != old.position_id


def test_deferred_reduction_marks_reduce_pending(world):
    executed(world, choice="CUSTOM", amount="15.00")
    world.event(world.wallet, world.coin, "REDUCE")  # $7.50 < $10 minimum
    world.run()
    assert len(fills(world)) == 1  # nothing filled yet (D1)
    [mapping] = mappings(world)
    assert (mapping.mapping_status, mapping.deferred_notional) == (
        "REDUCE_DEFERRED", D("7.5"))
    assert positions(world)[0].status == "REDUCE_PENDING"
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    close = fills(world)[-1]
    assert (close.action, close.notional) == ("FULL_CLOSE", D("15"))
    assert positions(world)[0].status == "CLOSED_CONFIRMED"


def test_below_minimum_close_is_flagged(world):
    executed(world, choice="CUSTOM", amount="15.00")
    world.event(world.wallet, world.coin, "REDUCE", after=D("0.2"))  # $12 of $15
    world.run()
    world.event(world.wallet, world.coin, "FULL_CLOSE")  # $3 left
    world.run()
    close = fills(world)[-1]
    assert close.detail["exit_flag"] == "EXIT_BELOW_MINIMUM_UNVERIFIED"
    [position] = positions(world)
    assert position.status == "CLOSED_CONFIRMED"


# --- Sections 48-49: independent attribution --------------------------------


def test_two_traders_share_a_position_with_independent_attribution(world):
    alpha, beta = world.wallet, world.trader()
    executed(world, alpha, choice="BASE_UNIT")
    executed(world, beta, choice="BASE_UNIT")
    [position] = positions(world)  # account-style: one BTC LONG
    by_wallet = {m.source_wallet: m for m in mappings(world)}
    assert {w: m.attribution_notional for w, m in by_wallet.items()} == {
        alpha: D("100"), beta: D("100")}
    assert {m.position_id for m in by_wallet.values()} == {position.position_id}
    world.event(alpha, world.coin, "REDUCE")
    world.run()
    by_wallet = {m.source_wallet: m for m in mappings(world)}
    assert by_wallet[alpha].attribution_notional == D("50")
    assert by_wallet[beta].attribution_notional == D("100")
    world.event(alpha, world.coin, "FULL_CLOSE")
    world.run()
    assert positions(world)[0].status == "OPEN"  # Beta still holds it
    world.event(beta, world.coin, "FULL_CLOSE")
    world.run()
    assert positions(world)[0].status == "CLOSED_CONFIRMED"


# --- Section 51: reconciliation ---------------------------------------------


def test_unknown_reduce_size_is_a_lifecycle_mismatch_and_audited(world):
    executed(world)
    world.event(world.wallet, world.coin, "REDUCE", before=D("0"))
    world.run()
    check = reconciliations(world)[-1]
    assert (check.result, check.mismatch_codes) == ("MISMATCH", ["LIFECYCLE_MISMATCH"])
    [audit] = rows(world, """
        SELECT * FROM audit_events WHERE action = :a AND target = :t""",
        a=L.RECONCILIATION_MISMATCH_AUDIT,
        t=f"shadow_position:{positions(world)[0].position_id}")
    assert audit.after_state["codes"] == ["LIFECYCLE_MISMATCH"]


def test_ledger_drift_is_detected_and_blocks_a_confirmed_close(world):
    event_id = executed(world)
    [mapping] = rows(world, "SELECT * FROM shadow_position_mappings "
                            "WHERE owner_id = :o")
    first = rows(world, "SELECT * FROM shadow_mapping_events WHERE mapping_id = :m",
                 m=mapping.mapping_id)[0]
    with world.engine.begin() as connection:  # a corrupt ledger row (append-only)
        connection.execute(text("""
            INSERT INTO shadow_mapping_events
                (mapping_id, owner_id, execution_intent_id, source_event_id,
                 mapping_status, attribution_size, attribution_notional,
                 entry_price, deferred_notional)
            VALUES (:m, :o, :i, :e, 'ACTIVE', 1, 999, 1, 0)
        """), {"m": mapping.mapping_id, "o": world.owner,
               "i": world.decision(event_id).execution_intent_id,
               "e": first.source_event_id})
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    check = reconciliations(world)[-1]
    assert "ATTRIBUTION_MISMATCH" in check.mismatch_codes
    position = positions(world)[0]
    assert position.status == "EXIT_FAILED_CRITICAL"  # never CLOSED_CONFIRMED
    assert "CLOSED_CONFIRMED" not in position_states(world, position.position_id)


# --- restart safety and storage rules ---------------------------------------


def test_repeated_passes_never_fill_twice(world):
    executed(world)
    world.event(world.wallet, world.coin, "REDUCE")
    for _ in range(3):
        world.run()
        world.pending()
    assert [f.action for f in fills(world)] == ["OPEN", "REDUCE"]


def test_one_fill_per_decision(world):
    executed(world)
    [fill] = fills(world)
    with pytest.raises(IntegrityError), world.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO shadow_fills (owner_id, position_id, mapping_id,
                execution_intent_id, action, side, size, notional, price_status,
                fee_rate, fill_model_version, simulated_execution_at)
            VALUES (:o, :p, :m, :i, 'OPEN', 'BUY', 1, 1, 'UNKNOWN', 0, 'x', now())
        """), {"o": world.owner, "p": fill.position_id, "m": fill.mapping_id,
               "i": fill.execution_intent_id})


@pytest.mark.parametrize("table", [
    "shadow_positions", "shadow_position_events", "shadow_position_mappings",
    "shadow_fills", "shadow_mapping_events", "shadow_reconciliations"])
def test_ledger_tables_are_append_only(world, table):
    executed(world)
    for statement in (f"UPDATE {table} SET owner_id = owner_id",
                      f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
        with (pytest.raises(DBAPIError, match="append-only"),
              world.engine.begin() as connection):
            connection.execute(text(statement))


def test_fill_cannot_use_a_later_price(world):
    executed(world)
    [fill] = fills(world)
    with pytest.raises(IntegrityError), world.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO shadow_fills (owner_id, position_id, mapping_id,
                execution_intent_id, action, side, size, notional, price_status,
                reference_price, simulated_price, slippage_bps, slippage_usd,
                fee_rate, fee_usd, market_observed_at, fill_model_version,
                simulated_execution_at)
            VALUES (:o, :p, :m, gen_random_uuid(), 'OPEN', 'BUY', 1, 1, 'KNOWN',
                    1, 1, 5, 0, 0, 0, now() + interval '1 second', 'x', now())
        """), {"o": world.owner, "p": fill.position_id, "m": fill.mapping_id})


def test_simulated_costs_count_as_daily_loss(world):
    executed(world)
    from app.decision.evidence import load_exposure
    with world.engine.connect() as connection:
        exposure = load_exposure(connection, world.owner, datetime.now(UTC))
    assert exposure.daily_loss(world.market()) == D("0.2375")  # fee + slippage


# --- pure fill model and reserve --------------------------------------------


def snapshot(coin="BTC", *, at=None, **ctx):
    entries = parse_meta_and_asset_ctxs(fixture_meta(coin, **ctx))
    if "impactPxs" in ctx:
        entries[coin][0]["ctx"]["impactPxs"] = ctx["impactPxs"]
    return MarketSnapshot(at or datetime.now(UTC) - timedelta(seconds=1), entries)


def test_impact_spread_above_the_floor_sets_slippage():
    market = snapshot(mark="100000", midPx="100000", impactPxs=["99800", "100100"])
    now = datetime.now(UTC)
    buy = F.simulate(action="OPEN", direction="LONG", notional=D("100"),
                     asset="BTC", market=market, decided_at=now)
    sell = F.simulate(action="REDUCE", direction="LONG", notional=D("100"),
                      asset="BTC", market=market, decided_at=now)
    assert (buy.side, buy.slippage_bps, buy.detail["slippage_basis"]) == (
        "BUY", D("10"), "IMPACT_SPREAD")
    assert (sell.side, sell.slippage_bps, sell.slippage_usd) == (
        "SELL", D("20"), D("0.2"))


def test_tight_spread_uses_the_floor():
    market = snapshot(mark="100000", midPx="100000", impactPxs=["99999", "100001"])
    fill = F.simulate(action="OPEN", direction="SHORT", notional=D("100"),
                      asset="BTC", market=market, decided_at=datetime.now(UTC))
    assert (fill.side, fill.slippage_bps, fill.detail["slippage_basis"]) == (
        "SELL", D("5"), "FLOOR")


def test_exit_costs_are_charged_on_the_value_executed():
    """v1.1.0: an exit pays on size x reference, not on the stale entry value."""
    market = snapshot(mark="110000", midPx="110000", impactPxs=["109999", "110001"])
    now = datetime.now(UTC)
    exit_fill = F.simulate(action="FULL_CLOSE", direction="LONG",
                           notional=D("125"), size=D("0.00125"), asset="BTC",
                           market=market, decided_at=now)
    assert D(exit_fill.detail["cost_basis_usd"]) == D("137.5")
    assert exit_fill.fee_usd == D("0.061875")
    assert exit_fill.slippage_usd == D("0.06875")
    entry = F.simulate(action="OPEN", direction="LONG", notional=D("125"),
                       size=D("0.00125"), asset="BTC", market=market,
                       decided_at=now)
    assert entry.fee_usd == D("0.05625")  # an entry's notional is already current


def test_a_snapshot_taken_after_the_decision_is_never_used():
    decided = datetime.now(UTC)
    market = snapshot(at=decided + timedelta(seconds=1))
    fill = F.simulate(action="FULL_CLOSE", direction="LONG", notional=D("10"),
                      asset="BTC", market=market, decided_at=decided)
    assert (fill.price_status, fill.reference_price) == ("UNKNOWN", None)


@pytest.mark.parametrize(("used", "state"), [
    ("0", "AVAILABLE"), ("1", "PARTIALLY_USED"), ("50", "HIGH_USAGE"),
    ("99.99", "HIGH_USAGE"), ("100", "EXHAUSTED"), ("150", "EXHAUSTED")])
def test_management_reserve_states(used, state):
    assert L.reserve_status(D("100"), D(used)) == state


def test_reserve_usage_sums_simulated_costs(world):
    executed(world)
    with world.engine.connect() as connection:
        used = L.reserve_usage(connection, world.owner,
                               datetime.now(UTC) - timedelta(hours=1))
    assert used == D("0.2375")


# --- Section 29: security boundary ------------------------------------------

FORBIDDEN = ("httpx", "requests", "aiohttp", "websockets", "urllib", "socket",
             "eth_account", "hyperliquid", "app.core.config",
             "app.services.hyperliquid_account_state",
             "app.services.hyperliquid_historical_fills", "app.services.nansen_probe")
ROOT = Path(__file__).resolve().parents[1]


def _imports(module: str) -> set[str]:
    path = ROOT / (module.replace(".", "/") + ".py")
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_shadow_executor_cannot_reach_an_exchange_or_a_key():
    seen, todo = set(), ["app.decision.shadow_ledger", "app.decision.shadow_fill"]
    while todo:
        module = todo.pop()
        if module in seen:
            continue
        seen.add(module)
        for name in _imports(module):
            assert not any(name == f or name.startswith(f + ".") for f in FORBIDDEN), (
                f"{module} imports {name}")
            if name.startswith("app.") and (
                ROOT / (name.replace(".", "/") + ".py")
            ).exists():
                todo.append(name)
    assert "app.decision.shadow_fill" in seen and len(seen) > 2
    assert "httpx" not in sys.modules.get("app.decision.shadow_ledger").__dict__
