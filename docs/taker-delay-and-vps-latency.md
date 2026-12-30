# Predict.fun Speed Bump (Taker Delay), Post-Only Bypass & VPS Region

> Verified against [dev.predict.fun/predict/trading/place-orders#speed-bump](https://dev.predict.fun/predict/trading/place-orders#speed-bump), [dev.predict.fun/predict/trading/market-making](https://dev.predict.fun/predict/trading/market-making), [dev.predict.fun/faqs](https://dev.predict.fun/faqs), and live DNS/API responses on 2026-12-30.

Short-round bots on Predict.fun (5m BTC/ETH, 15m US equities) face two separate latency budgets: the exchange's **speed bump** on taking orders and your network **round-trip time** to Predict.fun's servers. Optimizing one without the other wastes edge.

---

## 1. How the speed bump (`market.speedBump`) works

On markets where a speed bump is configured (for example, live up/down rounds commonly carry `delayMs: 250`, typically in the **150–250 ms** band when enabled), Predict.fun holds incoming orders for a delay before releasing them to the matching engine. While waiting, an order cannot match.

**What waits vs what bypasses the delay:**

| Action | Held by speed bump? | Notes |
|---|---|---|
| `IOC` / `FOK` order | **Yes** | Waits full delay; makers can pull quotes during the window |
| Normal `GTD` (`isPostOnly: false`) | **Yes** | Held even if priced passively |
| **Post-only `GTD` (`isPostOnly: true`)** | **No** | Enters the book immediately; rejected (`REJECTED_POST_ONLY`) if it would cross |
| **Remove order (`POST /v2/orders/remove`)** | **No** | Never delayed — unless the order is removal-locked (`isRemovalLocked: true`) |

### Exact `speedBump` object on `GET /v1/markets/{id}`

`market.speedBump` is `null` when disabled, or:

```json
{
  "delayMs": 250,
  "liveDelayMs": null,
  "liveFrom": null,
  "isRemovalLocked": false
}
```

| Field | Meaning |
|---|---|
| `delayMs` | Hold duration in ms (applies until `liveFrom`, or always when `liveDelayMs` is `null`) |
| `liveDelayMs` | Hold duration in ms once the event goes live (`liveFrom`), replacing `delayMs` |
| `liveFrom` | Timestamp when `liveDelayMs` starts applying, or `null` |
| `isRemovalLocked` | If `true`, non-post-only orders cannot be removed before `removalLockedUntil` |

**Removal-lock trap:** when `isRemovalLocked` is `true`, read `removalLockedUntil` directly from the `201` order response (or `GET /v2/orders/{hash}`) — its duration is independent of `delayMs`. Post-only `GTD` orders never lock removal (`removalLockedUntil: null`).

In this repo, `client.detect_contract(market)` exposes `prof.speed_bump_ms`, and `round_lifecycle.RoundTracker` includes `speed_bump_ms` on every round object.

---

## 2. Bypassing the speed bump with post-only `GTD`

For strategies that can join the top of book or quote inside the spread instead of crossing it, sending a **post-only `GTD`** order gives you three simultaneous wins:

1. **0 ms exchange speed bump** — lands on the book immediately.
2. **0% maker fee** (`makerFeeBps = 0` on every market today vs `180–200 bps` taker rate) + zero extra `maxFee` collateral lock.
3. **Zero accidental taker fills** — if the book moved while your request was in flight and your limit would cross any resting order (even your own), the engine rejects it immediately (`orderNotAccepted` with `reason: "rejectedPostOnly"`, `statusReason: "REJECTED_POST_ONLY"`) instead of charging a taker fee.

Also note `tradingStatus == "MATCHING_NOT_ENABLED"`: while a market is staging before `OPEN`, **only** post-only `GTD` orders are accepted (`IOC`/`FOK` fail with `create_order_market_orders_disabled`, non-post-only `GTD` with `create_order_trading_disabled`).

### The 2-minute GTD rule on 5m rounds

Predict.fun enforces a minimum `GTD` expiration of **≥ 2 minutes** (and ≤ 30 days) in the future. Inside the last 2 minutes of a 5m round you cannot rely on GTD auto-expiry before `endsAt`. Handle it cleanly:

```python
from datetime import datetime, timedelta, timezone
from client import PredictClient

client = PredictClient()  # uses PREDICT_API_KEY for mainnet, keyless testnet otherwise
prof = client.detect_contract(market_id)

# Decide execution mode based on remaining round time and speed bump
seconds_left = round_obj.ends_at_ts - now_ts

if seconds_left > 20 and strategy_can_make:
    # Post-only GTD bypasses speedBump.delayMs and pays 0 maker fee.
    # Always set expiration >= now + 125s to satisfy the >= 2 min rule,
    # then actively cancel via POST /v2/orders/remove before no_new_entries_after.
    order_opts = {
        "timeInForce": "GTD",
        "isPostOnly": True,
        "selfTradePrevention": "CANCEL_MAKER",
        "expiresAt": datetime.now(timezone.utc) + timedelta(seconds=150),
    }
else:
    # Late-round crossing fill: use IOC/FOK, budget for taker fee + prof.speed_bump_ms.
    order_opts = {
        "timeInForce": "IOC",
        "selfTradePrevention": "CANCEL_MAKER",
        "slippageBps": 50,
        "isMinAmountOut": True,
    }
```

Remember to pair resting `GTD` orders with `PredictWS(..., on_disconnect=[gw.on_disconnect])` so a WebSocket drop triggers `POST /v2/orders/remove` automatically (removals are free and never hit the speed bump).

---

## 3. Real server location & choosing a VPS region

Per the official FAQ ([dev.predict.fun/faqs#where-are-your-servers](https://dev.predict.fun/faqs#where-are-your-servers)):

> **"In AWS `ap-northeast-1` (Tokyo). It is also the closest region that is not geo-restricted."**

Live network routing (verified 2026-12-30):
- **WebSocket (`wss://ws.predict.fun/ws`):** resolves directly to an **AWS ELB in `ap-northeast-1`** (`*.ap-northeast-1.elb.amazonaws.com`) — no Cloudflare proxy hop.
- **REST (`https://api.predict.fun`):** fronted by Cloudflare edge (`cf-cache-status: DYNAMIC`) routing to the `ap-northeast-1` origin.

### Practical VPS placement guide

| Region | Typical RTT to `ap-northeast-1` | Verdict for 5m / 15m bots |
|---|---|---|
| **AWS Tokyo (`ap-northeast-1`)** | **~1–3 ms** (WS direct to ELB) | **Best.** Same region as matching engine; non-geo-restricted per Predict.fun FAQ |
| Other Tokyo DCs (GCP `asia-northeast1`, Vultr/Linode Tokyo) | ~3–8 ms | Strong budget alternative if peering to AWS Tokyo is clean |
| AWS Osaka (`ap-northeast-3`) / Seoul (`ap-northeast-2`) | ~10–35 ms | Acceptable fallback for non-HFT directional bots |
| Singapore (`ap-southeast-1`) | ~65–75 ms | Noticeable lag on top of a 250 ms speed bump; verify current ToS eligibility |
| US East (`us-east-1`) / EU (`eu-central-1`) | ~150–240 ms | **Avoid** for latency-sensitive 5m bots (and restricted jurisdictions receive `403 forbidden` on order placement) |

Always check Predict.fun's current Terms of Service for jurisdiction eligibility before provisioning a VPS.

### Measure real latency from your box

Run `preflight.py` directly on your candidate VPS to measure both REST and WebSocket handshake latency (plus confirm `permessage-deflate` negotiation):

```bash
python3 preflight.py
# [OK] REST https://api.predict.fun/v1/markets -> 3 markets in 18 ms | ...
# [OK] WS wss://ws.predict.fun/ws handshake 14 ms, negotiated: permessage-deflate; ...
```

### Latency hygiene that matters as much as region

1. **Keep `permessage-deflate` enabled on WS** — `predictOrderbook/{id}` sends full-book snapshots; compression cuts wire payload dramatically and prevents the upcoming HTTP 400 rejection.
2. **Use `predictTopOfBook/{id}`** instead of `predictOrderbook/{id}` for secondary markets where you only track best bid/ask.
3. **Reuse HTTP/2 keep-alive connections** for REST order posts and removals (avoid fresh TLS handshakes per order).
4. **Watch `ws` `system`/`reconnect` notices** — Predict.fun sends `graceMs` before draining a server (`1001`); open a replacement socket immediately instead of waiting for disconnect.

---

## Related guides

- [api-key-and-auth.md](api-key-and-auth.md) — API key setup, EOA vs Predict Account JWT auth, and `POST /v1/account/referral`
- [fees-and-existing-wallet-discount.md](fees-and-existing-wallet-discount.md) — PREDICT vs LEGACY fee formulas, `fee-estimate`, and −10% taker discount
- [predict-fun-5m-bot-guide.md](predict-fun-5m-bot-guide.md) — full REST, WebSocket, and short-round lifecycle reference
