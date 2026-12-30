#!/usr/bin/env python3
"""Predict.fun bot day-1 preflight: REST + rate-limit headers, WS permessage-deflate, protocol routing, risk mode,
and ONE optional, explicit referral step.

    python3 preflight.py                 # checks only, never binds anything
    python3 preflight.py --bind-ref      # opt-in: asks for confirmation, then binds REF_CODE if none is set yet
    python3 preflight.py --bind-ref --yes  # non-interactive opt-in (CI / scripts)

Referral disclosure: .env.example ships REF_CODE=0FTJU, the maintainers' (PolyBotIndex) Predict.fun code. Binding
any valid code once on a wallet with no referrer set yet lowers its future taker rate by 10%; the referrer earns a share of fees.
Set `REF_CODE=` (empty) to remove the step entirely. Nothing is ever sent without --bind-ref + your confirmation,
and referral codes are never attached to orders.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from client import PredictAPIError, PredictClient, load_dotenv_if_present, resolve_network
from risk import RiskConfig


def ref_code() -> str:
    return (os.getenv("REF_CODE") if os.getenv("REF_CODE") is not None
            else os.getenv("PREDICT_REFERRAL_CODE", "")).strip()


def check_rest(client: PredictClient) -> bool:
    t0 = time.perf_counter()
    try:
        markets = client.get_markets(first=3)
        ms = (time.perf_counter() - t0) * 1000
        b = client.budget
        print(f"[OK]   REST {client.base_url}/v1/markets -> {len(markets)} markets in {ms:.0f} ms | "
              f"RateLimit remaining={b.remaining}/{b.limit} reset={b.reset_s}s policy={b.policy or '-'}")
        if markets:
            prof = client.detect_contract(markets[0])
            print(f"[OK]   protocol routing: market {prof.market_id} -> {prof.protocol} (orders {prof.order_endpoint}, "
                  f"fee model {prof.fee_model}, {prof.fee_rate_bps} bps)")
        return True
    except PredictAPIError as exc:
        if exc.status == 401:
            print("[INFO] REST 401: mainnet needs PREDICT_API_KEY in .env (or use PREDICT_NETWORK=testnet)")
        else:
            print(f"[ERR]  REST: {exc}")
        return False


async def check_ws(url: str, api_key: str) -> bool:
    try:
        from ws_stream import negotiated_extensions, ws_connect
    except ImportError:
        print("[WARN] `websockets` not installed -> pip install -r requirements.txt")
        return False
    t0 = time.perf_counter()
    try:
        async with ws_connect(url, {"x-api-key": api_key} if api_key else {}) as ws:
            ext = negotiated_extensions(ws)
            ms = (time.perf_counter() - t0) * 1000
            if "permessage-deflate" in ext:
                print(f"[OK]   WS {url} handshake {ms:.0f} ms, negotiated: {ext}")
                return True
            print(f"[ERR]  WS connected but permessage-deflate NOT negotiated ({ext!r}) — will be refused with 400")
            return False
    except Exception as exc:
        msg = str(exc)
        if "401" in msg or "403" in msg:
            print(f"[INFO] WS reached auth gate ({msg}) -> add PREDICT_API_KEY")
            return True
        print(f"[ERR]  WS handshake failed: {exc}")
        return False


def referral_step(client: PredictClient, bind: bool, assume_yes: bool) -> None:
    code = ref_code()
    if not code:
        print("[SKIP] referral step disabled (REF_CODE is empty).")
        return
    if not bind:
        print(f"[INFO] optional: REF_CODE={code} can be bound once on any wallet with no referral code set yet "
              f"(-10% future taker rate). Run `python3 preflight.py --bind-ref` to opt in, or set REF_CODE= to hide this.")
        return
    if not client.jwt:
        print("[ERR]  --bind-ref needs PREDICT_JWT (wallet JWT from /v1/auth) in .env")
        return
    print(f"About to call POST {client.base_url}/v1/account/referral with code {code!r}.")
    print("This is permanent for this wallet (works once if no referral code is set yet; applies to future fills).")
    if not assume_yes:
        if not sys.stdin.isatty():
            print("[SKIP] non-interactive shell: re-run with --yes to confirm")
            return
        if input("Type 'bind' to confirm: ").strip().lower() != "bind":
            print("[SKIP] not confirmed")
            return
    client.allow_writes = True
    try:
        res = client.request("POST", "/v1/account/referral", body={"data": {"referralCode": code}}, auth=True)
        print(f"[OK]   referral bound: {res}")
    except PredictAPIError as exc:
        print(f"[ERR]  referral bind failed: {exc}")
    finally:
        client.allow_writes = False


def main() -> None:
    load_dotenv_if_present()
    ap = argparse.ArgumentParser(description="Predict.fun bot preflight")
    ap.add_argument("--bind-ref", action="store_true", help="opt-in: bind REF_CODE once if wallet has no referrer yet (asks first)")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt for --bind-ref")
    ap.add_argument("--skip-ws", action="store_true")
    a = ap.parse_args()

    net = resolve_network()
    client = PredictClient(logger=lambda m: print("       " + m))
    print(f"Predict.fun bot preflight | network={net['name']} | REST={client.base_url} | WS={net['ws']} | "
          f"API key={'set' if client.api_key else 'none'}")
    rest_ok = check_rest(client)
    ws_ok = True if a.skip_ws else asyncio.run(check_ws(net["ws"], client.api_key))
    cfg = RiskConfig.from_env()
    print(f"[OK]   risk mode: {'DRY-RUN (paper)' if cfg.dry_run else 'LIVE (LIVE_TRADING=1)'} | max order "
          f"${cfg.max_order_usd:g} | max position ${cfg.max_position_usd:g} | daily loss ${cfg.max_daily_loss_usd:g}")
    referral_step(client, a.bind_ref, a.yes)
    sys.exit(0 if (rest_ok and ws_ok) else 1)


if __name__ == "__main__":
    main()
