"""Live notice of new transactions of followed wallets. Read-only.

A websocket ``logsSubscribe`` per wallet tells, within seconds, that a
transaction mentioning it was confirmed: only a signature and whether it
failed. The transaction is then read with the usual read method and handled
like a polled one. The websocket is never given anything to send; the
subscription is the only method called on it.

A notice only makes a swap be seen sooner. The 5-minute poll still reads
every wallet, so a lost notice or a dropped connection costs time, never a
swap; the connection is opened again with growing pauses.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from app.memecoin.solana_rpc import DEFAULT_RPC_URL, RPC_URL_ENV

LOG = logging.getLogger(__name__)

FLAG_ENV = "MEMECOIN_STREAM_ENABLED"
SUBSCRIBE_METHOD = "logsSubscribe"
NOTIFICATION = "logsNotification"
REFRESH_SECONDS = 300      # the followed wallets are checked again this often
RECV_TIMEOUT_SECONDS = 5
BACKOFF_SECONDS = (1, 2, 5, 10, 30, 60)
QUEUE_SIZE = 1000
SEEN_SIZE = 5000


class StreamError(RuntimeError):
    pass


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(FLAG_ENV, "").strip().lower() == "true"


def ws_url(environ=None) -> str:
    url = (environ if environ is not None else os.environ).get(
        RPC_URL_ENV) or DEFAULT_RPC_URL
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):]
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):]
    return url


def subscribe_message(request_id: int, wallet: str) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": request_id,
                       "method": SUBSCRIBE_METHOD,
                       "params": [{"mentions": [wallet]},
                                  {"commitment": "confirmed"}]})


def _default_connect(url: str):
    from websockets.sync.client import connect
    return connect(url, open_timeout=20, close_timeout=5,
                   max_size=2_000_000)


class WalletStream:
    """Watch the wallets ``wallets()`` returns; call ``on_notice(wallet,
    signature)`` for each successful transaction confirmed."""

    def __init__(self, url: str, wallets: Callable[[], Iterable[str]],
                 on_notice: Callable[[str, str], None], *,
                 connect=_default_connect, clock=time.monotonic):
        self.url, self.wallets, self.on_notice = url, wallets, on_notice
        self.connect, self.clock = connect, clock

    def run(self, stop: threading.Event) -> None:
        failures = 0
        while not stop.is_set():
            try:
                if self.session(stop):
                    failures = 0
            except Exception as exc:  # noqa: BLE001 - reconnect, never die
                LOG.warning("Memecoin stream disconnected: %s",
                            type(exc).__name__)
                delay = BACKOFF_SECONDS[min(failures, len(BACKOFF_SECONDS) - 1)]
                failures += 1
                stop.wait(delay)

    def session(self, stop: threading.Event) -> bool:
        watched = sorted(set(self.wallets()))
        if not watched:
            stop.wait(REFRESH_SECONDS)
            return False
        with self.connect(self.url) as ws:
            pending = {}
            for request_id, wallet in enumerate(watched, start=1):
                ws.send(subscribe_message(request_id, wallet))
                pending[request_id] = wallet
            subscriptions: dict[int, str] = {}
            LOG.info("Memecoin stream watching %s wallets", len(watched))
            checked = self.clock()
            while not stop.is_set():
                if self.clock() - checked >= REFRESH_SECONDS:
                    checked = self.clock()
                    if sorted(set(self.wallets())) != watched:
                        return True  # reopen with the new list
                try:
                    raw = ws.recv(timeout=RECV_TIMEOUT_SECONDS)
                except TimeoutError:
                    continue
                self.handle(json.loads(raw), pending, subscriptions)
        return True

    def handle(self, message: dict, pending: dict, subscriptions: dict):
        if message.get("id") in pending:
            wallet = pending.pop(message["id"])
            if "result" not in message:
                raise StreamError(f"subscription refused for {wallet[:6]}")
            subscriptions[message["result"]] = wallet
            return
        if message.get("method") != NOTIFICATION:
            return
        params = message.get("params") or {}
        wallet = subscriptions.get(params.get("subscription"))
        value = ((params.get("result") or {}).get("value")) or {}
        if wallet and value.get("err") is None and value.get("signature"):
            self.on_notice(wallet, value["signature"])


class NoticeQueue:
    """Notices waiting to be read, each signature once, oldest first."""

    def __init__(self, handle: Callable[[str, str, datetime], None], *,
                 now=lambda: datetime.now(UTC)):
        self.handle, self.now = handle, now
        self.items: queue.Queue = queue.Queue(maxsize=QUEUE_SIZE)
        self.seen: deque = deque(maxlen=SEEN_SIZE)
        self.lock = threading.Lock()

    def notice(self, wallet: str, signature: str) -> None:
        with self.lock:
            if signature in self.seen:
                return
            self.seen.append(signature)
        try:
            self.items.put_nowait((wallet, signature, self.now()))
        except queue.Full:  # the poll will read it
            LOG.warning("Memecoin stream queue full; notice left to the poll")

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                wallet, signature, seen_at = self.items.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.handle(wallet, signature, seen_at)
            except Exception as exc:  # noqa: BLE001 - the poll covers it
                LOG.warning("Memecoin live read failed: %s",
                            type(exc).__name__)
