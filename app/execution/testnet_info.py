"""Read-only Hyperliquid Testnet ``/info`` client (Prompt 4 batch 2).

Only a few public read request types are allowed, and only to the Testnet
info route from ``environment.testnet_endpoint``. There is no exchange route, no
signing and no key here. A transport error or an unexpected payload is never
read as an approval: the result is UNVERIFIED.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.execution.environment import assert_testnet_url, testnet_endpoint

ALLOWED_TYPES = frozenset({
    "userRole", "extraAgents", "clearinghouseState",
    # Prompt 4 batch 4: market metadata and order evidence, all public reads.
    "meta", "allMids", "orderStatus", "userFillsByTime",
})
MAX_RESPONSE_BYTES = 1_000_000
TIMEOUT_SECONDS = 10
_ADDRESS = re.compile(r"^0x[0-9a-f]{40}$")

Transport = Callable[[str, dict], object]


class TestnetInfoError(RuntimeError):
    """The Testnet info request failed or returned an unusable payload."""


def _urllib_transport(url: str, body: dict) -> object:
    request = Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise TestnetInfoError(type(exc).__name__) from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise TestnetInfoError("response_too_large")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise TestnetInfoError("invalid_json") from exc


def post_testnet_info(body: dict, *, transport: Transport | None = None) -> object:
    if body.get("type") not in ALLOWED_TYPES:
        raise TestnetInfoError("request_type_not_allowed")
    url = testnet_endpoint("info")
    assert_testnet_url(url)
    return (transport or _urllib_transport)(url, body)


def _address(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    address = value.lower()
    return address if _ADDRESS.fullmatch(address) else None


@dataclass(frozen=True)
class AgentApproval:
    verification: str          # one of 0031 VERIFICATIONS
    valid_until_ms: int | None
    reason: str | None = None

    @property
    def approved(self) -> bool:
        return self.verification == "APPROVED"


def check_agent_approval(master_address: str, agent_address: str, *,
                         now_ms: int,
                         transport: Transport | None = None) -> AgentApproval:
    """Is ``agent_address`` an unexpired agent of ``master_address`` on Testnet?

    Both sources must agree: ``userRole`` of the agent names the master, and
    the master's ``extraAgents`` lists the agent with a future (or no)
    ``validUntil``.
    """
    master = _address(master_address)
    agent = _address(agent_address)
    if master is None or agent is None:
        raise ValueError("Invalid public address")
    try:
        role = post_testnet_info({"type": "userRole", "user": agent},
                                 transport=transport)
        agents = post_testnet_info({"type": "extraAgents", "user": master},
                                   transport=transport)
    except TestnetInfoError as exc:
        return AgentApproval("UNVERIFIED", None, str(exc))
    if not isinstance(role, dict) or not isinstance(agents, list):
        return AgentApproval("UNVERIFIED", None, "unexpected_payload")
    if role.get("role") != "agent":
        return AgentApproval("NOT_AN_AGENT", None, str(role.get("role")))
    data = role.get("data")
    if not isinstance(data, dict) or _address(data.get("user")) != master:
        return AgentApproval("WRONG_MASTER", None, None)
    listed = [a for a in agents
              if isinstance(a, dict) and _address(a.get("address")) == agent]
    if not listed:
        return AgentApproval("NOT_LISTED", None, None)
    valid_until = listed[0].get("validUntil")
    if valid_until is not None and (
        isinstance(valid_until, bool) or not isinstance(valid_until, int)
    ):
        return AgentApproval("UNVERIFIED", None, "unexpected_valid_until")
    if valid_until is not None and valid_until <= now_ms:
        return AgentApproval("EXPIRED", valid_until, None)
    return AgentApproval("APPROVED", valid_until, None)
