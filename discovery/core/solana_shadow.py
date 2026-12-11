"""Read-only Solana adapter and research-replay simulator for pump.fun tokens.

What this is: a design prototype for a future *separate* Solana Shadow adapter. It reads
finalized transactions, normalizes pump.fun bonding-curve trades, and estimates what a
mirrored buy / partial sell / full sell would have filled at. Output is labelled
``RESEARCH_REPLAY`` (not FomoCopy SHADOW): approved decision OD-6 makes RISK_UNKNOWN block
new risk in Shadow, and no Solana Asset Risk policy exists yet.

What this is not: there is no keypair, no signer, no transaction builder and no send method.
The read interface has exactly three methods. Every Solana token is SHADOW_ONLY and there is
no function that can return any other authorization state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from enum import StrEnum
from typing import Protocol

from .checkpoints import CheckpointStore, stream_key
from .events import Action, ActivityEvent
from .evidence import Evidence, EvidenceSource
from .identity import Chain, InstrumentRef, WalletRef
from .solana_pump import (
    LAMPORTS_PER_SOL,
    TOKEN_2022_PROGRAM_ID,
    TOKEN_PROGRAM_ID,
    normalize_transaction,
)
from .solana_tx import (
    MAX_SUPPORTED_TRANSACTION_VERSION,
    UnreadableTransaction,
    validate_transaction,
)

SIM_VERSION = "sol-replay-0.1.0-proposed"
BPS = Decimal(10_000)


class SolanaReadSource(Protocol):
    """The ONLY capabilities the adapter gets. All calls must use commitment='finalized'."""

    def get_signatures_for_address(
        self, address: str, *, before: str | None, until: str | None, limit: int
    ) -> list[dict]: ...

    def get_transaction(self, signature: str) -> dict | None: ...

    def get_account_info(self, address: str) -> dict | None: ...


class AssetAuthorization(StrEnum):
    SHADOW_ONLY = "SHADOW_ONLY"


def asset_authorization_state(instrument: InstrumentRef) -> AssetAuthorization:
    """Memecoins are never LIVE_ELIGIBLE or LIVE_AUTHORIZED automatically. There is no
    code path here that returns anything else."""
    return AssetAuthorization.SHADOW_ONLY


# ---------------------------------------------------------------- token identity
@dataclass(frozen=True)
class TokenIdentity:
    instrument: InstrumentRef
    mint: str
    token_program: str
    decimals: int
    symbol_display: str | None  # display only, never identity
    mint_authority: str | None
    freeze_authority: str | None
    has_transfer_fee: bool
    risk_flags: tuple[str, ...]

    @property
    def blocks_new_risk(self) -> bool:
        return bool(self.risk_flags)


def resolve_token_identity(source: SolanaReadSource, mint: str) -> TokenIdentity:
    inst = InstrumentRef(Chain.SOLANA_MAINNET, "mint", mint)
    acct = source.get_account_info(mint)
    if acct is None:
        raise LookupError("mint account not found")
    owner = acct["owner"]
    if owner not in (TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID):
        raise ValueError("account is not a token mint")
    info = acct["data"]["parsed"]["info"]
    exts = {e.get("extension") for e in info.get("extensions", [])}
    flags: list[str] = []
    if info.get("freezeAuthority"):
        flags.append("FREEZE_AUTHORITY_SET")
    if info.get("mintAuthority"):
        flags.append("MINT_AUTHORITY_SET")
    if "transferFeeConfig" in exts:
        flags.append("TOKEN_2022_TRANSFER_FEE")
    if exts & {
        "permanentDelegate",
        "transferHook",
        "nonTransferable",
        "defaultAccountState",
    }:
        flags.append("TOKEN_2022_RESTRICTIVE_EXTENSION")
    return TokenIdentity(
        instrument=inst,
        mint=mint,
        token_program=owner,
        decimals=int(info["decimals"]),
        symbol_display=acct.get("symbol_display"),
        mint_authority=info.get("mintAuthority"),
        freeze_authority=info.get("freezeAuthority"),
        has_transfer_fee="transferFeeConfig" in exts,
        risk_flags=tuple(flags),
    )


# ---------------------------------------------------------------- liquidity + quotes
@dataclass(frozen=True)
class CurveState:
    virtual_sol: int
    virtual_token: int
    real_sol: int
    fee_bps_total: int
    observed_at: datetime
    source_event_id: str

    @property
    def spot_price_sol(
        self,
    ) -> Decimal:  # SOL per base unit (lamports/atoms scaled outside)
        return Decimal(self.virtual_sol) / Decimal(self.virtual_token)


def curve_after(ev: ActivityEvent) -> CurveState | None:
    x = ev.extra
    if "virtual_sol_reserves" not in x or x.get("consistency") != "VERIFIED":
        return None
    return CurveState(
        virtual_sol=int(x["virtual_sol_reserves"]),
        virtual_token=int(x["virtual_token_reserves"]),
        real_sol=int(x["real_sol_reserves"]),
        fee_bps_total=int(x["fee_bps_total"]),
        observed_at=ev.occurred_at,
        source_event_id=ev.event_id,
    )


def quote_buy_atoms(curve: CurveState, sol_in_lamports: int) -> int:
    """ESTIMATE. Constant product on virtual reserves; fee taken from the SOL input. The
    exact on-chain rounding and fee placement differ between buy instructions."""
    net = Decimal(sol_in_lamports) * BPS / (BPS + curve.fee_bps_total)
    k = Decimal(curve.virtual_sol) * Decimal(curve.virtual_token)
    out = Decimal(curve.virtual_token) - k / (Decimal(curve.virtual_sol) + net)
    return int(out.to_integral_value(ROUND_DOWN))


def quote_sell_lamports(curve: CurveState, token_atoms_in: int) -> int:
    k = Decimal(curve.virtual_sol) * Decimal(curve.virtual_token)
    gross = Decimal(curve.virtual_sol) - k / (Decimal(curve.virtual_token) + token_atoms_in)
    net = gross * (BPS - curve.fee_bps_total) / BPS
    return int(min(net, Decimal(curve.real_sol)).to_integral_value(ROUND_DOWN))


# ---------------------------------------------------------------- replay ledger
@dataclass
class ReplayFill:
    leader_event_id: str
    instrument_key: str
    side: str  # BUY | SELL
    kind: str  # OPEN | INCREASE | PARTIAL_SELL | FULL_SELL
    token_atoms: int
    sol_lamports: int
    fee_lamports_est: int
    price_impact_bps: Decimal
    adverse_vs_leader_bps: Decimal | None
    curve_source_event_id: str
    mode: str = "RESEARCH_REPLAY"
    simulated: bool = True
    trading: str = "disabled"


@dataclass
class ReplayRejection:
    leader_event_id: str
    reason: str


@dataclass
class ReplayPolicy:
    version: str = SIM_VERSION
    unit_lamports: int = 100_000_000  # 0.1 SOL per entry (proposed research value)
    max_source_age: timedelta = timedelta(seconds=15)  # mirrors OD-5 for HL Shadow
    max_curve_age: timedelta = timedelta(seconds=30)
    max_price_impact_bps: Decimal = Decimal(300)
    allow_increase: bool = False


@dataclass
class ReplayLedger:
    policy: ReplayPolicy = field(default_factory=ReplayPolicy)
    positions: dict[str, int] = field(default_factory=dict)  # instrument_key -> atoms
    fills: list[ReplayFill] = field(default_factory=list)
    rejections: list[ReplayRejection] = field(default_factory=list)
    processed: set[str] = field(default_factory=set)
    curves: dict[str, CurveState] = field(default_factory=dict)

    def observe_market(self, ev: ActivityEvent) -> None:
        """Any verified trade by anyone updates the curve view for that mint."""
        c = curve_after(ev)
        cur = self.curves.get(ev.instrument.key)
        if c and (cur is None or c.observed_at >= cur.observed_at):
            self.curves[ev.instrument.key] = c

    def on_leader_event(
        self, ev: ActivityEvent, token: TokenIdentity, now: datetime
    ) -> ReplayFill | ReplayRejection | None:
        if ev.event_id in self.processed:
            return None  # idempotent replay
        self.processed.add(ev.event_id)
        self.observe_market(ev)
        if asset_authorization_state(ev.instrument) is not AssetAuthorization.SHADOW_ONLY:
            raise AssertionError("unreachable")
        key = ev.instrument.key
        if token.instrument.key != key:
            return self._reject(ev, "TOKEN_IDENTITY_MISMATCH")
        if ev.extra.get("consistency") != "VERIFIED":
            return self._reject(ev, "SOURCE_EVENT_UNVERIFIED")
        curve = self.curves.get(key)
        if curve is None:
            return self._reject(ev, "LIQUIDITY_UNKNOWN")
        if now - curve.observed_at > self.policy.max_curve_age:
            return self._reject(ev, "LIQUIDITY_STALE")
        held = self.positions.get(key, 0)
        leader_px = ev.price  # SOL per token (decimal-adjusted)
        scale = Decimal(10) ** token.decimals

        if ev.opens_or_adds:
            if ev.action is Action.INCREASE and not self.policy.allow_increase:
                return self._reject(ev, "INCREASE_NOT_MIRRORED")
            if token.blocks_new_risk:
                return self._reject(ev, "TOKEN_RISK_FLAGS:" + ",".join(token.risk_flags))
            if now - ev.occurred_at > self.policy.max_source_age:
                return self._reject(ev, "SOURCE_EVENT_TOO_OLD")
            atoms = quote_buy_atoms(curve, self.policy.unit_lamports)
            if atoms <= 0:
                return self._reject(ev, "QUOTE_ZERO")
            spot = curve.spot_price_sol
            eff = Decimal(self.policy.unit_lamports) / Decimal(atoms)
            impact = (eff / spot - 1) * BPS
            if impact > self.policy.max_price_impact_bps:
                return self._reject(ev, "PRICE_IMPACT_TOO_HIGH")
            adverse = None
            if leader_px:
                eff_sol_per_token = (Decimal(self.policy.unit_lamports) / LAMPORTS_PER_SOL) / (
                    Decimal(atoms) / scale
                )
                adverse = (eff_sol_per_token / leader_px - 1) * BPS
            fee = self.policy.unit_lamports - int(
                Decimal(self.policy.unit_lamports) * BPS / (BPS + curve.fee_bps_total)
            )
            self.positions[key] = held + atoms
            return self._fill(
                ev,
                "BUY",
                "OPEN" if held == 0 else "INCREASE",
                atoms,
                self.policy.unit_lamports,
                fee,
                impact,
                adverse,
                curve,
            )

        # exits: mirror the leader's reduced share; full close -> sell everything
        if held == 0:
            return self._reject(ev, "NO_REPLAY_POSITION")
        if ev.action is Action.CLOSE:
            atoms, kind = held, "FULL_SELL"
        else:
            frac = ev.reduce_fraction or Decimal(0)
            atoms = int((Decimal(held) * frac).to_integral_value(ROUND_DOWN))
            kind = "PARTIAL_SELL"
            if atoms <= 0:
                return self._reject(ev, "PARTIAL_SELL_ROUNDS_TO_ZERO")
            if atoms >= held:
                atoms, kind = held, "FULL_SELL"
        lamports = quote_sell_lamports(curve, atoms)
        gross_spot = Decimal(atoms) * curve.spot_price_sol
        impact = (1 - Decimal(lamports) / gross_spot) * BPS if gross_spot else Decimal(0)
        adverse = None
        if leader_px:
            eff = (Decimal(lamports) / LAMPORTS_PER_SOL) / (Decimal(atoms) / scale)
            adverse = (1 - eff / leader_px) * BPS
        fee = int(Decimal(lamports) * curve.fee_bps_total / (BPS - curve.fee_bps_total))
        self.positions[key] = held - atoms
        return self._fill(ev, "SELL", kind, atoms, lamports, fee, impact, adverse, curve)

    def _reject(self, ev: ActivityEvent, reason: str) -> ReplayRejection:
        r = ReplayRejection(ev.event_id, reason)
        self.rejections.append(r)
        return r

    def _fill(self, ev, side, kind, atoms, lamports, fee, impact, adverse, curve) -> ReplayFill:
        f = ReplayFill(
            leader_event_id=ev.event_id,
            instrument_key=ev.instrument.key,
            side=side,
            kind=kind,
            token_atoms=atoms,
            sol_lamports=lamports,
            fee_lamports_est=fee,
            price_impact_bps=impact.quantize(Decimal("0.01")),
            adverse_vs_leader_bps=adverse.quantize(Decimal("0.01"))
            if adverse is not None
            else None,
            curve_source_event_id=curve.source_event_id,
        )
        self.fills.append(f)
        return f


# ---------------------------------------------------------------- ingestion + recovery
@dataclass
class IngestResult:
    inserted: int
    duplicates: int
    failed_txs: int
    unverified_events: int
    events: list[ActivityEvent]


def ingest_wallet(
    source: SolanaReadSource,
    store: CheckpointStore,
    wallet: WalletRef,
    retrieved_at: datetime,
    *,
    page_limit: int = 100,
    _crash_before_commit: bool = False,
) -> IngestResult:
    """Page newest -> older until the checkpoint signature, then process oldest first and
    commit events + new cursor atomically. Re-running after a crash is idempotent."""
    if wallet.chain is not Chain.SOLANA_MAINNET:
        raise ValueError("Solana adapter only accepts Solana wallets")
    skey = stream_key("sol:signatures", wallet.key)
    cur = store.cursor(skey)
    until = cur["signature"] if cur else None
    sigs: list[dict] = []
    before = None
    while True:
        page = source.get_signatures_for_address(
            wallet.address, before=before, until=until, limit=page_limit
        )
        sigs.extend(page)
        if len(page) < page_limit:
            break
        before = page[-1]["signature"]
    sigs.reverse()  # oldest first

    events: list[ActivityEvent] = []
    failed = unverified = 0
    for s in sigs:
        try:
            tx = source.get_transaction(s["signature"])
            version = None if tx is None else validate_transaction(tx, s["signature"])
        except UnreadableTransaction:
            tx = None  # research replay: never guess, stop before it like an unavailable tx
        if tx is None:
            # Not yet available (or unreadable) at finalized: stop so the cursor never skips it.
            sigs = sigs[: sigs.index(s)]
            break
        ev = Evidence(
            source=EvidenceSource.FIXTURE,
            stands_in_for=EvidenceSource.SOLANA_RPC_FINALIZED,
            method="rpc:getTransaction(finalized,jsonParsed,"
            f"maxSupportedTransactionVersion={MAX_SUPPORTED_TRANSACTION_VERSION})",
            retrieved_at=retrieved_at,
            payload={"signature": s["signature"], "slot": tx["slot"],
                     "transaction_version": version},
        )
        norm = normalize_transaction(tx, ev)
        failed += int(norm.failed)
        for e in norm.events:
            if e.wallet == wallet:
                events.append(e)
                unverified += int(e.extra.get("consistency") != "VERIFIED")
    if not sigs:
        return IngestResult(0, 0, failed, unverified, events)
    new_cursor = {"signature": sigs[-1]["signature"], "slot": sigs[-1]["slot"]}
    res = store.commit_batch(skey, events, new_cursor, _fail_after_events=_crash_before_commit)
    return IngestResult(res.inserted, res.duplicates, failed, unverified, events)
