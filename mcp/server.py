#!/usr/bin/env python3
"""Zero-dependency local MCP server (JSON-RPC 2.0 over stdio) for 5-minute prediction-market bots.

Exposes 3 read-only engineering tools to Claude Code, Cursor, Codex, Windsurf, and Antigravity:
  1. calculate_5m_bot_ev         — Exact 4-venue 30-day fee burn & net P&L (Predict.fun, Polymarket, Limitless, Opinion)
  2. get_predict_fun_api_gotchas — Verified Dec 2026 API/WS bug fixes (WS 400 permessage-deflate, 429 RateLimit-Reset, dual contracts)
  3. get_fresh_wallet_checklist  — Transparent pre-trade checklist & opt-in POST /v1/account/referral command (-10% taker x0.9)

Zero external dependencies (Python 3.9+ stdlib only), zero private keys, zero hidden network calls.

Example MCP config (Claude Desktop / Cursor / Claude Code):
{
  "mcpServers": {
    "predict-fun-5m-ev": {
      "command": "python3",
      "args": ["/path/to/predict-fun-5m-btc-bot-starter/mcp/server.py"]
    }
  }
}
"""

from __future__ import annotations

import json
import sys
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "predict-fun-5m-bot-ev", "version": "1.0.0"}
DEFAULT_REF_CODE = "0FTJU"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "calculate_5m_bot_ev",
        "description": (
            "Calculate exact 30-day taker fee burn, break-even edge, and net P&L for a 5-minute or 15-minute "
            "prediction-market trading bot across Predict.fun (with -10% API ref vs no code), Polymarket 5m short-crypto, "
            "Limitless COLLATERAL, and Opinion Trade ($0.25 floor)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "clips_per_day": {"type": "integer", "minimum": 1, "default": 200, "description": "Daily order count (max 288 5m windows/day)"},
                "size_usd": {"type": "number", "minimum": 1, "default": 100.0, "description": "Average order notional in USD"},
                "price": {"type": "number", "minimum": 0.01, "maximum": 0.99, "default": 0.50, "description": "Average entry share price p (0.01..0.99)"},
                "taker_share": {"type": "number", "minimum": 0.0, "maximum": 1.0, "default": 1.0, "description": "Fraction of taker fills (0.0..1.0; remainder = 0% maker)"},
                "edge_bps": {"type": "number", "default": 210.0, "description": "Gross pre-fee strategy edge in basis points (e.g. 210 = +2.10%)"},
            },
        },
    },
    {
        "name": "get_predict_fun_api_gotchas",
        "description": (
            "Return verified late-2026 Predict.fun, Polymarket, and Limitless API/WebSocket production bug fixes "
            "(wss://ws.predict.fun/ws HTTP 400 permessage-deflate by language, HTTP 429 RateLimit-Reset, LEGACY vs PREDICT contracts, Chainlink tie rule)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "client_stack": {
                    "type": "string",
                    "enum": ["all", "python-websockets", "python-aiohttp", "node-ws", "rust", "go"],
                    "default": "all",
                    "description": "Filter WebSocket RFC 7692 permessage-deflate fix for a specific stack.",
                }
            },
        },
    },
    {
        "name": "get_fresh_wallet_checklist",
        "description": (
            "Return the transparent pre-trade #1 fresh bot wallet checklist for Predict.fun, including the opt-in "
            "POST /v1/account/referral curl snippet that permanently cuts variable taker fees by 10% (x0.9)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "referral_code": {
                    "type": "string",
                    "default": DEFAULT_REF_CODE,
                    "description": "Referral code to insert in the opt-in curl template (defaults to verified -10% code 0FTJU; user may supply their own).",
                }
            },
        },
    },
]


