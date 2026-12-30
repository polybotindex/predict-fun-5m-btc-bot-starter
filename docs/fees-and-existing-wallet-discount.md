# Predict.fun Fees (PREDICT vs LEGACY) & Existing-Wallet −10% Taker Discount

> Verified against [dev.predict.fun/predict/trading/fees](https://dev.predict.fun/predict/trading/fees), [dev.predict.fun/legacy/trading/fees](https://dev.predict.fun/legacy/trading/fees), and [dev.predict.fun/api/account/set-a-referral](https://dev.predict.fun/api/account/set-a-referral) on 2026-12-30. Implemented in [`fee_ev.py`](../fee_ev.py).

Since 2026-12-17, Predict.fun runs **two protocols side by side** — **PREDICT** (all new markets, including 5m BTC/ETH and 15m US stock up/down rounds) and **LEGACY** (older markets until they resolve or migrate).

**Critical:** at the exact same `feeRateBps = 200`, a taker trade at `p = 0.50` costs **1.00% of notional on PREDICT** and **2.00% of notional on LEGACY** (a 2× difference). Always inspect `protocol` from `GET /v1/categories/{categorySlug}` (or `client.detect_contract(market)`) before modeling EV.

---

## 1. Exact fee formulas (PREDICT vs LEGACY)

| Property | PREDICT protocol (`POST /v2/orders`) | LEGACY protocol (`POST /v1/orders`) |
|---|---|---|
| Markets | New markets, incl. 5m/15m up/down rounds | Older markets not yet migrated |
| Taker fee formula | `rateBps / 10000 × (p × (1 − p))^feeExponent × shares` | `rateBps / 10000 × min(p, 1 − p) × shares` |
| Maker fee (`makerFeeBps`) | `0` on every market today (read per market; contract supports non-zero) | Always `0` |
| Buy (bid) settlement | Paid in **USDT on top** of spend (`collateral + fee`) | Taken in **outcome shares** (`fee / p` fewer shares received) |
| Sell (ask) settlement | Deducted from USDT proceeds | Deducted from USDT proceeds |
| Signed in EIP-712 order? | **No** (fee updates never invalidate resting orders) | **Yes** (`feeRateBps` cap ≤ 1000 bps; below effective rate → `create_order_fee_rate_too_low`) |
| Break-even win prob `q*` (taker) | `p + fee / shares` | `shares × p / (shares − fee / p)` |

Both contracts compute fees in wei and round down. On PREDICT, the `Exchange` caps fees at 10% of fill value.

### Worked comparison — $100 notional taker clip (`feeRateBps = 200`, `feeExponent = 1`)

| Price `p` | Shares (`$100 / p`) | PREDICT base (`200 bps`) | PREDICT −10% ref (`180 bps`) | LEGACY base (`200 bps`) | LEGACY −10% ref (`180 bps`) |
|---:|---:|---:|---:|---:|---:|
| `0.10` | `1,000.00` | `$1.80` (`1.80%`) | `$1.62` (`1.62%`) | `$2.00` (`2.00%`) | `$1.80` (`1.80%`) |
| `0.25` | `400.00` | `$1.50` (`1.50%`) | `$1.35` (`1.35%`) | `$2.00` (`2.00%`) | `$1.80` (`1.80%`) |
| `0.50` | `200.00` | **`$1.00` (`1.00%`)** | **`$0.90` (`0.90%`)** | `$2.00` (`2.00%`) | `$1.80` (`1.80%`) |
| `0.75` | `133.33` | `$0.50` (`0.50%`) | `$0.45` (`0.45%`) | `$0.67` (`0.67%`) | `$0.60` (`0.60%`) |
| `0.90` | `111.11` | `$0.20` (`0.20%`) | `$0.18` (`0.18%`) | `$0.22` (`0.22%`) | `$0.20` (`0.20%`) |

*Matches the official docs examples (100 shares @ 200 bps, exp 1): PREDICT `0.50 → 0.50 USDT`, `0.90 → 0.18 USDT`; LEGACY `0.50 → 1.00 USDT`, `0.99 → 0.02 USDT`.*

---

## 2. −10% taker discount on an existing wallet (no wallet switch required)

### Discount formula

With a referral code bound to your wallet, your taker rate is reduced by **10%**, rounded **up** to a whole basis point (`math.ceil(feeRateBps * 0.9)`):

- `200 bps → 180 bps`
- `150 bps → 135 bps`
- `125 bps → 113 bps` (rounded up)

### Works on existing unreferred wallets

`POST /v1/account/referral` is documented as: *"Set a referral code if not already set."*

If your bot is **already trading live** on an EOA or Predict Account that was never referred:
1. You do **not** need to deploy a new wallet, move USDT, or redo approvals.
2. Calling `POST /v1/account/referral` once on that existing wallet locks in the **−10% taker rate** for every future fill immediately.
3. Past volume is unaffected; once bound, the code is permanent and cannot be overwritten.

### Monthly fee savings on 5m / 15m taker bots (`p = 0.50`, PREDICT 200 bps, exp 1)

| Monthly taker volume | Base fee (`200 bps`, `1.00%`) | With −10% ref (`180 bps`, `0.90%`) | Net EV saved / month | Break-even `q*` drop |
|---:|---:|---:|---:|---:|
| `$100,000` | `$1,000` | `$900` | **`$100/mo`** | `0.5050 → 0.5045` |
| `$300,000` | `$3,000` | `$2,700` | **`$300/mo`** | `0.5050 → 0.5045` |
| `$600,000` (200 × `$100`/day) | `$6,000` | `$5,400` | **`$600/mo`** | `0.5050 → 0.5045` |

### Opt-in activation

```bash
# Option 1 — this repo's guarded helper (prompts for 'bind' confirmation; reads REF_CODE from .env)
python3 preflight.py --bind-ref

# Option 2 — direct API call (needs API key + wallet JWT)
curl -X POST https://api.predict.fun/v1/account/referral \
  -H "Content-Type: application/json" \
  -H "x-api-key: $PREDICT_API_KEY" \
  -H "Authorization: Bearer $PREDICT_JWT" \
  -d '{"data": {"referralCode": "0FTJU"}}'
```

> **Disclosure:** `0FTJU` is the maintainers' (PolyBotIndex) Predict.fun referral code (−10% taker fee for your wallet, fee share for the maintainers). Any valid 5-character code gives your wallet the same −10% taker discount; set `REF_CODE=` in `.env` to disable the helper step. Never bind a referral code silently and never attach one to order payloads.

---

## 3. Live rate check & collateral reservation (`GET /v2/orders/fee-estimate`)

Call `GET /v2/orders/fee-estimate` with your `x-api-key` and `Authorization: Bearer <jwt>` to confirm your exact effective `takerFeeBps` (with referral discount applied) and the USDT collateral an order will reserve:

```bash
curl "https://api.predict.fun/v2/orders/fee-estimate?positionId=<POS_ID>&side=BID&price=500000000000000000&shares=100000000000000000000&timeInForce=GTD" \
  -H "x-api-key: $PREDICT_API_KEY" \
  -H "Authorization: Bearer $PREDICT_JWT"
```

Response fields (amounts in wei, `10^18 = 1 USDT`):
- `takerFeeBps` / `makerFeeBps` — your effective rates on this market (e.g. `180` vs `200` after referral).
- `collateral` — `price × shares` before fees.
- `takerFee` / `makerFee` — expected fee if filled immediately vs resting.
- `maxFee` & `requiredCollateral` — what a **bid** actually reserves from your USDT balance/allowance (`0` for asks, whose fee is taken from proceeds).

**Capital-efficiency gotcha:** a non-post-only bid can fill at a lower price than its limit, where 1 USDT buys more shares. For `feeExponent = 1`, `maxFee` is bounded at the market's lowest quoted tick — so `requiredCollateral` locks noticeably **more** USDT than `collateral + takerFee`. A **post-only `GTD` bid** (`isPostOnly=true`) can only rest, so its `maxFee` uses `makerFeeBps` (`0` today) and reserves zero extra fee buffer.

---

## 4. Local fee & EV CLI + on-chain fee audit

Run the bundled stdlib calculator (`fee_ev.py`) before deploying any strategy:

```bash
# Compare Predict.fun PREDICT (base & -10% referral) vs LEGACY vs other venue models
python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210

# Single-trade EV check with referral discount
python3 fee_ev.py --ev --price 0.52 --prob 0.56 --size 50 --venue predict --protocol PREDICT --role taker --referral
```

To reconcile realized fees and rebates from live trading:
- `GET /v2/orders/matches` (API key) — settled matches on PREDICT markets.
- `GET /v2/account/activity` (JWT) — your wallet's `MATCH_SUCCESS` events with exact `collateralAmount` and `fee`.
- `GET /v1/maker-rebates?fee_in_collateral=true` and `GET /v1/referral-fees?fee_in_collateral=true` (JWT) — on-chain maker rebate and referral fee payouts.

---

## Related guides

- [api-key-and-auth.md](api-key-and-auth.md) — API key setup, EOA vs Predict Account JWT auth, and `POST /v1/account/referral`
- [taker-delay-and-vps-latency.md](taker-delay-and-vps-latency.md) — bypassing the `speedBump` taker delay with post-only `GTD` + AWS Tokyo VPS selection
- [predict-fun-5m-bot-guide.md](predict-fun-5m-bot-guide.md) — full REST, WebSocket, and short-round lifecycle reference
