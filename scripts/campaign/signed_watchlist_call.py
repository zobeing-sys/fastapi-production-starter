"""Send one v2-signed Watchlist owner call for the Prompt 2 runtime campaign.

Fallback only. The normal path is the Base44 UI, which also produces the UI
evidence. Use this when Base44 cannot yet send a call.

FOLLOW != MONITORING != TRADING. These calls record or revoke monitoring
consent; none of them signs a transaction or places an order.

Actions (exact backend routes):
- request  -> POST   /service/watchlist/{wallet}/request   (consent + slot)
- activate -> POST   /service/watchlist/{wallet}/activate  (SUBSCRIBING)
- release  -> DELETE /service/watchlist/{wallet}?owner_id=..&explicitly_authorized=true

The signature uses the same canonical string as the backend verifier
(app.core.watchlist_signature.build_canonical_string), version v2.

Secrets come only from the environment and are never printed:
- BACKEND_SERVICE_TOKEN
- WATCHLIST_SIGNING_SECRET

Usage:

    python -m scripts.campaign.signed_watchlist_call \\
        --api-url https://<non-production-backend> \\
        --wallet 0x... --owner-id <base44-owner-id> --action request
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from app.core.watchlist_signature import SIGNATURE_V2, build_canonical_string

WALLET_PATTERN = re.compile(r"^0x[0-9a-fA-F]{40}$")
HTTP_TIMEOUT_SECONDS = 15


def build_request(
    *,
    api_url: str,
    action: str,
    wallet: str,
    owner_id: str,
    token: str,
    secret: str,
    now: int | None = None,
) -> urllib.request.Request:
    """Build the signed request; pure, so tests can check it against the verifier."""

    wallet = wallet.lower()
    if action == "release":
        method = "DELETE"
        query = urllib.parse.urlencode(
            {"owner_id": owner_id, "explicitly_authorized": "true"}
        )
        path_and_query = f"/service/watchlist/{wallet}?{query}"
        body = b""
    elif action in {"request", "activate"}:
        method = "POST"
        path_and_query = f"/service/watchlist/{wallet}/{action}"
        body = json.dumps(
            {"owner_id": owner_id, "explicitly_authorized": True},
            separators=(",", ":"),
        ).encode("utf-8")
    else:
        raise ValueError(f"unknown action: {action}")

    timestamp = str(int(time.time()) if now is None else now)
    canonical = build_canonical_string(
        version=SIGNATURE_V2,
        method=method,
        path_and_query=path_and_query,
        owner_id=owner_id,
        timestamp=timestamp,
        body=body,
    )
    signature = hmac.new(
        secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "X-Owner-Id": owner_id,
        "X-Owner-Timestamp": timestamp,
        "X-Owner-Signature": signature,
        "X-Owner-Signature-Version": SIGNATURE_V2,
    }
    if body:
        headers["Content-Type"] = "application/json"

    return urllib.request.Request(
        api_url.rstrip("/") + path_and_query,
        data=body or None,
        headers=headers,
        method=method,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--wallet", required=True)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument(
        "--action", required=True, choices=["request", "activate", "release"]
    )
    args = parser.parse_args(argv)
    if not WALLET_PATTERN.fullmatch(args.wallet):
        parser.error("--wallet must be a 0x-prefixed 40-hex address")

    token = os.environ.get("BACKEND_SERVICE_TOKEN", "")
    secret = os.environ.get("WATCHLIST_SIGNING_SECRET", "")
    if not token or not secret:
        print(
            "BACKEND_SERVICE_TOKEN and WATCHLIST_SIGNING_SECRET must be set",
            file=sys.stderr,
        )
        return 2

    request = build_request(
        api_url=args.api_url,
        action=args.action,
        wallet=args.wallet,
        owner_id=args.owner_id,
        token=token,
        secret=secret,
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            print(f"HTTP {response.status}")
            print(json.dumps(json.loads(response.read()), indent=2))
            return 0
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}")
        print(exc.read().decode("utf-8", "replace")[:2000])
        return 1
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"request failed: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
