"""Opt-in profile-to-wallet verification: PREPARED, NOT ACTIVE.

Owner decisions (2026-12-11): challenge expires after 30 minutes (FD-8); a verification is
valid for 90 days and must be redone after expiry (FD-9, FD-10); never collect private keys
(FD-11); never request transaction signatures, only an off-chain message signature (FD-12);
wallets that cannot sign need official platform confirmation instead (FD-13); at most 3
active challenges per handle OR wallet (FD-14); every challenge is single-use (replay
protection).

No signature verifier ships with the MVP. ``complete_challenge`` therefore fails closed
(``VERIFIER_UNAVAILABLE``) unless a verifier is passed explicitly, and nothing in the
Discovery API or worker calls it. There is no HTTP endpoint for it.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from discovery.core.identity import Chain, WalletRef
from discovery.store import DiscoveryStore

CHALLENGE_TTL_S = 30 * 60
VERIFICATION_VALIDITY_S = 90 * 24 * 3600
MAX_ACTIVE_CHALLENGES = 3
PLATFORMS = frozenset({"INVO", "FOMO"})
MESSAGE_PREFIX = "FomoCopy wallet ownership check (off-chain message, not a transaction)"

Verifier = Callable[[str, str, WalletRef], bool]  # (message, signature, wallet) -> valid


class ChallengeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Challenge:
    challenge_id: str
    platform: str
    handle: str
    wallet: WalletRef
    nonce: str
    message: str
    expires_at: float


def _message(platform: str, handle: str, wallet: WalletRef, nonce: str, issued: float,
             expires: float) -> str:
    return "\n".join([
        MESSAGE_PREFIX,
        f"Platform: {platform}",
        f"Handle: @{handle}",
        f"Wallet: {wallet.key}",
        f"Nonce: {nonce}",
        f"Issued At (unix): {int(issued)}",
        f"Expiration Time (unix): {int(expires)}",
        "Signing this text grants no permission, moves no funds and is not a transaction.",
    ])


class ChallengeService:
    def __init__(self, store: DiscoveryStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    def _expire_old(self, db, now: float) -> None:
        db.execute("UPDATE optin_challenges SET status = 'EXPIRED', closed_at = ? "
                   "WHERE status = 'ISSUED' AND expires_at <= ?", (now, now))

    def issue(self, platform: str, handle: str, wallet: WalletRef) -> Challenge:
        if platform not in PLATFORMS:
            raise ChallengeError("unknown platform")
        handle = handle.strip().lstrip("@")
        if not handle or len(handle) > 64:
            raise ChallengeError("invalid handle")
        now = self.clock()
        with self.store.tx() as db:
            self._expire_old(db, now)
            for col, val in (("handle", f"{platform}:{handle}"), ("wallet_key", wallet.key)):
                n = db.execute(f"SELECT COUNT(*) FROM optin_challenges WHERE status = 'ISSUED' "
                               f"AND {col} = ?", (val,)).fetchone()[0]
                if n >= MAX_ACTIVE_CHALLENGES:
                    raise ChallengeError(f"too many active challenges for this {col}")
            nonce = secrets.token_hex(16)
            cid = "ch_" + secrets.token_hex(12)
            expires = now + CHALLENGE_TTL_S
            msg = _message(platform, handle, wallet, nonce, now, expires)
            db.execute("INSERT INTO optin_challenges VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (cid, f"{platform}:{handle}", wallet.key, nonce, msg, now, expires,
                        "ISSUED", None, None))
        return Challenge(cid, platform, handle, wallet, nonce, msg, expires)

    def complete(self, challenge_id: str, signature: str, *,
                 verifier: Verifier | None = None) -> float:
        """Returns valid_until. Single use: any outcome closes the challenge."""
        now = self.clock()
        with self.store.tx() as db:
            self._expire_old(db, now)
            row = db.execute("SELECT * FROM optin_challenges WHERE challenge_id = ?",
                             (challenge_id,)).fetchone()
            if row is None:
                raise ChallengeError("unknown challenge")
            if row["status"] != "ISSUED":
                raise ChallengeError(f"challenge is {row['status']} (single use)")
            wallet = WalletRef.parse(row["wallet_key"])

            def close(status: str, reason: str) -> None:
                db.execute("UPDATE optin_challenges SET status = ?, closed_at = ?, reason = ? "
                           "WHERE challenge_id = ?", (status, now, reason, challenge_id))

            if verifier is None:
                close("REJECTED", "VERIFIER_UNAVAILABLE")
                reason = "VERIFIER_UNAVAILABLE"
            elif not signature or not verifier(row["message"], signature, wallet):
                close("REJECTED", "INVALID_SIGNATURE")
                reason = "INVALID_SIGNATURE"
            else:
                close("CONSUMED", "VERIFIED")
                platform, handle = row["handle"].split(":", 1)
                valid_until = now + VERIFICATION_VALIDITY_S
                method = "SOLANA_SIGN_MESSAGE" if wallet.chain is Chain.SOLANA_MAINNET \
                    else "EIP191_PERSONAL_SIGN"
                db.execute("INSERT INTO optin_verifications VALUES (?,?,?,?,?,?,?)",
                           (wallet.key, handle, platform, now, valid_until, method, challenge_id))
                return valid_until
        raise ChallengeError(reason)
