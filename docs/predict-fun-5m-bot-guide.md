# Predict.fun 5m / 15m bot API guide (v2)

> Verified against [dev.predict.fun](https://dev.predict.fun/llms.txt) and the live mainnet/testnet API on 2026-12-30. Code references point to this repo's modules.

## 1. Environments

| | REST | WebSocket | Key |
|---|---|---|---|
| Mainnet | `https://api.predict.fun` | `wss://ws.predict.fun/ws` | `x-api-key` on every REST call and WS handshake |
| Testnet | `https://api-testnet.predict.fun` | `wss://ws-testnet.predict.fun/ws` | none needed (per-IP limits) |

`client.resolve_network()` picks mainnet when `PREDICT_API_KEY` is set, otherwise testnet.

## 2. WebSocket

### Compression (RFC 7692 `permessage-deflate`)

Required. Today the live server still accepts an uncompressed handshake but answers each subscribe with:

```json
{"type":"R","requestId":1,"success":true,
 "notice":{"code":"compression_required","message":"Enable permessage-deflate compression. From <date>, connections without it are refused.","requiredFromMs":1828792800000}}
```

After `requiredFromMs` the handshake is refused with **HTTP 400** (including when the server declines your offer). Check the handshake response: `Sec-WebSocket-Extensions` must contain `permessage-deflate`.

```python
# Python websockets (>=13 asyncio client; 12 uses extra_headers) — what ws_stream.ws_connect() does
async with websockets.asyncio.client.connect(
    "wss://ws.predict.fun/ws", compression="deflate", additional_headers={"x-api-key": API_KEY}) as ws: ...
```

```python
# aiohttp: compression is OFF by default
async with session.ws_connect("wss://ws.predict.fun/ws", compress=15, headers={"x-api-key": API_KEY}) as ws: ...
```

```typescript
// Node ws: on by default — never pass perMessageDeflate:false. Global WebSocket needs Node >= 22.3.
const ws = new WebSocket("wss://ws.predict.fun/ws", { headers: { "x-api-key": process.env.PREDICT_API_KEY! } });
```

```go
// Go coder/websocket (gorilla: Dialer{EnableCompression: true}, weaker)
conn, _, err := websocket.Dial(ctx, "wss://ws.predict.fun/ws", &websocket.DialOptions{
    HTTPHeader: http.Header{"x-api-key": []string{apiKey}}, CompressionMode: websocket.CompressionContextTakeover})
```

Rust: `yawc` with `Options::default().with_balanced_compression()`. `tokio-tungstenite` and Python `websocket-client` don't support deflate — switch libraries; adding the header by hand breaks on the first compressed message.

### Messages and liveness

- Request: `{"method":"subscribe","requestId":1,"params":["predictOrderbook/123"]}` → response `{"type":"R","requestId":1,"success":true}`. One topic per request; ids in plain decimal.
- Topics: `predictOrderbook/{id}`, `predictTopOfBook/{id}`, `predictTradingStatus/{id}`, `predictMarketStatus/{id}`, `predictMarketChanged/{id}`, `predictCategoryChanged/{id}`, `predictWalletEvents/{jwt}`.
- **Heartbeat** every 15 s: `{"type":"M","topic":"heartbeat","data":1736696400000}` → echo `{"method":"heartbeat","data":1736696400000}` before the next one or the server closes with `1000`.
- **Reconnect notice**: `{"type":"M","topic":"system","data":{"event":"reconnect","reason":"server_shutdown","graceMs":7431}}` → move to a new connection now (close `1001` follows).
- Close `1009`: a frame or message above 8 KiB. No close frame: you fell behind.
- **Backoff**: reconnect immediately, then 1, 2, 4, 8 s, then 10 s; add up to 0.5 s jitter; reset after a good open.

### Order-book semantics and resync

`predictOrderbook/{id}` carries the **whole book after it changes** — intermediate states can be skipped, each message replaces your copy. `version` is the schema version (currently `1`), not a sequence number. Nothing is replayed after a reconnect. So `ws_stream.PredictWS`:

1. resubscribes and refetches every book from `GET /v1/markets/{id}/orderbook` after each (re)connect,
2. drops a snapshot whose `updateTimestampMs` is older than the one it holds,
3. refetches a book that has been silent for `stale_after_s`,
4. refetches immediately if a payload ever carries a `sequence`/`seq` with a gap.

Prices are for the outcome with `indexSet=1` (Yes/Up). No side: No bids = 1 − Yes asks, No asks = 1 − Yes bids (`OrderBook.no_side()`).

## 3. REST rate limits

| Routes | New apps | Legacy keys | Testnet (no key, per IP) |
|---|---|---|---|
| `/v1/orders*`, `/v2/orders*`, `/v1/markets/{id}/orderbook`, quotes | 500/min (+ 40/s for order POSTs) | 500/min | 500/min |
| `/v1/search` | 120/min | 240/min | 240/min |
| everything else | 250/min | 240/min | 240/min |

Every response carries `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` (**seconds** until reset), `RateLimit-Policy` and the structured `RateLimit: "rps";r=0;t=1, "rpm";r=120;t=39`. A `429` has **no `Retry-After`**. `client.parse_rate_limit_reset()`:

```python
wait = parse_rate_limit_reset(resp_headers)  # exhausted limit's t, else RateLimit-Reset, else default
time.sleep(wait + random.random())          # jitter so parallel bots don't retry together
```

`PredictClient` also pauses before the next call when `RateLimit-Remaining` is nearly zero, and retries 5xx/network errors with capped exponential backoff + full jitter.

## 4. Two protocols: LEGACY vs PREDICT

Since 2026-12-17 new markets (including up/down rounds) trade on the **PREDICT** protocol; older ones stay **LEGACY** until they resolve or migrate.

| | PREDICT | LEGACY |
|---|---|---|
| Where to read it | `GET /v1/categories/{categorySlug}` → `protocol` | same |
| Order endpoint | `POST /v2/orders` (body not wrapped in `data`, `price` in wei, `timeInForce` GTD/IOC/FOK, `selfTradePrevention` required) | `POST /v1/orders` (`data` wrapper, `pricePerShare`, `strategy`) |
| Signed token | `positionId` | `onChainId` |
| Fee in signed order | no | `feeRateBps` (max you accept) |
| Remove | `POST /v2/orders/remove {"ids": [...]}` | `POST /v1/orders/remove {"data": {"ids": [...]}}` |
| Taker fee | `rate/1e4 × (p(1−p))^feeExponent × shares`, USDT on top of bids, from proceeds of asks | `rate/1e4 × min(p,1−p) × shares`, taken in shares on buys |
| Up/down flat round | resolves **Up** (never 50/50) | 50/50 |

`client.detect_contract()` returns all of this as a `ContractProfile` (cached with a short TTL because migrated markets switch protocol).

## 5. Fees and EV

Docs examples (100 shares, 200 bps, exponent 1): PREDICT 0.50 → 0.50 USDT, 0.90 → 0.18 USDT; LEGACY 0.50 → 1.00 USDT, 0.99 → 0.02 USDT. A referral discount lowers the taker rate by 10% rounded up to a whole bp (200 → 180). `makerFeeBps` is 0 on every market today. `GET /v2/orders/fee-estimate` (API key + JWT) returns your exact rates.

EV of buying an outcome at `p` with win probability `q` and `shares = notional / p`:

- PREDICT taker: `EV = shares × (q − p) − fee`, break-even `q* = p + fee / shares`
- LEGACY taker: fee is paid in shares worth `q` each → `EV = shares × (q − p) − (fee / p) × q`, `q* = shares·p / (shares − fee/p)`
- maker: no fee today; add your own adverse-selection haircut to `q`

`fee_ev.estimate_ev()` / `compare_venues()` implement this; Polymarket, Limitless and Opinion rows are documented models (verify on their docs).

## 6. Short rounds (series)

- `GET /v1/series` → `{slug, symbol, intervalSeconds, marketVariant}`. Discover the series by symbol + interval (`round_lifecycle.find_series`) — don't hardcode slugs (testnet currently lists 1h/1d crypto and a 15m XAG series; mainnet needs a key).
- `GET /v1/series/{slug}/rounds` → rounds that haven't ended, in start order (first = live). `status=ENDED` → past rounds, newest first. Round slug suffix = start epoch.
- Round fields used: `startsAt`, `endsAt`, `protocol`, `resolutionProvider` (`CHAINLINK` Data Streams or `ATLAS`), `variantData.startPrice/endPrice`, `tradingSession {opensAt, closesAt}` (equities; `null` if no session covers the round), market `status`, `tradingStatus`, `speedBump`, `resolvedAt`, outcome `settlementStatus`/`payoutPerShare`.
- GTD expiration must be ≥ 2 min (≤ 30 days) ahead → in the last 2 minutes of a 5m round use IOC/FOK.
- Testnet 1h rounds resolved 2–6 s after `endsAt` (`measure_resolve_lag`).
- Redeem after `RESOLVED`, no deadline: group positions by engine (bits 240–247 of `positionId`: 1 binary, 2 neg-risk), `POST /v1/gateway/authorize/redeem`, then the SDK's `redeem` (`AutoRedeemer` plans it, execution is left to your signer).

## 7. Idempotent orders

The API computes the order hash; re-sending the same signed order returns `create_order_duplicate_order` (it was placed — read it by hash). `risk.salt_from_client_order_id()` derives the salt from a deterministic `client_order_id`, so a retry after a timeout or `503` can never double-place. Batches (`/v2/orders/batch`, ≤ 15) return `DUPLICATE` with the existing `orderId`.

## 8. MCP server

`mcp/server.py` exposes read-only tools (`get_book`, `get_round_schedule`, `estimate_ev`, `compare_venues`, `get_fee_tape`, `calculate_5m_bot_ev`, `get_predict_fun_api_gotchas`, `get_fresh_wallet_checklist`). No JWT, no private key, no order/cancel/redeem tools. Docker image for Glama: see the repo `Dockerfile`.

## 9. Topic-specific guides

- [api-key-and-auth.md](api-key-and-auth.md) — API keys (`developers.predict.fun`), EOA vs Predict Account JWT flow, and one-time referral binding (`POST /v1/account/referral`) on fresh or existing unreferred wallets
- [fees-and-existing-wallet-discount.md](fees-and-existing-wallet-discount.md) — PREDICT vs LEGACY fee math, `GET /v2/orders/fee-estimate` collateral lock, and −10% taker savings
- [taker-delay-and-vps-latency.md](taker-delay-and-vps-latency.md) — `market.speedBump` taker delay, post-only `GTD` bypass, and AWS Tokyo (`ap-northeast-1`) VPS selection
