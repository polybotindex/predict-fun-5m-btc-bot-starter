---
name: predict-fun-5m-bot
description: Build, debug and harden 5-minute / 15-minute up-down trading bots on Predict.fun (BNB Chain) — 5m BTC/ETH and 15m NVDA/MSFT/SPY/AVGO rounds. Use when writing Predict.fun REST/WebSocket clients, fixing wss://ws.predict.fun/ws permessage-deflate / heartbeat / reconnect issues, handling HTTP 429 without Retry-After (RateLimit-Reset), routing LEGACY vs PREDICT markets, computing fees and taker/maker EV with the official formulas, timing rounds (GTD 2-minute rule, tie rule, resolution, redeem), or adding risk controls (dry-run, idempotent client order ids, kill-switch, cancel-on-disconnect).
license: MIT
compatibility: Python 3.9+; runtime dependency only `websockets>=12` for streaming. Read-only / dry-run by default; testnet needs no API key, mainnet needs PREDICT_API_KEY.
metadata:
  author: polybotindex
  version: "2.0.0"
  homepage: https://github.com/polybotindex/predict-fun-5m-btc-bot-starter
---

# Predict.fun short-round bot engineering

Use the modules of `polybotindex/predict-fun-5m-btc-bot-starter` instead of re-deriving the API. Facts verified against dev.predict.fun and the live API (2026-12-30).

## Step 1 — Run the zero-key demo and read the market's contract

```bash
make demo                       # testnet: fees, rounds, LEGACY vs PREDICT books, WS deflate stream, risk dry-run
python3 client.py <market_id>   # ContractProfile + book (add PREDICT_API_KEY for mainnet)
```

`client.PredictClient.detect_contract(market)` reads `protocol` from the market's category and returns the fee model, `feeRateBps`, `feeExponent`, tick, speed bump, tie rule, order endpoint and the token field to sign. Never trade a market whose protocol is `UNKNOWN`.

## Step 2 — Model fees and EV with the right formula

| Protocol | Taker fee | 200 bps at p=0.50 | Notes |
|---|---|---:|---|
| PREDICT | `rate/1e4 × (p(1−p))^exp × shares` | 1.00% of notional | paid in USDT on top of a bid; most new markets incl. up/down rounds |
| LEGACY | `rate/1e4 × min(p,1−p) × shares` | 2.00% of notional | taken in shares on buys |
| any + referral | rate × 0.9, rounded up to a whole bp | 0.90% (PREDICT) | once a referral code is bound via `POST /v1/account/referral` (sets once if none is already set) |

```python
from fee_ev import estimate_ev, compare_venues
estimate_ev(price=0.52, prob=0.56, size_usd=50, venue="predict", role="taker", protocol="PREDICT",
            fee_rate_bps=prof.fee_rate_bps, fee_exponent=prof.fee_exponent)   # net EV, break-even prob
compare_venues("btc-5m", price=0.5, prob=0.52)                                  # Predict vs Polymarket/Limitless/Opinion models
```

Trade only when net EV > 0 after fees. For flat-price mass use `round_lifecycle.fair_up_prob(p_up_strict, p_flat, protocol)`: PREDICT rounds resolve **Up** on end ≥ start (never 50/50); LEGACY rounds resolve flat as 50/50.

## Step 3 — Connection guards (already in `ws_stream.py` / `client.py`)

1. Negotiate `permessage-deflate` (Python `websockets` `compression="deflate"`, `aiohttp` `compress=15`, Node `ws` default, Go `coder/websocket` `CompressionContextTakeover`). The live server warns with `notice.code=compression_required` and will refuse uncompressed handshakes with HTTP 400.
2. Echo `{"type":"M","topic":"heartbeat","data":X}` with `{"method":"heartbeat","data":X}` within 15 s.
3. `topic=system event=reconnect` → reconnect now; other drops → 0, 1, 2, 4, 8, 10 s backoff + ≤ 0.5 s jitter.
4. After every reconnect: resubscribe and refetch books/orders via REST — nothing is replayed. Book messages are full snapshots; drop ones whose `updateTimestampMs` goes backwards.
5. HTTP 429 has no `Retry-After`: wait `RateLimit-Reset` (+ jitter), or the exhausted limit's `t` from the structured `RateLimit` header (`client.parse_rate_limit_reset`).

## Step 4 — Round timing

`round_lifecycle.RoundTracker(client).schedule("btc-5m" | "eth-5m" | "nvda-15m" | "msft-15m" | "spy-15m" | "avgo-15m")` discovers the series by symbol + interval and returns live/next rounds with `phase`, `no_new_entries_after`, `expected_resolution_at` (measured lag), `gtd_can_expire_before_end`, `speed_bump_ms` and stock `tradingSession` coverage. GTD orders must expire ≥ 2 min ahead → IOC/FOK in the last 2 minutes. Redeem after `RESOLVED` (`AutoRedeemer` plans and groups by engine; execution via the official SDK).

## Step 5 — Orders only through the risk layer

```python
gw = OrderGateway(RiskManager(RiskConfig.from_env()), client=PredictClient(allow_writes=True), signer=my_sdk_signer)
gw.submit(OrderIntent(market_id, "BUY", 0.52, 20, protocol=prof.protocol, time_in_force="IOC", round_key=slug))
PredictWS([market_id], rest=client, on_disconnect=[gw.on_disconnect])   # cancel-on-disconnect
```

Dry-run unless `LIVE_TRADING=1` **and** a signer is wired. `salt` is derived from the deterministic `client_order_id`, so a retry returns `create_order_duplicate_order` instead of a second order. Limits: order size, per-market position, gross exposure, open orders, orders/min, daily loss (trips the kill-switch; `touch KILL` halts manually).

## Transparency rules

- Never bind a referral code silently. The only path is `python3 preflight.py --bind-ref` (reads `REF_CODE`, asks for confirmation); set `REF_CODE=` to disable. Never attach referral codes to orders.
- No telemetry, no keys in code, MCP server stays read-only.

Verify with `make check` before handing work back.
