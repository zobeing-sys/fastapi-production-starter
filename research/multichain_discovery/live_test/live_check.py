"""Live-data check for the V1.1 Discovery MVP (read-only, isolated environment only).

Does not change any code under test (discovery/ at ac82ca8). Every step is read-only:
public Hyperliquid data and Solana JSON-RPC reads through Helius Free. Output is redacted so
the Helius URL / API key can never be printed. Writes only to a local SQLite research file and
to the throwaway local PostgreSQL that holds the shared rate-limit ledger.

    python research/multichain_discovery/live_test/live_check.py preflight
    python research/multichain_discovery/live_test/live_check.py hl-stream --coin BTC --seconds 60
    python research/multichain_discovery/live_test/live_check.py hl-fills --wallet 0x... --hours 24
    python research/multichain_discovery/live_test/live_check.py solana --wallet <base58> ...
    python research/multichain_discovery/live_test/live_check.py summary
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

CODE_UNDER_TEST = "ac82ca8"
WORKDIR = Path(os.environ.get("DISCOVERY_LIVE_DIR", "/tmp/discovery-live"))
EVIDENCE = WORKDIR / "evidence.jsonl"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
SOL_PACE_S = 0.35  # <= ~2.9 requests/s, under the 4 rps Discovery cap and Helius Free 10 rps


# ----------------------------------------------------------------------------- safety
_EXTRA_SECRETS: set[str] = set()  # raw / cleaned Helius input that never went to the env


def _secrets() -> list[str]:
    out = [s for s in _EXTRA_SECRETS if s]
    url = os.environ.get("HELIUS_RPC_URL", "")
    if url:
        out.append(url)
        q = urlparse(url).query
        out += [v for v in re.findall(r"=([^&]+)", q) if len(v) >= 8]
    for k in ("DATABASE_URL", "TEST_DATABASE_URL", "GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(k):
            out.append(os.environ[k])
    return sorted(set(out), key=len, reverse=True)


def redact(text: str) -> str:
    for s in _secrets():
        text = text.replace(s, "[REDACTED]")
    text = re.sub(r"(api[-_]?key=)[^&\s\"']+", r"\1[REDACTED]", text, flags=re.I)
    return re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                  "[REDACTED-UUID]", text, flags=re.I)


# ----------------------------------------------------------------------------- Helius URL
HELIUS_MAINNET_HOST = "mainnet.helius-rpc.com"
_PASTE_MARKERS = ("\x1b[200~", "\x1b[201~")  # terminal bracketed-paste wrappers
_KEY_RE = re.compile(r"[A-Za-z0-9-]+")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_CHAR_NAMES = {"\t": "tab", "\r": "carriage return", "\n": "newline", " ": "space",
               "\x1b": "escape"}


def inspect_helius_url(raw: str | None) -> dict:
    """Validate a pasted Helius RPC URL WITHOUT revealing it.

    Only bracketed-paste markers and surrounding whitespace are removed (reported as
    ``trimmed``). Anything else that is wrong is reported and the URL is rejected. The returned
    summary never contains the key: only its length and shape. ``clean`` holds the usable URL
    for the caller and must never be printed.
    """
    res: dict = {"ok": False, "problems": [], "trimmed": False, "host": None,
                 "key_length": 0, "key_shape": "missing", "clean": None}
    if raw is None or raw == "":
        res["problems"].append("empty")
        return res
    if not isinstance(raw, str):
        res["problems"].append("not text")
        return res
    _EXTRA_SECRETS.add(raw)
    _EXTRA_SECRETS.add(repr(raw)[1:-1])
    tail = raw.split("api-key", 1)[1] if "api-key" in raw else ""
    _EXTRA_SECRETS.update(t for t in re.findall(r"[A-Za-z0-9-]{8,}", tail))
    s = raw
    for m in _PASTE_MARKERS:
        s = s.replace(m, "")
    s = s.strip(" \t\r\n\v\f")
    res["trimmed"] = s != raw
    bad = sorted({_CHAR_NAMES.get(c, f"control U+{ord(c):04X}") for c in s
                  if ord(c) < 0x21 or ord(c) == 0x7F})
    if bad:
        res["problems"].append("contains whitespace/control characters inside: " + ", ".join(bad))
    if any(ord(c) > 0x7E for c in s):
        res["problems"].append("contains non-ASCII characters (e.g. invisible zero-width "
                               "characters from copy/paste)")
    if res["problems"]:
        return res
    try:
        u = urlparse(s)
        port = u.port
    except ValueError:
        res["problems"].append("not a valid URL")
        return res
    res["host"] = u.hostname
    if u.scheme != "https":
        res["problems"].append("must start with https://")
    if u.hostname != HELIUS_MAINNET_HOST:
        res["problems"].append(f"host must be {HELIUS_MAINNET_HOST} (Solana mainnet)")
    if u.username or u.password:
        res["problems"].append("must not contain user:password@")
    if port not in (None, 443):
        res["problems"].append("unexpected port")
    if u.path not in ("", "/"):
        res["problems"].append("unexpected path (expected https://mainnet.helius-rpc.com/?api-key=...)")
    if u.fragment:
        res["problems"].append("unexpected #fragment")
    params = parse_qsl(u.query, keep_blank_values=True)
    keys = [v for k, v in params if k == "api-key"]
    if [k for k, _ in params if k != "api-key"]:
        res["problems"].append("unexpected query parameters (only api-key is allowed)")
    if len(keys) != 1:
        res["problems"].append("exactly one api-key=... parameter is required")
    else:
        key = keys[0]
        _EXTRA_SECRETS.add(key)
        res["key_length"] = len(key)
        if not key or not _KEY_RE.fullmatch(key):
            res["key_shape"] = "invalid" if key else "missing"
            res["problems"].append("api-key is empty or has unexpected characters")
        else:
            res["key_shape"] = "uuid" if _UUID_RE.fullmatch(key) else "other"
    if not res["problems"]:
        res["ok"] = True
        res["clean"] = s
        _EXTRA_SECRETS.add(s)
    return res


def public_summary(info: dict) -> dict:
    return {k: info[k] for k in ("ok", "problems", "trimmed", "host", "key_length", "key_shape")}


def obtain_helius_url(prompt=None, attempts: int = 3, out=print) -> str | None:
    """Use HELIUS_RPC_URL from the environment if valid, else ask (hidden) up to ``attempts``
    times. Returns the cleaned URL, or None. Never prints the URL or key."""
    if prompt is None:
        try:  # hidden input needs a real terminal; never fall back to echoing input
            with open("/dev/tty"):
                pass
        except OSError:
            prompt = None
        else:
            prompt = getpass.getpass
    env = os.environ.get("HELIUS_RPC_URL")
    if env is not None:
        info = inspect_helius_url(env)
        if info["ok"]:
            out(json.dumps({"helius_url_source": "environment", **public_summary(info)}))
            return info["clean"]
        out(json.dumps({"helius_url_source": "environment", **public_summary(info),
                        "action": "ignored; please paste it again"}))
        os.environ.pop("HELIUS_RPC_URL", None)
    if prompt is None:
        out(json.dumps({"helius_url_source": "none",
                        "problems": ["no terminal for hidden input; run this in a terminal"]}))
        return None
    for i in range(attempts):
        try:
            raw = prompt("Paste your Helius Free MAINNET RPC URL (hidden, not saved): ")
        except (EOFError, KeyboardInterrupt):
            return None
        info = inspect_helius_url(raw)
        out(json.dumps({"helius_url_source": f"hidden input (attempt {i + 1})",
                        **public_summary(info)}))
        if info["ok"]:
            return info["clean"]
    return None


def auth_hint(error_text: str) -> str | None:
    if "RPC HTTP 401" in error_text or "RPC HTTP 403" in error_text:
        return ("Helius rejected the API key. Copy a fresh mainnet RPC URL from the Helius "
                "dashboard, run `unset HELIUS_RPC_URL`, and rerun.")
    return None


def emit(step: str, result: dict) -> None:
    rec = {"step": step, "at": datetime.now(UTC).isoformat(), **result}
    line = redact(json.dumps(rec, default=str, sort_keys=True))
    WORKDIR.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("a") as f:
        f.write(line + "\n")
    print(redact(json.dumps(rec, default=str, indent=2, sort_keys=True)))


def stop(step: str, reason: str) -> None:
    emit(step, {"verdict": "STOP", "reason": reason})
    sys.exit(3)


def _host(url: str) -> str:
    try:
        return urlparse(url.replace("postgresql+psycopg", "postgresql")).hostname or ""
    except Exception:
        return ""


def isolation_problems() -> list[str]:
    problems = []
    for k in ("DATABASE_URL", "TEST_DATABASE_URL", "MIGRATION_DATABASE_URL"):
        v = os.environ.get(k)
        if v and _host(v) not in LOCAL_HOSTS:
            problems.append(f"{k} points to a non-local host")
    railway = sorted(k for k in os.environ if k.startswith("RAILWAY_"))
    if railway:
        problems.append(f"Railway variables present: {railway}")
    if os.environ.get("RAILWAY_TOKEN") or os.environ.get("RAILWAY_API_TOKEN"):
        problems.append("Railway token present")
    for k in ("NANSEN_API_KEY", "BACKEND_SERVICE_TOKEN_PROD"):
        if os.environ.get(k):
            problems.append(f"{k} present (not needed, remove it)")
    return problems


def code_problems() -> list[str]:
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)

    if git("cat-file", "-e", f"{CODE_UNDER_TEST}^{{commit}}").returncode != 0:
        return [f"commit {CODE_UNDER_TEST} not present (fetch the branch)"]
    diff = git("diff", "--name-only", CODE_UNDER_TEST, "--", "discovery", "app", "alembic").stdout
    return [f"code differs from {CODE_UNDER_TEST}: {diff.split()}"] if diff.strip() else []


def require_safe(step: str) -> None:
    probs = isolation_problems() + code_problems()
    if probs:
        stop(step, "; ".join(probs))


def store():
    from discovery.store import DiscoveryStore

    WORKDIR.mkdir(parents=True, exist_ok=True)
    return DiscoveryStore(str(WORKDIR / "research.sqlite"))


def usage(st, provider: str) -> dict:
    rows = st.db.execute(
        "SELECT outcome, COUNT(*), COALESCE(SUM(units),0) FROM provider_usage "
        "WHERE provider = ? GROUP BY outcome", (provider,)).fetchall()
    return {r[0]: {"requests": r[1], "units": r[2]} for r in rows}


# ----------------------------------------------------------------------------- steps
def preflight(_args) -> None:
    ver = sys.version_info
    res = {
        "python": f"{ver.major}.{ver.minor}.{ver.micro}",
        "code_under_test": CODE_UNDER_TEST,
        "code_problems": code_problems(),
        "isolation_problems": isolation_problems(),
        "inputs_present": {
            "HELIUS_RPC_URL": bool(os.environ.get("HELIUS_RPC_URL")),
            "HELIUS_RPC_URL_valid": inspect_helius_url(os.environ.get("HELIUS_RPC_URL"))["ok"],
            "HELIUS_PLAN_MONTHLY_CREDITS": os.environ.get("HELIUS_PLAN_MONTHLY_CREDITS"),
            "DATABASE_URL_local": _host(os.environ.get("DATABASE_URL", "")) in LOCAL_HOSTS,
            "HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE":
                os.environ.get("HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE"),
        },
        "codespace": bool(os.environ.get("CODESPACES")),
    }
    res["verdict"] = "PASS" if not (res["code_problems"] or res["isolation_problems"]) \
        and ver[:2] >= (3, 12) else "STOP"
    emit("preflight", res)
    if res["verdict"] != "PASS":
        sys.exit(3)


def hl_stream(args) -> None:
    require_safe("hl-stream")
    from discovery.core.identity import Chain, WalletRef
    from discovery.hl_discovery import TradeStreamProcessor, run_trades_stream

    st = store()
    leaders = [WalletRef.of(Chain.HYPERCORE_MAINNET, w) for w in args.leader or []]

    class Counting(TradeStreamProcessor):
        trades = 0
        with_two_users = 0
        sample = None

        def on_trade(self, trade):
            Counting.trades += 1
            users = trade.get("users")
            if isinstance(users, list) and len(users) == 2:
                Counting.with_two_users += 1
            if Counting.sample is None:
                Counting.sample = {k: trade.get(k) for k in ("coin", "side", "px", "sz",
                                                             "time", "tid")}
                Counting.sample["users_len"] = len(users or [])
            return super().on_trade(trade)

    p = Counting(st, leaders)
    t0 = time.time()
    obs = asyncio.run(run_trades_stream(p, args.coin, duration_s=args.seconds))
    res = {
        "coins": args.coin, "seconds": round(time.time() - t0, 1),
        "trades_received": Counting.trades, "trades_with_buyer_and_seller": Counting.with_two_users,
        "observations_recorded": obs, "sample_trade": Counting.sample,
        "user_specific_subscriptions": 0,
    }
    res["verdict"] = "PASS" if Counting.trades > 0 and \
        Counting.with_two_users == Counting.trades else "FAIL"
    emit("hl-stream", res)


def hl_fills(args) -> None:
    require_safe("hl-fills")
    url = os.environ.get("DATABASE_URL")
    if not url or _host(url) not in LOCAL_HOSTS:
        stop("hl-fills", "DATABASE_URL must point to the throwaway local PostgreSQL")
    from discovery.budget import BudgetDenied, HyperliquidDiscoveryBudget
    from discovery.clients.hyperliquid import HyperliquidDiscoveryReader, ProviderThrottled
    from discovery.core.identity import Chain, WalletRef
    from discovery.hl_discovery import ingest_fills
    from sqlalchemy import create_engine, text

    from app.db.url import normalize_database_url
    from app.services.rate_limit_priority import HYPERLIQUID_INFO, configure_rate_limit_store

    engine = create_engine(normalize_database_url(url))
    configure_rate_limit_store(engine, producer="discovery_live_check")
    st = store()
    wallet = WalletRef.of(Chain.HYPERCORE_MAINNET, args.wallet)
    st.add_hl_leader(wallet, "live check (public address supplied by owner)")
    reader = HyperliquidDiscoveryReader(HyperliquidDiscoveryBudget(st))
    now = datetime.now(UTC)
    res: dict = {"wallet": wallet.key, "hours": args.hours}
    try:
        res["ingest"] = ingest_fills(reader, st, wallet, since=now - timedelta(hours=args.hours),
                                     until=now, max_pages=1)
        evs = st.events_for(wallet.key)
        res["events_stored"] = len(evs)
        res["sample_event"] = None if not evs else {
            "action": evs[-1].action.value, "instrument": evs[-1].instrument.key,
            "tx": evs[-1].source.tx_id, "component": evs[-1].source.component,
            "attribution": st.attribution_for(evs[-1].event_id)["headline"],
            "execution_app": st.attribution_for(evs[-1].event_id)["execution_app"]}
        res["verdict"] = "PASS"
    except (BudgetDenied, ProviderThrottled) as exc:
        res.update(verdict="STOP_FAIL_CLOSED", reason=str(exc))
    except Exception as exc:  # network / provider error: still record ledger evidence
        res.update(verdict="ERROR", error_type=type(exc).__name__, error=redact(str(exc))[:300])
    with engine.connect() as c:
        res["shared_ledger"] = [dict(r) for r in c.execute(text(
            "SELECT priority, work_class, request_type, reserved_weight, weight, settled, items "
            "FROM provider_rate_limit_ledger WHERE provider = :p ORDER BY id"),
            {"p": HYPERLIQUID_INFO}).mappings()]
    res["discovery_budget_usage"] = usage(st, "hyperliquid_info")
    emit("hl-fills", res)


def solana(args) -> None:
    require_safe("solana")
    if os.environ.get("HELIUS_PLAN_MONTHLY_CREDITS") != "1000000":
        stop("solana", "set HELIUS_PLAN_MONTHLY_CREDITS=1000000 only if your Helius plan is Free")
    if len(args.wallet) > 10:
        stop("solana", "at most 10 research wallets")
    url = obtain_helius_url()  # validated BEFORE any RPC request
    if not url:
        stop("solana", "no valid Helius mainnet RPC URL (see the problems listed above)")
    os.environ["HELIUS_RPC_URL"] = url  # cleaned value, for this process only
    from discovery.budget import BudgetDenied, HeliusCreditBudget
    from discovery.clients import solana_rpc
    from discovery.clients.hyperliquid import ProviderThrottled
    from discovery.core.identity import Chain, WalletRef
    from discovery.solana_discovery import discover_after_leader_buy, ingest_wallet

    last = [0.0]

    def paced(url, payload):
        wait = SOL_PACE_S - (time.monotonic() - last[0])
        if wait > 0:
            time.sleep(wait)
        last[0] = time.monotonic()
        return solana_rpc._http_transport(url, payload)

    st = store()
    budget = HeliusCreditBudget(st)
    reader = solana_rpc.SolanaRpcReader(budget, transport=paced)
    now = datetime.now(UTC)
    since = now - timedelta(days=30)
    out: dict = {"wallets": [], "windows": []}
    try:
        for addr in args.wallet:
            w = WalletRef.of(Chain.SOLANA_MAINNET, addr)
            if w.key not in {x.key for x in st.research_wallets()}:
                st.add_research_wallet(w, "live check (public address supplied by owner)")
            r = ingest_wallet(reader, st, w, since=since, now=now, page_limit=args.page_limit,
                              max_pages=1)
            out["wallets"].append({
                "wallet": w.key, "inserted": r.inserted, "duplicates": r.duplicates,
                "failed_txs": r.failed_txs, "unreadable_txs": r.unreadable_txs,
                "unverified_events": r.unverified_events,
                "coverage_complete": r.coverage_complete, "stopped": r.stopped_reason})
            buys = [e for e in st.events_for(w.key, since) if e.opens_or_adds]
            for e in buys[-args.max_windows:]:
                wr = discover_after_leader_buy(reader, st, e)
                out["windows"].append({"leader_event": e.event_id, "status": wr.status,
                                       "observations": wr.observations, "detail": wr.detail})
        out["verdict"] = "PASS"
    except (BudgetDenied, ProviderThrottled) as exc:
        out.update(verdict="STOP_FAIL_CLOSED", reason=str(exc))
    except Exception as exc:  # network / provider error: still record budget evidence
        out.update(verdict="ERROR", error_type=type(exc).__name__, error=redact(str(exc))[:300])
        hint = auth_hint(str(exc))
        if hint:
            out.update(verdict="STOP_AUTH", hint=hint)
    out["candidates"] = len(st.candidate_rows())
    out["unreadable_transactions"] = [
        {k: r[k] for k in ("signature", "slot", "reason", "context", "attempts")}
        for r in st.unreadable_rows()]
    out["events_by_transaction_version"] = {}
    for w in st.research_wallets():
        for e in st.events_for(w.key):
            v = str(e.evidence.payload.get("transaction_version", "unrecorded"))
            out["events_by_transaction_version"][v] = \
                out["events_by_transaction_version"].get(v, 0) + 1
    if out.get("verdict") == "PASS" and out["unreadable_transactions"]:
        out["verdict"] = "PASS_WITH_UNREADABLE"  # recorded explicitly, coverage incomplete
    out["helius_budget"] = budget.snapshot()
    out["helius_usage_by_outcome"] = usage(st, "helius")
    emit("solana", out)


def summary(_args) -> None:
    from discovery.api import create_app
    from discovery.inference import run_inference
    from fastapi.testclient import TestClient

    st = store()
    inf = run_inference(st)
    token = os.urandom(16).hex()
    c = TestClient(create_app(st, token=token))
    h = {"Authorization": f"Bearer {token}"}
    status = c.get("/discovery/v1/status", headers=h).json()
    infs = c.get("/discovery/v1/inferences", headers=h).json()["inferences"]
    emit("summary", {
        "inference_run": inf,
        "api_envelope": {k: status[k] for k in ("contract", "mode", "read_only", "trading",
                                                "user_facing")},
        "events": status["events"], "research_wallets": len(status["research_wallets"]),
        "inferences_all_have_correlation_statement": all(
            i["statement"] for i in infs if i["label"] != "CONFIRMED_BY_DIRECT_EVIDENCE"),
        "verdict": "PASS" if status["read_only"] and status["trading"] == "disabled" else "FAIL",
    })


def check_helius_url(_args) -> None:
    url = obtain_helius_url()
    emit("check-helius-url", {"verdict": "PASS" if url else "STOP",
                              "note": "format check only; no RPC request was made"})
    if not url:
        sys.exit(3)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight").set_defaults(fn=preflight)
    p = sub.add_parser("hl-stream")
    p.add_argument("--coin", action="append", required=True)
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--leader", action="append")
    p.set_defaults(fn=hl_stream)
    p = sub.add_parser("hl-fills")
    p.add_argument("--wallet", required=True)
    p.add_argument("--hours", type=float, default=24)
    p.set_defaults(fn=hl_fills)
    p = sub.add_parser("solana")
    p.add_argument("--wallet", action="append", required=True)
    p.add_argument("--page-limit", type=int, default=50)
    p.add_argument("--max-windows", type=int, default=3)
    p.set_defaults(fn=solana)
    sub.add_parser("summary").set_defaults(fn=summary)
    sub.add_parser("check-helius-url").set_defaults(fn=check_helius_url)
    args = ap.parse_args()
    try:
        args.fn(args)
    except SystemExit:
        raise
    except BaseException as exc:  # never let a traceback print a secret
        emit(args.cmd, {"verdict": "ERROR", "error_type": type(exc).__name__,
                        "error": redact(str(exc))[:500],
                        "where": redact(traceback.format_exc(limit=3))[-1500:]})
        sys.exit(4)


if __name__ == "__main__":
    main()
