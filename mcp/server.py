#!/usr/bin/env python3
"""Read-only MCP server (JSON-RPC 2.0 over stdio, Python 3.9+ stdlib only) for 5m/15m prediction-market bots.

Tools (all read-only — no private keys, no JWT, no order placement, no cancels, no telemetry):
  get_book              live Predict.fun order book + LEGACY/PREDICT contract profile for a market
  get_round_schedule    active/next rounds for 5m BTC/ETH and 15m NVDA/MSFT/SPY/AVGO (+ timings, tie rule)
  estimate_ev           taker/maker EV, fee and break-even prob for one trade (official Predict formulas)
  compare_venues        same clip across Predict (PREDICT/LEGACY), Polymarket, Limitless, Opinion
  get_fee_tape          measured fees from a fee-tape JSON vs model fees (local file or FEE_TAPE_URL)
  calculate_5m_bot_ev   30-day fee burn & net P&L table (v1-compatible)
  get_predict_fun_api_gotchas   verified API/WS production fixes
  get_fresh_wallet_checklist    pre-trade #1 checklist (referral binding is an explicit operator choice)

Network: testnet by default (no key). Set PREDICT_NETWORK=mainnet + PREDICT_API_KEY (a read-only API key, not a
wallet key) for mainnet books. PREDICT_OFFLINE=1 serves bundled real testnet snapshots (CI / sandboxes).

{"mcpServers": {"predict-fun-5m-ev": {"command": "python3", "args": ["/abs/path/to/repo/mcp/server.py"]}}}
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from client import (NETWORKS, PredictAPIError, PredictClient, fixtures_captured_at,  # noqa: E402
                    load_dotenv_if_present, resolve_network)
from fee_ev import (MARKET_TARGETS, PROTOCOLS, ROLES, VENUES, compare_venues, estimate_ev,  # noqa: E402
                    predict_protocol_fee, legacy_protocol_fee, venue_taker_fee)
from round_lifecycle import DEFAULT_TARGETS, TARGETS, RoundTracker  # noqa: E402

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "predict-fun-5m-bot-ev", "version": "2.0.0"}
REPO_URL = "https://github.com/polybotindex/predict-fun-5m-btc-bot-starter"

RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}


def _tool(name: str, description: str, props: Dict[str, Any], required: Optional[List[str]] = None,
          open_world: bool = False) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema,
            "annotations": {**RO, "openWorldHint": open_world, "title": name.replace("_", " ")}}


NETWORK_PROP = {"type": "string", "enum": ["testnet", "mainnet"],
                "description": "Default: PREDICT_NETWORK env, else testnet (mainnet needs PREDICT_API_KEY env)."}

TOOLS: List[Dict[str, Any]] = [
    _tool("get_book",
          "Live Predict.fun order book (Yes side + derived No side) for a market id, with its contract profile: "
          "LEGACY vs PREDICT protocol, fee model/rate/exponent, tick, speed bump, tie rule, order endpoint.",
          {"market_id": {"type": "integer", "minimum": 1, "description": "Predict.fun market id"},
           "depth": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5},
           "network": NETWORK_PROP},
          ["market_id"], open_world=True),
    _tool("get_round_schedule",
          "Active and next rounds of short up/down series (5m BTC/ETH, 15m NVDA/MSFT/SPY/AVGO, ...): market ids, "
          "start/end, phase, entry cutoff, expected resolution time, GTD 2-min expiry hint, tie rule, last winners. "
          "Falls back to a computed epoch-aligned schedule when the network has no such series.",
          {"targets": {"type": "array", "items": {"type": "string", "enum": sorted(TARGETS)},
                       "default": list(DEFAULT_TARGETS)},
           "rounds": {"type": "integer", "minimum": 1, "maximum": 10, "default": 2},
           "network": NETWORK_PROP},
          open_world=True),
    _tool("estimate_ev",
          "EV of buying an outcome at `price` when you think it wins with probability `prob`: fee, net EV, "
          "break-even probability. Predict.fun uses the official PREDICT ((p(1-p))^exp) or LEGACY (min(p,1-p)) "
          "formula; other venues are documented models. For the other side pass its own price and 1-prob.",
          {"price": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1},
           "prob": {"type": "number", "minimum": 0, "maximum": 1},
           "size": {"type": "number", "exclusiveMinimum": 0, "description": "USD notional"},
           "venue": {"type": "string", "enum": list(VENUES), "default": "predict"},
           "role": {"type": "string", "enum": list(ROLES), "default": "taker"},
           "protocol": {"type": "string", "enum": list(PROTOCOLS), "default": "PREDICT"},
           "fee_rate_bps": {"type": "number", "minimum": 0, "maximum": 1000, "default": 200},
           "fee_exponent": {"type": "number", "minimum": 1, "maximum": 10, "default": 1},
           "referral": {"type": "boolean", "default": False, "description": "apply the -10% referral taker discount"}},
          ["price", "prob", "size"]),
    _tool("compare_venues",
          "Same clip on Predict.fun (PREDICT and LEGACY protocol, with/without referral), Polymarket, Limitless and "
          "Opinion: fee per clip, break-even prob, net EV per clip and per month.",
          {"market": {"type": "string", "enum": sorted(MARKET_TARGETS), "default": "btc-5m"},
           "price": {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, "default": 0.5},
           "prob": {"type": "number", "minimum": 0, "maximum": 1, "description": "default = price (zero edge)"},
           "size": {"type": "number", "exclusiveMinimum": 0, "default": 100},
           "clips_per_day": {"type": "integer", "minimum": 1, "default": 200},
           "fee_rate_bps": {"type": "number", "minimum": 0, "maximum": 1000, "default": 200},
           "fee_exponent": {"type": "number", "minimum": 1, "maximum": 10, "default": 1}}),
    _tool("get_fee_tape",
          "Measured fees from a fee-tape JSON (polybotindex.fee-tape/v1): each fill vs the model fee, deviation in "
          "bps, verified receipts only counted when verified=true. Source: FEE_TAPE_URL, FEE_TAPE_PATH, "
          "data/fee-tape.json, else the bundled schema example.",
          {"venue": {"type": "string", "enum": list(VENUES)},
           "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50}},
          open_world=True),
    _tool("calculate_5m_bot_ev",
          "30-day taker fee burn, break-even and net P&L for a 5m/15m bot across venues (v1-compatible inputs).",
          {"clips_per_day": {"type": "integer", "minimum": 1, "default": 200},
           "size_usd": {"type": "number", "minimum": 1, "default": 100.0},
           "price": {"type": "number", "minimum": 0.01, "maximum": 0.99, "default": 0.5},
           "taker_share": {"type": "number", "minimum": 0, "maximum": 1, "default": 1.0},
           "edge_bps": {"type": "number", "default": 210.0},
           "fee_rate_bps": {"type": "number", "minimum": 0, "maximum": 1000, "default": 200},
           "fee_exponent": {"type": "number", "minimum": 1, "maximum": 10, "default": 1}}),
    _tool("get_predict_fun_api_gotchas",
          "Verified Predict.fun API/WebSocket production fixes: permessage-deflate (by client stack), heartbeat, "
          "reconnect notices, 429 RateLimit-Reset, LEGACY vs PREDICT routing, fees, tie rule, GTD expiry, speed bump.",
          {"client_stack": {"type": "string", "default": "all",
                            "enum": ["all", "python-websockets", "python-aiohttp", "node-ws", "go", "rust"]}}),
    _tool("get_fresh_wallet_checklist",
          "Pre-trade #1 checklist for a fresh Predict.fun bot wallet (API key, JWT, approvals, protocol routing, "
          "risk limits, optional referral binding that only the operator may choose).",
          {"referral_code": {"type": "string", "default": "",
                             "description": "Optional code to template into the opt-in snippet. Empty = placeholder."}}),
]
TOOL_NAMES = {t["name"] for t in TOOLS}


# ---------------------------------------------------------------------------------------------------------------

def _client(network: Optional[str] = None) -> PredictClient:
    """Read-only client: never a JWT, never allow_writes."""
    if os.getenv("PREDICT_OFFLINE", "").strip() == "1":
        return PredictClient.offline(jwt="", max_retries=1)
    net = resolve_network()
    name = (network or net["name"]).lower()
    if name not in NETWORKS:
        raise ValueError(f"network must be one of {sorted(NETWORKS)}")
    if name == "mainnet" and not net["api_key"]:
        raise ValueError("mainnet needs PREDICT_API_KEY in the MCP server env (read-only API key, not a wallet key); "
                         "or use network=testnet")
    base = net["rest"] if name == net["name"] else NETWORKS[name]["rest"]
    return PredictClient(base_url=base, api_key=net["api_key"] if name == "mainnet" else "", jwt="",
                         timeout=8.0, max_retries=2, allow_writes=False)


def _now_fn() -> Callable[[], float]:
    import time

    return fixtures_captured_at if os.getenv("PREDICT_OFFLINE", "").strip() == "1" else time.time


def t_get_book(a: Dict[str, Any]) -> Dict[str, Any]:
    c = _client(a.get("network"))
    mid = int(a["market_id"])
    depth = int(a.get("depth", 5))
    market = c.get_market(mid)
    prof = c.detect_contract(market)
    book = c.get_orderbook(mid)
    yes = book.summary(depth)
    no = book.no_side().summary(depth)
    out = {"network_base": c.base_url, "market": {"id": mid, "title": market.get("title"),
                                                   "question": market.get("question"),
                                                   "outcomes": [o.get("name") for o in market.get("outcomes") or []]},
           "contract": prof.to_dict(), "yes_book": yes, "no_book": {k: no[k] for k in ("best_bid", "best_ask", "mid",
                                                                                     "spread", "bids", "asks")},
           "rate_budget": {"remaining": c.budget.remaining, "limit": c.budget.limit, "reset_s": c.budget.reset_s}}
    if book.best_ask:
        ev = estimate_ev(book.best_ask, book.best_ask, 100, "predict", "taker",
                         protocol=prof.protocol if prof.protocol in PROTOCOLS else "PREDICT",
                         fee_rate_bps=prof.fee_rate_bps or 200, fee_exponent=prof.fee_exponent or 1)
        out["taker_buy_yes_at_ask"] = {"fee_pct_of_notional": round(ev.fee_pct_of_notional, 4),
                                       "breakeven_prob": round(ev.breakeven_prob, 4)}
    return out


def t_get_round_schedule(a: Dict[str, Any]) -> Dict[str, Any]:
    c = _client(a.get("network"))
    tracker = RoundTracker(c, now=_now_fn())
    targets = a.get("targets") or list(DEFAULT_TARGETS)
    n = int(a.get("rounds", 2))
    return {"network_base": c.base_url, "offline": os.getenv("PREDICT_OFFLINE") == "1",
            "schedules": [tracker.schedule(t, n) for t in targets]}


def t_estimate_ev(a: Dict[str, Any]) -> Dict[str, Any]:
    res = estimate_ev(float(a["price"]), float(a["prob"]), float(a["size"]), a.get("venue", "predict"),
                      a.get("role", "taker"), protocol=a.get("protocol", "PREDICT"),
                      fee_rate_bps=float(a.get("fee_rate_bps", 200)), fee_exponent=float(a.get("fee_exponent", 1)),
                      referral=bool(a.get("referral", False)))
    d = res.to_dict()
    d["verdict"] = "positive EV after fees" if res.net_ev_usd > 0 else "no trade: EV <= 0 after fees"
    return d


def t_compare_venues(a: Dict[str, Any]) -> Dict[str, Any]:
    return compare_venues(a.get("market", "btc-5m"), float(a.get("price", 0.5)),
                          float(a["prob"]) if a.get("prob") is not None else None, float(a.get("size", 100)),
                          int(a.get("clips_per_day", 200)), fee_rate_bps=float(a.get("fee_rate_bps", 200)),
                          fee_exponent=float(a.get("fee_exponent", 1)))


def _load_fee_tape() -> Dict[str, Any]:
    url = os.getenv("FEE_TAPE_URL", "").strip()
    if url:
        if not url.startswith("https://"):
            raise ValueError("FEE_TAPE_URL must be https://")
        req = urllib.request.Request(url, headers={"User-Agent": f"predict-5m-bot-starter-mcp/{SERVER_INFO['version']}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return {"source": url, **json.loads(r.read(2_000_000).decode())}
    for p in (os.getenv("FEE_TAPE_PATH", ""), str(ROOT / "data" / "fee-tape.json"),
              str(ROOT / "data" / "fee-tape.example.json")):
        if p and Path(p).is_file():
            return {"source": p, **json.loads(Path(p).read_text(encoding="utf-8"))}
    raise FileNotFoundError("no fee tape found (set FEE_TAPE_PATH or FEE_TAPE_URL)")


def _model_fee(e: Dict[str, Any]) -> Optional[float]:
    try:
        price, shares = float(e["price"]), float(e["shares"])
        venue = str(e.get("venue", "predict")).lower()
        if str(e.get("role", "taker")) == "maker":
            return 0.0
        if venue == "predict":
            rate = float(e.get("fee_rate_bps") or 200)
            if e.get("referral"):
                import math
                rate = math.ceil(rate * 0.9 - 1e-9)
            if str(e.get("protocol", "PREDICT")).upper() == "LEGACY":
                return legacy_protocol_fee(price, shares, rate)
            return predict_protocol_fee(price, shares, rate, float(e.get("fee_exponent") or 1))
        return venue_taker_fee(venue, price, shares)
    except (KeyError, TypeError, ValueError):
        return None


def t_get_fee_tape(a: Dict[str, Any]) -> Dict[str, Any]:
    tape = _load_fee_tape()
    entries = tape.get("entries") or []
    venue = a.get("venue")
    if venue:
        entries = [e for e in entries if str(e.get("venue", "")).lower() == venue]
    rows = []
    for e in entries[: int(a.get("limit", 50))]:
        model = _model_fee(e)
        measured = e.get("fee_usdt")
        notional = float(e.get("price") or 0) * float(e.get("shares") or 0)
        dev_bps = None
        if model is not None and measured is not None and notional > 0:
            dev_bps = round((float(measured) - model) / notional * 10_000, 3)
        rows.append({**e, "model_fee_usdt": None if model is None else round(model, 6),
                     "deviation_bps_of_notional": dev_bps})
    verified = [r for r in rows if r.get("verified") is True and r.get("tx_hash")]
    return {"source": tape.get("source"), "schema": tape.get("schema"),
            "status": "verified receipts present" if verified else "example/unverified only — no on-chain receipts yet",
            "verified_count": len(verified), "rows": rows}


def t_calculate_5m_bot_ev(a: Dict[str, Any]) -> Dict[str, Any]:
    clips, size = int(a.get("clips_per_day", 200)), float(a.get("size_usd", 100.0))
    price, share = float(a.get("price", 0.5)), float(a.get("taker_share", 1.0))
    edge_bps = float(a.get("edge_bps", 210.0))
    if not 0 <= share <= 1:
        raise ValueError("taker_share must be between 0 and 1")
    fills_mo, vol_mo = clips * 30, clips * 30 * size
    gross = vol_mo * edge_bps / 10_000
    rows = []
    for row in compare_venues("btc-5m", price, None, size, clips, fee_rate_bps=float(a.get("fee_rate_bps", 200)),
                              fee_exponent=float(a.get("fee_exponent", 1)))["venues"]:
        fee_mo = row["fee_per_clip_usd"] * fills_mo * share
        rows.append({"venue": row["venue"], "effective_taker_pct": row["fee_pct_of_notional"],
                     "monthly_fee_usd": round(fee_mo, 2), "monthly_net_pnl_usd": round(gross - fee_mo, 2)})
    return {"inputs": {"clips_per_day": clips, "size_usd": size, "price": price, "taker_share": share,
                       "edge_bps": edge_bps, "monthly_volume_usd": round(vol_mo, 2), "gross_alpha_usd": round(gross, 2)},
            "venues": rows, "interactive_calculator_url": "https://polybotindex.com/bot-ev-calculator/"}


def t_api_gotchas(a: Dict[str, Any]) -> Dict[str, Any]:
    stack = a.get("client_stack", "all")
    ws_fixes = {
        "python-websockets": 'websockets.connect(url, compression="deflate", additional_headers={"x-api-key": key}) '
                             "# never compression=None",
        "python-aiohttp": "session.ws_connect(url, compress=15, headers={'x-api-key': key})  # aiohttp default is off",
        "node-ws": "new WebSocket(url, { headers: { 'x-api-key': key } })  # don't pass perMessageDeflate:false; "
                   "Node 22.0-22.2 global WebSocket lacks deflate -> 22.3+",
        "go": "websocket.Dial(ctx, url, &websocket.DialOptions{CompressionMode: websocket.CompressionContextTakeover})",
        "rust": "yawc Options::default().with_balanced_compression(); tokio-tungstenite has no deflate -> switch",
    }
    return {
        "websocket": {
            "urls": {"mainnet": NETWORKS["mainnet"]["ws"], "testnet": NETWORKS["testnet"]["ws"]},
            "permessage_deflate": "Required (RFC 7692). Live server today accepts uncompressed handshakes but returns "
                                  "notice.code=compression_required with requiredFromMs; after that date -> HTTP 400.",
            "fixes": ws_fixes if stack == "all" else {stack: ws_fixes[stack]},
            "heartbeat": 'Every 15 s {"type":"M","topic":"heartbeat","data":X} -> echo {"method":"heartbeat","data":X} '
                         "before the next one, else close 1000.",
            "reconnect_notice": "topic=system event=reconnect graceMs -> open a new connection now (close 1001 follows).",
            "snapshots": "predictOrderbook/{id} sends full snapshots, no sequence: resubscribe + REST refetch after "
                         "every reconnect (no replay); drop snapshots whose updateTimestampMs goes backwards.",
            "limits": "frames <= 8 KiB; ids in topics in plain decimal; upgrade must finish in 30 s.",
        },
        "rest": {
            "auth": "mainnet: x-api-key on every request; testnet: keyless (per-IP limits).",
            "rate_limits": "trading routes 500/min (+40/s for order POSTs), search 120/min, rest 250/min (new apps).",
            "http_429": "No Retry-After. Wait RateLimit-Reset seconds (+ jitter); structured RateLimit header lists "
                        'every limit as "name";r=<remaining>;t=<reset>.',
        },
        "protocols": {
            "routing": "Read protocol from GET /v1/categories/{categorySlug}. PREDICT -> /v2/orders, sign positionId, "
                       "no feeRateBps in order, selfTradePrevention required. LEGACY -> /v1/orders, onChainId, "
                       "sign feeRateBps. Don't cache forever: legacy markets migrate.",
            "fees": "PREDICT: rate/1e4 * (p(1-p))^feeExponent * shares (1.00% of notional at 0.50 for 200 bps). "
                    "LEGACY: rate/1e4 * min(p,1-p) * shares (2.00% at 0.50). Referral: rate*(1-discount) rounded up.",
            "tie_rule": "PREDICT up/down rounds: end >= start resolves Up, never 50/50. LEGACY up/down: flat = 50/50.",
        },
        "orders": {
            "gtd_expiry": "expiration must be >= 2 min and <= 30 days ahead -> last 2 min of a 5m round: IOC/FOK.",
            "speed_bump": "market.speedBump.delayMs delays non-post-only orders (250 ms seen on testnet up/down).",
            "idempotency": "Derive salt from a deterministic client_order_id: a retry re-signs the same hash and gets "
                           "create_order_duplicate_order instead of a second order.",
        },
        "docs_url": "https://dev.predict.fun/llms.txt",
    }


def t_fresh_wallet_checklist(a: Dict[str, Any]) -> Dict[str, Any]:
    code = str(a.get("referral_code") or "").strip() or "<OPTIONAL_CODE>"
    return {
        "checklist": [
            "Get an API key (developers.predict.fun) — mainnet needs it on every REST/WS call.",
            "Get a wallet JWT via /v1/auth (only for private endpoints) and keep it out of logs.",
            "Approve USDT for the Predict Exchange once; bids pay the fee ON TOP of spend (hold extra USDT).",
            "Route each market by its category protocol (PREDICT vs LEGACY) before signing.",
            "Run dry-run first: LIVE_TRADING stays 0 until risk limits and kill-switch are tested.",
            "Optional, operator's choice only: POST /v1/account/referral sets a referral code once per wallet if none is already set "
            "(works on fresh or existing unreferred wallets) and lowers all future taker fees by 10% (rounded up to a whole bp). Never bind it silently.",
        ],
        "optional_referral_snippet": (
            "curl -X POST 'https://api.predict.fun/v1/account/referral' \\\n"
            "  -H 'x-api-key: YOUR_PREDICT_API_KEY' -H 'Authorization: Bearer YOUR_WALLET_JWT' \\\n"
            "  -H 'Content-Type: application/json' \\\n"
            f"  -d '{{\"data\": {{\"referralCode\": \"{code}\"}}}}'"
        ),
        "starter_repo": REPO_URL,
        "repo_preflight": "python3 preflight.py  # shows the opt-in step; set REF_CODE= (empty) in .env to skip it",
    }


HANDLERS: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    "get_book": t_get_book,
    "get_round_schedule": t_get_round_schedule,
    "estimate_ev": t_estimate_ev,
    "compare_venues": t_compare_venues,
    "get_fee_tape": t_get_fee_tape,
    "calculate_5m_bot_ev": t_calculate_5m_bot_ev,
    "get_predict_fun_api_gotchas": t_api_gotchas,
    "get_fresh_wallet_checklist": t_fresh_wallet_checklist,
}


def _ok(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_request(req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(req, dict):
        return _err(None, -32600, "invalid request")
    req_id = req.get("id")
    method = str(req.get("method") or "")
    params = req.get("params") or {}
    if req_id is None and method.startswith("notifications/"):
        return None
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return _ok(req_id, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                            "serverInfo": SERVER_INFO,
                            "instructions": "Read-only tools for Predict.fun 5m/15m bots. No keys, no orders."})
    if method == "ping":
        return _ok(req_id, {})
    if method == "tools/list":
        return _ok(req_id, {"tools": TOOLS})
    if method == "resources/list":
        return _ok(req_id, {"resources": []})
    if method == "prompts/list":
        return _ok(req_id, {"prompts": []})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in HANDLERS:
            return _err(req_id, -32602, f"Unknown tool: {name}")
        try:
            payload = HANDLERS[name](args)
            return _ok(req_id, {"content": [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}],
                                "structuredContent": payload, "isError": False})
        except (PredictAPIError, ValueError, KeyError, FileNotFoundError, OSError) as exc:
            return _ok(req_id, {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True})
    if req_id is None:
        return None
    return _err(req_id, -32601, f"Method not found: {method}")


def main() -> int:
    load_dotenv_if_present(str(ROOT / ".env"))
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            resp: Optional[Dict[str, Any]] = _err(None, -32700, f"Parse error: {exc}")
        else:
            if isinstance(req, list):  # JSON-RPC batch
                out = [r for r in (handle_request(x) for x in req) if r is not None]
                resp = out or None  # type: ignore[assignment]
            else:
                resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, default=str) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
