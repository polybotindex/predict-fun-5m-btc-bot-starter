# predict-fun-5m-btc-bot-starter

Minimal, transparent Python starter kit & **Polymarket 50ms / 2.50% taker fee alternative** for **5-minute BTC / ETH Up-or-Down trading bots** on **Predict.fun (BNB Chain)** — with Polymarket-to-Predict.fun migration notes, day-one API bug fixes (`WS HTTP 400 permessage-deflate`, `HTTP 429 RateLimit-Reset`), a 4-venue 5m EV fee calculator, and a read-only paper-trading WebSocket stream.

> **Languages:** English · [Русская версия (README.ru.md — бот на 5-минутки BTC, API и рефкод)](README.ru.md)  
> Built & maintained by [PolyBotIndex](https://polybotindex.com/) · Live 4-venue EV calculator: [polybotindex.com/bot-ev-calculator/](https://polybotindex.com/bot-ev-calculator/) · Polymarket vs Predict.fun 5m fee breakdown: [polybotindex.com/predict-fun-vs-polymarket-5m-bot-fees/](https://polybotindex.com/predict-fun-vs-polymarket-5m-bot-fees/) · Live volume & liquidity CSV: [`data/liquidity-snapshot.csv`](data/liquidity-snapshot.csv)

---

## Migrating Off Polymarket (50ms Hold Cut & 2.50% Taker Fee)?

If your 5m BTC/ETH bot lost edge on Polymarket after the **50ms taker hold reduction**, **2.50% short-crypto taker fee** (`4.50%` at `10¢`), and **`$200k` 30-day maker rebate gate**, **Predict.fun (BNB Chain)** uses the same Conditional Tokens Framework (CTF) + off-chain CLOB architecture with lower taker drag and automatic maker rebates from `$0`.

On `200 clips/day x $100 notional @ $0.50` (`$600,000/mo` volume):

| Venue | Chain | 5m Taker @ `$0.50` | Monthly Taker Cost | Maker Fee & Rebates |
|---|---|---:|---:|---|
| **Polymarket (5m short-crypto)** | Polygon | `2.50%` (up to `4.50%` @ `10¢`) | `$15,000/mo` | `0%` maker; `$0` rebates below `$200k` 30d wV |
| **Limitless (COLLATERAL)** | Base | `2.50%` (`5%*(1-p)`) | `$15,000/mo` | `0%` maker (run maker-only) |
| **Opinion Trade** | BNB | `$0.25` min fee floor | Kills `<$25` clips | — |
| **Predict.fun (base)** | BNB Chain | `2.00%` cap (`<= $0.50`) | `$12,000/mo` | `0%` maker + `25%–30%` auto in-tx rebates from `$0` + Venus yield |
| **Predict.fun (`-10%` API ref)** | BNB Chain | **`1.80%`** (`x0.9` permanent) | **`$10,800/mo`** | **Saves `$1,200/mo` (`$14,400/yr`) vs base · `$4,200/mo` vs Polymarket** |

---

## 4 Day-One API Gotchas Fixed Out of the Box

1. **WebSocket `HTTP 400` on `wss://ws.predict.fun/ws`:** Predict.fun strictly requires **RFC 7692 `permessage-deflate`** during the WebSocket upgrade handshake. `ws_stream.py` sets `compression="deflate"` explicitly.
2. **`HTTP 429` omits `Retry-After`:** Predict.fun returns `RateLimit-Reset` (Unix timestamp / seconds) instead of `Retry-After`. `preflight.py` and `ws_stream.py` parse `RateLimit-Reset` cleanly.
3. **Fresh EOA wallet referral lock (`POST /v1/account/referral`):** The `-10%` taker discount (`x0.9`) must be bound **once on a fresh wallet strictly BEFORE trade #1** — either via [predict.fun?ref=0FTJU](https://predict.fun?ref=0FTJU) or programmatically via `preflight.py --bind-ref` using your JWT. It cannot be applied retroactively after your first fill.
4. **Order book math & dry-run safety:** All scripts default to **read-only / paper mode** — no private key or live order placement is ever executed unless you wire your own strategy signer.

---

## Quick Start (2 Minutes)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### 1. Run the 4-Venue 5m Bot EV & Break-Even Calculator (no API key needed)
```bash
python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
```

### 2. Run API Preflight (checks REST latency, `RateLimit-Reset`, WS `permessage-deflate`)
```bash
python3 preflight.py
```

### 3. Optional: Bind `-10%` Taker Discount on a Fresh Bot Wallet (BEFORE Trade #1)
Set `PREDICT_JWT` and `PREDICT_REFERRAL_CODE` in `.env` (default example `0FTJU`, or replace with your own / leave blank to skip), then run explicitly:
```bash
python3 preflight.py --bind-ref
```

### 4. Stream Live Order Books with RFC 7692 Deflate Fix (Paper Mode)
```bash
python3 ws_stream.py --market-id 1
```

---

## Use with AI Coding Agents (Claude Code, Codex, Cursor, Windsurf, Antigravity)

This repo ships native agent metadata so coding assistants avoid day-one Predict.fun API bugs automatically:

- **Agent Skills (`skills.sh` / Open Agent Skills standard):**
  ```bash
  npx skills add polybotindex/predict-fun-5m-btc-bot-starter
  ```
  Installs both [`skills/predict-fun-5m-bot/SKILL.md`](skills/predict-fun-5m-bot/SKILL.md) (Predict.fun API/WS/EV engineering) and [`skills/polymarket-5m-alternative/SKILL.md`](skills/polymarket-5m-alternative/SKILL.md) (Polymarket 50ms & 2.50% fee migration guide). [`AGENTS.md`](AGENTS.md) is auto-loaded when opening this repo in Cursor, Claude Code, or Codex.
- **Context7 Docs:** [`context7.json`](context7.json) indexes [`docs/predict-fun-5m-bot-guide.md`](docs/predict-fun-5m-bot-guide.md) (WS 400 deflate fixes for Python `websockets`, `aiohttp`, Node `ws`, Go; `RateLimit-Reset`; 4-venue EV math).
- **Zero-Dependency Local MCP Server (`mcp/server.py`):** stdlib-only JSON-RPC 2.0 stdio server exposing `calculate_5m_bot_ev`, `get_predict_fun_api_gotchas`, and `get_fresh_wallet_checklist`:
  ```json
  {
    "mcpServers": {
      "predict-fun-5m-ev": {
        "command": "python3",
        "args": ["/absolute/path/to/predict-fun-5m-btc-bot-starter/mcp/server.py"]
      }
    }
  }
  ```

---

## Predict.fun Referral Code & Fee Discount (`0FTJU`)

Per official Predict.fun docs ([`docs.predict.fun/the-basics/predict-fees-and-limits`](https://docs.predict.fun/the-basics/predict-fees-and-limits) and [`docs.predict.fun/knowledge-base/invites`](https://docs.predict.fun/knowledge-base/invites), verified `2026-12-30`):
- **Maker fee:** `0.00%` + `25%–30%` automatic in-tx maker rebates from `$0` volume.
- **Taker fee formula:** `TakerFee = Shares × rateBps × min(p, 1 - p)` (`0.018%–2.00%` of notional).
- **With referral code `0FTJU`** ([predict.fun?ref=0FTJU](https://predict.fun?ref=0FTJU)): multiplies variable taker fees by **`×0.9` (`-10%` fee discount**, cutting the `$0.50` cap from `2.00%` to `1.80%` — direct fee discount, not cashback).
- **API bots:** bind once on a fresh wallet strictly before trade #1 via `POST /v1/account/referral` with `{"data": {"referralCode": "0FTJU"}}` (or run `python3 preflight.py --bind-ref`).
- **Disclosure:** `0FTJU` is PolyBotIndex's referral code — it cuts your taker fees by `10%` at zero extra cost and pays PolyBotIndex a `10%` fee share + `10%` Predict Points. You can swap or clear `PREDICT_REFERRAL_CODE` in `.env` at any time.

---

## Disclosure & Security

- **100% open, auditable code:** zero obfuscation, zero hidden telemetry, zero hardcoded private keys.
- **Referral transparency:** `.env.example` includes `PREDICT_REFERRAL_CODE=0FTJU` (PolyBotIndex's verified referral code). Using it grants your fresh bot wallet the official Predict.fun `-10%` taker fee multiplier (`x0.9`) at zero extra cost and pays PolyBotIndex a standard platform fee share. You can change or clear `PREDICT_REFERRAL_CODE` at any time; `preflight.py` only calls `POST /v1/account/referral` when you explicitly pass `--bind-ref`.
- **Not financial advice.** Always verify live fee schedules in official [Predict.fun Docs](https://docs.predict.fun/) before deploying capital.

## License
MIT
