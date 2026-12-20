"""
FomoCopy V1 - PostgreSQL role separation (single source of truth).

Three roles:

- owner role (NOLOGIN, e.g. ``fomocopy_owner``): owns the schema objects.
  Nobody logs in as it.
- migration role (LOGIN, e.g. ``fomocopy_migrator``, NOINHERIT, member of
  the owner role): used ONLY by Alembic and operator tools through
  MIGRATION_DATABASE_URL; it runs ``SET ROLE <owner>`` (DB_OWNER_ROLE).
- runtime role (LOGIN, e.g. ``fomocopy_app``, NOINHERIT, no memberships):
  used by the API and the workers through DATABASE_URL. It owns nothing,
  so it cannot ALTER or DROP tables, disable triggers, or GRANT; it has no
  UPDATE / DELETE / TRUNCATE on the append-only audit tables and read-only
  access to the reviewer allowlist and alembic_version.

`runtime_grant_statements` is re-applied by Alembic after every upgrade
when DB_RUNTIME_ROLE is set, so new tables are covered and the protected
tables are re-restricted. `inspect_runtime_privileges` is read-only and is
what the operator runs before and after the production change.

Command line (operator; reads settings from the environment):

    python -m app.db.privileges inspect          # read-only, DATABASE_URL role
    python -m app.db.privileges show-grants      # prints SQL, changes nothing
    python -m app.db.privileges show-ownership   # prints SQL, changes nothing

Nothing here creates roles, sets passwords or touches production by itself.
NO TRADING.
"""

from __future__ import annotations

import json
import re
import sys

from sqlalchemy import text

ROLE_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Append-only history: INSERT + SELECT only (triggers also refuse changes).
APPEND_ONLY_TABLES = (
    "audit_events",
    "asset_risk_certifications",
    "asset_risk_review_nonces",
    "asset_risk_evidence_snapshots",
    # Day-2 (Prompt 3) B1, SHADOW only.
    "policy_versions",
    "capital_configurations",
    "execution_intents",
    # Day-2 (Prompt 3) B2 foundations, SHADOW only.
    "shadow_api_requests",
    "shadow_trader_pause_events",
    # Day-2 (Prompt 3) B3 pending entries, SHADOW only.
    "shadow_pending_entries",
    "shadow_pending_entry_events",
    # Day-2 (Prompt 3) B4 executor and Attribution Ledger, SHADOW only.
    "shadow_positions",
    "shadow_position_events",
    "shadow_position_mappings",
    "shadow_fills",
    "shadow_mapping_events",
    "shadow_reconciliations",
    # Day-2 (Prompt 3) B5b alerts, SHADOW only.
    "shadow_alerts",
)
# Changed only by migrations or the operator CLI: SELECT only at runtime.
READ_ONLY_TABLES = (
    "risk_reviewers",
    "alembic_version",
    # Prompt 4: the runtime can never enable execution in any environment.
    # TESTNET is enabled only by a migration or the operator; the MAINNET
    # row is also locked by a CHECK constraint.
    "execution_environments",
)
PROTECTED_TABLES = APPEND_ONLY_TABLES + READ_ONLY_TABLES
RUNTIME_DML = ("SELECT", "INSERT", "UPDATE", "DELETE")


def quote_role(role: str) -> str:
    if not ROLE_PATTERN.fullmatch(role or ""):
        raise ValueError(f"Invalid role name: {role!r}")
    return f'"{role}"'


def runtime_grant_statements(runtime_role: str, owner_role: str | None = None,
                             schema: str = "public") -> list[str]:
    """Idempotent least-privilege grants for the runtime role.

    Run as the object owner (or a superuser). Order matters: start from
    nothing, grant DML, then take back everything the runtime must not do.
    """
    app = quote_role(runtime_role)
    s = f'"{schema}"'
    statements = [
        f"REVOKE CREATE ON SCHEMA {s} FROM PUBLIC",
        f"REVOKE ALL ON SCHEMA {s} FROM {app}",
        f"GRANT USAGE ON SCHEMA {s} TO {app}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {s} FROM {app}",
        f"GRANT {', '.join(RUNTIME_DML)} ON ALL TABLES IN SCHEMA {s} TO {app}",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {s} FROM {app}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {s} TO {app}",
    ]
    for table in APPEND_ONLY_TABLES:
        statements.append(
            f"DO $$ BEGIN IF to_regclass('{schema}.{table}') IS NOT NULL THEN "
            f"REVOKE UPDATE, DELETE ON {s}.\"{table}\" FROM {app}; END IF; END $$")
    for table in READ_ONLY_TABLES:
        statements.append(
            f"DO $$ BEGIN IF to_regclass('{schema}.{table}') IS NOT NULL THEN "
            f"REVOKE INSERT, UPDATE, DELETE ON {s}.\"{table}\" FROM {app}; "
            f"END IF; END $$")
    if owner_role:
        owner = quote_role(owner_role)
        statements += [
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {s} "
            f"GRANT {', '.join(RUNTIME_DML)} ON TABLES TO {app}",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA {s} "
            f"GRANT USAGE, SELECT ON SEQUENCES TO {app}",
        ]
    return statements


