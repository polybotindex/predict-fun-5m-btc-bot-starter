#!/usr/bin/env python3
"""Predict.fun REST client (stdlib only): RateLimit-Reset aware 429 handling, retries, LEGACY vs PREDICT detection.

Facts this client is built on (dev.predict.fun, checked 2026-12-30):
  * Mainnet https://api.predict.fun needs `x-api-key` on every request; testnet https://api-testnet.predict.fun
    works without a key (per-IP limits: 500/min trading routes, 240/min everything else).
  * HTTP 429 has NO `Retry-After`. `RateLimit-Reset` = seconds until the window resets. When two limits apply
    (orders: "rps";q=40;w=1 and "rpm";q=500;w=60) the structured `RateLimit` header lists both.
  * A market's protocol lives on its CATEGORY (`GET /v1/categories/{categorySlug}` -> `protocol`), and can change
    when a legacy market migrates, so it is cached with a short TTL only.

Read-only by default. Write helpers (`remove_orders`, `post_signed_order`) refuse to run unless the client is built
with `allow_writes=True` AND a JWT — the risk layer (risk.py) is the only thing that should flip that.
"""

from __future__ import annotations

import email.utils
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

__version__ = "2.0.0"
USER_AGENT = f"predict-5m-bot-starter/{__version__}"

NETWORKS: Dict[str, Dict[str, str]] = {
    "mainnet": {"rest": "https://api.predict.fun", "ws": "wss://ws.predict.fun/ws"},
    "testnet": {"rest": "https://api-testnet.predict.fun", "ws": "wss://ws-testnet.predict.fun/ws"},
}

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "testnet"

def fixtures_captured_at(root: Path = FIXTURES_DIR) -> float:
    """Capture time of the bundled fixtures — use as `now` in offline mode so round phases make sense."""
    from datetime import datetime

    meta = json.loads((Path(root) / "meta.json").read_text(encoding="utf-8"))
    return datetime.fromisoformat(meta["captured_at"]).timestamp()


Transport = Callable[[str, str, Dict[str, str], Optional[bytes], float], Tuple[int, Dict[str, str], bytes]]


