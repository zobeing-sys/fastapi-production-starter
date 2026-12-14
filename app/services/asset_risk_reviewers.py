"""
FomoCopy V1 - Asset Risk reviewer keys, signed decisions and audit chain.

Reviewer identity is a per-reviewer Ed25519 key pair. The private key never
reaches this service (or Railway, or Base44): only the 32-byte PUBLIC key is
allowlisted in risk_reviewers, by an operator-run CLI, never through HTTP.

A reviewer signs this canonical payload (UTF-8, '\\n'-separated):

    fomocopy-asset-risk-review-v1
    <reviewer_id>
    <asset_id>
    <decision>
    <snapshot_id>
    <snapshot_sha256>
    <policy_version>
    <approval_scope>
    <sha256 hex of the review note>
    <nonce: UUIDv4>
    <issued_at: integer epoch seconds>

The server accepts it only within a server-enforced validity window (database
clock), only once per nonce, and only with the reviewer's allowlisted ACTIVE
key. Every accepted decision is appended to asset_risk_certifications, a
hash chain whose integrity (hashes, signatures, nonces) can be re-verified
at any time.

NO TRADING. NO SIGNING OF TRANSACTIONS. NO ORDERS.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import text

PAYLOAD_PREFIX = "fomocopy-asset-risk-review-v1"
SIGNATURE_MAX_AGE_SECONDS = 120
SIGNATURE_MAX_FUTURE_SKEW_SECONDS = 30
GENESIS_HASH = "0" * 64
CHAIN_LOCK_KEY = 74021023
PERMISSIONS = ("CERTIFY", "REVIEW")
DECISIONS = {
    "CERTIFY_RISK_NORMAL": "CERTIFY",
    "ACKNOWLEDGE_ELEVATED_RISK": "REVIEW",
    "RESOLVE_TO_UNKNOWN": "REVIEW",
}
REVIEWER_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ReviewRejected(Exception):
    """A signed review request was refused (code is stable, detail is not)."""

    def __init__(self, code: str, detail: str = "", *, status: int = 401):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.status = status


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def _raw_public_key(public_key_b64: str) -> bytes:
    try:
        raw = base64.b64decode(public_key_b64, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise ValueError("Public key must be standard base64") from exc
    if len(raw) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    Ed25519PublicKey.from_public_bytes(raw)
    return raw


def key_fingerprint(public_key_b64: str) -> str:
    return sha256(_raw_public_key(public_key_b64)).hexdigest()


def verify_signature(public_key_b64: str, payload: str, signature_b64: str) -> bool:
    try:
        signature = base64.b64decode(signature_b64, validate=True)
        if len(signature) != 64:
            return False
        Ed25519PublicKey.from_public_bytes(_raw_public_key(public_key_b64)).verify(
            signature, payload.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError, TypeError, binascii.Error):
        return False


def db_now(session) -> datetime:
    """The database clock: the only time source for review decisions."""
    value = session.execute(text("SELECT clock_timestamp()")).scalar_one()
    return value.astimezone(UTC)


# ---------------------------------------------------------------------------
# Reviewer registry (operator CLI only)
# ---------------------------------------------------------------------------


def register_reviewer(session, *, reviewer_id: str, display_name: str,
                      public_key_b64: str, permissions, created_by: str) -> dict:
    from app.services.asset_risk_coverage import audit_asset_event

    if not REVIEWER_ID_PATTERN.fullmatch(reviewer_id or ""):
        raise ValueError("reviewer_id must match ^[a-z0-9][a-z0-9._-]{2,63}$")
    if not display_name or not created_by:
        raise ValueError("display_name and created_by are required")
    permissions = sorted(set(permissions))
    if not permissions or not set(permissions) <= set(PERMISSIONS):
        raise ValueError(f"permissions must be a subset of {PERMISSIONS}")
    fingerprint = key_fingerprint(public_key_b64)
    session.execute(text("""
        INSERT INTO risk_reviewers
            (reviewer_id, display_name, public_key, key_fingerprint,
             permissions, status, created_by)
        VALUES (:id, :name, :key, :fp, CAST(:perms AS jsonb), 'ACTIVE', :by)
    """), {"id": reviewer_id, "name": display_name, "key": public_key_b64,
           "fp": fingerprint, "perms": json.dumps(permissions), "by": created_by})
    audit_asset_event(session, action="asset_risk_reviewer_registered",
                      asset_id=f"reviewer:{reviewer_id}", before=None,
                      after={"reviewer_id": reviewer_id, "key_fingerprint": fingerprint,
                             "permissions": permissions, "created_by": created_by},
                      actor_id=created_by, actor_type="user")
    return {"reviewer_id": reviewer_id, "key_fingerprint": fingerprint,
            "permissions": permissions}


def lock_reviewer(session, reviewer_id: str, *, exclusive: bool) -> None:
    """Transaction-scoped advisory lock on one reviewer key.

    Reviews take it shared, revocation takes it exclusive, so a revocation
    waits for in-flight reviews and later reviews see REVOKED. An advisory
    lock (not SELECT ... FOR SHARE) because the runtime role has SELECT only
    on risk_reviewers, and row locks need UPDATE privilege.
    """
    function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    session.execute(text(f"SELECT {function}(hashtextextended(:key, 0))"),
                    {"key": f"fomocopy:risk_reviewer:{reviewer_id}"})


def get_reviewer(session, reviewer_id: str, *, lock: str | None = None) -> dict | None:
    if lock in ("share", "update"):
        lock_reviewer(session, reviewer_id, exclusive=lock == "update")
    row = session.execute(text("""
        SELECT reviewer_id, display_name, public_key, key_fingerprint,
               permissions, status, revoked_at
        FROM risk_reviewers WHERE reviewer_id = :id
    """), {"id": reviewer_id}).mappings().first()
    return dict(row) if row else None


def revoke_reviewer(session, *, reviewer_id: str, revoked_by: str, reason: str) -> dict:
    """Revoke a reviewer key and lapse every asset it currently certifies.

    Takes the reviewer lock exclusively, which serializes with any
    in-flight certification (shared lock), so no certification by this key
    can commit after revocation. Idempotent. Caller controls the transaction.
    """
    from app.models.asset_registry import AssetRegistry
    from app.models.asset_risk_event import AssetRiskEvent
    from app.services.asset_risk_coverage import audit_asset_event
    from app.services.asset_risk_policy import RISK_COVERAGE_INCOMPLETE
    from app.services.asset_risk_service import event_fingerprint, lock_asset_row

    if not revoked_by or not reason:
        raise ValueError("revoked_by and reason are required")
    reviewer = get_reviewer(session, reviewer_id, lock="update")
    if reviewer is None:
        raise ValueError(f"Unknown reviewer {reviewer_id}")
    now = db_now(session)
    if reviewer["status"] != "REVOKED":
        session.execute(text("""
            UPDATE risk_reviewers
            SET status = 'REVOKED', revoked_at = :now, revoked_by = :by,
                revocation_reason = :reason
            WHERE reviewer_id = :id
        """), {"now": now, "by": revoked_by, "reason": reason[:500], "id": reviewer_id})
        audit_asset_event(session, action="asset_risk_reviewer_revoked",
                          asset_id=f"reviewer:{reviewer_id}",
                          before={"status": reviewer["status"]},
                          after={"status": "REVOKED", "revoked_by": revoked_by,
                                 "reason": reason[:500],
                                 "key_fingerprint": reviewer["key_fingerprint"]},
                          actor_id=revoked_by, actor_type="user")
    affected = session.execute(text("""
        SELECT DISTINCT a.id FROM asset_registry a
        JOIN asset_risk_certifications c
          ON c.id = CAST(a.risk_coverage ->> 'certification_record_id' AS bigint)
        WHERE a.risk_state = 'RISK_NORMAL' AND c.reviewer_id = :id
    """), {"id": reviewer_id}).scalars().all()
    lapsed = []
    for asset_id in affected:
        asset = session.get(AssetRegistry, asset_id)
        lock_asset_row(session, asset)
        if asset.risk_state != "RISK_NORMAL":
            continue
        session.add(AssetRiskEvent(
            asset_registry_id=asset.id, asset=asset.asset_symbol,
            risk_category="CERTIFICATION_REVOKED", severity="INFO",
            source=f"revocation:{revoked_by}"[:100],
            source_reference=f"risk_reviewers:{reviewer_id}", observed_at=now,
            evidence_summary=f"Reviewer key revoked: {reason[:400]}",
            previous_risk_state="RISK_NORMAL", new_risk_state="RISK_UNKNOWN",
            review_status="RESOLVED",
            event_fingerprint=event_fingerprint(str(asset.id), "CERTIFICATION_REVOKED",
                                                reviewer_id, revoked_by, now),
        ))
        previous = dict(asset.risk_coverage or {})
        asset.risk_state = "RISK_UNKNOWN"
        asset.risk_coverage = {"status": RISK_COVERAGE_INCOMPLETE, "inputs": {},
                               "missing_evidence": ["signed_certification"],
                               "revoked_certification": previous,
                               "revoked_at": now.isoformat()}
        session.flush()
        audit_asset_event(session, action="asset_risk_certification_revoked",
                          asset_id=asset.id, before={"risk_state": "RISK_NORMAL"},
                          after={"risk_state": "RISK_UNKNOWN",
                                 "reviewer_id": reviewer_id, "revoked_by": revoked_by,
                                 "authorization_state": asset.authorization_state,
                                 "authorization_unchanged": True},
                          actor_id=revoked_by, actor_type="user")
        lapsed.append(str(asset.id))
    return {"reviewer_id": reviewer_id, "status": "REVOKED",
            "lapsed_assets": lapsed}


# ---------------------------------------------------------------------------
# Signed payloads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewRequest:
    reviewer_id: str
    asset_id: str
    decision: str
    snapshot_id: int
    snapshot_sha256: str
    policy_version: str
    approval_scope: str
    review_note: str
    nonce: str
    issued_at: int
    signature: str

    @property
    def review_note_sha256(self) -> str:
        return sha256(self.review_note.encode("utf-8")).hexdigest()

    def canonical_payload(self) -> str:
        return canonical_payload(
            reviewer_id=self.reviewer_id, asset_id=self.asset_id,
            decision=self.decision, snapshot_id=self.snapshot_id,
            snapshot_sha256=self.snapshot_sha256,
            policy_version=self.policy_version,
            approval_scope=self.approval_scope,
            review_note_sha256=self.review_note_sha256, nonce=self.nonce,
            issued_at=self.issued_at)

    def validate_format(self) -> None:
        from app.services.asset_risk_policy import APPROVAL_SCOPES

        if not REVIEWER_ID_PATTERN.fullmatch(self.reviewer_id or ""):
            raise ReviewRejected("invalid_request", "reviewer_id", status=422)
        try:
            parsed_asset = uuid.UUID(self.asset_id)
            parsed = uuid.UUID(self.nonce)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ReviewRejected(
                "invalid_request", "asset_id/nonce", status=422
            ) from exc
        # The signed payload carries asset_id verbatim, while the decision
        # chain is later re-verified from the stored UUID (canonical form).
        # Accept only that canonical form (lowercase, hyphenated), so an
        # accepted signature always re-verifies (F1).
        if str(parsed_asset) != self.asset_id:
            raise ReviewRejected(
                "invalid_request",
                "asset_id must be a canonical lowercase UUID", status=422)
        if parsed.version != 4 or str(parsed) != self.nonce:
            raise ReviewRejected("invalid_request", "nonce must be UUIDv4", status=422)
        if self.decision not in DECISIONS:
            raise ReviewRejected("invalid_request", "decision", status=422)
        if self.approval_scope not in APPROVAL_SCOPES:
            raise ReviewRejected("invalid_request", "approval_scope", status=422)
        if not SHA256_PATTERN.fullmatch(self.snapshot_sha256 or ""):
            raise ReviewRejected("invalid_request", "snapshot_sha256", status=422)
        if isinstance(self.snapshot_id, bool) or not isinstance(self.snapshot_id, int):
            raise ReviewRejected("invalid_request", "snapshot_id", status=422)
        if isinstance(self.issued_at, bool) or not isinstance(self.issued_at, int):
            raise ReviewRejected("invalid_request", "issued_at", status=422)
        if not isinstance(self.review_note, str) or not self.review_note.strip() or (
            len(self.review_note) > 2000
        ):
            raise ReviewRejected("invalid_request", "review_note", status=422)


def canonical_payload(*, reviewer_id, asset_id, decision, snapshot_id,
                      snapshot_sha256, policy_version, approval_scope,
                      review_note_sha256, nonce, issued_at) -> str:
    return "\n".join([
        PAYLOAD_PREFIX, str(reviewer_id), str(asset_id), str(decision),
        str(int(snapshot_id)), str(snapshot_sha256), str(policy_version),
        str(approval_scope), str(review_note_sha256), str(nonce),
        str(int(issued_at)),
    ])


def verify_and_consume(session, request: ReviewRequest) -> dict:
    """Authenticate a signed request and consume its nonce (caller commits).

    Order: reviewer allowlist + permission, server validity window, signature,
    then the nonce (unique; a replay fails here even for a valid signature).
    """
    request.validate_format()
    reviewer = get_reviewer(session, request.reviewer_id)
    if reviewer is None:
        raise ReviewRejected("unknown_reviewer")
    if reviewer["status"] != "ACTIVE":
        raise ReviewRejected("reviewer_revoked")
    if DECISIONS[request.decision] not in (reviewer["permissions"] or []):
        raise ReviewRejected("reviewer_not_permitted", status=403)
    now = db_now(session)
    age = now.timestamp() - request.issued_at
    if age > SIGNATURE_MAX_AGE_SECONDS:
        raise ReviewRejected("signature_expired")
    if age < -SIGNATURE_MAX_FUTURE_SKEW_SECONDS:
        raise ReviewRejected("signature_from_future")
    payload = request.canonical_payload()
    if not verify_signature(reviewer["public_key"], payload, request.signature):
        raise ReviewRejected("invalid_signature")
    payload_hash = sha256(payload.encode("utf-8")).hexdigest()
    inserted = session.execute(text("""
        INSERT INTO asset_risk_review_nonces (nonce, reviewer_id, payload_sha256)
        VALUES (:nonce, :reviewer, :hash)
        ON CONFLICT (nonce) DO NOTHING
        RETURNING nonce
    """), {"nonce": request.nonce, "reviewer": request.reviewer_id,
           "hash": payload_hash}).scalar_one_or_none()
    if inserted is None:
        raise ReviewRejected("nonce_reused")
    return {"reviewer": reviewer, "payload_sha256": payload_hash,
            "verified_at": now}


# ---------------------------------------------------------------------------
# Hash-chained decision records
# ---------------------------------------------------------------------------

RECORD_FIELDS = (
    "asset_registry_id", "reviewer_id", "key_fingerprint", "decision",
    "snapshot_id", "snapshot_sha256", "policy_version", "approval_scope",
    "issued_at", "accepted_at", "valid_until", "nonce", "review_note_sha256",
    "payload_sha256", "signature", "previous_risk_state", "new_risk_state",
)


def _canonical_value(value):
    if isinstance(value, datetime):
        value = value if value.tzinfo else value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def record_hash(prev_hash: str, record: dict) -> str:
    canonical = json.dumps({k: _canonical_value(record[k]) for k in RECORD_FIELDS},
                           sort_keys=True, separators=(",", ":"))
    return sha256(f"{prev_hash}\n{canonical}".encode()).hexdigest()


def append_decision_record(session, record: dict) -> dict:
    """Append one accepted decision to the chain (serialized, caller's txn)."""
    session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CHAIN_LOCK_KEY})
    prev = session.execute(text("""
        SELECT record_hash FROM asset_risk_certifications ORDER BY id DESC LIMIT 1
    """)).scalar_one_or_none() or GENESIS_HASH
    digest = record_hash(prev, record)
    row_id = session.execute(text(f"""
        INSERT INTO asset_risk_certifications
            ({", ".join(RECORD_FIELDS)}, prev_record_hash, record_hash)
        VALUES ({", ".join(":" + f for f in RECORD_FIELDS)}, :prev, :hash)
        RETURNING id
    """), {**record, "prev": prev, "hash": digest}).scalar_one()
    return {"id": row_id, "record_hash": digest, "prev_record_hash": prev}