def _calc_ev(args: dict[str, Any]) -> dict[str, Any]:
    clips = int(args.get("clips_per_day", 200))
    size = float(args.get("size_usd", 100.0))
    p = float(args.get("price", 0.50))
    taker_share = float(args.get("taker_share", 1.0))
    edge_bps = float(args.get("edge_bps", 210.0))

    if not (0.01 <= p <= 0.99):
        raise ValueError("price must be between 0.01 and 0.99")
    if not (0.0 <= taker_share <= 1.0):
        raise ValueError("taker_share must be between 0.0 and 1.0")

    fills_mo = clips * 30
    vol_mo = fills_mo * size
    taker_fills = fills_mo * taker_share
    taker_vol = vol_mo * taker_share
    gross_alpha = vol_mo * (edge_bps / 10_000.0)

    pf_rate_base = (0.02 * min(p, 1.0 - p)) / p
    pf_rate_ref = pf_rate_base * 0.9
    pm_rate = 0.05 * (1.0 - p)
    lim_rate = 0.05 * (1.0 - p)
    op_clip_fee = max(0.25, size * 0.01)

    pf_fee_base = taker_vol * pf_rate_base
    pf_fee_ref = taker_vol * pf_rate_ref
    pm_fee = taker_vol * pm_rate
    lim_fee = taker_vol * lim_rate
    op_fee = taker_fills * op_clip_fee

    return {
        "inputs": {
            "clips_per_day": clips,
            "size_usd": size,
            "price": p,
            "taker_share": taker_share,
            "edge_bps": edge_bps,
            "monthly_volume_usd": round(vol_mo, 2),
            "gross_alpha_usd": round(gross_alpha, 2),
        },
        "venues": [
            {
                "venue": f"Predict.fun (-10% API ref {DEFAULT_REF_CODE})",
                "effective_taker_pct": round(pf_rate_ref * 100.0, 4),
                "monthly_fee_usd": round(pf_fee_ref, 2),
                "monthly_net_pnl_usd": round(gross_alpha - pf_fee_ref, 2),
                "maker_rebates": "0% maker + 25%-30% auto in-tx USDT rebates from $0 vol + Venus yield",
            },
            {
                "venue": "Predict.fun (no referral code)",
                "effective_taker_pct": round(pf_rate_base * 100.0, 4),
                "monthly_fee_usd": round(pf_fee_base, 2),
                "monthly_net_pnl_usd": round(gross_alpha - pf_fee_base, 2),
                "note": f"Overpays ${round(pf_fee_base - pf_fee_ref, 2):,.2f}/mo (+11.1% extra taker drag forever)",
            },
            {
                "venue": "Polymarket (5m short-crypto 0.05 rate)",
                "effective_taker_pct": round(pm_rate * 100.0, 4),
                "monthly_fee_usd": round(pm_fee, 2),
                "monthly_net_pnl_usd": round(gross_alpha - pm_fee, 2),
                "maker_rebates": "0% maker; $0 rebates under $200k rolling 30d weighted volume",
            },
            {
                "venue": "Limitless Exchange (COLLATERAL 5%*(1-p))",
                "effective_taker_pct": round(lim_rate * 100.0, 4),
                "monthly_fee_usd": round(lim_fee, 2),
                "monthly_net_pnl_usd": round(gross_alpha - lim_fee, 2),
                "note": "Run 0% passive maker only (zero trader ref cut)",
            },
            {
                "venue": "Opinion Trade ($0.25 min taker floor)",
                "effective_taker_pct": round((op_clip_fee / size) * 100.0, 4),
                "monthly_fee_usd": round(op_fee, 2),
                "monthly_net_pnl_usd": round(gross_alpha - op_fee, 2),
                "note": "Hard $0.25 floor wrecks <$25 taker clips; 50% maker rebates (15 req/s REST cap)",
            },
        ],
        "savings_predict_ref_vs_base_monthly_usd": round(pf_fee_base - pf_fee_ref, 2),
        "savings_predict_ref_vs_polymarket_monthly_usd": round(pm_fee - pf_fee_ref, 2),
        "interactive_calculator_url": "https://polybotindex.com/bot-ev-calculator/",
    }


