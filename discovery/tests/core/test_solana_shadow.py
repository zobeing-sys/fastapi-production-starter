from datetime import timedelta
from decimal import Decimal

import pytest

from discovery.core.checkpoints import CheckpointStore
from discovery.core.evidence import EvidenceSource
from discovery.core.identity import Chain, InstrumentRef, WalletRef
from discovery.core.solana_pump import normalize_transaction
from discovery.core.solana_shadow import (
    AssetAuthorization,
    ReplayFill,
    ReplayLedger,
    ReplayRejection,
    asset_authorization_state,
    ingest_wallet,
    quote_buy_atoms,
    quote_sell_lamports,
    resolve_token_identity,
)

from .factory import (
    FixtureSolanaSource,
    at,
    fixture_evidence,
    mint_account,
    pump_tx,
    sol_addr,
)

LEADER = sol_addr("sol-leader")
MINT = sol_addr("sol-mint")
EV = fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc", {"f": 1})


def leader_tx(label, t, is_buy, amount, pre, post, slot):
    return pump_tx(
        sig_label=label,
        slot=slot,
        t=t,
        user=LEADER,
        mint=MINT,
        is_buy=is_buy,
        token_amount=amount,
        sol_amount=amount * 40_000_000_000 // 900_000_000_000_000,  # at the fixture curve price
        pre=pre,
        post=post,
    )


def source_with_mint(**kw):
    src = FixtureSolanaSource()
    src.accounts[MINT] = mint_account(**kw)
    return src


def events(*txs):
    return [e for tx in txs for e in normalize_transaction(tx, EV).events]


def test_authorization_is_always_shadow_only():
    inst = InstrumentRef(Chain.SOLANA_MAINNET, "mint", MINT)
    assert asset_authorization_state(inst) is AssetAuthorization.SHADOW_ONLY
    assert [m.value for m in AssetAuthorization] == ["SHADOW_ONLY"]


def test_token_identity_and_risk_flags():
    clean = resolve_token_identity(source_with_mint(), MINT)
    assert clean.risk_flags == () and clean.decimals == 6
    flagged = resolve_token_identity(
        source_with_mint(freeze_authority=sol_addr("f"), extensions=["transferFeeConfig"]),
        MINT,
    )
    assert "FREEZE_AUTHORITY_SET" in flagged.risk_flags
    assert "TOKEN_2022_TRANSFER_FEE" in flagged.risk_flags
    bad = FixtureSolanaSource()
    bad.accounts[MINT] = {
        "owner": sol_addr("not-token-program"),
        "data": {"parsed": {"info": {}}},
    }
    with pytest.raises(ValueError):
        resolve_token_identity(bad, MINT)


def test_buy_partial_full_sell_replay():
    token = resolve_token_identity(source_with_mint(), MINT)
    buy, part, full = events(
        leader_tx("b", at(), True, 10_000_000, None, 10_000_000, 1),
        leader_tx("p", at(1), False, 2_500_000, 10_000_000, 7_500_000, 2),
        leader_tx("f", at(2), False, 7_500_000, 7_500_000, 0, 3),
    )
    led = ReplayLedger()
    f1 = led.on_leader_event(buy, token, now=buy.occurred_at + timedelta(seconds=3))
    assert isinstance(f1, ReplayFill) and f1.kind == "OPEN" and f1.mode == "RESEARCH_REPLAY"
    assert f1.price_impact_bps > 0 and f1.fee_lamports_est > 0
    held = led.positions[buy.instrument.key]
    f2 = led.on_leader_event(part, token, now=part.occurred_at + timedelta(seconds=3))
    assert f2.kind == "PARTIAL_SELL" and f2.token_atoms == held // 4
    f3 = led.on_leader_event(full, token, now=full.occurred_at + timedelta(seconds=3))
    assert f3.kind == "FULL_SELL" and led.positions[buy.instrument.key] == 0
    assert led.on_leader_event(full, token, now=full.occurred_at) is None  # dedup


