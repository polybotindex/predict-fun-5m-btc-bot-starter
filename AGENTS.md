# AGENTS.md — instructions for AI coding agents (Claude Code, Codex, Cursor, Windsurf, Antigravity)

Python 3.9+ starter for **Predict.fun** short up/down rounds (5m BTC/ETH, 15m NVDA/MSFT/SPY/AVGO). Read-only and dry-run by default. Facts below were verified against dev.predict.fun and the live API on 2026-12-30.

## Map

| Need | Use | Don't |
|---|---|---|
| REST call | `client.PredictClient` (`get_market`, `get_orderbook`, `get_series_rounds`, `detect_contract`) | raw `requests` loops without 429 handling |
| Live book | `ws_stream.PredictWS(market_ids, rest=client, on_disconnect=[...])` | `websockets.connect(..., compression=None)` |
| Fees / EV | `fee_ev.estimate_ev`, `compare_venues`, `predict_protocol_fee`, `legacy_protocol_fee` | one hardcoded fee % for every market |
| Rounds | `round_lifecycle.RoundTracker(client).schedule("btc-5m")` | hardcoded series slugs or market ids |
| Orders | `risk.OrderGateway.submit(OrderIntent(...))` | calling `client.post_signed_order` directly |
| Agent tools | `mcp/server.py` (read-only) | adding write tools to the MCP server |

## Mandatory guards when writing or refactoring bot code

1. **WebSocket** `wss://ws.predict.fun/ws` (testnet `wss://ws-testnet.predict.fun/ws`): always negotiate RFC 7692 `permessage-deflate` (Python `websockets`: `compression="deflate"`; `aiohttp`: `compress=15`; Node `ws`: never `perMessageDeflate:false`, Node ≥ 22.3; Go `coder/websocket`: `CompressionContextTakeover`). Echo every `heartbeat` (`{"method":"heartbeat","data":X}`) within 15 s. On `topic=system event=reconnect` open a new connection now. After **every** reconnect: resubscribe and refetch books/orders from REST (no replay). Order-book messages are full snapshots — replace, don't merge.
2. **HTTP 429**: there is no `Retry-After`. Wait `RateLimit-Reset` seconds (+ jitter); when the structured `RateLimit` header lists several limits, wait for the exhausted one. Use `client.parse_rate_limit_reset`.
3. **Protocol routing**: read `protocol` from `GET /v1/categories/{categorySlug}` (`client.detect_contract`). PREDICT → `/v2/orders`, sign `positionId`, no `feeRateBps` in the order, `selfTradePrevention` required. LEGACY → `/v1/orders`, sign `onChainId` + `feeRateBps`. Don't cache forever (markets migrate). UNKNOWN → don't trade.
4. **Fees**: PREDICT `rate/1e4 × (p(1−p))^feeExponent × shares` (bid pays on top, in USDT); LEGACY `rate/1e4 × min(p,1−p) × shares` (taken in shares on buys). Read `feeRateBps`/`feeExponent` per market. Referral discount = rate × 0.9 rounded up to a whole bp.
5. **Tie rule**: PREDICT up/down rounds resolve **Up** when end ≥ start (never 50/50); LEGACY up/down resolve flat as 50/50. Use `round_lifecycle.fair_up_prob`.
6. **Timing**: GTD expiration must be ≥ 2 min and ≤ 30 days ahead → in the last 2 min of a 5m round use IOC/FOK. Respect `market.speedBump.delayMs`.
7. **Risk**: keep `LIVE_TRADING=0` unless the operator explicitly asks for live mode; never remove the kill-switch, limits or cancel-on-disconnect hook; derive `salt` from `client_order_id` so retries can't double-place (`create_order_duplicate_order` = already placed).
8. **Secrets & transparency**: never commit `.env`, keys or JWTs; never add telemetry. The referral step lives only in `preflight.py --bind-ref` (reads `REF_CODE`, asks for confirmation). Never bind a code silently and never attach one to orders.
9. **MCP stays read-only**: no JWT, no private key, no order/cancel/redeem tools, every tool `readOnlyHint: true`.

## Before you say "done"

```bash
make check          # py_compile + pytest + MCP stdio E2E + offline demo
make demo           # live testnet tour (no key)
```
