#!/usr/bin/env python3
"""`make demo`: 2-minute end-to-end tour on PUBLIC data — Predict.fun testnet, no API key, no wallet, no orders.

  1. fee & EV audit (official PREDICT vs LEGACY formulas + venue models)
  2. active/next round schedule: 5m BTC/ETH + 15m NVDA/MSFT/SPY/AVGO (live series discovery, computed fallback)
  3. LEGACY vs PREDICT contract detection + live order books
  4. WebSocket stream with forced permessage-deflate, heartbeat echo, REST resync
  5. paper strategy through the risk layer: dry-run, idempotent ids, limits, cancel-on-disconnect, kill-switch

    python3 demo.py              # live testnet (falls back to bundled fixtures if offline)
    python3 demo.py --offline    # bundled real testnet snapshots only
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from client import (PredictAPIError, PredictClient, fixtures_captured_at, load_dotenv_if_present, resolve_network)
from fee_ev import compare_venues, estimate_ev
from risk import OrderGateway, OrderIntent, RiskConfig, RiskManager
from round_lifecycle import RoundTracker, fair_up_prob

BAR = "=" * 78


def banner(n: int, title: str) -> None:
    print(f"\n{BAR}\n[{n}/5] {title}\n{BAR}")


def step_fees() -> None:
    banner(1, "Fee & EV audit — 200 clips/day x $100 @ 0.50, model prob 0.52")
    res = compare_venues("btc-5m", price=0.50, prob=0.52, size_usd=100, clips_per_day=200)
    print(f"{'venue':38} {'fee%':>6} {'BE prob':>8} {'EV/clip':>9} {'EV/mo':>10}")
    for r in res["venues"]:
        print(f"{r['venue']:38} {r['fee_pct_of_notional']:5.2f}% {r['breakeven_prob']:8.4f} "
              f"{r['net_ev_per_clip_usd']:9.3f} {r['monthly_net_ev_usd']:10,.0f}")
    print("-> Same 200 bps feeRateBps: PREDICT protocol charges 1.00% at 0.50, LEGACY charges 2.00%. Read the"
          " market's protocol before you trust any fee table (step 3).")


def step_rounds(client: PredictClient, now_fn) -> List[Dict[str, Any]]:
    banner(2, "Round lifecycle — active / next rounds")
    tracker = RoundTracker(client, now=now_fn)
    out = []
    for target in ("btc-5m", "eth-5m", "nvda-15m", "msft-15m", "spy-15m", "avgo-15m", "btc-1h"):
        s = tracker.schedule(target, n=2)
        out.append(s)
        r0 = (s.get("rounds") or [{}])[0]
        t = r0.get("timings") or {}
        print(f"{target:9} src={s['source']:8} series={str(s.get('series_slug')):18} "
              f"live={r0.get('slug', '-')!s:30} phase={t.get('phase', '-'):10} "
              f"ends_in={t.get('seconds_to_end', '-')}s tie={t.get('tie_rule', '-')}")
        if s.get("measured_resolve_lag_s") is not None:
            print(f"{'':9} measured resolve lag {s['measured_resolve_lag_s']}s; last winners: "
                  f"{[x['winner'] for x in s.get('last_ended', [])]}")
    print("-> 'computed' = the network has no such series (testnet today: no 5m/stocks). Same code lists live "
          "mainnet series once PREDICT_API_KEY is set.")
    p = fair_up_prob(0.49, 0.02, "PREDICT")
    print(f"-> Tie math: P(up strict)=0.49, P(flat)=0.02 -> fair Up = {p:.2f} on PREDICT (flat resolves Up), "
          f"{fair_up_prob(0.49, 0.02, 'LEGACY'):.2f} on LEGACY (flat = 50/50).")
    return out


def find_liquid_market(client: PredictClient) -> Optional[int]:
    try:
        markets = client.get_markets(status="OPEN", first=50)
    except PredictAPIError:
        return None
    best: Optional[Tuple[float, int]] = None
    for m in markets:
        o = (m.get("outcomes") or [{}])[0]
        bb, ba = (o.get("bestBid") or {}).get("price"), (o.get("bestAsk") or {}).get("price")
        if bb and ba and ba > bb:
            if best is None or ba - bb < best[0]:
                best = (ba - bb, int(m["id"]))
    return best[1] if best else None


def step_books(client: PredictClient, schedules: List[Dict[str, Any]], offline: bool) -> Dict[str, Any]:
    banner(3, "Contract detection (LEGACY vs PREDICT) + order books")
    ids: List[int] = []
    for s in schedules:
        for r in s.get("rounds") or []:
            if r.get("market_id"):
                ids.append(int(r["market_id"]))
                break
        if ids:
            break
    liquid = 437 if offline else (find_liquid_market(client) or 437)
    ids.append(liquid)
    books: Dict[str, Any] = {}
    for mid in dict.fromkeys(ids):
        try:
            prof = client.detect_contract(mid)
            book = client.get_orderbook(mid)
        except PredictAPIError as exc:
            print(f"market {mid}: {exc}")
            continue
        books[str(mid)] = {"profile": prof, "book": book}
        print(f"market {mid}: protocol={prof.protocol} (from {prof.source}) fee={prof.fee_model} "
              f"{prof.fee_rate_bps}bps exp={prof.fee_exponent} orders->{prof.order_endpoint} sign={prof.token_field} "
              f"tie={prof.tie_rule} speedBump={prof.speed_bump_ms}ms")
        print(f"{'':12}book bid={book.best_bid} ask={book.best_ask} mid={book.mid} spread={book.spread} "
              f"levels={len(book.bids)}/{len(book.asks)} | No side bid={book.no_side().best_bid}")
    print(f"-> REST budget after calls: remaining={client.budget.remaining}/{client.budget.limit} "
          f"reset={client.budget.reset_s}s (429s retried={client.stats['retries_429']})")
    return books


async def step_ws(market_ids: List[int], seconds: float, rest: PredictClient, url: Optional[str]) -> Dict[str, Any]:
    from ws_stream import PredictWS

    events: List[str] = []
    ws = PredictWS(market_ids, url=url, rest=rest, stale_after_s=12.0,
                   on_book=lambda b, src: events.append(f"{src}:{b.market_id}:{b.best_bid}/{b.best_ask}"),
                   on_disconnect=[lambda reason: events.append(f"disconnect:{reason}")])
    stats = await ws.run(duration=seconds)
    stats["events_sample"] = events[:6]
    return stats


def step_risk(books: Dict[str, Any]) -> None:
    banner(5, "Paper strategy through the risk layer (dry-run is the default)")
    cfg = RiskConfig(dry_run=True, max_order_usd=25, max_position_usd=40, max_daily_loss_usd=15, kill_file="")
    risk = RiskManager(cfg)
    gw = OrderGateway(risk, client=None, signer=None)
    mid, entry = next(((int(k), v) for k, v in books.items() if v["book"].best_ask), (437, None))
    prof = entry["profile"] if entry else None
    ask = entry["book"].best_ask if entry else 0.37
    proto = prof.protocol if prof else "LEGACY"
    model_prob = min(0.99, ask + 0.04)  # toy signal for the demo only
    ev = estimate_ev(ask, model_prob, 20, "predict", "taker", protocol=proto,
                     fee_rate_bps=(prof.fee_rate_bps if prof else 200) or 200,
                     fee_exponent=(prof.fee_exponent if prof else 1))
    print(f"signal: buy Yes m={mid} @ask {ask} model_prob={model_prob:.2f} -> net EV ${ev.net_ev_usd:.3f} "
          f"(fee ${ev.fee_usd:.3f}, breakeven {ev.breakeven_prob:.4f}, {proto})")
    intent = OrderIntent(market_id=mid, side="BUY", price=ask, size_usd=20, protocol=proto, time_in_force="IOC",
                         strategy="demo", round_key="demo-round")
    r1 = gw.submit(intent, protocol_known=proto != "UNKNOWN")
    r2 = gw.submit(OrderIntent(market_id=mid, side="BUY", price=ask, size_usd=20, protocol=proto,
                               time_in_force="IOC", strategy="demo", round_key="demo-round"))
    print(f"submit #1 -> {r1['status']} cid={r1['client_order_id']} salt={r1['salt']}")
    print(f"submit #2 (same decision, retried) -> idempotent_replay={r2.get('idempotent_replay')} (no 2nd order)")
    r3 = gw.submit(OrderIntent(market_id=mid, side="BUY", price=ask, size_usd=30, protocol=proto, strategy="demo"))
    print(f"oversized $30 -> {r3['status']}: {r3.get('reasons')}")
    r4 = gw.submit(OrderIntent(market_id=mid, side="BUY", price=ask, size_usd=25, protocol=proto, strategy="demo2"))
    print(f"position cap $40 -> {r4['status']}: {r4.get('reasons')}")
    gw.on_disconnect("ws_disconnect (simulated)")
    print(f"open orders after cancel-on-disconnect: {len(risk.open_orders)}")
    risk.on_settlement(mid, -16.0)
    r5 = gw.submit(OrderIntent(market_id=mid, side="BUY", price=ask, size_usd=5, protocol=proto, strategy="demo3"))
    print(f"after -$16 settlement (limit $15) -> {r5['status']}: {r5.get('reasons')}")
    print("-> Nothing left this machine. Live mode needs LIVE_TRADING=1 AND your own signer (README 'Going live').")


def main() -> None:
    load_dotenv_if_present()
    ap = argparse.ArgumentParser(description="Predict.fun 5m bot starter — public-data demo")
    ap.add_argument("--offline", action="store_true", help="bundled real testnet fixtures, no network")
    ap.add_argument("--ws-seconds", type=float, default=20.0, help="WebSocket demo length (0 = skip)")
    a = ap.parse_args()
    t0 = time.time()
    net = resolve_network()
    offline = a.offline
    client = PredictClient.offline() if offline else PredictClient(logger=lambda m: print("   " + m))
    if not offline:
        try:
            client.get_series()
        except PredictAPIError as exc:
            print(f"[demo] live API unreachable ({exc}) -> switching to bundled fixtures")
            offline, client = True, PredictClient.offline()
    now_fn = fixtures_captured_at if offline else time.time
    mode = "OFFLINE fixtures (real testnet snapshots)" if offline else f"LIVE {net['name']} {client.base_url}"
    print(f"Predict.fun 5m bot starter v2 demo | {mode} | API key: {'yes' if client.api_key else 'none needed'}")

    step_fees()
    schedules = step_rounds(client, now_fn)
    books = step_books(client, schedules, offline)

    banner(4, "WebSocket: forced permessage-deflate, heartbeat echo, resync")
    if offline or a.ws_seconds <= 0:
        print("skipped (offline). Run `make demo` online to stream testnet books.")
    else:
        try:
            import websockets  # noqa: F401

            mids = [int(k) for k in books] or [437]
            stats = asyncio.run(step_ws(mids, a.ws_seconds, client, url=net["ws"]))
            print(json.dumps({k: stats[k] for k in ("connects", "extensions", "heartbeats", "books", "resyncs",
                                                     "compression_notice", "events_sample")}, indent=2, default=str))
            if stats.get("heartbeats", 0) == 0 and a.ws_seconds < 16:
                print("(heartbeats arrive every 15 s — run longer to see the echo)")
        except ImportError:
            print("`websockets` not installed -> `pip install -r requirements.txt` (make install does it)")
    step_risk(books)
    print(f"\nDemo finished in {time.time() - t0:.1f}s. Next: `make test`, `make mcp-e2e`, README 'Going live'.")


if __name__ == "__main__":
    main()