@pytest.mark.parametrize(
    "case,reason",
    [
        ("risk", "TOKEN_RISK_FLAGS"),
        ("old", "SOURCE_EVENT_TOO_OLD"),
        ("stale_curve", "LIQUIDITY_STALE"),
        ("unverified", "SOURCE_EVENT_UNVERIFIED"),
        ("sell_without_position", "NO_REPLAY_POSITION"),
    ],
)
def test_rejections_fail_closed(case, reason):
    token = resolve_token_identity(
        source_with_mint(freeze_authority=sol_addr("f") if case == "risk" else None),
        MINT,
    )
    if case == "sell_without_position":
        ev = events(leader_tx("s", at(), False, 100, 100, 0, 1))[0]
    elif case == "unverified":
        ev = normalize_transaction(
            pump_tx(
                sig_label="u",
                slot=1,
                t=at(),
                user=LEADER,
                mint=MINT,
                is_buy=True,
                token_amount=100,
                sol_amount=5,
                pre=0,
                post=99,
            ),
            EV,
        ).events[0]
    else:
        ev = events(leader_tx("b", at(), True, 10_000_000, None, 10_000_000, 1))[0]
    now = ev.occurred_at + timedelta(seconds={"old": 20, "stale_curve": 31}.get(case, 2))
    r = ReplayLedger().on_leader_event(ev, token, now=now)
    assert isinstance(r, ReplayRejection) and r.reason.startswith(reason), r


def test_increase_not_mirrored_by_default_and_identity_mismatch():
    token = resolve_token_identity(source_with_mint(), MINT)
    b1, b2 = events(
        leader_tx("b1", at(), True, 1_000_000, None, 1_000_000, 1),
        leader_tx("b2", at(0, 5), True, 1_000_000, 1_000_000, 2_000_000, 2),
    )
    led = ReplayLedger()
    assert isinstance(led.on_leader_event(b1, token, now=b1.occurred_at), ReplayFill)
    r = led.on_leader_event(b2, token, now=b2.occurred_at)
    assert isinstance(r, ReplayRejection) and r.reason == "INCREASE_NOT_MIRRORED"
    other = sol_addr("other-mint")
    src = FixtureSolanaSource()
    src.accounts[other] = mint_account()
    wrong = resolve_token_identity(src, other)
    b3 = events(leader_tx("b3", at(0, 9), True, 1_000_000, None, 1_000_000, 3))[0]
    assert (
        ReplayLedger().on_leader_event(b3, wrong, now=b3.occurred_at).reason
        == "TOKEN_IDENTITY_MISMATCH"
    )


def test_quotes_are_monotonic_and_bounded():
    ev = events(leader_tx("b", at(), True, 10_000_000, None, 10_000_000, 1))[0]
    led = ReplayLedger()
    led.observe_market(ev)
    curve = led.curves[ev.instrument.key]
    small, big = quote_buy_atoms(curve, 10**8), quote_buy_atoms(curve, 10**10)
    assert 0 < small < big
    assert Decimal(10**10) / big > Decimal(10**8) / small  # bigger order, worse price
    assert quote_sell_lamports(curve, 10**18) <= curve.real_sol  # never more than real SOL


def test_ingest_recovery_is_idempotent(tmp_path):
    src = source_with_mint()
    for i, (b, amt, pre, post) in enumerate(
        [(True, 1000, None, 1000), (False, 400, 1000, 600), (False, 600, 600, 0)]
    ):
        src.add_tx(LEADER, leader_tx(f"t{i}", at(i), b, amt, pre, post, 10 + i))
    w = WalletRef.of(Chain.SOLANA_MAINNET, LEADER)
    store = CheckpointStore(str(tmp_path / "s.sqlite"))
    with pytest.raises(RuntimeError):
        ingest_wallet(src, store, w, at(), page_limit=2, _crash_before_commit=True)
    assert store.event_count() == 0
    r1 = ingest_wallet(src, store, w, at(), page_limit=2)
    assert r1.inserted == 3
    assert ingest_wallet(src, store, w, at()).inserted == 0  # nothing new after cursor
    # A newer tx that is not yet available at 'finalized' must not move the cursor past it.
    sig = src.add_tx(LEADER, leader_tx("t3", at(5), True, 50, 0, 50, 20))
    src.hidden.add(sig)
    assert ingest_wallet(src, store, w, at()).inserted == 0
    src.hidden.clear()
    assert ingest_wallet(src, store, w, at()).inserted == 1
    assert set(src.calls) <= {
        "getSignaturesForAddress",
        "getTransaction",
        "getAccountInfo",
    }


def test_adapter_rejects_non_solana_wallets(tmp_path):
    w = WalletRef.of(Chain.HYPERCORE_MAINNET, "0x" + "1" * 40)
    with pytest.raises(ValueError):
        ingest_wallet(FixtureSolanaSource(), CheckpointStore(str(tmp_path / "x.sqlite")), w, at())