def apply_runtime_grants(connection, runtime_role: str,
                         owner_role: str | None = None) -> None:
    for statement in runtime_grant_statements(runtime_role, owner_role):
        connection.execute(text(statement))


def ownership_transfer_statements(connection, owner_role: str,
                                  schema: str = "public") -> list[str]:
    """ALTER ... OWNER TO statements for every object in the schema that the
    owner role does not own yet. Read-only: returns SQL, executes nothing.
    Run the result as the current owner (or a superuser)."""
    owner = quote_role(owner_role)
    rows = connection.execute(text("""
        SELECT c.relkind, c.relname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
          AND pg_get_userbyid(c.relowner) <> :owner
          AND NOT (c.relkind = 'S' AND EXISTS (
              SELECT 1 FROM pg_depend d
              WHERE d.objid = c.oid AND d.deptype IN ('a', 'i')))
        ORDER BY c.relkind, c.relname
    """), {"schema": schema, "owner": owner_role}).all()
    kinds = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW",
             "S": "SEQUENCE", "f": "FOREIGN TABLE"}
    statements = [f'ALTER {kinds[k]} "{schema}"."{name}" OWNER TO {owner}'
                  for k, name in rows]
    for name, args in connection.execute(text("""
        SELECT p.proname, pg_get_function_identity_arguments(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = :schema AND pg_get_userbyid(p.proowner) <> :owner
        ORDER BY 1
    """), {"schema": schema, "owner": owner_role}).all():
        statements.append(
            f'ALTER FUNCTION "{schema}"."{name}"({args}) OWNER TO {owner}')
    for (name,) in connection.execute(text("""
        SELECT t.typname FROM pg_type t
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = :schema AND t.typtype IN ('e', 'd')
          AND pg_get_userbyid(t.typowner) <> :owner
        ORDER BY 1
    """), {"schema": schema, "owner": owner_role}).all():
        statements.append(f'ALTER TYPE "{schema}"."{name}" OWNER TO {owner}')
    return statements


