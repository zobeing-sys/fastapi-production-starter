"""Environment separation (Prompt 4 Sections 2, 5 and 9).

SHADOW, TESTNET and MAINNET are explicit identifiers. During Prompt 4 the
execution environment is TESTNET and MAINNET is disabled:

- this module defines a Testnet endpoint only; MAINNET has no endpoint here,
  so Testnet execution has no technical route to Mainnet;
- ``testnet_endpoint`` refuses any host that is not the Testnet host;
- ``require_execution_enabled`` reads ``execution_environments``, which the
  runtime role cannot modify and whose MAINNET row a CHECK constraint keeps
  disabled.
"""

from __future__ import annotations

from enum import StrEnum
from urllib.parse import urlparse

from sqlalchemy import text


class Environment(StrEnum):
    SHADOW = "SHADOW"
    TESTNET = "TESTNET"
    MAINNET = "MAINNET"


# The only execution environment Prompt 4 may use.
EXECUTION_ENVIRONMENT = Environment.TESTNET

TESTNET_HOST = "api.hyperliquid-testnet.xyz"
TESTNET_INFO_URL = f"https://{TESTNET_HOST}/info"
TESTNET_EXCHANGE_URL = f"https://{TESTNET_HOST}/exchange"


class EnvironmentViolation(RuntimeError):
    """An execution action targeted an environment it must never reach."""


class ExecutionDisabled(RuntimeError):
    """Execution is not enabled for this environment."""


def require_testnet(environment: str) -> Environment:
    """Return TESTNET, or refuse every other environment."""
    try:
        value = Environment(environment)
    except ValueError as exc:
        raise EnvironmentViolation(f"Unknown environment {environment!r}") from exc
    if value is not Environment.TESTNET:
        raise EnvironmentViolation(
            f"Execution is only allowed on TESTNET, not {value.value}"
        )
    return value


def testnet_endpoint(kind: str) -> str:
    """Return the Testnet Info or Exchange URL; nothing else exists."""
    url = {"info": TESTNET_INFO_URL, "exchange": TESTNET_EXCHANGE_URL}.get(kind)
    if url is None:
        raise EnvironmentViolation(f"Unknown endpoint kind {kind!r}")
    assert_testnet_url(url)
    return url


def assert_testnet_url(url: str) -> None:
    """Refuse any URL whose host is not exactly the Testnet host."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != TESTNET_HOST:
        raise EnvironmentViolation("Execution URL is not the Hyperliquid Testnet host")


def execution_enabled(connection, environment: str) -> bool:
    row = connection.execute(
        text("""
            SELECT execution_enabled FROM execution_environments
            WHERE environment = :environment
        """),
        {"environment": environment},
    ).scalar_one_or_none()
    return bool(row)


def require_execution_enabled(connection, environment: str) -> Environment:
    """Refuse unless the environment is TESTNET and enabled by the operator."""
    value = require_testnet(environment)
    if not execution_enabled(connection, value.value):
        raise ExecutionDisabled(
            "TESTNET execution is not enabled (operator action required)"
        )
    return value
