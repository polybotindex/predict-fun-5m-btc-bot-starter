---
name: polymarket-5m-alternative
description: Evaluate Predict.fun as an alternative venue for 5m/15m BTC or ETH (and 15m US-stock) up/down bots coming from Polymarket. Use when migrating or benchmarking a Polymarket short-crypto bot against Predict.fun (BNB Chain), Limitless (Base) and Opinion Trade — comparing taker fees and break-even probability with the right Predict.fun protocol formula (PREDICT vs LEGACY), CTF/CLOB API differences, tie rules, order types and fresh-wallet setup.
license: MIT
compatibility: Python 3.9+; read-only EV comparison and migration checklist by default.
metadata:
  author: polybotindex
  version: "2.0.0"
  homepage: https://github.com/polybotindex/predict-fun-5m-btc-bot-starter
---

# Porting a Polymarket 5m bot to Predict.fun

Use when an operator's Polymarket 5m/15m bot lost edge to fees or latency changes and they ask where to port or split flow.

## Step 1 — Compare the operator's real clip, not a headline rate

```bash
python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
python3 fee_ev.py --ev --price 0.52 --prob 0.56 --size 50 --venue predict --protocol PREDICT
```

At 200 bps / exponent 1, `$100` clip:

| Price | Predict PREDICT | Predict LEGACY | Polymarket crypto *(model)* | Limitless COLLATERAL *(model)* | Opinion *(model)* |
|---:|---:|---:|---:|---:|---:|
| 0.50 | 1.00% | 2.00% | 2.50% | 2.50% | max($0.25, 1%) |
| 0.10 | 1.80% | 2.00% | 4.50% | 4.50% | max($0.25, 1%) |

Predict.fun numbers use the official formulas and the market's live `feeRateBps`/`feeExponent` (`client.detect_contract`). Other venues are documented models — verify on their docs. Report break-even probability (`estimate_ev(...).breakeven_prob`), not just fee %.

## Step 2 — Breaking differences when porting

1. **Two protocols on one venue.** Route each market by its category `protocol`. PREDICT: `POST /v2/orders`, sign `positionId`, no `feeRateBps` in the order, `selfTradePrevention` required, fee charged in USDT on top of bids (hold extra USDT). LEGACY: `POST /v1/orders`, sign `onChainId` + `feeRateBps`.
2. **Collateral.** BNB Chain USDT has 18 decimals (Polygon USDC: 6). Amounts and prices are wei strings.
3. **WebSocket.** `permessage-deflate` required, heartbeat echo every 15 s, `system` reconnect notices, full-snapshot books with no replay → resubscribe + REST refetch after every reconnect (`ws_stream.PredictWS`).
4. **Rate limits.** 429 has no `Retry-After`; use `RateLimit-Reset` / structured `RateLimit` (`client.PredictClient` does it). Mainnet needs `x-api-key`; testnet is keyless.
5. **Round mechanics.** PREDICT up/down rounds resolve Up on end ≥ start (never 50/50) via CHAINLINK or ATLAS oracles; GTD expiry ≥ 2 min → IOC/FOK near the close; `speedBump.delayMs` on taker orders. Discover series by symbol + interval (`round_lifecycle.RoundTracker`) — don't hardcode slugs.
6. **Multi-venue hygiene.** Keep per-venue fee models, tick sizes and tie rules separate; never reuse one fee % across venues or protocols.

## Step 3 — Fresh wallet setup

- API key (developers.predict.fun), wallet JWT only for private endpoints, one USDT approval for the Predict Exchange.
- Start in dry-run (`LIVE_TRADING=0`) and test the kill-switch and cancel-on-disconnect before going live.
- A referral code can lower the wallet's future taker rate by 10% via `POST /v1/account/referral` (sets once per wallet if no referrer is already set, including existing unreferred accounts). This is the operator's choice: mention it neutrally, never bind silently; the repo's only path is `python3 preflight.py --bind-ref` with confirmation (`REF_CODE=` disables it).

Verify with `make check`.
