import base64
from decimal import Decimal

import pytest

from discovery.core.checkpoints import CheckpointStore, hl_next_start_time, stream_key
from discovery.core.events import Action
from discovery.core.evidence import EvidenceSource
from discovery.core.hyperliquid_normalizer import normalize_fill
from discovery.core.solana_pump import (
    decode_trade_event,
    extract_trade_events,
    normalize_transaction,
)

from .factory import (
    at,
    encode_trade_event,
    evm_addr,
    fixture_evidence,
    hl_fill,
    pump_tx,
    sol_addr,
)

USER, MINT = sol_addr("user"), sol_addr("mint")
EV = fixture_evidence(EvidenceSource.SOLANA_RPC_FINALIZED, "rpc:getTransaction", {"x": 1})


def test_trade_event_roundtrip_tolerates_appended_fields():
    raw = encode_trade_event(
        mint=MINT,
        sol_amount=5,
        token_amount=7,
        is_buy=True,
        user=USER,
        timestamp=1,
        vsol=1,
        vtok=2,
        rsol=3,
        rtok=4,
        trailing=b"\x01" * 300,
    )
    ev = decode_trade_event(raw)
    assert (ev.mint, ev.user, ev.token_amount, ev.is_buy) == (MINT, USER, 7, True)
    assert decode_trade_event(b"\x00" * 8 + raw[8:]) is None
    with pytest.raises(ValueError):
        decode_trade_event(raw[:40])


def test_program_data_from_other_programs_is_ignored():
    raw = base64.b64encode(
        encode_trade_event(
            mint=MINT,
            sol_amount=1,
            token_amount=1,
            is_buy=True,
            user=USER,
            timestamp=1,
            vsol=1,
            vtok=1,
            rsol=1,
            rtok=1,
        )
    ).decode()
    logs = [
        "Program Evil1111111111111111111111111111111111 invoke [1]",
        f"Program data: {raw}",
        "Program Evil1111111111111111111111111111111111 success",
    ]
    events, complete = extract_trade_events(logs)
    assert events == [] and complete


def test_buy_partial_and_full_sell():
    buy = normalize_transaction(
        pump_tx(
            sig_label="b",
            slot=1,
            t=at(),
            user=USER,
            mint=MINT,
            is_buy=True,
            token_amount=1_000_000,
            sol_amount=50_000_000,
            pre=None,
            post=1_000_000,
        ),
        EV,
    )
    assert buy.events[0].action is Action.OPEN
    assert buy.events[0].extra["consistency"] == "VERIFIED"
    assert buy.events[0].size_delta == Decimal(1)
    part = normalize_transaction(
        pump_tx(
            sig_label="p",
            slot=2,
            t=at(1),
            user=USER,
            mint=MINT,
            is_buy=False,
            token_amount=400_000,
            sol_amount=20_000_000,
            pre=1_000_000,
            post=600_000,
        ),
        EV,
    )
    assert part.events[0].action is Action.REDUCE
    assert part.events[0].reduce_fraction == Decimal("0.4")
    full = normalize_transaction(
        pump_tx(
            sig_label="f",
            slot=3,
            t=at(2),
            user=USER,
            mint=MINT,
            is_buy=False,
            token_amount=600_000,
            sol_amount=30_000_000,
            pre=600_000,
            post=0,
        ),
        EV,
    )
    assert full.events[0].action is Action.CLOSE


def test_balances_summed_over_token_accounts():
    tx = pump_tx(
        sig_label="m",
        slot=4,
        t=at(),
        user=USER,
        mint=MINT,
        is_buy=False,
        token_amount=500,
        sol_amount=10,
        pre=500,
        post=0,
        extra_accounts=[(300, 300)],
    )
    ev = normalize_transaction(tx, EV).events[0]
    assert ev.action is Action.REDUCE  # still holds 300 in a second account: not a full sell
    assert ev.extra["consistency"] == "VERIFIED"


def test_inconsistent_truncated_and_failed_transactions():
    bad = normalize_transaction(
        pump_tx(
            sig_label="x",
            slot=5,
            t=at(),
            user=USER,
            mint=MINT,
            is_buy=True,
            token_amount=100,
            sol_amount=1,
            pre=0,
            post=90,
        ),
        EV,
    )
    assert bad.events[0].extra["consistency"] == "UNVERIFIED"
    trunc = normalize_transaction(
        pump_tx(
            sig_label="y",
            slot=6,
            t=at(),
            user=USER,
            mint=MINT,
            is_buy=True,
            token_amount=100,
            sol_amount=1,
            pre=0,
            post=100,
            truncate=True,
        ),
        EV,
    )
    assert trunc.events == [] and trunc.issues
    failed = normalize_transaction(
        pump_tx(
            sig_label="z",
            slot=7,
            t=at(),
            user=USER,
            mint=MINT,
            is_buy=True,
            token_amount=100,
            sol_amount=1,
            pre=0,
            post=100,
            err={"x": 1},
        ),
        EV,
    )
    assert failed.failed and failed.events == []


def _hl_events(n, start_tid=1):
    out, pos = [], 0
    for i in range(n):
        f = hl_fill(
            coin="BTC",
            side="B",
            sz=1,
            px=100,
            start=pos,
            t=at(seconds=i // 2),
            tid=start_tid + i,
        )
        pos += 1
        out.append(
            normalize_fill(
                evm_addr("w"),
                f,
                fixture_evidence(EvidenceSource.HYPERLIQUID_INFO_API, "f", f),
            )
        )
    return out


def test_checkpoint_dedup_overlap_crash_and_reopen(tmp_path):
    db = str(tmp_path / "cp.sqlite")
    store = CheckpointStore(db)
    key = stream_key("hl:userFillsByTime", "hypercore:mainnet:" + evm_addr("w"))
    evs = _hl_events(6)
    assert hl_next_start_time(store.cursor(key), 123) == 123

    with pytest.raises(RuntimeError):
        store.commit_batch(key, evs[:4], {"last_time_ms": 1}, _fail_after_events=True)
    assert store.event_count() == 0 and store.cursor(key) is None  # atomic rollback

    r1 = store.commit_batch(
        key, evs[:4], {"last_time_ms": int(evs[3].occurred_at.timestamp() * 1000)}
    )
    assert (r1.inserted, r1.duplicates) == (4, 0)
    # Inclusive overlap: the next page starts at the same millisecond and re-reads evs[2:4].
    r2 = store.commit_batch(
        key,
        evs[2:],
        {"last_time_ms": int(evs[5].occurred_at.timestamp() * 1000)},
        expected_version=1,
    )
    assert (r2.inserted, r2.duplicates) == (2, 2)
    with pytest.raises(RuntimeError):
        store.commit_batch(key, [], {"last_time_ms": 0}, expected_version=1)  # stale writer loses
    store.close()

    reopened = CheckpointStore(db)
    assert reopened.event_count() == 6
    assert reopened.version(key) == 2
    assert reopened.cursor(key)["last_time_ms"] == int(evs[5].occurred_at.timestamp() * 1000)
