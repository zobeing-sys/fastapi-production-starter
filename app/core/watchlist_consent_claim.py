"""
FomoCopy - Watchlist monitoring consent claims.

Security boundaries:
- FOLLOW does not authorize MONITORING.
- MONITORING does not authorize TRADING.
- Consent must be explicit and owner-scoped.
- Missing, expired, or revoked consent must fail closed.

This module validates consent claims.
It does not grant consent, access the database,
or authorize order execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping


class WatchlistConsentError(ValueError):
    """Raised when a monitoring consent claim is invalid."""


@dataclass(frozen=True)
class WatchlistConsentClaim:
    owner_id: str
    wallet_address: str
    monitoring_authorized: bool
    issued_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.owner_id, str) or not self.owner_id.strip():
            raise WatchlistConsentError("owner_id is required")

        if (
            not isinstance(self.wallet_address, str)
            or not self.wallet_address.strip()
        ):
            raise WatchlistConsentError("wallet_address is required")

        if type(self.monitoring_authorized) is not bool:
            raise WatchlistConsentError(
                "monitoring_authorized must be a boolean"
            )

        for name in ("issued_at", "expires_at", "revoked_at"):
            value = getattr(self, name)

            if value is None and name != "issued_at":
                continue

            if not isinstance(value, datetime):
                raise WatchlistConsentError(
                    f"{name} must be a datetime"
                )

            if value.tzinfo is None or value.utcoffset() is None:
                raise WatchlistConsentError(
                    f"{name} must be timezone-aware"
                )

        if (
            self.expires_at is not None
            and self.expires_at <= self.issued_at
        ):
            raise WatchlistConsentError(
                "expires_at must be after issued_at"
            )

    def allows_monitoring(
        self,
        *,
        owner_id: str,
        wallet_address: str,
        now: datetime | None = None,
    ) -> bool:
        if now is None:
            now = datetime.now(timezone.utc)

        if not isinstance(now, datetime):
            return False

        if now.tzinfo is None or now.utcoffset() is None:
            return False

        if not self.monitoring_authorized:
            return False

        if self.owner_id != owner_id:
            return False

        if self.wallet_address.lower() != wallet_address.lower():
            return False

        if self.issued_at > now:
            return False

        if self.revoked_at is not None:
            return False

        if self.expires_at is not None and now >= self.expires_at:
            return False

        return True


def parse_watchlist_consent_claim(
    payload: Mapping[str, Any],
) -> WatchlistConsentClaim:
    """
    Parse a consent claim from a trusted mapping.

    Parsing does not verify the origin or authenticity
    of the claim.
    """

    if not isinstance(payload, Mapping):
        raise WatchlistConsentError(
            "Consent payload must be a mapping"
        )

    def parse_datetime(
        value: Any,
        field_name: str,
    ) -> datetime:
        if isinstance(value, datetime):
            return value

        if not isinstance(value, str):
            raise WatchlistConsentError(
                f"{field_name} must be an ISO datetime"
            )

        try:
            return datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise WatchlistConsentError(
                f"Invalid {field_name}"
            ) from exc

    issued_at = parse_datetime(
        payload.get("issued_at"),
        "issued_at",
    )

    expires_at = payload.get("expires_at")
    revoked_at = payload.get("revoked_at")

    return WatchlistConsentClaim(
        owner_id=payload.get("owner_id"),
        wallet_address=payload.get("wallet_address"),
        monitoring_authorized=payload.get(
            "monitoring_authorized"
        ),
        issued_at=issued_at,
        expires_at=(
            parse_datetime(expires_at, "expires_at")
            if expires_at is not None
            else None
        ),
        revoked_at=(
            parse_datetime(revoked_at, "revoked_at")
            if revoked_at is not None
            else None
        ),
    )
