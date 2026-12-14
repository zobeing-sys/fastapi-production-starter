"""
FomoCopy V1 - Asset Risk reviewer key administration (operator CLI).

Reviewer keys are managed ONLY here, by an operator using the migration /
owner connection (MIGRATION_DATABASE_URL, DB_OWNER_ROLE);
there is no HTTP route for it. This tool never generates, receives or stores
a private key on the server side.

    python -m app.services.asset_risk_reviewer_cli add \\
        --reviewer-id admin-1 --display-name "Administrator" \\
        --public-key-file reviewer.pub.pem --created-by <operator>
    python -m app.services.asset_risk_reviewer_cli revoke \\
        --reviewer-id admin-1 --revoked-by <operator> --reason "key rotated"
    python -m app.services.asset_risk_reviewer_cli list
    python -m app.services.asset_risk_reviewer_cli verify-chain

Reviewer side (runs on the reviewer's own machine, no database needed): the
reviewer creates the key pair locally, e.g.
    openssl genpkey -algorithm ed25519 -out reviewer.key.pem
    openssl pkey -in reviewer.key.pem -pubout -out reviewer.pub.pem
and signs each decision with tools/reviewer/asset_risk_review_sign.py, which
is NOT part of the server package or any deployed image: the server never
handles a private key.

NO TRADING. NO ORDERS.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def public_key_b64_from_file(path: str) -> str:
    data = Path(path).read_bytes()
    if b"PRIVATE KEY" in data:
        raise SystemExit("Refusing a PRIVATE key: pass the PUBLIC key file only")
    if data.lstrip().startswith(b"-----BEGIN"):
        key = serialization.load_pem_public_key(data)
        if not isinstance(key, Ed25519PublicKey):
            raise SystemExit("Public key is not Ed25519")
        raw = key.public_bytes(serialization.Encoding.Raw,
                               serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode("ascii")
    return data.decode("ascii").strip()


def _factory():
    """Operator connection: MIGRATION_DATABASE_URL (as DB_OWNER_ROLE when
    set). The runtime role can only read the reviewer allowlist."""
    from app.core.config import get_settings
    from app.db.session import create_migration_engine, create_session_factory

    return create_session_factory(create_migration_engine(get_settings()))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="asset_risk_reviewer_cli")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("--reviewer-id", required=True)
    add.add_argument("--display-name", required=True)
    add.add_argument("--public-key-file", required=True)
    add.add_argument("--permissions", default="CERTIFY,REVIEW")
    add.add_argument("--created-by", required=True)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("--reviewer-id", required=True)
    revoke.add_argument("--revoked-by", required=True)
    revoke.add_argument("--reason", required=True)
    sub.add_parser("list")
    sub.add_parser("verify-chain")
    args = parser.parse_args(argv)

    from sqlalchemy import text

    from app.services.asset_risk_reviewers import (
        register_reviewer,
        revoke_reviewer,
        verify_certification_chain,
    )

    factory = _factory()
    if args.command == "add":
        with factory.begin() as session:
            result = register_reviewer(
                session, reviewer_id=args.reviewer_id,
                display_name=args.display_name,
                public_key_b64=public_key_b64_from_file(args.public_key_file),
                permissions=[
                    p.strip() for p in args.permissions.split(",") if p.strip()
                ],
                created_by=args.created_by)
    elif args.command == "revoke":
        with factory.begin() as session:
            result = revoke_reviewer(session, reviewer_id=args.reviewer_id,
                                     revoked_by=args.revoked_by, reason=args.reason)
    elif args.command == "list":
        with factory() as session:
            result = [dict(r) for r in session.execute(text("""
                SELECT reviewer_id, display_name, key_fingerprint, permissions,
                       status, created_by, created_at, revoked_at
                FROM risk_reviewers ORDER BY created_at
            """)).mappings()]
    else:
        with factory() as session:
            result = verify_certification_chain(session)
    print(json.dumps(result, indent=2, default=str))
    return 0 if not (isinstance(result, dict) and result.get("status")
                     == "INTEGRITY_FAILURE") else 2


if __name__ == "__main__":
    sys.exit(main())