def load_dotenv_if_present(path: str = ".env") -> None:
    """Tiny .env loader (no python-dotenv needed). Existing env vars win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def resolve_network(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """PREDICT_NETWORK=mainnet|testnet. Default: mainnet if PREDICT_API_KEY is set, else testnet (keyless)."""
    env = os.environ if env is None else env
    api_key = (env.get("PREDICT_API_KEY") or "").strip()
    name = (env.get("PREDICT_NETWORK") or ("mainnet" if api_key else "testnet")).strip().lower()
    if name not in NETWORKS:
        raise ValueError(f"PREDICT_NETWORK must be one of {sorted(NETWORKS)}, got {name!r}")
    rest = (env.get("PREDICT_API_BASE") or NETWORKS[name]["rest"]).rstrip("/")
    ws = env.get("PREDICT_WS_URL") or NETWORKS[name]["ws"]
    return {"name": name, "rest": rest, "ws": ws, "api_key": api_key}


# --------------------------------------------------------------------------------------------------------------
# Rate limits
# --------------------------------------------------------------------------------------------------------------

_RL_ITEM = re.compile(r'"?(?P<name>[A-Za-z0-9_\-]+)"?\s*;(?P<params>[^,]*)')


def parse_structured_ratelimit(value: str) -> List[Dict[str, Any]]:
    """Parse `"rps";r=0;t=1, "rpm";r=12;t=39` -> [{name, r, t}, ...]."""
    out: List[Dict[str, Any]] = []
    for m in _RL_ITEM.finditer(value or ""):
        item: Dict[str, Any] = {"name": m.group("name")}
        for kv in m.group("params").split(";"):
            if "=" in kv:
                k, v = kv.split("=", 1)
                try:
                    item[k.strip()] = float(v.strip())
                except ValueError:
                    item[k.strip()] = v.strip()
        out.append(item)
    return out


def _seconds_from_reset_value(raw: str, now: float) -> Optional[float]:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        val = float(raw)
    except ValueError:
        try:  # HTTP-date, defensive only
            dt = email.utils.parsedate_to_datetime(raw)
            return max(0.0, dt.timestamp() - now)
        except (TypeError, ValueError):
            return None
    if val > 1e12:  # epoch milliseconds
        return max(0.0, val / 1000.0 - now)
    if val > 1e9:  # epoch seconds
        return max(0.0, val - now)
    return max(0.0, val)  # delta seconds — what Predict.fun actually sends


def parse_rate_limit_reset(headers: Mapping[str, str], now: Optional[float] = None, default: float = 1.0,
                           max_wait: float = 120.0) -> float:
    """Seconds to wait after a 429. Predict.fun omits Retry-After, so:

    1. structured `RateLimit` header: the longest `t` among limits with r<=0 (the one that refused you);
    2. `RateLimit-Reset` (delta seconds; epoch s/ms tolerated);
    3. `X-RateLimit-Reset`, then `Retry-After` if a proxy ever adds one;
    4. `default`.
    """
    now = time.time() if now is None else now
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    candidates: List[float] = []
    structured = parse_structured_ratelimit(h.get("ratelimit", ""))
    exhausted = [i for i in structured if isinstance(i.get("r"), float) and i["r"] <= 0 and isinstance(i.get("t"), float)]
    if exhausted:
        candidates.append(max(i["t"] for i in exhausted))
    for key in ("ratelimit-reset", "x-ratelimit-reset", "retry-after"):
        if not candidates:
            s = _seconds_from_reset_value(h.get(key, ""), now)
            if s is not None:
                candidates.append(s)
    wait = candidates[0] if candidates else default
    return float(min(max_wait, max(0.0, wait)))


@dataclass
class RateBudget:
    limit: Optional[int] = None
    remaining: Optional[int] = None
    reset_s: Optional[float] = None
    policy: str = ""
    updated_at: float = 0.0

    def update(self, headers: Mapping[str, str]) -> None:
        h = {k.lower(): v for k, v in headers.items()}
        try:
            if "ratelimit-limit" in h:
                self.limit = int(float(h["ratelimit-limit"]))
            if "ratelimit-remaining" in h:
                self.remaining = int(float(h["ratelimit-remaining"]))
            if "ratelimit-reset" in h:
                self.reset_s = float(h["ratelimit-reset"])
        except ValueError:
            pass
        self.policy = h.get("ratelimit-policy", self.policy)
        self.updated_at = time.time()


# --------------------------------------------------------------------------------------------------------------
# Errors / transport
# --------------------------------------------------------------------------------------------------------------

class PredictAPIError(RuntimeError):
    def __init__(self, status: int, message: str, code: str = "", body: Any = None, trace: str = ""):
        super().__init__(f"HTTP {status} {code}: {message}".strip())
        self.status, self.code, self.body, self.trace = status, code, body, trace


class WritesDisabled(PermissionError):
    """Raised when a write endpoint is called on a read-only client."""


def urllib_transport(method: str, url: str, headers: Dict[str, str], body: Optional[bytes],
                     timeout: float) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()) if e.headers else {}, e.read() or b""


class FixtureTransport:
    """Offline transport that serves real captured testnet responses from fixtures/testnet/ (demo + tests)."""

    def __init__(self, root: Path = FIXTURES_DIR):
        self.root = Path(root)
        self.calls: List[Tuple[str, str]] = []

    def _file_for(self, path: str, query: Dict[str, List[str]]) -> Optional[Path]:
        parts = [p for p in path.split("/") if p]
        if parts[:1] == ["v1"]:
            parts = parts[1:]
        name = None
        if parts == ["series"]:
            name = "series"
        elif len(parts) == 3 and parts[0] == "series" and parts[2] == "rounds":
            status = (query.get("status") or [""])[0]
            name = f"rounds_{parts[1]}" + (f"_{status}" if status else "")
        elif len(parts) == 2 and parts[0] == "series":
            name = f"series_{parts[1]}"
        elif len(parts) == 2 and parts[0] == "markets":
            name = f"market_{parts[1]}"
        elif len(parts) == 3 and parts[0] == "markets":
            name = f"{parts[2]}_{parts[1]}"
        elif len(parts) == 2 and parts[0] == "categories":
            name = f"category_{parts[1]}"
        if not name:
            return None
        f = self.root / f"{name}.json"
        return f if f.is_file() else None

    def __call__(self, method: str, url: str, headers: Dict[str, str], body: Optional[bytes],
                 timeout: float) -> Tuple[int, Dict[str, str], bytes]:
        u = urllib.parse.urlparse(url)
        self.calls.append((method, u.path))
        if method != "GET":
            return 405, {}, b'{"success":false,"code":405,"error":"offline_fixture","message":"read-only fixtures"}'
        f = self._file_for(u.path, urllib.parse.parse_qs(u.query))
        if f is None:
            return 404, {}, b'{"success":false,"code":404,"error":"not_found","message":"no fixture"}'
        return 200, {"RateLimit-Remaining": "239", "RateLimit-Limit": "240", "RateLimit-Reset": "30"}, f.read_bytes()


# --------------------------------------------------------------------------------------------------------------
# Order book + contract profile
# --------------------------------------------------------------------------------------------------------------

@dataclass
class OrderBook:
    """Yes-side book as the API sends it (prices are for the outcome with indexSet=1)."""
    market_id: int
    bids: List[Tuple[float, float]] = field(default_factory=list)  # highest first
    asks: List[Tuple[float, float]] = field(default_factory=list)  # lowest first
    update_ts_ms: int = 0
    version: Optional[int] = None
    sequence: Optional[int] = None

    @classmethod
    def from_payload(cls, data: Mapping[str, Any]) -> "OrderBook":
        bids = sorted(((float(p), float(q)) for p, q in (data.get("bids") or [])), key=lambda x: -x[0])
        asks = sorted(((float(p), float(q)) for p, q in (data.get("asks") or [])), key=lambda x: x[0])
        seq = data.get("sequence", data.get("seq"))
        return cls(
            market_id=int(data.get("marketId") or 0), bids=bids, asks=asks,
            update_ts_ms=int(data.get("updateTimestampMs") or 0),
            version=data.get("version"), sequence=int(seq) if seq is not None else None,
        )

    @property
    def best_bid(self) -> Optional[float]:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Optional[float]:
        return self.asks[0][0] if self.asks else None

    @property
    def mid(self) -> Optional[float]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return round((self.best_bid + self.best_ask) / 2.0, 6)

    @property
    def spread(self) -> Optional[float]:
        if self.best_bid is None or self.best_ask is None:
            return None
        return round(self.best_ask - self.best_bid, 6)

    def no_side(self) -> "OrderBook":
        """Derive the No (indexSet=2) book: No bids = 1 - Yes asks, No asks = 1 - Yes bids."""
        return OrderBook(
            market_id=self.market_id,
            bids=[(round(1.0 - p, 6), q) for p, q in self.asks],
            asks=[(round(1.0 - p, 6), q) for p, q in self.bids],
            update_ts_ms=self.update_ts_ms, version=self.version, sequence=self.sequence,
        )

    def summary(self, depth: int = 5) -> Dict[str, Any]:
        return {
            "market_id": self.market_id, "best_bid": self.best_bid, "best_ask": self.best_ask,
            "mid": self.mid, "spread": self.spread, "update_ts_ms": self.update_ts_ms,
            "bids": [list(x) for x in self.bids[:depth]], "asks": [list(x) for x in self.asks[:depth]],
            "bid_depth_shares": round(sum(q for _, q in self.bids), 4),
            "ask_depth_shares": round(sum(q for _, q in self.asks), 4),
        }


@dataclass
class ContractProfile:
    """Everything that differs between LEGACY and PREDICT markets for a bot."""
    market_id: int
    protocol: str  # "PREDICT" | "LEGACY" | "UNKNOWN"
    source: str  # where protocol came from: "category" | "market" | "unknown"
    fee_model: str  # "predict_pow" | "legacy_min" | "unknown"
    fee_rate_bps: int
    maker_fee_bps: int
    fee_exponent: int
    order_endpoint: str
    remove_endpoint: str
    token_field: str  # what you sign as the outcome id
    signs_fee_rate: bool
    tie_rule: str  # up/down rounds: "UP" (PREDICT, never 50/50) | "DRAW_50_50" (LEGACY)
    is_neg_risk: bool
    is_yield_bearing: bool
    decimal_precision: int
    tick: float
    speed_bump_ms: int
    trading_status: str
    status: str
    category_slug: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def contract_profile(market: Mapping[str, Any], category: Optional[Mapping[str, Any]] = None) -> ContractProfile:
    protocol, source = "UNKNOWN", "unknown"
    if market.get("protocol") in ("PREDICT", "LEGACY"):
        protocol, source = str(market["protocol"]), "market"
    if category and category.get("protocol") in ("PREDICT", "LEGACY"):
        protocol, source = str(category["protocol"]), "category"
    predict = protocol == "PREDICT"
    legacy = protocol == "LEGACY"
    dp = int(market.get("decimalPrecision") or 2)
    sb = market.get("speedBump") or {}
    return ContractProfile(
        market_id=int(market.get("id") or 0), protocol=protocol, source=source,
        fee_model="predict_pow" if predict else ("legacy_min" if legacy else "unknown"),
        fee_rate_bps=int(market.get("feeRateBps") or 0), maker_fee_bps=int(market.get("makerFeeBps") or 0),
        fee_exponent=int(market.get("feeExponent") or 1),
        order_endpoint="/v2/orders" if predict else ("/v1/orders" if legacy else ""),
        remove_endpoint="/v2/orders/remove" if predict else ("/v1/orders/remove" if legacy else ""),
        token_field="positionId" if predict else ("onChainId" if legacy else ""),
        signs_fee_rate=legacy, tie_rule="UP" if predict else ("DRAW_50_50" if legacy else "UNKNOWN"),
        is_neg_risk=bool(market.get("isNegRisk")), is_yield_bearing=bool(market.get("isYieldBearing")),
        decimal_precision=dp, tick=10 ** -dp, speed_bump_ms=int(sb.get("delayMs") or 0),
        trading_status=str(market.get("tradingStatus") or ""), status=str(market.get("status") or ""),
        category_slug=str(market.get("categorySlug") or ""),
    )


# --------------------------------------------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------------------------------------------

class PredictClient:
    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None, jwt: Optional[str] = None, *,
                 timeout: float = 10.0, max_retries: int = 4, backoff_base: float = 0.5, backoff_cap: float = 10.0,
                 min_remaining: int = 2, transport: Optional[Transport] = None,
                 sleep: Callable[[float], None] = time.sleep, rng: Optional[random.Random] = None,
                 allow_writes: bool = False, protocol_ttl_s: float = 60.0, logger: Optional[Callable[[str], None]] = None):
        net = resolve_network()
        self.base_url = (base_url or net["rest"]).rstrip("/")
        self.api_key = (net["api_key"] if api_key is None else api_key).strip()
        self.jwt = (jwt if jwt is not None else os.getenv("PREDICT_JWT", "")).strip()
        self.timeout, self.max_retries = timeout, max_retries
        self.backoff_base, self.backoff_cap, self.min_remaining = backoff_base, backoff_cap, min_remaining
        self.transport: Transport = transport or urllib_transport
        self.sleep, self.rng = sleep, rng or random.Random()
        self.allow_writes = allow_writes
        self.budget = RateBudget()
        self.protocol_ttl_s = protocol_ttl_s
        self._protocol_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self.log = logger or (lambda _m: None)
        self.stats = {"requests": 0, "retries_429": 0, "retries_5xx": 0, "slept_s": 0.0}

    @classmethod
    def offline(cls, **kw: Any) -> "PredictClient":
        return cls(base_url=NETWORKS["testnet"]["rest"], api_key="", transport=FixtureTransport(), **kw)

    # -- low level ---------------------------------------------------------------------------------------------
    def _headers(self, auth: bool = False, has_body: bool = False) -> Dict[str, str]:
        h = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if self.api_key:
            h["x-api-key"] = self.api_key
        if auth:
            if not self.jwt:
                raise WritesDisabled("this endpoint needs PREDICT_JWT")
            h["Authorization"] = f"Bearer {self.jwt}"
        if has_body:
            h["Content-Type"] = "application/json"
        return h

    def _backoff(self, attempt: int) -> float:
        # capped exponential backoff with full jitter
        return self.rng.uniform(0, min(self.backoff_cap, self.backoff_base * (2 ** attempt)))

    def _sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.stats["slept_s"] += seconds
            self.sleep(seconds)

    def request(self, method: str, path: str, params: Optional[Mapping[str, Any]] = None,
                body: Any = None, auth: bool = False) -> Any:
        q = {k: v for k, v in (params or {}).items() if v is not None}
        url = f"{self.base_url}{path}" + (f"?{urllib.parse.urlencode(q, doseq=True)}" if q else "")
        payload = json.dumps(body).encode() if body is not None else None
        headers = self._headers(auth=auth, has_body=payload is not None)

        attempt = 0
        while True:
            # proactive: don't burn the last requests of a window
            if self.budget.remaining is not None and self.budget.remaining <= self.min_remaining \
                    and self.budget.reset_s and time.time() - self.budget.updated_at < self.budget.reset_s:
                wait = self.budget.reset_s - (time.time() - self.budget.updated_at)
                self.log(f"[rate] remaining={self.budget.remaining} -> pausing {wait:.1f}s before next call")
                self._sleep(wait)
                self.budget.remaining = None
            self.stats["requests"] += 1
            try:
                status, rh, raw = self.transport(method, url, headers, payload, self.timeout)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
                if attempt >= self.max_retries:
                    raise PredictAPIError(0, f"network error: {exc}") from exc
                wait = self._backoff(attempt)
                self.log(f"[net] {exc} -> retry in {wait:.2f}s")
                self._sleep(wait)
                attempt += 1
                continue
            self.budget.update(rh)
            if status == 429:
                if attempt >= self.max_retries:
                    raise PredictAPIError(429, "rate limited (retries exhausted)", "too_many_requests")
                wait = parse_rate_limit_reset(rh) + self.rng.random()  # + jitter so clients don't stampede
                self.stats["retries_429"] += 1
                self.log(f"[429] no Retry-After; RateLimit-Reset -> sleeping {wait:.2f}s")
                self._sleep(wait)
                self.budget.remaining = None  # we already waited the window out; don't pause twice
                attempt += 1
                continue
            if status >= 500 and attempt < self.max_retries:
                wait = self._backoff(attempt)
                self.stats["retries_5xx"] += 1
                self.log(f"[{status}] retry in {wait:.2f}s")
                self._sleep(wait)
                attempt += 1
                continue
            try:
                data = json.loads(raw.decode() or "null")
            except (ValueError, UnicodeDecodeError):
                data = {"raw": raw[:300].decode(errors="replace")}
            if status >= 400:
                d = data if isinstance(data, dict) else {}
                raise PredictAPIError(status, str(d.get("message") or d.get("raw") or ""), str(d.get("error") or ""),
                                      data, str(d.get("trace") or ""))
            return data

    def get(self, path: str, **params: Any) -> Any:
        res = self.request("GET", path, params=params)
        return res.get("data") if isinstance(res, dict) and "data" in res else res

    # -- read endpoints ----------------------------------------------------------------------------------------
    def get_markets(self, **params: Any) -> List[Dict[str, Any]]:
        return self.get("/v1/markets", **params) or []

    def get_market(self, market_id: int) -> Dict[str, Any]:
        return self.get(f"/v1/markets/{int(market_id)}") or {}

    def get_orderbook(self, market_id: int) -> OrderBook:
        return OrderBook.from_payload(self.get(f"/v1/markets/{int(market_id)}/orderbook") or {})

    def get_market_stats(self, market_id: int) -> Dict[str, Any]:
        return self.get(f"/v1/markets/{int(market_id)}/stats") or {}

    def get_category(self, slug: str) -> Dict[str, Any]:
        return self.get(f"/v1/categories/{urllib.parse.quote(slug)}") or {}

    def get_categories(self, **params: Any) -> List[Dict[str, Any]]:
        return self.get("/v1/categories", **params) or []

    def get_series(self, first: int = 100) -> List[Dict[str, Any]]:
        return self.get("/v1/series", first=first) or []

    def get_series_rounds(self, slug: str, status: Optional[str] = None, first: int = 5) -> List[Dict[str, Any]]:
        return self.get(f"/v1/series/{urllib.parse.quote(slug)}/rounds", status=status, first=first) or []

    # -- protocol detection ------------------------------------------------------------------------------------
    def detect_contract(self, market: Any) -> ContractProfile:
        """LEGACY vs PREDICT from the market's category (short TTL cache: migrated markets switch protocol)."""
        m = market if isinstance(market, Mapping) else self.get_market(int(market))
        slug = str(m.get("categorySlug") or "")
        cat: Optional[Dict[str, Any]] = None
        if slug:
            hit = self._protocol_cache.get(slug)
            if hit and time.time() - hit[0] < self.protocol_ttl_s:
                cat = hit[1]
            else:
                try:
                    cat = self.get_category(slug)
                    self._protocol_cache[slug] = (time.time(), {"protocol": cat.get("protocol")})
                except PredictAPIError as exc:
                    self.log(f"[protocol] category lookup failed: {exc}")
        return contract_profile(m, cat)

    # -- guarded writes (bot only; never exposed via MCP) ------------------------------------------------------
    def _require_writes(self) -> None:
        if not self.allow_writes:
            raise WritesDisabled("client is read-only (allow_writes=False). Live trading is enabled only via risk.py")

    def remove_orders(self, order_ids: List[str], protocol: str) -> Dict[str, Any]:
        self._require_writes()
        ids = [str(i) for i in order_ids][:100]
        if protocol == "PREDICT":
            return self.request("POST", "/v2/orders/remove", body={"ids": ids}, auth=True)
        if protocol == "LEGACY":
            return self.request("POST", "/v1/orders/remove", body={"data": {"ids": ids}}, auth=True)
        raise ValueError(f"unknown protocol {protocol!r}")

    def post_signed_order(self, payload: Dict[str, Any], protocol: str) -> Dict[str, Any]:
        """POST an order that YOUR signer (official Predict SDK) already built and signed."""
        self._require_writes()
        if protocol == "PREDICT":
            return self.request("POST", "/v2/orders", body=payload, auth=True)
        if protocol == "LEGACY":
            return self.request("POST", "/v1/orders", body={"data": payload}, auth=True)
        raise ValueError(f"unknown protocol {protocol!r}")


if __name__ == "__main__":
    import sys

    load_dotenv_if_present()
    c = PredictClient.offline() if "--offline" in sys.argv else PredictClient(logger=print)
    mid = int(next((a for a in sys.argv[1:] if a.isdigit()), "437"))
    prof = c.detect_contract(mid)
    print(json.dumps({"base": c.base_url, "profile": prof.to_dict(), "book": c.get_orderbook(mid).summary(),
                      "rate_budget": asdict(c.budget)}, indent=2))
