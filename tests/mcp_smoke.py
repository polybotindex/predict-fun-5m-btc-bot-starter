#!/usr/bin/env python3
"""Stdio end-to-end check of mcp/server.py exactly as an MCP client (Claude Code / Cursor / Glama) talks to it.

    python3 tests/mcp_smoke.py          # offline fixtures (PREDICT_OFFLINE=1), CI-safe
    python3 tests/mcp_smoke.py --live   # live Predict.fun testnet
Exit code 0 = all checks passed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp" / "server.py"
EXPECTED_TOOLS = {"get_book", "get_round_schedule", "estimate_ev", "compare_venues", "get_fee_tape",
                  "calculate_5m_bot_ev", "get_predict_fun_api_gotchas", "get_fresh_wallet_checklist"}
WRITE_WORDS = ("place", "cancel", "submit", "sign", "redeem", "transfer", "withdraw", "bind", "post_order")


def run_session(messages: List[Dict[str, Any]], live: bool = False, timeout: float = 90.0) -> List[Dict[str, Any]]:
    env = dict(os.environ)
    env.pop("PREDICT_API_KEY", None)
    env.pop("PREDICT_JWT", None)
    env["PREDICT_NETWORK"] = "testnet"
    if live:
        env.pop("PREDICT_OFFLINE", None)
    else:
        env["PREDICT_OFFLINE"] = "1"
    stdin = "".join(json.dumps(m) + "\n" for m in messages) + "this is not json\n"
    proc = subprocess.run([sys.executable, str(SERVER)], input=stdin, capture_output=True, text=True,
                          timeout=timeout, env=env, cwd=str(ROOT))
    if proc.returncode != 0:
        raise AssertionError(f"server exited {proc.returncode}: {proc.stderr[-2000:]}")
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    return [json.loads(l) for l in lines]  # every stdout line must be JSON-RPC


def call(i: int, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def main(live: bool = False) -> int:
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        call(3, "estimate_ev", {"price": 0.5, "prob": 0.55, "size": 100}),
        call(4, "compare_venues", {"market": "btc-5m", "price": 0.5, "prob": 0.52}),
        call(5, "get_round_schedule", {"targets": ["btc-5m", "nvda-15m", "btc-1h"], "rounds": 2}),
        call(6, "get_book", {"market_id": 437, "depth": 3}),
        call(7, "get_fee_tape", {}),
        call(8, "calculate_5m_bot_ev", {"clips_per_day": 200, "size_usd": 100, "price": 0.5}),
        call(9, "get_predict_fun_api_gotchas", {"client_stack": "python-aiohttp"}),
        call(10, "get_fresh_wallet_checklist", {}),
        call(11, "does_not_exist", {}),
        call(12, "estimate_ev", {"price": 1.5, "prob": 0.5, "size": 10}),
        {"jsonrpc": "2.0", "id": 13, "method": "ping"},
    ]
    out = run_session(msgs, live=live)
    by_id = {m.get("id"): m for m in out}
    checks: List[str] = []

    def ok(cond: bool, label: str) -> None:
        if not cond:
            raise AssertionError(f"FAIL: {label}")
        checks.append(label)

    ok(by_id[1]["result"]["protocolVersion"] == "2025-06-18", "initialize negotiates 2025-06-18")
    tools = by_id[2]["result"]["tools"]
    names = {t["name"] for t in tools}
    ok(names == EXPECTED_TOOLS, f"tools/list = {len(EXPECTED_TOOLS)} expected tools")
    ok(all(t["annotations"]["readOnlyHint"] and not t["annotations"]["destructiveHint"] for t in tools),
       "every tool annotated readOnlyHint=true, destructiveHint=false")
    ok(not any(w in n for n in names for w in WRITE_WORDS), "no write-sounding tool names")

    def payload(i: int) -> Dict[str, Any]:
        r = by_id[i]["result"]
        ok(r["isError"] is False, f"tool call id={i} succeeded")
        return json.loads(r["content"][0]["text"])

    ev = payload(3)
    ok(abs(ev["fee_usd"] - 1.0) < 1e-9 and ev["net_ev_usd"] > 0, "estimate_ev: $100 @0.50 PREDICT 200bps -> $1.00 fee")
    cv = payload(4)
    ok(cv["venues"][0]["venue"].startswith("Predict.fun PREDICT"), "compare_venues: cheapest row is Predict PREDICT")
    rs = payload(5)
    ok(len(rs["schedules"]) == 3 and rs["schedules"][2]["source"] in ("api", "computed"), "get_round_schedule: 3 targets")
    bk = payload(6)
    ok(bk["contract"]["protocol"] == "LEGACY" and bk["yes_book"]["best_bid"] is not None,
       "get_book: market 437 detected LEGACY with a live book")
    ft = payload(7)
    ok(ft["verified_count"] == 0 and len(ft["rows"]) >= 2 and all(r["deviation_bps_of_notional"] == 0 for r in ft["rows"]),
       "get_fee_tape: schema example rows match the model exactly")
    payload(8)
    gt = payload(9)
    ok("compress=15" in json.dumps(gt), "api gotchas: aiohttp compress=15 fix present")
    ck = payload(10)
    ok("0FTJU" not in json.dumps(ck), "fresh wallet checklist: no referral code pushed by default")
    ok(by_id[11]["error"]["code"] == -32602, "unknown tool -> JSON-RPC error -32602")
    ok(by_id[12]["result"]["isError"] is True, "invalid price -> isError result")
    ok(by_id[13]["result"] == {}, "ping")
    ok(any(m.get("error", {}).get("code") == -32700 for m in out), "garbage line -> -32700 parse error")
    ok(len(out) == 14, "13 requests + 1 parse error = 14 responses (notification answered with nothing)")
    print(f"MCP stdio E2E ({'live testnet' if live else 'offline fixtures'}): {len(checks)} checks passed")
    for c in checks:
        print(f"  ✓ {c}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(live="--live" in sys.argv))
