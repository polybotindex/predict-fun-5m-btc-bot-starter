#!/usr/bin/env python3
"""Production-grade Predict.fun WebSocket stream: forced permessage-deflate, backoff+jitter, heartbeats, book resync.

What the server actually does (dev.predict.fun/websocket, live-checked 2026-12-30):
  * permessage-deflate (RFC 7692) is required. Today the server still accepts uncompressed handshakes but answers
    every subscribe with notice.code="compression_required" + requiredFromMs; after that date the handshake is
    refused with HTTP 400. We always force `compression="deflate"` and verify `Sec-WebSocket-Extensions`.
  * Heartbeat every 15 s: {"type":"M","topic":"heartbeat","data":<ms>} -> echo {"method":"heartbeat","data":<ms>}
    before the next one or the server closes with 1000.
  * {"topic":"system","data":{"event":"reconnect","graceMs":...}} -> move to a new connection right away.
  * predictOrderbook/{id} sends FULL snapshots (no diffs, intermediate states may be skipped). There is no public
    sequence number, so "resync" = drop out-of-order snapshots (updateTimestampMs going backwards), resync from REST
    after every (re)connect (messages are not replayed), and on a stale-book watchdog. If a future payload carries
    `sequence`/`seq`, a gap triggers a REST resync automatically.
  * Reconnect at once after a drop, then 1, 2, 4, 8, 10, 10... s with up to 0.5 s jitter; reset after a good open.

Usage:
    python3 ws_stream.py --market-id 5638522 --duration 30          # testnet, no API key needed
    PREDICT_NETWORK=mainnet PREDICT_API_KEY=... python3 ws_stream.py --market-id <id>
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import random
import signal
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Union

from client import OrderBook, PredictClient, load_dotenv_if_present, resolve_network

Hook = Callable[..., Union[None, Awaitable[None]]]


class Backoff:
    """Docs schedule: 0 s on the first retry, then 1, 2, 4, 8 s, then `cap` s; plus U(0, jitter) seconds."""

    def __init__(self, base: float = 1.0, cap: float = 10.0, jitter: float = 0.5, rng: Optional[random.Random] = None):
        self.base, self.cap, self.jitter = base, cap, jitter
        self.rng = rng or random.Random()
        self.attempt = 0

    def next_delay(self) -> float:
        wait = 0.0 if self.attempt == 0 else min(self.base * (2 ** (self.attempt - 1)), self.cap)
        self.attempt += 1
        return wait + self.rng.uniform(0.0, self.jitter)

    def reset(self) -> None:
        self.attempt = 0


@dataclass
class BookState:
    """Keeps the latest full snapshot per market and decides when a REST resync is needed."""
    books: Dict[int, OrderBook] = field(default_factory=dict)
    last_update_monotonic: Dict[int, float] = field(default_factory=dict)
    needs_resync: Set[int] = field(default_factory=set)
    dropped_stale: int = 0
    gaps: int = 0

    def apply(self, data: Dict[str, Any], now: Optional[float] = None) -> str:
        book = OrderBook.from_payload(data)
        mid = book.market_id
        now = time.monotonic() if now is None else now
        prev = self.books.get(mid)
        if prev is not None:
            if book.sequence is not None and prev.sequence is not None and book.sequence > prev.sequence + 1:
                self.gaps += 1
                self.needs_resync.add(mid)
                self.books[mid] = book
                self.last_update_monotonic[mid] = now
                return "gap"
            if book.update_ts_ms and prev.update_ts_ms and book.update_ts_ms < prev.update_ts_ms:
                self.dropped_stale += 1
                return "stale"
        self.books[mid] = book
        self.last_update_monotonic[mid] = now
        return "applied"

    def replace_from_rest(self, book: OrderBook, now: Optional[float] = None) -> None:
        prev = self.books.get(book.market_id)
        if prev is None or not prev.update_ts_ms or book.update_ts_ms >= prev.update_ts_ms or book.update_ts_ms == 0:
            self.books[book.market_id] = book
        self.last_update_monotonic[book.market_id] = time.monotonic() if now is None else now
        self.needs_resync.discard(book.market_id)

    def stale_markets(self, market_ids: Iterable[int], stale_after_s: float, now: Optional[float] = None) -> List[int]:
        now = time.monotonic() if now is None else now
        return [m for m in market_ids if now - self.last_update_monotonic.get(m, -1e18) > stale_after_s]


class ReconnectNow(Exception):
    """Server asked us to move to a new connection (system/reconnect)."""


def ws_connect(url: str, headers: Dict[str, str], **kw: Any) -> Any:
    """websockets>=13 asyncio client (additional_headers) with fallback to the legacy client (extra_headers)."""
    opts = dict(compression="deflate", open_timeout=10, ping_interval=20, ping_timeout=20, max_size=2 ** 20)
    opts.update(kw)
    try:
        from websockets.asyncio.client import connect as new_connect  # websockets >= 13
        return new_connect(url, additional_headers=headers or None, **opts)
    except ImportError:
        import websockets  # websockets 12

        return websockets.connect(url, extra_headers=headers or None, **opts)


def negotiated_extensions(ws: Any) -> str:
    resp = getattr(ws, "response", None)
    headers = getattr(resp, "headers", None) or getattr(ws, "response_headers", None) or {}
    try:
        return str(headers.get("Sec-WebSocket-Extensions") or "")
    except AttributeError:
        return ""


async def _call_hooks(hooks: Iterable[Hook], *args: Any) -> None:
    for h in hooks:
        try:
            res = h(*args)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # a broken hook must never kill the stream
            print(f"[WS] hook {getattr(h, '__name__', h)} failed: {exc}")


class PredictWS:
    def __init__(self, market_ids: Iterable[int], *, url: Optional[str] = None, api_key: Optional[str] = None,
                 extra_topics: Iterable[str] = (), rest: Optional[PredictClient] = None,
                 stale_after_s: float = 30.0, require_deflate: bool = True,
                 on_book: Optional[Hook] = None, on_message: Optional[Hook] = None,
                 on_disconnect: Iterable[Hook] = (), connect: Callable[..., Any] = ws_connect,
                 backoff: Optional[Backoff] = None, log: Callable[[str], None] = print):
        net = resolve_network()
        self.url = url or net["ws"]
        self.api_key = net["api_key"] if api_key is None else api_key
        self.market_ids = [int(m) for m in market_ids]
        self.topics = [f"predictOrderbook/{m}" for m in self.market_ids] + list(extra_topics)
        self.rest = rest
        self.stale_after_s = stale_after_s
        self.require_deflate = require_deflate
        self.on_book, self.on_message = on_book, on_message
        self.on_disconnect: List[Hook] = list(on_disconnect)
        self.connect = connect
        self.backoff = backoff or Backoff()
        self.log = log
        self.state = BookState()
        self.stats: Dict[str, Any] = {"connects": 0, "disconnects": 0, "heartbeats": 0, "books": 0,
                                      "resyncs": 0, "server_reconnects": 0, "compression_notice": None,
                                      "extensions": ""}
        self._req = 0

    # ---- message routing (pure-ish, unit-testable) ----
    def route(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Return an action: {"send": {...}} | {"reconnect": True} | {"book": status, "market_id": id} | {}."""
        if msg.get("type") == "R":
            notice = msg.get("notice") or {}
            if notice.get("code") == "compression_required":
                self.stats["compression_notice"] = notice
                self.log(f"[WS] server notice: {notice.get('message')}")
            if msg.get("success") is False:
                err = msg.get("error") or {}
                self.log(f"[WS] request {msg.get('requestId')} failed: {err.get('code')} {err.get('message')}")
            return {}
        topic = str(msg.get("topic") or "")
        if topic == "heartbeat":
            self.stats["heartbeats"] += 1
            return {"send": {"method": "heartbeat", "data": msg.get("data")}}
        if topic == "system":
            data = msg.get("data") or {}
            self.stats["server_reconnects"] += 1
            self.log(f"[WS] server reconnect notice: {data.get('reason')} graceMs={data.get('graceMs')}")
            return {"reconnect": True}
        if topic.startswith("predictOrderbook/") and isinstance(msg.get("data"), dict):
            status = self.state.apply(msg["data"])
            self.stats["books"] += 1
            return {"book": status, "market_id": int(msg["data"].get("marketId") or topic.split("/")[-1])}
        return {"other": topic}

    async def _resync(self, market_ids: Iterable[int], reason: str) -> None:
        if not self.rest:
            return
        loop = asyncio.get_running_loop()
        for mid in market_ids:
            try:
                book = await loop.run_in_executor(None, self.rest.get_orderbook, mid)
                self.state.replace_from_rest(book)
                self.stats["resyncs"] += 1
                self.log(f"[RESYNC] market={mid} via REST ({reason}) bid={book.best_bid} ask={book.best_ask}")
                if self.on_book:
                    await _call_hooks([self.on_book], self.state.books[mid], "rest")
            except Exception as exc:
                self.log(f"[RESYNC] market={mid} failed: {exc}")

    async def _subscribe_all(self, ws: Any) -> None:
        for topic in self.topics:
            self._req += 1
            await ws.send(json.dumps({"method": "subscribe", "requestId": self._req, "params": [topic]}))

    async def run(self, stop: Optional[asyncio.Event] = None, duration: Optional[float] = None,
                  max_connects: Optional[int] = None) -> Dict[str, Any]:
        stop = stop or asyncio.Event()
        deadline = time.monotonic() + duration if duration else None
        headers = {"x-api-key": self.api_key} if self.api_key else {}
        while not stop.is_set() and (deadline is None or time.monotonic() < deadline):
            if max_connects is not None and self.stats["connects"] >= max_connects:
                break
            reconnect_now = False
            try:
                async with self.connect(self.url, headers) as ws:
                    self.stats["connects"] += 1
                    ext = negotiated_extensions(ws)
                    self.stats["extensions"] = ext
                    if "permessage-deflate" not in ext.lower():
                        msg = f"[WS] permessage-deflate NOT negotiated (Sec-WebSocket-Extensions={ext!r})"
                        if self.require_deflate:
                            raise ConnectionError(msg + " — refusing: server will 400 this soon")
                        self.log(msg)
                    self.log(f"[WS] connected {self.url} | ext={ext or '-'} | topics={len(self.topics)}")
                    self.backoff.reset()
                    await self._subscribe_all(ws)
                    await self._resync(self.market_ids, "post-connect: WS does not replay missed messages")
                    while not stop.is_set():
                        if deadline is not None and time.monotonic() >= deadline:
                            stop.set()
                            break
                        stale = self.state.stale_markets(self.market_ids, self.stale_after_s)
                        todo = sorted(set(stale) | self.state.needs_resync)
                        if todo:
                            await self._resync(todo, "stale/gap watchdog")
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        msg = json.loads(raw)
                        action = self.route(msg)
                        if "send" in action:
                            await ws.send(json.dumps(action["send"]))
                        elif action.get("reconnect"):
                            raise ReconnectNow()
                        elif "book" in action:
                            if action["book"] == "gap":
                                await self._resync([action["market_id"]], "sequence gap")
                            elif action["book"] == "applied" and self.on_book:
                                await _call_hooks([self.on_book], self.state.books[action["market_id"]], "ws")
                        elif self.on_message:
                            await _call_hooks([self.on_message], msg)
            except ReconnectNow:
                reconnect_now = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log(f"[WS] disconnected: {type(exc).__name__}: {exc}")
            if self.stats["connects"]:
                self.stats["disconnects"] += 1
                await _call_hooks(self.on_disconnect, "ws_disconnect")  # cancel-on-disconnect lives here
            if stop.is_set() or (deadline is not None and time.monotonic() >= deadline):
                break
            delay = 0.0 if reconnect_now else self.backoff.next_delay()
            self.log(f"[WS] reconnecting in {delay:.2f}s")
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay) if delay > 0 else None
            except asyncio.TimeoutError:
                pass
        return self.stats


def _print_book(book: OrderBook, source: str) -> None:
    print(f"[BOOK:{source}] market={book.market_id} bid={book.best_bid} ask={book.best_ask} "
          f"mid={book.mid} spread={book.spread} levels={len(book.bids)}/{len(book.asks)}")


def main() -> None:
    load_dotenv_if_present()
    ap = argparse.ArgumentParser(description="Predict.fun order book WS stream (read-only)")
    ap.add_argument("--market-id", type=int, action="append", required=True, help="repeatable")
    ap.add_argument("--duration", type=float, default=0, help="seconds to run (0 = until Ctrl+C)")
    ap.add_argument("--stale-after", type=float, default=30.0, help="REST resync if no book update for N s")
    a = ap.parse_args()

    rest = PredictClient(logger=print)
    stream = PredictWS(a.market_id, rest=rest, stale_after_s=a.stale_after, on_book=_print_book)

    async def runner() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        stats = await stream.run(stop, duration=a.duration or None)
        print(f"[WS] done: {json.dumps(stats, default=str)}")

    asyncio.run(runner())


if __name__ == "__main__":
    main()
