"""Structural guarantees of the research prototype (Task 5 / hard boundary)."""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "discovery.core"
REPO = Path(__file__).resolve().parents[3]

FORBIDDEN_IMPORTS = {
    "app",
    "requests",
    "httpx",
    "urllib",
    "socket",
    "aiohttp",
    "websockets",
    "solana",
    "solders",
    "nacl",
    "cryptography",
    "psycopg",
    "sqlalchemy",
    "alembic",
}
FORBIDDEN_NAMES = {
    "sendTransaction",
    "send_transaction",
    "sendRawTransaction",
    "Keypair",
    "sign_transaction",
    "private_key",
    "secret_key",
    "seed_phrase",
    "LIVE_AUTHORIZED",
    "LIVE_ELIGIBLE",
    "place_order",
    "exchange",
}


def _code_strings_and_names(tree: ast.AST):
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, ast.Attribute):
            yield node.attr
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            yield node.name
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            yield node.value


def test_prototype_has_no_network_db_signing_or_app_imports():
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                roots = {(node.module or "").split(".")[0]}
            else:
                continue
            assert not roots & FORBIDDEN_IMPORTS, f"{path.name} imports {roots & FORBIDDEN_IMPORTS}"
        for token in _code_strings_and_names(tree):
            for bad in FORBIDDEN_NAMES:
                assert bad not in token, f"{path.name} contains {bad!r} in code"


def test_application_does_not_import_the_prototype():
    for path in (REPO / "app").rglob("*.py"):
        text = path.read_text()
        assert "discovery.core" not in text and "multichain_discovery" not in text, path


def test_no_migration_touches_prototype_tables():
    for path in (REPO / "alembic").rglob("*.py"):
        text = path.read_text()
        for table in ("stream_checkpoints", "activity_events", "wallet_copy_inference"):
            assert table not in text, f"{path} mentions {table}"