def inspect_runtime_privileges(connection, schema: str = "public") -> dict:
    """Read-only check of the CURRENT role against the runtime policy.

    Every check must be False for a compliant runtime role. Nothing is
    printed that could reveal credentials (role names only).
    """
    role = connection.execute(text("""
        SELECT current_user AS role, r.rolsuper, r.rolcreaterole, r.rolcreatedb,
               r.rolreplication, r.rolbypassrls
        FROM pg_roles r WHERE r.rolname = current_user
    """)).mappings().one()
    memberships = list(connection.execute(text("""
        SELECT r.rolname FROM pg_auth_members m
        JOIN pg_roles r ON r.oid = m.roleid
        WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND r.rolname NOT LIKE 'pg\\_%'
    """)).scalars())
    owned = list(connection.execute(text("""
        SELECT c.relname FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :schema AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
          AND pg_has_role(current_user, c.relowner, 'USAGE')
        ORDER BY 1
    """), {"schema": schema}).scalars())
    functions_owned = list(connection.execute(text("""
        SELECT p.proname FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = :schema AND pg_has_role(current_user, p.proowner, 'USAGE')
    """), {"schema": schema}).scalars())
    table_rights: dict[str, dict] = {}
    for table in PROTECTED_TABLES:
        exists = connection.execute(text("SELECT to_regclass(:t) IS NOT NULL"),
                                    {"t": f"{schema}.{table}"}).scalar_one()
        if not exists:
            continue
        rights = connection.execute(text(f"""
            SELECT has_table_privilege(:t, 'UPDATE') AS update,
                   has_table_privilege(:t, 'DELETE') AS delete,
                   has_table_privilege(:t, 'TRUNCATE') AS truncate,
                   has_table_privilege(:t, 'TRIGGER') AS trigger,
                   has_table_privilege(:t, 'REFERENCES') AS references,
                   {"has_table_privilege(:t, 'INSERT')" if table in READ_ONLY_TABLES
                    else "false"} AS insert
        """), {"t": f"{schema}.{table}"}).mappings().one()
        table_rights[table] = dict(rights)
    grantable = connection.execute(text("""
        SELECT count(*) FROM information_schema.role_table_grants
        WHERE grantee = current_user AND is_grantable = 'YES'
          AND table_schema = :schema
    """), {"schema": schema}).scalar_one()
    can_set_replication = connection.execute(text(
        "SELECT has_parameter_privilege('session_replication_role', 'SET')"
    )).scalar_one() if _server_major(connection) >= 15 else bool(role["rolsuper"])
    can_create = connection.execute(text(
        "SELECT has_schema_privilege(:s, 'CREATE')"), {"s": schema}).scalar_one()
    triggers = {r["relname"] + "." + r["tgname"]: r["tgenabled"]
                for r in connection.execute(text("""
        SELECT c.relname, t.tgname, t.tgenabled FROM pg_trigger t
        JOIN pg_class c ON c.oid = t.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE NOT t.tgisinternal AND n.nspname = :schema
          AND c.relname = ANY(:tables)
    """), {"schema": schema, "tables": list(PROTECTED_TABLES)}).mappings()}

    violations: list[str] = []
    for attribute in ("rolsuper", "rolcreaterole", "rolcreatedb",
                      "rolreplication", "rolbypassrls"):
        if role[attribute]:
            violations.append(f"role:{attribute}")
    violations += [f"member_of:{m}" for m in memberships]
    violations += [f"owns:{t}" for t in owned]
    violations += [f"owns_function:{f}" for f in functions_owned]
    for table, rights in table_rights.items():
        violations += [f"{table}:{right}" for right, has in rights.items() if has]
    if grantable:
        violations.append("grant_option_on_tables")
    if can_set_replication:
        violations.append("can_set_session_replication_role")
    if can_create:
        violations.append(f"create_on_schema:{schema}")
    disabled = sorted(k for k, v in triggers.items() if v not in ("O", "A"))
    violations += [f"trigger_not_enabled:{k}" for k in disabled]
    expected = {f"{t}.{t}_append_only" for t in APPEND_ONLY_TABLES} | {
        f"{t}.{t}_no_truncate" for t in APPEND_ONLY_TABLES + ("risk_reviewers",)} | {
        "risk_reviewers.risk_reviewers_guard"}
    present = set(triggers)
    if any(t in table_rights for t in APPEND_ONLY_TABLES):
        violations += [f"trigger_missing:{k}" for k in sorted(expected - present)]
    return {
        "status": "PASS" if not violations else "FAIL",
        "role": role["role"],
        "attributes": {k: bool(v) for k, v in role.items() if k != "role"},
        "memberships": memberships,
        "owned_objects": owned,
        "protected_table_rights": table_rights,
        "can_set_session_replication_role": bool(can_set_replication),
        "can_create_in_schema": bool(can_create),
        "triggers": triggers,
        "violations": violations,
    }


def _server_major(connection) -> int:
    version = connection.execute(text("SHOW server_version_num")).scalar_one()
    return int(version) // 10000


def main(argv=None) -> int:  # pragma: no cover - thin operator wrapper
    import argparse

    from app.core.config import get_settings
    from app.db.session import create_engine_from_settings, create_migration_engine

    parser = argparse.ArgumentParser(prog="app.db.privileges")
    parser.add_argument("command",
                        choices=("inspect", "show-grants", "show-ownership"))
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.command == "inspect":
        engine = create_engine_from_settings(settings)   # the runtime role
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            result = inspect_runtime_privileges(connection)
            connection.rollback()
        engine.dispose()
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["status"] == "PASS" else 2
    if not settings.db_runtime_role or not settings.db_owner_role:
        raise SystemExit("Set DB_OWNER_ROLE and DB_RUNTIME_ROLE")
    if args.command == "show-grants":
        print(";\n".join(runtime_grant_statements(
            settings.db_runtime_role, settings.db_owner_role)) + ";")
        return 0
    engine = create_migration_engine(settings)
    with engine.connect() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        statements = ownership_transfer_statements(connection,
                                                   settings.db_owner_role)
        connection.rollback()
    engine.dispose()
    print(";\n".join(statements) + (";" if statements else "-- nothing to transfer"))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
