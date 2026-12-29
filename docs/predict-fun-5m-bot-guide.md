# Predict.fun 5-Minute BTC Bot API Reference & Cross-Venue Fee Audit

> Verified against official Predict.fun (`dev.predict.fun`, `docs.predict.fun`), Polymarket (`docs.polymarket.com`), Limitless (`docs.limitless.exchange`), and Opinion Trade developer docs (December 2026).
> Interactive EV calculator: https://polybotindex.com/bot-ev-calculator/

## 1. WebSocket Connection (`wss://ws.predict.fun/ws`) — Fixing HTTP 400

Predict.fun's WebSocket gateway strictly requires **RFC 7692 `permessage-deflate`** compression during the HTTP Upgrade handshake. Clients that omit compression negotiation receive an immediate **`HTTP 400 Bad Request`** rejection before the socket opens.

### Working Client Configurations by Language

#### Python (`websockets`)
```python
import asyncio
import websockets

async def connect_ws(api_key: str) -> None:
    async with websockets.connect(
        "wss://ws.predict.fun/ws",
        compression="deflate",  # Required: compression=None triggers HTTP 400
        additional_headers={"x-api-key": api_key},
        ping_interval=20,
    ) as ws:
        await ws.send('{"method":"subscribe","requestId":1,"params":["predictOrderbook/12345"]}')
        async for raw in ws:
            print(raw)
```

#### Python (`aiohttp`)
`aiohttp.ClientSession.ws_connect()` disables `permessage-deflate` by default (`compress=0`). You **must** pass `compress=15`:
```python
import aiohttp

async def connect_aiohttp_ws(api_key: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(
            "wss://ws.predict.fun/ws",
            headers={"x-api-key": api_key},
            compress=15,  # Required by Predict.fun WS gateway (RFC 7692)
            heartbeat=10.0,
        ) as ws:
            async for msg in ws:
                print(msg.data)
```

#### Node.js / TypeScript (`ws`)
```typescript
import WebSocket from "ws";

const ws = new WebSocket("wss://ws.predict.fun/ws", {
  headers: { "x-api-key": process.env.PREDICT_API_KEY! },
  perMessageDeflate: true, // Never set to false; on native Node WebSocket upgrade to v22.3+
});
```

#### Go (`github.com/coder/websocket`)
```go
conn, _, err := websocket.Dial(ctx, "wss://ws.predict.fun/ws", &websocket.DialOptions{
    HTTPHeader:      http.Header{"x-api-key": []string{apiKey}},
    CompressionMode: websocket.CompressionContextTakeover,
})
```

### Heartbeat Echo Requirement
When the server emits `{"type": "M", "topic": "heartbeat", "data": <payload>}`, immediately echo back:
```json
{"method": "heartbeat", "data": "<same payload>"}
```

---

## 2. REST Rate Limits (`HTTP 429` without `Retry-After`)

- Trade/REST cap: `500 req/min` (`40 req/s` burst).
- **Gotcha:** `api.predict.fun` omits the standard `Retry-After` header on `429 Too Many Requests`.
- **Fix:** Parse `RateLimit-Reset` (or `X-RateLimit-Reset`). Handle both Unix epoch timestamps (`> 1e9`) and relative seconds, capped cleanly:

```python
import time
import requests

def predict_get_safe(url: str, api_key: str, max_attempts: int = 4) -> dict:
    for attempt in range(max_attempts):
        resp = requests.get(url, headers={"x-api-key": api_key}, timeout=10)
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp.json()
        reset_raw = resp.headers.get("RateLimit-Reset") or resp.headers.get("X-RateLimit-Reset")
        if reset_raw:
            val = float(reset_raw)
            wait_s = max(1.0, val - time.time()) if val > 1_000_000_000 else max(1.0, val)
        else:
            wait_s = float(2 ** attempt)
        time.sleep(min(wait_s, 15.0))
    raise RuntimeError(f"Predict.fun HTTP 429 persisted after {max_attempts} attempts")
```

---

## 3. Exact 4-Venue 5-Minute Bot Fee & Break-Even Formulas

Let `N` = order notional in USD, `p` = entry share price (`0 < p < 1`), and `Shares = N / p`.

1. **Predict.fun (`200 bps` variable crypto curve, BNB Chain USDT):**
   - Base taker: `TakerFee = Shares * 0.02 * min(p, 1 - p)` (`2.00%` of notional for `p <= $0.50`, tapering down to `0.353%` at `$0.85` and `0.020%` at `$0.99`).
   - With `-10%` referral multiplier (`x0.9`): `TakerFee = Shares * 0.02 * min(p, 1 - p) * 0.9` (`1.80%` max `<= $0.50`, `0.318%` at `$0.85`, `0.018%` at `$0.99`).
   - Maker: `0.00%` + automatic `25%` (Crypto) / `30%` (Politics) in-tx USDT Maker Rebates starting from `$0` volume + native Venus Protocol yield on resting USDT collateral.
