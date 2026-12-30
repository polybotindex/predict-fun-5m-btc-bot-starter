import asyncio
import json
import random

import pytest

from client import OrderBook
from ws_stream import Backoff, BookState, PredictWS


# --- pure logic -----------------------------------------------------------------------------------------------

def test_backoff_follows_docs_schedule_with_bounded_jitter():
    b = Backoff(rng=random.Random(3))
    delays = [b.next_delay() for _ in range(7)]
    floors = [0, 1, 2, 4, 8, 10, 10]
    for d, f in zip(delays, floors):
        assert f <= d <= f + 0.5
    b.reset()
    assert b.next_delay() <= 0.5


def test_book_state_drops_out_of_order_snapshots():
    s = BookState()
    assert s.apply({"marketId": 1, "bids": [[0.4, 1]], "asks": [], "updateTimestampMs": 10}, now=0) == "applied"
    assert s.apply({"marketId": 1, "bids": [[0.1, 1]], "asks": [], "updateTimestampMs": 5}, now=1) == "stale"
    assert s.books[1].best_bid == 0.4 and s.dropped_stale == 1


def test_book_state_sequence_gap_requests_resync():
    s = BookState()
    s.apply({"marketId": 2, "sequence": 1, "updateTimestampMs": 1})
    assert s.apply({"marketId": 2, "sequence": 2, "updateTimestampMs": 2}) == "applied"
    assert s.apply({"marketId": 2, "sequence": 5, "updateTimestampMs": 3}) == "gap"
    assert 2 in s.needs_resync and s.gaps == 1
    s.replace_from_rest(OrderBook(market_id=2, update_ts_ms=4))
    assert 2 not in s.needs_resync


def test_stale_watchdog():
    s = BookState()
    s.apply({"marketId": 1, "updateTimestampMs": 1}, now=100.0)
    assert s.stale_markets([1, 2], stale_after_s=30, now=120.0) == [2]
    assert s.stale_markets([1], stale_after_s=30, now=131.0) == [1]


def test_route_heartbeat_system_notice_and_errors():
    logs = []
    ws = PredictWS([1], url="wss://example", api_key="", log=logs.append)
    assert ws.route({"type": "M", "topic": "heartbeat", "data": 1736696400000}) == \
           {"send": {"method": "heartbeat", "data": 1736696400000}}
    assert ws.route({"type": "M", "topic": "system", "data": {"event": "reconnect", "graceMs": 7431}}) == \
           {"reconnect": True}
    ws.route({"type": "R", "requestId": 1, "success": True,
              "notice": {"code": "compression_required", "message": "Enable permessage-deflate",
                         "requiredFromMs": 1828792800000}})
    assert ws.stats["compression_notice"]["requiredFromMs"] == 1828792800000
    ws.route({"type": "R", "requestId": 2, "success": False, "error": {"code": "invalid_topic", "message": "x"}})
    assert any("invalid_topic" in l for l in logs)
    act = ws.route({"type": "M", "topic": "predictOrderbook/1", "data": {"marketId": 1, "bids": [[0.5, 1]],
                                                                       "asks": [], "updateTimestampMs": 1}})
    assert act == {"book": "applied", "market_id": 1}


def test_topics_and_default_compression_flag():
    ws = PredictWS([5, 6], url="wss://example", api_key="", extra_topics=["predictTradingStatus/5"])
    assert ws.topics == ["predictOrderbook/5", "predictOrderbook/6", "predictTradingStatus/5"]
    assert ws.require_deflate is True


# --- integration against a local deflate WebSocket server -----------------------------------------------------

websockets = pytest.importorskip("websockets")
try:
    from websockets.asyncio.server import serve  # websockets >= 13
except ImportError:  # pragma: no cover
    serve = None


class FakeRest:
    def __init__(self):
        self.calls = []

    def get_orderbook(self, mid):
        self.calls.append(mid)
        return OrderBook(market_id=mid, bids=[(0.41, 3.0)], asks=[(0.45, 2.0)], update_ts_ms=0)


