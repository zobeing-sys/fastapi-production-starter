"""Signed Asset Risk certification: reviewer keys, decisions, append-only audit.

- risk_reviewers: per-reviewer Ed25519 PUBLIC keys (allowlist). Rows can
  never be deleted; the only permitted update is ACTIVE -> REVOKED.
- asset_risk_review_nonces: every nonce of a verified reviewer signature,
  consumed once (replay protection). Append-only.
- asset_risk_certifications: every accepted signed decision, hash-chained
  (record_hash = sha256(prev_record_hash || canonical record)). Append-only.
- asset_risk_evidence_snapshots gains producer, raw provider inputs and a
  content hash, and becomes append-only.
- audit_events becomes append-only (UPDATE / DELETE / TRUNCATE rejected).
- Every existing RISK_NORMAL asset is lapsed to RISK_UNKNOWN (audited): no
  certification made before this revision was signed by a reviewer or
  bound to collector evidence.

Revision ID: 0023_asset_risk_signed_cert
Revises: 0022_asset_risk_evidence
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0023_asset_risk_signed_cert"
down_revision: str | None = "0022_asset_risk_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
APPEND_ONLY_TABLES = (
    "audit_events",
    "asset_risk_evidence_snapshots",
    "asset_risk_review_nonces",
    "asset_risk_certifications",
)


def upgrade() -> None:
    op.create_table(
        "risk_reviewers",
        sa.Column("reviewer_id", sa.Text(), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("key_fingerprint", sa.Text(), nullable=False, unique=True),
        sa.Column("permissions", JSONB, nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="ACTIVE"),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.Column("revoked_at", TS, nullable=True),
        sa.Column("revoked_by", sa.Text(), nullable=True),
        sa.Column("revocation_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('ACTIVE','REVOKED')",
                           name="ck_risk_reviewers_status"),
        sa.CheckConstraint(
            "(status = 'ACTIVE' AND revoked_at IS NULL) OR "
            "(status = 'REVOKED' AND revoked_at IS NOT NULL "
            "AND revoked_by IS NOT NULL)",
            name="ck_risk_reviewers_revocation"),
        sa.CheckConstraint("length(public_key) = 44",
                           name="ck_risk_reviewers_public_key_b64"),
    )
    op.create_table(
        "asset_risk_review_nonces",
        sa.Column("nonce", sa.Text(), primary_key=True),
        sa.Column("reviewer_id", sa.Text(),
                  sa.ForeignKey("risk_reviewers.reviewer_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("consumed_at", TS, nullable=False,
                  server_default=sa.text("clock_timestamp()")),
    )
    op.add_column("asset_risk_evidence_snapshots",
                  sa.Column("producer", sa.Text(), nullable=True))
    op.add_column("asset_risk_evidence_snapshots",
                  sa.Column("raw_inputs", JSONB, nullable=True))
    op.add_column("asset_risk_evidence_snapshots",
                  sa.Column("content_sha256", sa.Text(), nullable=True))
    op.create_table(
        "asset_risk_certifications",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("asset_registry_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("asset_registry.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("reviewer_id", sa.Text(),
                  sa.ForeignKey("risk_reviewers.reviewer_id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("key_fingerprint", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(),
                  sa.ForeignKey("asset_risk_evidence_snapshots.id",
                                ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("snapshot_sha256", sa.Text(), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=False),
        sa.Column("approval_scope", sa.Text(), nullable=False),
        sa.Column("issued_at", TS, nullable=False),
        sa.Column("accepted_at", TS, nullable=False),
        sa.Column("valid_until", TS, nullable=True),
        sa.Column("nonce", sa.Text(),
                  sa.ForeignKey("asset_risk_review_nonces.nonce",
                                ondelete="RESTRICT"),
                  nullable=False, unique=True),
        sa.Column("review_note_sha256", sa.Text(), nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("previous_risk_state", sa.Text(), nullable=False),
        sa.Column("new_risk_state", sa.Text(), nullable=False),
        sa.Column("prev_record_hash", sa.Text(), nullable=False),
        sa.Column("record_hash", sa.Text(), nullable=False, unique=True),
        sa.CheckConstraint(
            "decision IN ('CERTIFY_RISK_NORMAL','ACKNOWLEDGE_ELEVATED_RISK',"
            "'RESOLVE_TO_UNKNOWN')",
            name="ck_asset_risk_certifications_decision"),
        sa.CheckConstraint("approval_scope IN ('SHADOW','MAINNET')",
                           name="ck_asset_risk_certifications_scope"),
        sa.CheckConstraint(
            "decision <> 'CERTIFY_RISK_NORMAL' OR valid_until > accepted_at",
            name="ck_asset_risk_certifications_validity"),
    )
    op.create_index("ix_asset_risk_certifications_asset",
                    "asset_risk_certifications", ["asset_registry_id", "id"])

    op.execute("""
        CREATE FUNCTION fomocopy_reject_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'append-only table %: % rejected',
                TG_TABLE_NAME, TG_OP USING ERRCODE = 'insufficient_privilege';
        END $$;
    """)
    op.execute("""
        CREATE FUNCTION fomocopy_reviewer_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'risk_reviewers rows cannot be deleted'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF OLD.status = 'REVOKED'
               OR NEW.status <> 'REVOKED'
               OR NEW.reviewer_id IS DISTINCT FROM OLD.reviewer_id
               OR NEW.public_key IS DISTINCT FROM OLD.public_key
               OR NEW.key_fingerprint IS DISTINCT FROM OLD.key_fingerprint
               OR NEW.permissions IS DISTINCT FROM OLD.permissions
               OR NEW.display_name IS DISTINCT FROM OLD.display_name
               OR NEW.created_by IS DISTINCT FROM OLD.created_by
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'risk_reviewers: only ACTIVE -> REVOKED is allowed'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            RETURN NEW;
        END $$;
    """)
    for table in APPEND_ONLY_TABLES:
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION fomocopy_reject_mutation()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION fomocopy_reject_mutation()
        """)
    op.execute("""
        CREATE TRIGGER risk_reviewers_guard
        BEFORE UPDATE OR DELETE ON risk_reviewers
        FOR EACH ROW EXECUTE FUNCTION fomocopy_reviewer_guard()
    """)
    op.execute("""
        CREATE TRIGGER risk_reviewers_no_truncate
        BEFORE TRUNCATE ON risk_reviewers
        FOR EACH STATEMENT EXECUTE FUNCTION fomocopy_reject_mutation()
    """)

    # Lapse every pre-existing RISK_NORMAL: none was signed by a reviewer.
    op.execute("""
        WITH lapsed AS (
            UPDATE asset_registry
            SET risk_state = 'RISK_UNKNOWN',
                risk_coverage = CAST(json_build_object(
                    'status', 'RISK_COVERAGE_INCOMPLETE',
                    'inputs', json_build_object(),
                    'missing_evidence', json_build_array('signed_certification'),
                    'lapsed_by', '0023_asset_risk_signed_cert') AS json)
            WHERE risk_state = 'RISK_NORMAL'
            RETURNING id
        )
        INSERT INTO audit_events
            (actor_type, actor_id, action, target, before_state, after_state)
        SELECT 'service', 'migration-0023', 'asset_risk_unsigned_certification_lapsed',
               'asset:' || id,
               CAST('{"risk_state":"RISK_NORMAL"}' AS jsonb),
               CAST('{"risk_state":"RISK_UNKNOWN","reason":"unsigned_certification"}'
                    AS jsonb)
        FROM lapsed
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS risk_reviewers_no_truncate ON risk_reviewers")
    op.execute("DROP TRIGGER IF EXISTS risk_reviewers_guard ON risk_reviewers")
    for table in APPEND_ONLY_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS fomocopy_reviewer_guard()")
    op.execute("DROP FUNCTION IF EXISTS fomocopy_reject_mutation()")
    op.drop_index("ix_asset_risk_certifications_asset",
                  table_name="asset_risk_certifications")
    op.drop_table("asset_risk_certifications")
    op.drop_column("asset_risk_evidence_snapshots", "content_sha256")
    op.drop_column("asset_risk_evidence_snapshots", "raw_inputs")
    op.drop_column("asset_risk_evidence_snapshots", "producer")
    op.drop_table("asset_risk_review_nonces")
    op.drop_table("risk_reviewers")
