#!/usr/bin/env python3
"""Predict.fun 5m Bot Day-1 Preflight & Opt-In Referral Binder.

Checks:
  1. REST connectivity, latency, and `RateLimit-Reset` header handling (Predict.fun omits `Retry-After` on 429).
  2. WebSocket handshake with RFC 7692 `permessage-deflate` (fixes silent HTTP 400).
  3. Opt-in `--bind-ref`: binds `PREDICT_REFERRAL_CODE` on a fresh wallet BEFORE trade #1 via POST /v1/account/referral.

Usage:
    python3 preflight.py
    python3 preflight.py --bind-ref
"""

import argparse
import asyncio
import os
import sys
import time
from typing import Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import requests


API_BASE = os.getenv("PREDICT_API_BASE", "https://api.predict.fun").rstrip("/")
WS_URL = os.getenv("PREDICT_WS_URL", "wss://ws.predict.fun/ws")
API_KEY = os.getenv("PREDICT_API_KEY", "").strip()
JWT = os.getenv("PREDICT_JWT", "").strip()
REF_CODE = os.getenv("PREDICT_REFERRAL_CODE", "").strip()


def build_headers(include_auth: bool = False) -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "predict-5m-bot-starter/1.0"}
    if API_KEY:
        headers["x-api-key"] = API_KEY
    if include_auth and JWT:
        headers["Authorization"] = f"Bearer {JWT}"
    return headers


def parse_rate_limit_wait(resp: requests.Response) -> float:
    """Predict.fun omits Retry-After on HTTP 429; parse RateLimit-Reset instead."""
    reset = resp.headers.get("RateLimit-Reset") or resp.headers.get("X-RateLimit-Reset")
    if reset:
        try:
            val = float(reset)
            return max(1.0, val - time.time()) if val > 1_000_000_000 else max(1.0, val)
        except ValueError:
            pass
    return 5.0


def check_rest() -> bool:
    url = f"{API_BASE}/v1/markets?first=5"
    t0 = time.perf_counter()
    try:
        resp = requests.get(url, headers=build_headers(), timeout=10)
        ms = (time.perf_counter() - t0) * 1000
        if resp.status_code == 429:
            wait_s = parse_rate_limit_wait(resp)
            print(f"[WARN] REST HTTP 429 ({ms:.0f} ms) — RateLimit-Reset backoff: {wait_s:.1f}s")
            return False
        if resp.status_code == 401 and not API_KEY:
            print(f"[INFO] REST returned HTTP 401 ({ms:.0f} ms) — Mainnet requires PREDICT_API_KEY in .env (expected without key)")
            return True
        print(f"[OK]   REST GET /v1/markets -> HTTP {resp.status_code} in {ms:.0f} ms")
        return resp.status_code < 400
    except Exception as exc:
        print(f"[ERR]  REST check failed: {exc}")
        return False


async def check_ws_deflate() -> bool:
    try:
        import websockets
    except ImportError:
        print("[WARN] `websockets` not installed — run `pip install -r requirements.txt` to test WS deflate.")
        return False

    ws_target = f"{WS_URL}?apiKey={API_KEY}" if API_KEY else WS_URL
    t0 = time.perf_counter()
    try:
        async with websockets.connect(ws_target, compression="deflate", open_timeout=10) as ws:
            ms = (time.perf_counter() - t0) * 1000
            await ws.close()
            print(f"[OK]   WS handshake (RFC 7692 permessage-deflate) connected in {ms:.0f} ms")
            return True
    except Exception as exc:
        msg = str(exc)
        if "401" in msg or "403" in msg:
            print(f"[INFO] WS deflate upgrade reached auth gate ({msg}) — add PREDICT_API_KEY in .env")
            return True
        print(f"[ERR]  WS handshake failed: {exc}")
        return False


def bind_referral(code: Optional[str]) -> bool:
    target_code = (code or REF_CODE).strip()
    if not target_code:
        print("[SKIP] No referral code provided (--code or PREDICT_REFERRAL_CODE in .env).")
        return False
    if not JWT:
        print("[ERR]  Cannot bind referral: PREDICT_JWT is missing in .env.")
        print("       Obtain a JWT via Predict.fun /v1/auth for your fresh EOA wallet first.")
        return False

    url = f"{API_BASE}/v1/account/referral"
    payload = {"data": {"referralCode": target_code}}
    print(f"[INFO] Calling POST /v1/account/referral with code={target_code!r} (fresh wallets before trade #1 only)...")
    try:
        resp = requests.post(url, json=payload, headers=build_headers(include_auth=True), timeout=10)
        if resp.status_code == 429:
            wait_s = parse_rate_limit_wait(resp)
            print(f"[WARN] HTTP 429 — retry after {wait_s:.1f}s (RateLimit-Reset)")
            return False
        print(f"[RESP] HTTP {resp.status_code}: {resp.text[:300]}")
        return 200 <= resp.status_code < 300
    except Exception as exc:
        print(f"[ERR]  Referral bind failed: {exc}")
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Predict.fun 5m Bot Day-1 Preflight")
    parser.add_argument("--bind-ref", action="store_true", help="Opt-in: bind PREDICT_REFERRAL_CODE via POST /v1/account/referral before trade #1")
    parser.add_argument("--code", type=str, default=None, help="Override referral code for --bind-ref")
    args = parser.parse_args()

    print(f"Predict.fun Bot Preflight | REST={API_BASE} | WS={WS_URL}")
    rest_ok = check_rest()
    ws_ok = asyncio.run(check_ws_deflate())

    if args.bind_ref:
        bind_referral(args.code)
    else:
        print("[INFO] Dry preflight complete. To bind a -10% taker referral on a fresh wallet, run: python3 preflight.py --bind-ref")

    sys.exit(0 if (rest_ok and ws_ok) else 1)


if __name__ == "__main__":
    main()