@pytest.mark.skipif(serve is None, reason="needs websockets>=13 server")
def test_end_to_end_heartbeat_reconnect_resync_and_cancel_on_disconnect():
    async def scenario():
        seen = {"subs": 0, "echo": [], "conns": 0, "ext": []}

        async def handler(conn):
            seen["conns"] += 1
            seen["ext"].append(conn.request.headers.get("Sec-WebSocket-Extensions", ""))
            sub = json.loads(await conn.recv())
            assert sub["method"] == "subscribe" and sub["params"] == ["predictOrderbook/7"]
            seen["subs"] += 1
            await conn.send(json.dumps({"type": "R", "requestId": sub["requestId"], "success": True}))
            await conn.send(json.dumps({"type": "M", "topic": "predictOrderbook/7",
                                        "data": {"marketId": 7, "bids": [[0.5, 10]], "asks": [[0.52, 4]],
                                                 "updateTimestampMs": 100, "version": 1}}))
            await conn.send(json.dumps({"type": "M", "topic": "predictOrderbook/7",
                                        "data": {"marketId": 7, "bids": [[0.1, 1]], "asks": [],
                                                 "updateTimestampMs": 50, "version": 1}}))
            if seen["conns"] == 1:
                await conn.send(json.dumps({"type": "M", "topic": "heartbeat", "data": 123}))
                echo = json.loads(await conn.recv())
                seen["echo"].append(echo)
                await conn.send(json.dumps({"type": "M", "topic": "system",
                                            "data": {"event": "reconnect", "reason": "server_shutdown",
                                                     "graceMs": 100}}))
            try:
                await conn.wait_closed()
            except Exception:
                pass

        async with serve(handler, "127.0.0.1", 0, compression="deflate") as server:
            port = server.sockets[0].getsockname()[1]
            rest = FakeRest()
            disconnects, books = [], []
            ws = PredictWS([7], url=f"ws://127.0.0.1:{port}/ws", api_key="", rest=rest, stale_after_s=60,
                           on_book=lambda b, src: books.append((src, b.best_bid)),
                           on_disconnect=[lambda reason: disconnects.append(reason)],
                           backoff=Backoff(jitter=0.0), log=lambda m: None)
            stats = await ws.run(duration=2.5, max_connects=2)
        return seen, stats, rest, disconnects, books, ws

    seen, stats, rest, disconnects, books, ws = asyncio.run(scenario())
    assert all("permessage-deflate" in e for e in seen["ext"])  # client offered RFC 7692 deflate
    assert "permessage-deflate" in stats["extensions"]
    assert seen["echo"] == [{"method": "heartbeat", "data": 123}]
    assert seen["conns"] == 2 and seen["subs"] == 2  # reconnect notice -> new connection -> resubscribed
    assert stats["server_reconnects"] == 1 and stats["heartbeats"] == 1
    assert rest.calls.count(7) >= 2  # REST resync after every (re)connect
    assert ws.state.dropped_stale >= 1 and ws.state.books[7].best_bid == 0.5
    assert disconnects and disconnects[0] == "ws_disconnect"  # cancel-on-disconnect hook fired
    assert ("ws", 0.5) in books


@pytest.mark.skipif(serve is None, reason="needs websockets>=13 server")
def test_refuses_connection_without_negotiated_deflate():
    async def scenario():
        async def handler(conn):
            await conn.wait_closed()

        async with serve(handler, "127.0.0.1", 0, compression=None) as server:
            port = server.sockets[0].getsockname()[1]
            logs = []
            ws = PredictWS([1], url=f"ws://127.0.0.1:{port}/ws", api_key="", log=logs.append,
                           backoff=Backoff(jitter=0.0))
            stats = await ws.run(duration=1.0, max_connects=1)
        return stats, logs

    stats, logs = asyncio.run(scenario())
    assert stats["connects"] == 1 and stats["extensions"] == ""
    assert any("NOT negotiated" in l for l in logs)
