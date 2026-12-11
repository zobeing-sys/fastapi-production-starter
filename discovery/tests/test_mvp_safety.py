"""Package-wide boundaries for the Discovery MVP (read-only, no trading, no Day-1 changes)."""

import ast
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
PKG = ROOT / "discovery"
SOURCES = [p for p in PKG.rglob("*.py") if "tests" not in p.parts]

FORBIDDEN_NAMES = re.compile(
    r"sendTransaction|sendRawTransaction|signTransaction|requestAirdrop|simulateTransaction|"
    r"Keypair|private_key|secret_key|mnemonic|place_order|LIVE_AUTHORIZED|LIVE_ELIGIBLE|"
    r"/exchange"
)


def _code_tokens(tree: ast.AST) -> list[str]:
    """Identifiers and string constants, excluding docstrings (which may name what is banned)."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.append(node.id)
        elif isinstance(node, ast.Attribute):
            out.append(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings:
            out.append(node.value)
    return out


def test_no_send_sign_or_trading_names_in_discovery_code():
    for p in SOURCES:
        for tok in _code_tokens(ast.parse(p.read_text())):
            assert not FORBIDDEN_NAMES.search(tok), (p, tok)
        assert "exchange" not in {t for t in _code_tokens(ast.parse(p.read_text()))}, p


def test_no_user_specific_ws_subscriptions():
    text = (PKG / "hl_discovery.py").read_text()
    for sub in ("userFills", "userEvents", "orderUpdates", "userFundings", "webData",
                "userNonFundingLedgerUpdates", "notification"):
        assert f'"{sub}"' not in text


def test_app_never_imports_discovery():
    for p in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(p.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(a.name.split(".")[0] == "discovery" for a in node.names), p
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] != "discovery", p


def test_discovery_only_imports_app_limiter_and_db_url():
    allowed = {"app.services.rate_limit_priority", "app.db.url"}
    for p in SOURCES:
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and \
                    node.module.split(".")[0] == "app":
                assert node.module in allowed, (p, node.module)


def test_no_alembic_or_day1_worker_changes_against_main():
    base = subprocess.run(["git", "merge-base", "HEAD", "origin/main"], cwd=ROOT,
                          capture_output=True, text=True)
    if base.returncode != 0:  # shallow clone without main: nothing to compare
        return
    diff = subprocess.run(["git", "diff", "--name-only", base.stdout.strip()], cwd=ROOT,
                          capture_output=True, text=True).stdout.split()
    assert not [f for f in diff if f.startswith(("alembic/", "app/", "Dockerfile"))], diff


def test_discovery_store_is_sqlite_only(tmp_path):
    import pytest

    from discovery.store import DiscoveryStore

    with pytest.raises(ValueError):
        DiscoveryStore("postgresql://user@host/db")
