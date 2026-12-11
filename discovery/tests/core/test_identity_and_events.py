from decimal import Decimal

import pytest

from discovery.core.events import Action, Direction
from discovery.core.evidence import EvidenceSource
from discovery.core.hyperliquid_normalizer import FillNormalizationError, normalize_fill
from discovery.core.identity import (
    Chain,
    IdentityError,
    InstrumentRef,
    LinkBasis,
    WalletLink,
    WalletRef,
    b58decode,
    b58encode,
)

from .factory import at, evm_addr, fixture_evidence, hl_fill, sol_addr

EV = fixture_evidence(EvidenceSource.HYPERLIQUID_INFO_API, "info:userFillsByTime", {"k": 1})


def test_same_evm_string_on_different_chains_never_collides():
    a = "0x" + "Ab" * 20
    core = WalletRef.of(Chain.HYPERCORE_MAINNET, a)
    evm = WalletRef.of(Chain.HYPEREVM_MAINNET, a)
    base = WalletRef.of(Chain.BASE_MAINNET, a)
    assert core.address == evm.address == a.lower()
    assert len({core.key, evm.key, base.key}) == 3
    assert core != evm


def test_solana_address_is_case_preserved_and_validated():
    addr = sol_addr("alice")
    w = WalletRef.of(Chain.SOLANA_MAINNET, addr)
    assert w.address == addr
    assert len(b58decode(addr)) == 32
    swapped = addr.swapcase()
    if swapped != addr:
        try:
            other = WalletRef.of(Chain.SOLANA_MAINNET, swapped)
        except IdentityError:
            pass
        else:
            assert other.key != w.key


@pytest.mark.parametrize(
    "chain,addr",
    [
        (Chain.SOLANA_MAINNET, "0x" + "a" * 40),  # EVM string on Solana
        (Chain.SOLANA_MAINNET, "0OIl" + "1" * 40),  # invalid base58 chars
        (Chain.SOLANA_MAINNET, b58encode(b"\x01" * 31)),  # wrong length
        (Chain.HYPERCORE_MAINNET, sol_addr("bob")),  # Solana string on HyperCore
        (Chain.HYPERCORE_MAINNET, "0x1234"),
    ],
)
def test_wrong_address_family_is_rejected(chain, addr):
    with pytest.raises(IdentityError):
        WalletRef.of(chain, addr)


def test_key_roundtrip_and_links_need_evidence():
    w = WalletRef.of(Chain.SOLANA_MAINNET, sol_addr("x"))
    assert WalletRef.parse(w.key) == w
    e = WalletRef.of(Chain.HYPEREVM_MAINNET, evm_addr("k"))
    c = WalletRef.of(Chain.HYPERCORE_MAINNET, evm_addr("k"))
    assert WalletRef.parse(c.key) == c
    with pytest.raises(IdentityError):
        WalletLink(c, e, LinkBasis.SAME_KEY_DECLARED_BY_PROTOCOL, ())
    assert WalletLink(c, e, LinkBasis.SAME_KEY_DECLARED_BY_PROTOCOL, ("ev_1",)).is_verified
    assert not WalletLink(c, e, LinkBasis.FUNDING_FLOW_HEURISTIC, ("ev_2",)).is_verified


def test_instrument_symbols_are_not_identity():
    hl_sol = InstrumentRef(Chain.HYPERCORE_MAINNET, "perp", "SOL")
    spl = InstrumentRef(Chain.SOLANA_MAINNET, "mint", sol_addr("mint-that-calls-itself-SOL"))
    assert hl_sol.key != spl.key
    with pytest.raises(IdentityError):
        InstrumentRef(Chain.SOLANA_MAINNET, "mint", "SOL")


@pytest.mark.parametrize(
    "side,start,sz,dir_,action,direction",
    [
        ("B", "0", "1", "Open Long", Action.OPEN, Direction.LONG),
        ("B", "1", "1", "Open Long", Action.INCREASE, Direction.LONG),
        ("A", "2", "0.5", "Close Long", Action.REDUCE, Direction.LONG),
        ("A", "1.5", "1.5", "Close Long", Action.CLOSE, Direction.LONG),
        ("A", "0", "3", "Open Short", Action.OPEN, Direction.SHORT),
        ("B", "-3", "5", "Short > Long", Action.FLIP, Direction.LONG),
    ],
)
def test_hl_fill_lifecycle(side, start, sz, dir_, action, direction):
    w = evm_addr("trader")
    ev = normalize_fill(
        w,
        hl_fill(coin="BTC", side=side, sz=sz, px=100, start=start, t=at(), tid=1, dir_=dir_),
        EV,
    )
    assert (ev.action, ev.direction) == (action, direction)
    assert ev.extra["warnings"] == []
    assert ev.instrument.key == "hypercore:mainnet:perp:BTC"


def test_hl_buyer_and_seller_share_tid_but_not_event_id():
    f_buy = hl_fill(coin="ETH", side="B", sz=1, px=10, start=0, t=at(), tid=42, hash_="0xabc")
    f_sell = hl_fill(coin="ETH", side="A", sz=1, px=10, start=0, t=at(), tid=42, hash_="0xabc")
    a = normalize_fill(evm_addr("buyer"), f_buy, EV)
    b = normalize_fill(evm_addr("seller"), f_sell, EV)
    assert a.source == b.source
    assert a.event_id != b.event_id


def test_hl_dir_disagreement_is_reported_not_hidden():
    f = hl_fill(coin="BTC", side="B", sz=1, px=1, start=0, t=at(), tid=3, dir_="Close Short")
    ev = normalize_fill(evm_addr("t"), f, EV)
    assert ev.action is Action.OPEN
    assert ev.extra["warnings"]


def test_hl_spot_and_bad_fills_rejected():
    with pytest.raises(FillNormalizationError):
        normalize_fill(
            evm_addr("t"),
            hl_fill(coin="@107", side="B", sz=1, px=1, start=0, t=at(), tid=1),
            EV,
        )
    with pytest.raises(FillNormalizationError):
        normalize_fill(
            evm_addr("t"),
            hl_fill(coin="BTC", side="X", sz=1, px=1, start=0, t=at(), tid=1),
            EV,
        )
    ev = normalize_fill(
        evm_addr("t"),
        hl_fill(coin="BTC", side="A", sz=2, px=1, start=4, t=at(), tid=9),
        EV,
    )
    assert ev.reduce_fraction == Decimal("0.5")