def verify_certification_chain(connection) -> dict:
    """Re-verify every decision record: chain links, hashes, the reviewer's
    Ed25519 signature over the reconstructed payload, and the consumed nonce.
    """
    rows = connection.execute(text(f"""
        SELECT c.id, {", ".join("c." + f for f in RECORD_FIELDS)},
               c.prev_record_hash, c.record_hash, r.public_key,
               r.key_fingerprint AS reviewer_fingerprint,
               n.payload_sha256 AS nonce_payload_sha256
        FROM asset_risk_certifications c
        LEFT JOIN risk_reviewers r ON r.reviewer_id = c.reviewer_id
        LEFT JOIN asset_risk_review_nonces n ON n.nonce = c.nonce
        ORDER BY c.id
    """)).mappings().all()
    errors: list[str] = []
    prev = GENESIS_HASH
    for row in rows:
        rid = row["id"]
        if row["prev_record_hash"] != prev:
            errors.append(f"record:{rid}:broken_link")
        if record_hash(row["prev_record_hash"], row) != row["record_hash"]:
            errors.append(f"record:{rid}:hash_mismatch")
        if (
            row["public_key"] is None
            or row["reviewer_fingerprint"] != row["key_fingerprint"]
        ):
            errors.append(f"record:{rid}:reviewer_key_mismatch")
        payload = canonical_payload(
            reviewer_id=row["reviewer_id"], asset_id=row["asset_registry_id"],
            decision=row["decision"], snapshot_id=row["snapshot_id"],
            snapshot_sha256=row["snapshot_sha256"],
            policy_version=row["policy_version"],
            approval_scope=row["approval_scope"],
            review_note_sha256=row["review_note_sha256"], nonce=row["nonce"],
            issued_at=int(row["issued_at"].timestamp()))
        payload_hash = sha256(payload.encode("utf-8")).hexdigest()
        if payload_hash != row["payload_sha256"] or (
            row["nonce_payload_sha256"] != payload_hash
        ):
            errors.append(f"record:{rid}:payload_mismatch")
        if row["public_key"] is not None and not verify_signature(
            row["public_key"], payload, row["signature"]
        ):
            errors.append(f"record:{rid}:invalid_signature")
        prev = row["record_hash"]
    return {"status": "VERIFIED" if not errors else "INTEGRITY_FAILURE",
            "records": len(rows), "errors": errors[:50], "head": prev}
