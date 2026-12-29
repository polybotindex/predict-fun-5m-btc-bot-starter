#!/usr/bin/env python3
"""Read-only Predict.fun Order Book WebSocket Stream (Paper Mode Starter).

Fixes the #1 day-one Predict.fun bot crash:
  - Forces RFC 7692 `permessage-deflate` (`compression="deflate"`) to prevent HTTP 400.
  - Handles heartbeats and clean reconnect backoff.

Usage:
    python3 ws_stream.py --market-id 1
"""

import argparse
import asyncio
import json
import os
import signal
import time

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import websockets


WS_URL = os.getenv("PREDICT_WS_URL", "wss://ws.predict.fun/ws")
API_KEY = os.getenv("PREDICT_API_KEY", "").strip()


async def stream_orderbook(market_id: int, max_messages: int = 0) -> None:
    url = f"{WS_URL}?apiKey={API_KEY}" if API_KEY else WS_URL
    topic = f"predictOrderbook/{market_id}"
    backoff = 1.0
    received = 0
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    while not stop.is_set():
        try:
            print(f"[WS] Connecting (permessage-deflate ON) -> {WS_URL} | topic={topic}")
            async with websockets.connect(url, compression="deflate", ping_interval=20, ping_timeout=15) as ws:
                backoff = 1.0
                sub = {"method": "subscribe", "requestId": int(time.time()), "params": [topic]}
                await ws.send(json.dumps(sub))
                print(f"[WS] Subscribed to {topic} (paper/read-only mode)")

                async for raw in ws:
                    if stop.is_set():
                        break
                    msg = json.loads(raw)
                    if msg.get("type") == "M" and msg.get("topic") == "heartbeat":
                        await ws.send(json.dumps({"method": "heartbeat", "data": msg.get("data")}))
                        continue

                    data = msg.get("data")
                    if isinstance(data, dict) and ("bids" in data or "asks" in data):
                        best_bid = data.get("bids", [[None]])[0]
                        best_ask = data.get("asks", [[None]])[0]
                        print(f"[BOOK] market={market_id} | best_bid={best_bid} | best_ask={best_ask}")
                    else:
                        print(f"[MSG]  {str(msg)[:180]}")

                    received += 1
                    if max_messages and received >= max_messages:
                        stop.set()
                        break
        except Exception as exc:
            print(f"[WARN] WS disconnected: {exc}. Reconnecting in {backoff:.1f}s...")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 30.0)


def main() -> None:
    parser = argparse.ArgumentParser(description="Predict.fun Paper-Mode Order Book WS Stream")
    parser.add_argument("--market-id", type=int, required=True, help="Numeric Predict.fun market ID")
    parser.add_argument("--max-messages", type=int, default=0, help="Stop after N messages (0 = run continuously)")
    args = parser.parse_args()
    asyncio.run(stream_orderbook(args.market_id, args.max_messages))


if __name__ == "__main__":
    main()
