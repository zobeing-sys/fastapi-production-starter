"""Day-2 B1 Shadow isolation guard (T28). Static, no database. SHADOW ONLY."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
DECISION = APP / "decision"
FORBIDDEN_MODULES = (
    "hyperliquid",
    "eth_account",
    "web3",
    "eth_keys",
    "coincurve",
    "nacl.signing",
)
FORBIDDEN_CALLS = {
    "sign_l1_action",
    "sign_user_signed_action",
    "bulk_orders",
    "market_open",
    "market_close",
}


def _python_files(base: Path):
    return sorted(p for p in base.rglob("*.py") if "__pycache__" not in p.parts)


# Prompt 4 batch 3: the Testnet signer is the only module that may import a
# signing library, and only eth_account (it signs with the Testnet key).
TESTNET_SIGNER = APP / "execution" / "testnet_signer.py"
# The owner's real-money trend trial (2026-12-25), sent only on their click.
TREND_SIGNER = APP / "trend_trial" / "signer.py"
TREND_EXCHANGE = APP / "trend_trial" / "exchange.py"


def test_no_exchange_or_signing_imports_in_app() -> None:
    for path in _python_files(APP):
        tree = ast.parse(path.read_text())
        forbidden_modules = (
            tuple(m for m in FORBIDDEN_MODULES if m != "eth_account")
            if path in (TESTNET_SIGNER, TREND_SIGNER) else FORBIDDEN_MODULES
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                names = []
            for name in names:
                assert not any(
                    name == m or name.startswith(m + ".") for m in forbidden_modules
                ), (path, name)
            if isinstance(node, ast.Call):
                func = node.func
                called = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", None)
                )
                assert called not in FORBIDDEN_CALLS, (path, called)


# Prompt 4: the only place an exchange URL is written is the Testnet
# environment guard, and only as a Testnet route (no Mainnet one). Batch 3's
# Testnet exchange client names the route but takes its URL from that guard.
TESTNET_ENVIRONMENT = APP / "execution" / "environment.py"
TESTNET_EXCHANGE_CLIENT = APP / "execution" / "testnet_exchange.py"


def test_only_hyperliquid_info_url_in_app() -> None:
    url = re.compile(r"(?:https|wss)://api\.hyperliquid(?:-testnet)?\.xyz[^\s\"']*")
    for path in _python_files(APP):
        source = path.read_text()
        if path not in (TESTNET_ENVIRONMENT, TESTNET_EXCHANGE_CLIENT,
                        TREND_EXCHANGE):
            assert "/exchange" not in source, path
        for found in url.findall(source):
            if path == TREND_EXCHANGE:
                assert found == "https://api.hyperliquid.xyz/exchange", found
                continue
            assert found in (
                "https://api.hyperliquid.xyz/info",
                "wss://api.hyperliquid.xyz/ws",
            ), (path, found)


def test_exchange_route_is_testnet_only() -> None:
    source = TESTNET_ENVIRONMENT.read_text()
    assert 'TESTNET_HOST = "api.hyperliquid-testnet.xyz"' in source
    assert "api.hyperliquid.xyz" not in source


def test_no_exchange_client_in_runtime_lock() -> None:
    # Prompt 4 batch 3 adds eth-account and msgpack for the Testnet signer;
    # no exchange SDK and no web3 client.
    lock = (ROOT / "requirements.lock.txt").read_text().lower()
    for package in ("hyperliquid-python-sdk", "hyperliquid", "web3"):
        assert package not in lock


def test_decision_package_has_no_mode_branches() -> None:
    for path in _python_files(DECISION):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                for side in [node.left, *node.comparators]:
                    if isinstance(side, ast.Constant) and isinstance(side.value, str):
                        assert side.value not in (
                            "MAINNET",
                            "TESTNET",
                            "LIVE_AUTHORIZED",
                        ), (path, side.value)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = [a.arg for a in node.args.args + node.args.kwonlyargs]
                assert "execution_mode" not in params, (path, node.name)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in ("MAINNET", "TESTNET"):
                    raise AssertionError(f"{path}: mode literal {node.value!r}")


def test_decision_package_does_no_io() -> None:
    forbidden = ("httpx", "requests", "aiohttp", "websockets", "socket", "urllib")
    for path in _python_files(DECISION):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in forbidden, (path, name)