2. **Polymarket (`0.05` short-crypto rate, Polygon CLOB):**
   - Taker: `Shares * 0.05 * p * (1 - p) = N * 0.05 * (1 - p)` → **`2.50%` at `$0.50`**, **`4.50%` at `$0.10`**, zero referral discount.
   - Maker: `0.00%`, but Maker Rebates pay **`$0` below `$200,000` rolling 30-day weighted volume (`wV`)**.
3. **Limitless Exchange (`COLLATERAL` venues, Base USDC):**
   - Taker: `N * 0.05 * (1 - p)` → **`2.50%` at `$0.50`**, **`4.50%` at `$0.10`**, zero trader referral cut. Run strictly `0%` passive maker quotes (`feeRateBps: 0`).
4. **Opinion Trade (BNB Chain USDT):**
   - Taker: `max($0.25, N * 0.01)` — the `$0.25` minimum floor turns `$5` clips into a `5.00%` tax and `$10` clips into `2.50%`. Maker: `0%` + `50%` auto rebates (`15 req/s` REST limit).

### Worked Monthly Benchmark (`200 clips/day x $100 @ $0.50` = `$600,000/mo`)
- **Polymarket 5m taker:** `$15,000/mo` (`2.50%`)
- **Limitless COLLATERAL taker:** `$15,000/mo` (`2.50%`)
- **Predict.fun unreferred:** `$12,000/mo` (`2.00%`)
- **Predict.fun with `-10%` API ref (`0FTJU`):** **`$10,800/mo` (`1.80%`)** — saves **`$1,200/mo` (`$14,400/yr`)** vs unreferred and **`$4,200/mo`** vs Polymarket.

---

## 4. Programmatic Referral Binding (`POST /v1/account/referral`)

Predict.fun locks referral status permanently per wallet once trade #1 executes. An unreferred wallet pays `+11.1%` extra taker fees for its entire lifetime.

On a **fresh bot wallet strictly BEFORE trade #1**, operators can opt into the `-10%` taker multiplier (`x0.9`) programmatically via the official endpoint:

```bash
curl -X POST 'https://api.predict.fun/v1/account/referral' \
  -H 'x-api-key: YOUR_PREDICT_API_KEY' \
  -H 'Authorization: Bearer YOUR_WALLET_JWT' \
  -H 'Content-Type: application/json; charset=utf-8' \
  -d '{"data": {"referralCode": "0FTJU"}}'
```

- `HTTP 201 Created` confirms the permanent `x0.9` multiplier is active on that wallet.
- `0FTJU` (`https://predict.fun?ref=0FTJU`) is PolyBotIndex's verified public `-10%` taker code; replace it with your own code if you already have one.
- Web/API binding (`-10%` instant taker cut) gives 2x the fee reduction of Binance Web3 Wallet dApp binding (`5%` rebate).

---

## 5. Dual Contracts & 5m Settlement Checklist

- **Dual Contracts:** Inspect each market's metadata (`LEGACY` vs `PREDICT`) before EIP-712 order signing — never hardcode a single verifying contract address.
- **Yield-Bearing Approvals:** Approve both standard (`isYieldBearing=False`) and yield-bearing (`isYieldBearing=True`) CTF/NegRisk Exchange contracts during wallet setup so Venus-enabled markets do not fail at fill time.
- **Chainlink Data Streams Tie Rule:** 5m BTC/ETH Up-or-Down markets settle on Chainlink Data Streams price reports; exact flat price ties settle as a tie outcome (not default Up).
- **Order Removal Timing:** Removing an order via REST does not cancel it on-chain instantly; keep monitoring wallet WebSocket events for `orderTransactionSubmitted` after `orderCancelled`.

---

## 6. Live Liquidity Snapshot & Russian Guide (`README.ru.md`)

- **Live Volume & Depth CSV:** See [`../data/liquidity-snapshot.csv`](../data/liquidity-snapshot.csv) (or `https://polybotindex.com/liquidity-snapshot.csv`) for timestamped 24h/30d DeFiLlama volumes and unauthenticated CLOB `$1k/$10k` orderbook slippage across Polymarket, Predict.fun (`$19.64M` 24h / `$602.87M` 30d), Hyperliquid Outcomes, and Limitless.
- **Russian-Language Bot Guide:** See [`../README.ru.md`](../README.ru.md) and `https://polybotindex.com/ru/predict-fun-bot-5m-btc-api-komissii/` for a standalone read-only Python example and Russian API reference.
- **Docker / MCP Runner:** This repository ships a stdlib-only [`../Dockerfile`](../Dockerfile) exposing `mcp/server.py` over stdio (`calculate_5m_bot_ev`, `get_predict_fun_api_gotchas`, `get_fresh_wallet_checklist`).
- **Disclosure:** `0FTJU` is PolyBotIndex's referral code — it cuts your Predict.fun taker fees by `10%` (`×0.9`) at zero extra cost and pays PolyBotIndex a `10%` fee share + `10%` Predict Points. Replace or omit `PREDICT_REFERRAL_CODE` anytime.
