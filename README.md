# Predict.fun 5m Bot Starter v2 — production-grade Python client, risk layer & read-only MCP

> **Disclosure:** `.env.example` ships `REF_CODE=0FTJU`, the maintainers' (PolyBotIndex) Predict.fun referral code (−10% taker rate for your wallet, a fee share for us). It is used only if you run `python3 preflight.py --bind-ref` and confirm; set `REF_CODE=` to remove the step. It is never attached to orders.

[![ci](https://github.com/polybotindex/predict-fun-5m-btc-bot-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/polybotindex/predict-fun-5m-btc-bot-starter/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.9%E2%80%933.13-blue) ![deps](https://img.shields.io/badge/runtime%20deps-websockets%20only-brightgreen) ![mcp](https://img.shields.io/badge/MCP-read--only-8A2BE2) ![license](https://img.shields.io/badge/license-MIT-green)

A starter you can actually run against **Predict.fun** short rounds — **5m BTC/ETH up/down** and **15m US stocks (NVDA / MSFT / SPY / AVGO)** — without learning the API's sharp edges the hard way:

- **Connection layer** — WebSocket with forced RFC 7692 `permessage-deflate`, heartbeat echo, server reconnect notices, backoff + jitter, REST book resync; stdlib REST client that waits out `429`s from `RateLimit-Reset` (there is no `Retry-After`) and routes every market to **LEGACY vs PREDICT** from its category.
- **Risk layer** — dry-run by default, idempotent `client_order_id` → deterministic order `salt`, position / gross / daily-loss / order-rate limits, kill-switch, cancel-on-disconnect.
- **Round lifecycle** — live series discovery, round phases and timings, 2-minute GTD expiry rule, tie rule per protocol, US equity session, auto-redeem skeleton.
- **Read-only MCP server** — `get_book`, `get_round_schedule`, `estimate_ev`, `compare_venues`, `get_fee_tape` + v1 tools. Stdlib only, Docker image for Glama.
- **86 pytest tests + stdio MCP E2E + GitHub Actions** (py3.9–3.13, websockets 12 → latest, Docker smoke, daily live-testnet canary).

Every protocol fact below was checked against [dev.predict.fun](https://dev.predict.fun/llms.txt) **and** the live API on 2026-12-30.

---

## 60-second start (no API key, no wallet)

```bash
git clone https://github.com/polybotindex/predict-fun-5m-btc-bot-starter
cd predict-fun-5m-btc-bot-starter
make demo            # live Predict.fun testnet, ~30 s; `make demo-offline` = bundled real snapshots, no network
```

Real output (trimmed):

```text
[1/5] Fee & EV audit — 200 clips/day x $100 @ 0.50, model prob 0.52
Predict.fun PREDICT (-10% referral)     0.90%   0.5045     3.100     18,600
Predict.fun PREDICT (base)              1.00%   0.5050     3.000     18,000
Predict.fun LEGACY (base)               2.00%   0.5102     1.920     11,520
Polymarket crypto (model)               2.50%   0.5125     1.500      9,000
[2/5] Round lifecycle — active / next rounds
btc-5m    src=computed series=None               live=btc-updown-5m-1798625700  phase=OPEN  ends_in=149.8s tie=UP
btc-1h    src=api      series=btc-updown-1h      live=btc-updown-1h-1798624800  phase=OPEN  ends_in=2549.4s tie=UP
          measured resolve lag 3.6s; last winners: ['Down', 'Up', 'Down']
[3/5] Contract detection (LEGACY vs PREDICT) + order books
market 5638522: protocol=PREDICT (from category) fee=predict_pow 200bps exp=1 orders->/v2/orders sign=positionId tie=UP speedBump=250ms
market 1050: protocol=LEGACY (from category) fee=legacy_min 200bps exp=1 orders->/v1/orders sign=onChainId tie=DRAW_50_50
[4/5] WebSocket: forced permessage-deflate, heartbeat echo, resync
[WS] connected wss://ws-testnet.predict.fun/ws | ext=permessage-deflate; client_max_window_bits=11 | topics=2
"heartbeats": 1, "books": 2, "resyncs": 4
[5/5] Paper strategy through the risk layer (dry-run is the default)
submit #2 (same decision, retried) -> idempotent_replay=True (no 2nd order)
oversized $30 -> REJECTED_BY_RISK: ['order $30.00 > max_order_usd $25.00', ...]
[CANCEL-ALL] ws_disconnect (simulated): 1 order(s) (dry-run)
after -$16 settlement (limit $15) -> REJECTED_BY_RISK: ['kill-switch: daily loss $16.00 >= limit $15.00', ...]
```

Testnet has no 5m or stock series today, so those rows show a **computed** epoch-aligned schedule; with `PREDICT_API_KEY` (mainnet) the same code lists the live series and market ids.

---

## What's inside

| File | What it does | Deps |
|---|---|---|
| [`client.py`](client.py) | REST client: `RateLimit-Reset`/structured `RateLimit` parsing, 429 + 5xx retries with jitter, proactive budget pause, LEGACY/PREDICT `ContractProfile`, `OrderBook` (+ derived No side), offline fixture transport, guarded write helpers | stdlib |
| [`ws_stream.py`](ws_stream.py) | `PredictWS`: forced deflate + verification, heartbeat echo, `system` reconnect notices, docs backoff (0,1,2,4,8,10 s + ≤0.5 s jitter), out-of-order snapshot drop, sequence-gap/stale watchdog → REST resync, `on_disconnect` hooks | `websockets>=12` |
| [`risk.py`](risk.py) | `RiskConfig` (env), `RiskManager` limits, `KillSwitch` (manual / `KILL` file / env), `OrderGateway` (dry-run journal, idempotent submit, live path needs signer, `cancel_all`) | stdlib |
| [`round_lifecycle.py`](round_lifecycle.py) | series discovery by symbol + interval, `Round` phases/timings, tie rule, `fair_up_prob`, US equity session (DST-aware, no tzdata), `AutoRedeemer` plan + engine grouping | stdlib |
| [`fee_ev.py`](fee_ev.py) | official PREDICT and LEGACY fee formulas, referral rounding, taker/maker EV, break-even prob, venue comparison, CLI | stdlib |
| [`mcp/server.py`](mcp/server.py) | read-only MCP server (8 tools) | stdlib |
| [`preflight.py`](preflight.py) | REST/WS/rate-limit/protocol/risk-mode checks + the optional referral step | stdlib (+ websockets for WS) |
| [`demo.py`](demo.py) · [`Makefile`](Makefile) | `make demo`, `make test`, `make mcp-e2e`, `make check`, `make docker-smoke` | — |
| [`fixtures/testnet/`](fixtures/testnet) | real public testnet responses for offline tests/demo | — |
| [`data/fee-tape.example.json`](data/fee-tape.example.json) | `polybotindex.fee-tape/v1` schema for measured fees | — |
| [`data/liquidity-snapshot.csv`](data/liquidity-snapshot.csv) | timestamped volume / book-depth snapshot across venues | — |
| [`docs/predict-fun-5m-bot-guide.md`](docs/predict-fun-5m-bot-guide.md) | full REST, WebSocket, protocol routing & short-round lifecycle reference | — |
| [`docs/api-key-and-auth.md`](docs/api-key-and-auth.md) | API key (`developers.predict.fun`), EOA & Predict Account JWT auth, `POST /v1/account/referral` (fresh or existing unreferred wallets) | — |
| [`docs/fees-and-existing-wallet-discount.md`](docs/fees-and-existing-wallet-discount.md) | PREDICT vs LEGACY fee formulas, `GET /v2/orders/fee-estimate`, and −10% taker discount without changing wallets | — |
| [`docs/taker-delay-and-vps-latency.md`](docs/taker-delay-and-vps-latency.md) | `speedBump` taker delay, post-only `GTD` bypass, 2-minute rule, and AWS Tokyo (`ap-northeast-1`) VPS routing | — |

---

## Facts the code is built on

| Topic | What actually happens | Where it's handled |
|---|---|---|
| WS compression | `permessage-deflate` is required. Live server today still accepts an uncompressed handshake but answers every subscribe with `notice.code=compression_required` + `requiredFromMs`; after that date → HTTP 400. | `ws_connect()` forces `compression="deflate"`, `PredictWS` refuses a connection where `Sec-WebSocket-Extensions` lacks it |
| WS liveness | Heartbeat every 15 s, echo `data` before the next or close `1000`. `system`/`reconnect` with `graceMs` before a server drains (`1001`). | `PredictWS.route()` |
| WS books | `predictOrderbook/{id}` sends **full snapshots**, no public sequence; nothing is replayed after a reconnect. | resubscribe + REST refetch on every connect, drop snapshots whose `updateTimestampMs` goes back, stale watchdog, auto-resync on `sequence` gaps if the field ever appears |
| REST 429 | No `Retry-After`. `RateLimit-Reset` = seconds to reset; order POSTs carry two limits (`"rps";q=40;w=1, "rpm";q=500;w=60`). | `parse_rate_limit_reset()` takes the exhausted limit's `t`, adds jitter |
| Keys | Mainnet needs `x-api-key` everywhere; testnet is keyless (500/min trading, 240/min other, per IP). | `resolve_network()` defaults to testnet without a key |
| Protocols | Since 2026-12-17 markets trade on **PREDICT** (new, incl. up/down rounds) or **LEGACY**. Protocol is on the **category**, can change on migration. | `detect_contract()` with short TTL cache |
| Fees | PREDICT: `rate/1e4 × (p(1−p))^exp × shares`, paid on top of bids. LEGACY: `rate/1e4 × min(p,1−p) × shares`, taken in shares on buys. Referral: rate × 0.9 rounded **up** to a whole bp. | `fee_ev.py` |
| Tie rule | PREDICT up/down (CHAINLINK or ATLAS oracle): `end >= start` → **Up**, never 50/50. LEGACY up/down: flat → 50/50. | `resolve_up_down()`, `fair_up_prob()` |
| Orders | PREDICT → `POST /v2/orders` (sign `positionId`, no `feeRateBps`, `selfTradePrevention` required); LEGACY → `/v1/orders`. GTD expiry must be ≥ 2 min away; `speedBump.delayMs` (250 ms seen on up/down). | `ContractProfile`, `Round.timings()` |
| Idempotency | A re-sent order with the same hash → `create_order_duplicate_order` (it was placed). | `salt_from_client_order_id()`; gateway treats duplicate as success |
| Resolution | Testnet 1h rounds resolved 2–6 s after `endsAt`; redeem any time after `RESOLVED`; `positionId` bits 240–247 = engine. | `measure_resolve_lag()`, `group_redemptions()` |

### Fee math at 200 bps, exponent 1 ($100 clip)

| Price | PREDICT protocol | PREDICT + referral | LEGACY protocol | Polymarket crypto *(model)* |
|---:|---:|---:|---:|---:|
| 0.10 | 1.80% | 1.62% | 2.00% | 4.50% |
| 0.50 | **1.00%** | **0.90%** | 2.00% | 2.50% |
| 0.90 | 0.20% | 0.18% | 0.22% | 0.50% |

Same `feeRateBps`, different protocol, 2× the fee at 0.50 — read the protocol before trusting any fee table. Non-Predict venues are documented models; `python3 fee_ev.py --ev --price 0.52 --prob 0.56 --size 50` for a single trade.

---

## Round lifecycle (5m crypto, 15m stocks)

```bash
python3 round_lifecycle.py btc-5m eth-5m nvda-15m msft-15m spy-15m avgo-15m   # JSON schedule
```

Each round returns `phase` (`UPCOMING → OPEN → CLOSING → AWAITING_RESOLUTION → RESOLVED`), `no_new_entries_after`, `expected_resolution_at` (measured lag), `gtd_can_expire_before_end`, `speed_bump_ms`, `tie_rule`, and for stocks whether the API's `tradingSession` covers the whole round. Price-model hint for flat rounds: `fair_up_prob(p_up_strict, p_flat, protocol)` feeds `estimate_ev(prob=...)`.

---

## Risk layer & going live

Dry-run is the default. Real orders need **both** `LIVE_TRADING=1` **and** a signer you wire yourself (the official Predict SDK builds and signs the EIP-712 order):

```python
from client import PredictClient
from risk import OrderGateway, OrderIntent, RiskConfig, RiskManager
from ws_stream import PredictWS

client = PredictClient(allow_writes=True)          # needs PREDICT_API_KEY + PREDICT_JWT
risk = RiskManager(RiskConfig.from_env())           # LIVE_TRADING=1 flips dry_run off
def signer(intent, salt):                           # your code: build + sign with the official SDK, use `salt`
    ...
gw = OrderGateway(risk, client=client, signer=signer, journal_path="orders.jsonl")

prof = client.detect_contract(market_id)            # PREDICT vs LEGACY, fee params, tick, speed bump
res = gw.submit(OrderIntent(market_id, "BUY", 0.52, 20, protocol=prof.protocol, time_in_force="IOC",
                            strategy="momo", round_key=round_slug), protocol_known=prof.protocol != "UNKNOWN")

stream = PredictWS([market_id], rest=client, on_disconnect=[gw.on_disconnect])   # cancel-on-disconnect
```

Limits come from `.env` (`RISK_MAX_ORDER_USD`, `RISK_MAX_POSITION_USD`, `RISK_MAX_GROSS_USD`, `RISK_MAX_DAILY_LOSS_USD`, `RISK_MAX_OPEN_ORDERS`, `RISK_MAX_ORDERS_PER_MIN`). `touch KILL` or `KILL_SWITCH=1` halts new orders; a daily-loss breach trips the kill-switch until the next UTC day.

---

## Read-only MCP server (Claude Code · Cursor · Codex · Windsurf · Antigravity · Glama)

```json
{ "mcpServers": { "predict-fun-5m-ev": {
    "command": "python3",
    "args": ["/absolute/path/to/predict-fun-5m-btc-bot-starter/mcp/server.py"],
    "env": { "PREDICT_NETWORK": "testnet" } } } }
```

Claude Code: `claude mcp add predict-fun-5m-ev -- python3 /abs/path/mcp/server.py`

| Tool | Returns |
|---|---|
| `get_book(market_id, depth?, network?)` | live Yes/No book, contract profile (protocol, fee model, tick, speed bump, tie rule), taker break-even at the ask |
| `get_round_schedule(targets?, rounds?, network?)` | active/next rounds for 5m BTC/ETH + 15m NVDA/MSFT/SPY/AVGO with timings and last winners |
| `estimate_ev(price, prob, size, venue?, role?, protocol?, fee_rate_bps?, fee_exponent?, referral?)` | fee, net EV, break-even prob, verdict |
| `compare_venues(market="btc-5m", price?, prob?, size?, clips_per_day?)` | same clip across Predict (PREDICT/LEGACY), Polymarket, Limitless, Opinion |
| `get_fee_tape(venue?, limit?)` | measured fills vs model fee, deviation in bps (`FEE_TAPE_PATH` / `FEE_TAPE_URL` / `data/fee-tape.json`) |
| `calculate_5m_bot_ev`, `get_predict_fun_api_gotchas`, `get_fresh_wallet_checklist` | v1-compatible tools, updated facts |

All tools carry `readOnlyHint: true`. The server never holds a JWT or private key, never builds a writable client, and has no order/cancel/redeem tools. Mainnet books need `PREDICT_API_KEY` (a read-only API key) in the server env; `PREDICT_OFFLINE=1` serves bundled snapshots. Docker: `make docker-smoke`.

---

## Tests & CI

```bash
make test        # 86 pytest tests: fee/EV formulas vs docs examples, 429 parsing, retries, protocol routing,
                 # risk limits, dry-run, kill-switch, rounds/DST/tie rules, WS against a local deflate server, MCP
make mcp-e2e     # stdio JSON-RPC session exactly like an MCP client (24 checks); --live for testnet
make check       # compile + test + mcp-e2e + demo-offline
```

[`ci.yml`](.github/workflows/ci.yml): Python 3.9–3.13 matrix, oldest supported `websockets==12.0`, Docker build + stdio smoke, and a daily live-testnet canary that fails loudly when Predict.fun changes something.

---

## For AI coding agents

[`AGENTS.md`](AGENTS.md) is auto-loaded by Cursor / Claude Code / Codex. Skills: `npx skills add polybotindex/predict-fun-5m-btc-bot-starter` installs [`skills/predict-fun-5m-bot`](skills/predict-fun-5m-bot/SKILL.md) and [`skills/polymarket-5m-alternative`](skills/polymarket-5m-alternative/SKILL.md). [`context7.json`](context7.json) indexes [`docs/`](docs/predict-fun-5m-bot-guide.md). Russian guide: [README.ru.md](README.ru.md).

## Security

No telemetry, no hidden network calls (the only hosts are the Predict.fun API/WS you configure and an optional `FEE_TAPE_URL` you set). No private keys anywhere in the repo; the bot never signs — your signer does. `.env`, `KILL` and `*.jsonl` journals are git-ignored. Not financial advice; verify fees in the official docs before deploying capital.

## License

MIT · maintained by [PolyBotIndex](https://polybotindex.com/) · live calculator: [polybotindex.com/bot-ev-calculator](https://polybotindex.com/bot-ev-calculator/)