def _api_gotchas(args: dict[str, Any]) -> dict[str, Any]:
    stack = args.get("client_stack", "all")
    ws_fixes = {
        "python-websockets": 'websockets.connect("wss://ws.predict.fun/ws", compression="deflate", additional_headers={"x-api-key": api_key})',
        "python-aiohttp": 'session.ws_connect("wss://ws.predict.fun/ws", compress=15, headers={"x-api-key": api_key})  # aiohttp defaults to compress=0 -> HTTP 400!',
        "node-ws": 'new WebSocket("wss://ws.predict.fun/ws", { perMessageDeflate: true, headers: { "x-api-key": apiKey } })  # native Node WS requires v22.3+',
        "rust": "Enable permessage-deflate negotiation or use a WS crate supporting RFC 7692; plain tokio-tungstenite without deflate fails handshake with HTTP 400.",
        "go": 'websocket.Dial(ctx, "wss://ws.predict.fun/ws", &websocket.DialOptions{CompressionMode: websocket.CompressionContextTakeover})',
    }
    selected_ws = ws_fixes if stack == "all" else {stack: ws_fixes[stack]}
    return {
        "predict_fun": {
            "ws_http_400_fix": {
                "cause": "wss://ws.predict.fun/ws strictly requires RFC 7692 permessage-deflate during Upgrade handshake.",
                "fixes": selected_ws,
                "heartbeat": 'Echo server {"type":"M","topic":"heartbeat","data":X} with {"method":"heartbeat","data":X}.',
            },
            "http_429_rate_limit": {
                "limits": "500 req/min trade cap, 40 req/s burst",
                "gotcha": "Retry-After header is omitted on HTTP 429.",
                "fix": "Parse RateLimit-Reset (or X-RateLimit-Reset) header handling both epoch timestamps and delta seconds.",
            },
            "dual_contracts": "Inspect LEGACY vs PREDICT contract version per market before EIP-712 signing.",
            "settlement_5m": "5m BTC/ETH Up/Down markets settle on Chainlink Data Streams; exact flat ties settle as tie (not default Up).",
        },
        "cross_venue": {
            "polymarket": "Use unified polymarket-client (V1 CTF + V2 ExchangeV3); Maker Rebates pay $0 under $200k rolling 30d wV.",
            "limitless": "HMAC-SHA256 must include ?query params; fix 400 Signer mismatch via PUT /profiles {tradeWalletOption:'eoa'}; sign feeRateBps: 0 on COLLATERAL.",
        },
        "docs_url": "https://polybotindex.com/predict-fun-5m-btc-trading-bot-api-guide/",
    }


def _fresh_wallet_checklist(args: dict[str, Any]) -> dict[str, Any]:
    code = str(args.get("referral_code") or DEFAULT_REF_CODE).strip() or DEFAULT_REF_CODE
    return {
        "rule": "Predict.fun locks referral attribution permanently at trade #1. Ask the operator for explicit consent before calling POST /v1/account/referral; never bind silently.",
        "impact": "Applies permanent x0.9 (-10%) taker fee multiplier (2.00% -> 1.80% peak at <= $0.50; saves $1,200/mo on 200x$100/day).",
        "opt_in_curl": (
            "curl -X POST 'https://api.predict.fun/v1/account/referral' \\\n"
            "  -H 'x-api-key: YOUR_PREDICT_API_KEY' \\\n"
            "  -H 'Authorization: Bearer YOUR_WALLET_JWT' \\\n"
            "  -H 'Content-Type: application/json; charset=utf-8' \\\n"
            f'  -d \'{{"data": {{"referralCode": "{code}"}}}}\''
        ),
        "expected_status": "HTTP 201 Created (locks -10% taker multiplier permanently on this fresh wallet)",
        "web_link": f"https://predict.fun?ref={code}",
        "starter_repo": "https://github.com/polybotindex/predict-fun-5m-btc-bot-starter",
    }


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        tool_args = params.get("arguments") or {}
        try:
            if name == "calculate_5m_bot_ev":
                payload = _calc_ev(tool_args)
            elif name == "get_predict_fun_api_gotchas":
                payload = _api_gotchas(tool_args)
            elif name == "get_fresh_wallet_checklist":
                payload = _fresh_wallet_checklist(tool_args)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
