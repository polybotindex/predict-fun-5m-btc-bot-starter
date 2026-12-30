# Predict.fun API Key, JWT Auth & Referral Binding

> Verified against [dev.predict.fun/trading/authentication](https://dev.predict.fun/trading/authentication), [dev.predict.fun/api/account/set-a-referral](https://dev.predict.fun/api/account/set-a-referral), and the live API on 2026-12-30.

Predict.fun uses two credentials:

| Credential | Header | Required for | Lifetime |
|---|---|---|---|
| API key | `x-api-key: <key>` | Every mainnet REST call and WS handshake (`?apiKey=` also accepted on WS) | Until revoked |
| Wallet JWT | `Authorization: Bearer <jwt>` | Wallet-scoped routes: orders, cancels, `fee-estimate`, `GET /v1/account`, `POST /v1/account/referral`, WS `predictWalletEvents/{jwt}` | **24 hours** |

Testnet (`https://api-testnet.predict.fun`, `wss://ws-testnet.predict.fun/ws`) needs **no API key** — omit the `x-api-key` header there, because testnet still rejects an invalid key.

---

## 1. Getting a mainnet API key

1. Open the developer console at **[developers.predict.fun](https://developers.predict.fun)** and create an app + API key.
2. Put it in `.env` as `PREDICT_API_KEY=...`. In this repo, `client.resolve_network()` automatically picks mainnet when `PREDICT_API_KEY` is set and falls back to keyless testnet otherwise.

**Rate-limit gotcha:** all keys created under the same app **share** the app's REST rate limits (500 req/min on trading routes + 40 req/s on order POSTs, 250 req/min on general routes, 120 req/min on `/v1/search`). Minting additional keys in the same app does not raise your quota.

---

## 2. Getting a wallet JWT (`GET /v1/auth/message` → `POST /v1/auth`)

The login flow has three steps:

1. Call `GET /v1/auth/message` (with `x-api-key` on mainnet) → read `data.message`.
2. Sign `message` within **10 minutes** (the message ends with a timestamp; stale messages are rejected).
3. Submit `{"signer", "message", "signature"}` to `POST /v1/auth` → read `data.token` (valid **24 hours**; expired/revoked tokens fail with `invalid_credentials`).

### Option A — Regular wallet (EOA)

Sign `message` as a standard EIP-191 personal message. `signer` is the checksummed EOA address.

```python
import os
import requests
from eth_account import Account
from eth_account.messages import encode_defunct

API_URL = "https://api.predict.fun"
API_KEY = os.environ["PREDICT_API_KEY"]
wallet = Account.from_key(os.environ["WALLET_PRIVATE_KEY"])

# 1. Fetch timestamped login message (valid 10 minutes)
msg = requests.get(
    f"{API_URL}/v1/auth/message",
    headers={"x-api-key": API_KEY},
    timeout=10,
).json()["data"]["message"]

# 2. Sign with EIP-191 personal_sign
sig = wallet.sign_message(encode_defunct(text=msg)).signature.to_0x_hex()

# 3. Exchange signature for a 24h JWT
resp = requests.post(
    f"{API_URL}/v1/auth",
    headers={"x-api-key": API_KEY},
    json={"signer": wallet.address, "message": msg, "signature": sig},
    timeout=10,
)
resp.raise_for_status()
jwt = resp.json()["data"]["token"]
```

### Option B — Predict Account (web-app smart wallet)

If your funds sit in the smart wallet created by the Predict.fun web app:

- `signer` **must** be your **Predict Account address** from [predict.fun/portfolio](https://predict.fun/portfolio) (your proxy/funder address — **not** the Privy EOA address and **not** the Smart Routing / Global Deposit Address).
- Export the signing key of its Privy wallet from [predict.fun/account/settings](https://predict.fun/account/settings).
- You **must** sign using the Predict Account signature format (`signPredictAccountMessage` in `predict-sdk` / `@predictdotfun/sdk`). A plain EIP-191 signature is rejected.

```python
import os
import requests
from predict_sdk import ChainId, OrderBuilder, OrderBuilderOptions

API_URL = "https://api.predict.fun"
API_KEY = os.environ["PREDICT_API_KEY"]
PREDICT_ACCOUNT = os.environ["PREDICT_ACCOUNT_ADDRESS"]  # from predict.fun/portfolio

builder = OrderBuilder.make(
    ChainId.BNB_MAINNET,
    os.environ["PRIVY_WALLET_PRIVATE_KEY"],               # from predict.fun/account/settings
    OrderBuilderOptions(predict_account=PREDICT_ACCOUNT),
)

msg = requests.get(
    f"{API_URL}/v1/auth/message",
    headers={"x-api-key": API_KEY},
    timeout=10,
).json()["data"]["message"]

sig = builder.sign_predict_account_message(msg)

resp = requests.post(
    f"{API_URL}/v1/auth",
    headers={"x-api-key": API_KEY},
    json={"signer": PREDICT_ACCOUNT, "message": msg, "signature": sig},
    timeout=10,
)
resp.raise_for_status()
jwt = resp.json()["data"]["token"]
```

---

## 3. Binding a referral code (`POST /v1/account/referral`) — fresh or existing wallets

Official API behavior (`dev.predict.fun/api/account/set-a-referral`):

> **"Set a referral code if not already set."**

This applies to **both**:
- **Brand-new bot wallets** before trade #1, **and**
- **Already-active wallets** that have trade history and USDT approvals, as long as no referral code has been set on the wallet yet.

You do **not** need to migrate funds or re-approve USDT on a new address just to activate the −10% taker discount. Binding is permanent (an existing referrer cannot be overwritten) and lowers the taker rate on **all future fills**.

### Direct `curl` call

```bash
curl -X POST https://api.predict.fun/v1/account/referral \
  -H "Content-Type: application/json" \
  -H "x-api-key: $PREDICT_API_KEY" \
  -H "Authorization: Bearer $PREDICT_JWT" \
  -d '{"data": {"referralCode": "0FTJU"}}'
```

- `data.referralCode` is a 5-character code. A valid first-time bind returns `HTTP 201` with `{"success": true}`.
- **Disclosure:** `0FTJU` is the maintainers' (PolyBotIndex) Predict.fun referral code (−10% taker rate for your wallet, fee share for the maintainers). Any valid 5-character code applies the same −10% taker discount.

### Using this repo's opt-in helper

`preflight.py` never binds a referral code silently. To run it interactively with a confirmation prompt:

```bash
# 1. Verify REST, rate-limit headers, protocol detection, and WS permessage-deflate (read-only)
python3 preflight.py

# 2. Optional: bind REF_CODE from .env once (asks you to type 'bind' to confirm)
python3 preflight.py --bind-ref
```

Set `REF_CODE=` (empty) in `.env` to disable the optional step completely.

### Verify your active taker rate

Check that your discount is active by calling `GET /v2/orders/fee-estimate` with your JWT — `data.takerFeeBps` will show `180` instead of `200` on a 200 bps market (see [fees-and-existing-wallet-discount.md](fees-and-existing-wallet-discount.md)).

---

## 4. Common authentication errors

| Symptom | Cause | Fix |
|---|---|---|
| `401` on mainnet public endpoints | Missing or invalid `x-api-key` | Pass `x-api-key` from [developers.predict.fun](https://developers.predict.fun) |
| `401` on testnet | Sent an invalid `x-api-key` header | Omit `x-api-key` completely on testnet |
| `invalid_credentials` | JWT expired (> 24 h), revoked, or auth message > 10 min old | Re-run `GET /v1/auth/message` → sign → `POST /v1/auth` |
| Signature rejected for Predict Account | Signed with plain EIP-191 or passed Privy EOA as `signer` | Use `signPredictAccountMessage` and set `signer` to the Predict Account address from `/portfolio` |
| `"The signer is not the owner of the Predict account"` | Privy key doesn't own that account or account wasn't initialized in the web app | Log in once in the web app and verify `/portfolio` address (not Smart Routing / Global Deposit Address) |
| `400` on `POST /v1/account/referral` | Wallet already has a referral code bound, or code length ≠ 5 | Referral is write-once; check `GET /v2/orders/fee-estimate` to see your active `takerFeeBps` |

---

## Related guides

- [fees-and-existing-wallet-discount.md](fees-and-existing-wallet-discount.md) — PREDICT vs LEGACY fee formulas, `fee-estimate`, and −10% taker savings math
- [taker-delay-and-vps-latency.md](taker-delay-and-vps-latency.md) — `speedBump` taker delay, post-only bypass, and AWS Tokyo (`ap-northeast-1`) VPS routing
- [predict-fun-5m-bot-guide.md](predict-fun-5m-bot-guide.md) — WebSocket `permessage-deflate`, 429 `RateLimit-Reset`, and short-round lifecycle
