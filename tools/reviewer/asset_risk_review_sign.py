"""
FomoCopy V1 - Asset Risk reviewer signing tool (REVIEWER SIDE ONLY).

Runs on the reviewer's own machine. It is deliberately outside the `app`
package and is not copied into any deployed image: the server only ever
holds reviewer PUBLIC keys. This tool reads the reviewer's local Ed25519
private key file, signs exactly one decision and prints the headers and JSON
body for POST /service/assets/{asset_id}/risk-reviews. It stores nothing and
sends nothing.

    openssl genpkey -algorithm ed25519 -out reviewer.key.pem      # once
    openssl pkey -in reviewer.key.pem -pubout -out reviewer.pub.pem
    # give ONLY reviewer.pub.pem to the operator (asset_risk_reviewer_cli add)

    python tools/reviewer/asset_risk_review_sign.py \\
        --private-key-file reviewer.key.pem --reviewer-id admin-1 \\
        --asset-id <uuid> --decision CERTIFY_RISK_NORMAL \\
        --snapshot-id <id> --snapshot-sha256 <hex> \\
        --policy-version asset-risk-v1.0.0 --approval-scope SHADOW \\
        --review-note "..."

The snapshot id and hash come from
GET /service/assets/{asset_id}/risk-evidence/latest. A signature is valid for
120 seconds (server clock) and its nonce can be used once.

NO TRADING. NO ORDERS.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def sign_request(private_key: Ed25519PrivateKey, *, reviewer_id: str, asset_id: str,
                 decision: str, snapshot_id: int, snapshot_sha256: str,
                 policy_version: str, approval_scope: str, review_note: str,
                 nonce: str | None = None, issued_at: int | None = None) -> dict:
    """Build the signed headers and body for one review decision."""
    from app.services.asset_risk_reviewers import ReviewRequest

    request = ReviewRequest(
        reviewer_id=reviewer_id, asset_id=asset_id, decision=decision,
        snapshot_id=int(snapshot_id), snapshot_sha256=snapshot_sha256,
        policy_version=policy_version, approval_scope=approval_scope,
        review_note=review_note, nonce=nonce or str(uuid.uuid4()),
        issued_at=int(issued_at if issued_at is not None else time.time()),
        signature="")
    signature = base64.b64encode(
        private_key.sign(request.canonical_payload().encode("utf-8"))).decode("ascii")
    return {
        "headers": {"X-Reviewer-Id": reviewer_id, "X-Reviewer-Nonce": request.nonce,
                    "X-Reviewer-Issued-At": str(request.issued_at),
                    "X-Reviewer-Signature": signature},
        "body": {"decision": decision, "snapshot_id": int(snapshot_id),
                 "snapshot_sha256": snapshot_sha256,
                 "policy_version": policy_version,
                 "approval_scope": approval_scope, "review_note": review_note},
        "request": ReviewRequest(**{**request.__dict__, "signature": signature}),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="asset_risk_review_sign")
    for name in ("private-key-file", "reviewer-id", "asset-id", "decision",
                 "snapshot-id", "snapshot-sha256", "policy-version",
                 "approval-scope", "review-note"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    key = serialization.load_pem_private_key(
        Path(args.private_key_file).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SystemExit("Private key is not Ed25519")
    try:
        canonical_asset_id = str(uuid.UUID(args.asset_id))
    except ValueError:
        raise SystemExit("--asset-id is not a UUID") from None
    if canonical_asset_id != args.asset_id:
        # The server refuses non-canonical ids (they would not re-verify).
        raise SystemExit(f"--asset-id must be the canonical lowercase UUID: "
                         f"{canonical_asset_id}")
    signed = sign_request(
        key, reviewer_id=args.reviewer_id, asset_id=args.asset_id,
        decision=args.decision, snapshot_id=int(args.snapshot_id),
        snapshot_sha256=args.snapshot_sha256, policy_version=args.policy_version,
        approval_scope=args.approval_scope, review_note=args.review_note)
    print(json.dumps({"headers": signed["headers"], "body": signed["body"]},
                     indent=2))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    sys.exit(main())
