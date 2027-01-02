"""Rug check: can a token be diluted, frozen or dumped by a few holders?

Made once per paper entry, just after it is opened, in its own thread so it
never delays the price read of a swap. It does NOT stop the paper copy: each
entry only carries its verdict, so the strategy lab can measure whether the
tokens that pass really do better than those refused.

BLOCK when one of these is read on the chain:
- the mint authority is still set (new tokens can be created);
- the freeze authority is still set (your tokens can be frozen);
- a Token-2022 rule can stop, tax or take the tokens;
- ten holders own more than ``MAX_TOP10_SHARE`` of the supply.

Holders controlled by a program (pools, bonding curves, lockers: addresses
off the ed25519 curve) are left out of the concentration. So is a multisig:
the share can be understated, never overstated. NOT checked: whether the
pool's liquidity is locked, and the creator's past tokens. A PASS is
therefore not a proof that a token is safe. Read-only.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from app.memecoin import solana_rpc

LOG = logging.getLogger(__name__)

FLAG_ENV = "MEMECOIN_RUG_CHECK_ENABLED"
MAX_TOP10_SHARE = Decimal("0.30")
# A token read less than this ago is not read again for another entry.
REUSE_SECONDS = 600
# A check made later than this after the entry says nothing of that moment.
MAX_CHECK_DELAY = timedelta(minutes=5)
QUEUE_SIZE = 200
CACHE_SIZE = 500
TABLE = "memecoin_entry_checks"

INCINERATOR = "1nc1nerator11111111111111111111111111111111"
TOKEN_PROGRAMS = frozenset({"spl-token", "spl-token-2022"})

REASONS = {
    "MINT_OPEN": "création de nouveaux tokens encore possible",
    "FREEZE_OPEN": "le créateur peut geler tes tokens",
    "TRANSFER_RESTRICTED": "une règle du token peut bloquer ou taxer la revente",
    "TOP10_CONCENTRATED": "10 portefeuilles détiennent trop de tokens",
    "HOLDERS_UNREAD": "détenteurs illisibles",
    "CHECK_FAILED": "vérification impossible",
}

_P = 2**255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P
_B58 = {c: i for i, c in enumerate(
    "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")}


def enabled(environ=None) -> bool:
    """On unless switched off."""
    env = os.environ if environ is None else environ
    return env.get(FLAG_ENV, "").strip().lower() != "false"


def is_program_address(address: str) -> bool:
    """True for an address no person can hold a key of (off the curve)."""
    number = 0
    for char in address:
        number = number * 58 + _B58[char]
    y = int.from_bytes(number.to_bytes(32, "big"), "little") & (2**255 - 1)
    if y >= _P:
        return True
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    return x2 != 0 and pow(x2, (_P - 1) // 2, _P) != 1


@dataclass(frozen=True)
class TokenCheck:
    verdict: str                 # PASS, BLOCK or UNKNOWN
    reasons: tuple[str, ...]
    top10_share: Decimal | None
    checked_at: datetime


def _restricted(extensions: list[dict]) -> bool:
    for item in extensions:
        name, state = item.get("extension"), item.get("state") or {}
        if name in ("nonTransferable", "confidentialTransferFeeConfig"):
            return True
        if name == "permanentDelegate" and state.get("delegate"):
            return True
        if name == "pausableConfig" and (state.get("authority")
                                         or state.get("paused")):
            return True
        if name == "transferHook" and (state.get("programId")
                                       or state.get("authority")):
            return True
        if name == "defaultAccountState" and (
                state.get("accountState") == "frozen"):
            return True
        if name == "transferFeeConfig":
            fees = [(state.get(k) or {}).get("transferFeeBasisPoints") or 0
                    for k in ("olderTransferFee", "newerTransferFee")]
            if any(fees) or state.get("transferFeeConfigAuthority"):
                return True
    return False


def _top10_share(rpc, mint: str, supply: Decimal) -> Decimal | None:
    largest = (rpc("getTokenLargestAccounts",
                   [mint, {"commitment": "confirmed"}]) or {}).get("value")
    if not largest or supply <= 0:
        return None
    accounts = (rpc("getMultipleAccounts", [
        [a["address"] for a in largest],
        {"encoding": "jsonParsed", "commitment": "confirmed"}])
        or {}).get("value") or []
    if len(accounts) != len(largest):
        return None
    held: dict[str, Decimal] = {}
    for row, account in zip(largest, accounts, strict=True):
        if account is None:  # closed between the two reads
            continue
        try:
            owner = account["data"]["parsed"]["info"]["owner"]
        except (KeyError, TypeError):
            return None
        if owner == INCINERATOR or is_program_address(owner):
            continue
        held[owner] = held.get(owner, Decimal(0)) + Decimal(row["amount"])
    return sum(sorted(held.values(), reverse=True)[:10], Decimal(0)) / supply


def check_token(rpc, mint: str, now: datetime) -> TokenCheck:
    account = (rpc("getAccountInfo", [mint, {
        "encoding": "jsonParsed", "commitment": "confirmed"}])
        or {}).get("value")
    try:
        data = account["data"]
        info = data["parsed"]["info"]
        known = (data["program"] in TOKEN_PROGRAMS
                 and data["parsed"]["type"] == "mint")
        supply = Decimal(info["supply"])
    except (KeyError, TypeError):
        known = False
    if not known:
        return TokenCheck("UNKNOWN", ("CHECK_FAILED",), None, now)
    reasons = []
    if info.get("mintAuthority"):
        reasons.append("MINT_OPEN")
    if info.get("freezeAuthority"):
        reasons.append("FREEZE_OPEN")
    if _restricted(info.get("extensions") or []):
        reasons.append("TRANSFER_RESTRICTED")
    try:
        share = _top10_share(rpc, mint, supply)
    except Exception as exc:  # noqa: BLE001 - what was read still counts
        LOG.warning("Memecoin holders read failed: %s", type(exc).__name__)
        share = None
    if share is not None and share > MAX_TOP10_SHARE:
        reasons.append("TOP10_CONCENTRATED")
    if reasons:
        return TokenCheck("BLOCK", tuple(reasons), share, now)
    if share is None:
        return TokenCheck("UNKNOWN", ("HOLDERS_UNREAD",), None, now)
    return TokenCheck("PASS", (), share, now)


def table_ready(connection) -> bool:
    """False until migration 0042 ran: the rest works without it."""
    return connection.execute(text("SELECT to_regclass(:t) IS NOT NULL"),
                              {"t": TABLE}).scalar_one()


def verdict_at_entry(row: dict) -> tuple[str | None, list[str]]:
    """The verdict of an entry; None when not checked, or checked too late."""
    checked = row.get("checked_at")
    if checked is None or checked - row["detected_at"] > MAX_CHECK_DELAY:
        return None, []
    return row["verdict"], [r for r in row["reasons"].split(",") if r]


class RugChecker:
    """Checks waiting to be made, one thread, each token read once in a
    while. A full queue or a failure leaves the entry unchecked."""

    def __init__(self, engine, owner_id: str, rpc, *,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 clock=time.monotonic):
        self.engine, self.owner_id, self.rpc = engine, owner_id, rpc
        self.now, self.clock = now, clock
        self.items: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
        self.cache: dict[str, tuple[float, TokenCheck]] = {}

    def submit(self, wallet: str, signature: str, mint: str) -> None:
        try:
            self.items.put_nowait((wallet, signature, mint))
        except queue.Full:
            LOG.warning("Memecoin rug check queue full; entry left unchecked")

    def check(self, mint: str) -> TokenCheck:
        cached = self.cache.get(mint)
        if cached and self.clock() - cached[0] < REUSE_SECONDS:
            return cached[1]
        try:
            result = check_token(self.rpc, mint, self.now())
        except Exception as exc:  # noqa: BLE001 - recorded, never guessed
            LOG.warning("Memecoin rug check failed: %s", type(exc).__name__)
            return TokenCheck("UNKNOWN", ("CHECK_FAILED",), None, self.now())
        if result.verdict != "UNKNOWN":
            if len(self.cache) >= CACHE_SIZE:
                self.cache.pop(next(iter(self.cache)))
            self.cache.pop(mint, None)
            self.cache[mint] = (self.clock(), result)
        return result

    def handle(self, wallet: str, signature: str, mint: str) -> None:
        result = self.check(mint)
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO memecoin_entry_checks (entry_id, verdict, reasons,
                    top10_share, checked_at)
                SELECT e.id, :v, :r, :share, :at FROM memecoin_paper_entries e
                WHERE e.owner_id = :o AND e.wallet_address = :w
                  AND e.trader_signature = :s AND e.mint = :m
                ON CONFLICT DO NOTHING
            """), {"v": result.verdict, "r": ",".join(result.reasons),
                   "share": result.top10_share, "at": result.checked_at,
                   "o": self.owner_id, "w": wallet, "s": signature, "m": mint})

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                item = self.items.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.handle(*item)
            except Exception as exc:  # noqa: BLE001 - the copy goes on
                LOG.warning("Memecoin rug check not stored: %s",
                            type(exc).__name__)


def start(engine, owner_id: str, stop: threading.Event) -> RugChecker | None:
    if not enabled():
        return None
    checker = RugChecker(engine, owner_id, solana_rpc.http_transport())
    threading.Thread(target=checker.run, args=(stop,),
                     name="memecoin-rug-check", daemon=True).start()
    LOG.info("Memecoin rug check started")
    return checker
