#!/usr/bin/env python3
"""Short-round lifecycle for Predict.fun up/down series: 5m BTC/ETH and 15m US stocks (NVDA/MSFT/SPY/AVGO).

Facts used (dev.predict.fun, checked 2026-12-30):
  * GET /v1/series -> {slug, symbol, intervalSeconds, marketVariant}; GET /v1/series/{slug}/rounds returns rounds
    that haven't ended in start order (first = live round), status=ENDED returns past rounds newest first.
    Series slugs are DISCOVERED by symbol + interval, never hardcoded (testnet today has only 1h/1d crypto and a
    15m XAG series; mainnet needs an API key).
  * Round slug suffix = start epoch (btc-updown-1h-1798624800 starts 2026-12-30T10:00Z).
  * Resolution: PREDICT up/down rounds resolve Up when end >= start — never 50/50 (CHAINLINK Data Streams or
    ATLAS oracle, see `resolutionProvider`). LEGACY up/down rounds resolve a flat price as 50/50 (DRAW).
  * Equity rounds carry `tradingSession` {opensAt, closesAt}; null = no session covers the whole round.
  * GTD orders must expire >= 2 min ahead -> in the last 2 min of a round only IOC/FOK make sense.
  * Redeem after status=RESOLVED, no deadline. positionId bits 240..247 = engine (1 binary, 2 neg-risk);
    authorization via POST /v1/gateway/authorize/redeem, then the official SDK's `redeem`.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from client import PredictAPIError, PredictClient, load_dotenv_if_present

GTD_MIN_EXPIRY_S = 120
DEFAULT_RESOLVE_LAG_S = 5.0  # testnet 1h rounds resolved 2-6 s after endsAt (measured 2026-12-30)

TARGETS: Dict[str, Tuple[str, int, str]] = {
    # key: (symbol, intervalSeconds, asset class)
    "btc-5m": ("BTC", 300, "crypto"),
    "eth-5m": ("ETH", 300, "crypto"),
    "btc-15m": ("BTC", 900, "crypto"),
    "eth-15m": ("ETH", 900, "crypto"),
    "btc-1h": ("BTC", 3600, "crypto"),
    "eth-1h": ("ETH", 3600, "crypto"),
    "nvda-15m": ("NVDA", 900, "equity"),
    "msft-15m": ("MSFT", 900, "equity"),
    "spy-15m": ("SPY", 900, "equity"),
    "avgo-15m": ("AVGO", 900, "equity"),
}
DEFAULT_TARGETS = ("btc-5m", "eth-5m", "nvda-15m", "msft-15m", "spy-15m", "avgo-15m")


def parse_ts(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value) / (1000.0 if value > 1e12 else 1.0)
    s = str(value).replace("Z", "+00:00")
    return datetime.fromisoformat(s).timestamp()


def iso(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def interval_label(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


# ---------------------------------------------------------------------------------------------------------------
# Tie / resolution
# ---------------------------------------------------------------------------------------------------------------

def tie_rule(protocol: str) -> str:
    return {"PREDICT": "UP", "LEGACY": "DRAW_50_50"}.get(protocol.upper(), "UNKNOWN")


def resolve_up_down(start_price: float, end_price: float, protocol: str = "PREDICT") -> str:
    """Outcome of an up/down round from oracle prices. PREDICT: end >= start -> UP. LEGACY: flat -> DRAW."""
    if end_price > start_price:
        return "UP"
    if end_price < start_price:
        return "DOWN"
    rule = tie_rule(protocol)
    if rule == "UP":
        return "UP"
    if rule == "DRAW_50_50":
        return "DRAW"
    raise ValueError(f"unknown protocol {protocol!r} for a flat round")


def fair_up_prob(p_up_strict: float, p_flat: float, protocol: str = "PREDICT") -> float:
    """Value of one Up share given P(end > start) and P(end == start). Feeds estimate_ev(prob=...)."""
    rule = tie_rule(protocol)
    if rule == "UP":
        return p_up_strict + p_flat
    if rule == "DRAW_50_50":
        return p_up_strict + 0.5 * p_flat
    raise ValueError(f"unknown protocol {protocol!r}")


# ---------------------------------------------------------------------------------------------------------------
# US equity session (fallback when the API's tradingSession is missing). No holiday calendar: trust the API first.
# ---------------------------------------------------------------------------------------------------------------

def _nth_sunday(year: int, month: int, n: int) -> datetime:
    d = datetime(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def us_eastern_offset_hours(dt_utc: datetime) -> int:
    """-4 during US DST (2nd Sun Mar 2:00 local .. 1st Sun Nov 2:00 local), else -5. Stdlib-only, no tzdata."""
    y = dt_utc.year
    dst_start_utc = _nth_sunday(y, 3, 2).replace(hour=7, tzinfo=timezone.utc)  # 2:00 EST = 07:00 UTC
    dst_end_utc = _nth_sunday(y, 11, 1).replace(hour=6, tzinfo=timezone.utc)  # 2:00 EDT = 06:00 UTC
    return -4 if dst_start_utc <= dt_utc < dst_end_utc else -5


def us_equity_session(day_utc: datetime) -> Optional[Tuple[float, float]]:
    """Regular NYSE session (09:30-16:00 ET) for the ET calendar day containing `day_utc`; None on weekends."""
    off = us_eastern_offset_hours(day_utc)
    local = day_utc + timedelta(hours=off)
    if local.weekday() >= 5:
        return None
    open_utc = datetime(local.year, local.month, local.day, 9, 30, tzinfo=timezone.utc) - timedelta(hours=off)
    close_utc = datetime(local.year, local.month, local.day, 16, 0, tzinfo=timezone.utc) - timedelta(hours=off)
    return open_utc.timestamp(), close_utc.timestamp()


def in_us_equity_session(ts: float) -> bool:
    s = us_equity_session(datetime.fromtimestamp(ts, tz=timezone.utc))
    return bool(s and s[0] <= ts < s[1])


# ---------------------------------------------------------------------------------------------------------------
# Rounds
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class Round:
    series_slug: str
    slug: str
    category_id: int
    market_id: int
    symbol: str
    interval_s: int
    starts_at: float
    ends_at: float
    protocol: str = "UNKNOWN"
    resolution_provider: str = ""
    status: str = ""
    trading_status: str = ""
    start_price: Optional[float] = None
    end_price: Optional[float] = None
    resolved_at: Optional[float] = None
    trading_session: Optional[Dict[str, Any]] = None
    speed_bump_ms: int = 0
    fee_rate_bps: int = 0
    fee_exponent: int = 1
    winner: Optional[str] = None
    source: str = "api"  # "api" | "computed"

    @classmethod
    def from_api(cls, r: Mapping[str, Any], symbol: str = "", interval_s: int = 0) -> "Round":
        m = (r.get("markets") or [{}])[0]
        vd = r.get("variantData") or m.get("variantData") or {}
        winner = None
        for o in m.get("outcomes") or []:
            if o.get("status") == "WON" or o.get("settlementStatus") == "WON":
                winner = str(o.get("name"))
            elif o.get("settlementStatus") == "DRAW":
                winner = "DRAW"
        start, end = parse_ts(r.get("startsAt")), parse_ts(r.get("endsAt"))
        if start is None and end is not None and interval_s:
            start = end - interval_s
        return cls(
            series_slug=str(r.get("seriesSlug") or ""), slug=str(r.get("slug") or ""),
            category_id=int(r.get("id") or 0), market_id=int(m.get("id") or 0), symbol=symbol,
            interval_s=int(interval_s or ((end or 0) - (start or 0))), starts_at=float(start or 0),
            ends_at=float(end or 0), protocol=str(r.get("protocol") or "UNKNOWN"),
            resolution_provider=str(r.get("resolutionProvider") or vd.get("priceFeedProvider") or ""),
            status=str(m.get("status") or r.get("status") or ""), trading_status=str(m.get("tradingStatus") or ""),
            start_price=vd.get("startPrice"), end_price=vd.get("endPrice"), resolved_at=parse_ts(m.get("resolvedAt")),
            trading_session=r.get("tradingSession"), speed_bump_ms=int((m.get("speedBump") or {}).get("delayMs") or 0),
            fee_rate_bps=int(m.get("feeRateBps") or 0), fee_exponent=int(m.get("feeExponent") or 1), winner=winner,
        )

    def phase(self, now: float, entry_cutoff_s: float = 20.0, resolve_lag_s: float = DEFAULT_RESOLVE_LAG_S) -> str:
        if self.status == "RESOLVED" or self.winner:
            return "RESOLVED"
        if now < self.starts_at:
            return "UPCOMING"
        if now < self.ends_at - entry_cutoff_s:
            return "OPEN"
        if now < self.ends_at:
            return "CLOSING"
        return "AWAITING_RESOLUTION"

    def timings(self, now: float, entry_cutoff_s: float = 20.0, resolve_lag_s: float = DEFAULT_RESOLVE_LAG_S
                ) -> Dict[str, Any]:
        to_end = self.ends_at - now
        session_ok = None
        if self.trading_session:
            o, c = parse_ts(self.trading_session.get("opensAt")), parse_ts(self.trading_session.get("closesAt"))
            session_ok = bool(o is not None and c is not None and o <= self.starts_at and self.ends_at <= c)
        return {
            "phase": self.phase(now, entry_cutoff_s, resolve_lag_s),
            "starts_at": iso(self.starts_at), "ends_at": iso(self.ends_at),
            "seconds_to_start": round(self.starts_at - now, 1), "seconds_to_end": round(to_end, 1),
            "no_new_entries_after": iso(self.ends_at - entry_cutoff_s),
            "expected_resolution_at": iso(self.ends_at + resolve_lag_s),
            "gtd_can_expire_before_end": to_end >= GTD_MIN_EXPIRY_S,
            "order_hint": ("GTD ok (expiry >= 2 min)" if to_end >= GTD_MIN_EXPIRY_S
                           else "last 2 min: GTD expiry would outlive the round -> use IOC/FOK or remove manually"),
            "speed_bump_ms": self.speed_bump_ms,
            "tie_rule": tie_rule(self.protocol),
            "session_covers_round": session_ok,
        }

    def to_dict(self, now: Optional[float] = None) -> Dict[str, Any]:
        d = asdict(self)
        d["starts_at"], d["ends_at"], d["resolved_at"] = iso(self.starts_at), iso(self.ends_at), iso(self.resolved_at)
        if now is not None:
            d["timings"] = self.timings(now)
        return d


def computed_rounds(symbol: str, interval_s: int, now: float, n: int = 3, asset_class: str = "crypto",
                    series_slug: str = "") -> List[Round]:
    """Epoch-aligned schedule used when the API has no series for the target (flagged source='computed')."""
    out: List[Round] = []
    start = (int(now) // interval_s) * interval_s
    slug_base = series_slug or f"{symbol.lower()}-updown-{interval_label(interval_s)}"
    while len(out) < n:
        end = start + interval_s
        if asset_class != "equity" or in_us_equity_session(start) and in_us_equity_session(end - 1):
            out.append(Round(series_slug=slug_base, slug=f"{slug_base}-{start}", category_id=0, market_id=0,
                             symbol=symbol, interval_s=interval_s, starts_at=float(start), ends_at=float(end),
                             protocol="PREDICT", source="computed"))
        start = end
        if start - now > 14 * 86400:
            break
    return out


def find_series(series: Iterable[Mapping[str, Any]], symbol: str, interval_s: int) -> Optional[str]:
    sym = symbol.upper()
    for s in series:
        if str(s.get("symbol") or "").upper() == sym and int(s.get("intervalSeconds") or 0) == int(interval_s):
            return str(s.get("slug"))
    guess = f"{symbol.lower()}-updown-{interval_label(interval_s)}"
    for s in series:
        if s.get("slug") == guess:
            return guess
    return None


def measure_resolve_lag(ended_rounds: Iterable[Round]) -> Optional[float]:
    lags = [r.resolved_at - r.ends_at for r in ended_rounds if r.resolved_at and r.ends_at]
    return round(sum(lags) / len(lags), 2) if lags else None


class RoundTracker:
    def __init__(self, client: PredictClient, now: Callable[[], float] = time.time):
        self.client, self.now = client, now
        self._series: Optional[List[Dict[str, Any]]] = None

    def series(self) -> List[Dict[str, Any]]:
        if self._series is None:
            self._series = self.client.get_series()
        return self._series

    def schedule(self, target: str, n: int = 3) -> Dict[str, Any]:
        key = target.lower()
        if key not in TARGETS:
            raise ValueError(f"unknown target {target!r}; expected one of {sorted(TARGETS)}")
        symbol, interval_s, asset = TARGETS[key]
        now = self.now()
        out: Dict[str, Any] = {"target": key, "symbol": symbol, "interval_s": interval_s, "asset_class": asset,
                               "network_base": self.client.base_url, "now": iso(now)}
        try:
            slug = find_series(self.series(), symbol, interval_s)
        except PredictAPIError as exc:
            slug, out["api_error"] = None, str(exc)
        if slug:
            rounds = [Round.from_api(r, symbol, interval_s) for r in self.client.get_series_rounds(slug, first=n)]
            ended: List[Round] = []
            try:
                ended = [Round.from_api(r, symbol, interval_s)
                         for r in self.client.get_series_rounds(slug, status="ENDED", first=5)]
            except PredictAPIError:
                pass
            lag = measure_resolve_lag(ended)
            out.update(series_slug=slug, source="api", measured_resolve_lag_s=lag,
                       rounds=[r.to_dict(now) for r in rounds],
                       last_ended=[{"slug": r.slug, "winner": r.winner, "start_price": r.start_price,
                                    "end_price": r.end_price, "resolved_at": iso(r.resolved_at)} for r in ended[:3]])
            if not rounds:
                out["note"] = "series exists but has no open rounds right now (e.g. equity market closed)"
        else:
            out.update(series_slug=None, source="computed",
                       note=f"no {symbol} {interval_label(interval_s)} series on this network — computed epoch-aligned "
                            "schedule (market ids unknown). Mainnet with PREDICT_API_KEY lists the live series.",
                       rounds=[r.to_dict(now) for r in computed_rounds(symbol, interval_s, now, n, asset)])
        return out


# ---------------------------------------------------------------------------------------------------------------
# Auto-redeem skeleton
# ---------------------------------------------------------------------------------------------------------------

def position_engine(position_id: Any) -> int:
    """Engine id from bits 240..247 of a positionId: 1 = binary, 2 = negative-risk."""
    return (int(position_id) >> 240) & 0xFF


def group_redemptions(positions: Iterable[Mapping[str, Any]]) -> Dict[str, List[List[str]]]:
    """Group resolved positions by engine -> the `positionIds` / `amounts` arrays the Gateway expects."""
    groups: Dict[int, List[Tuple[str, str]]] = {}
    for p in positions:
        pid = str(p["positionId"])
        groups.setdefault(position_engine(pid), []).append((pid, str(p["amount"])))
    engines = sorted(groups)
    return {"engines": [str(e) for e in engines],
            "positionIds": [[pid for pid, _ in groups[e]] for e in engines],
            "amounts": [[amt for _, amt in groups[e]] for e in engines]}


@dataclass
class RedeemPlan:
    eligible: List[Dict[str, Any]] = field(default_factory=list)
    skipped: List[Dict[str, Any]] = field(default_factory=list)
    grouped: Dict[str, List[List[str]]] = field(default_factory=dict)


class AutoRedeemer:
    """Plans redemptions of RESOLVED markets. Execution is intentionally left to the official Predict SDK."""

    def __init__(self, dry_run: bool = True, log: Callable[[str], None] = print):
        self.dry_run, self.log = dry_run, log

    def plan(self, positions: Iterable[Mapping[str, Any]], market_status: Mapping[int, str]) -> RedeemPlan:
        plan = RedeemPlan()
        for p in positions:
            mid = int(p.get("marketId") or 0)
            if market_status.get(mid) == "RESOLVED" and int(str(p.get("amount") or "0")) > 0:
                plan.eligible.append(dict(p))
            else:
                plan.skipped.append({**p, "why": f"market status {market_status.get(mid)!r}"})
        plan.grouped = group_redemptions(plan.eligible[:256]) if plan.eligible else {}
        return plan

    def execute(self, plan: RedeemPlan) -> Dict[str, Any]:
        if not plan.eligible:
            return {"status": "NOTHING_TO_REDEEM"}
        if self.dry_run:
            self.log(f"[REDEEM:dry-run] would redeem {len(plan.eligible)} position(s): {plan.grouped}")
            return {"status": "DRY_RUN", "grouped": plan.grouped}
        raise NotImplementedError(
            "Live redeem: POST /v1/gateway/authorize/redeem with plan.grouped (decimal strings), then the official "
            "Predict SDK builder.redeem(redemptions, auth). Wire it in your own signer module.")


def main() -> None:
    load_dotenv_if_present()
    ap = argparse.ArgumentParser(description="Active/next round schedule for short Predict.fun series")
    ap.add_argument("targets", nargs="*", default=list(DEFAULT_TARGETS), help=f"from {sorted(TARGETS)}")
    ap.add_argument("--offline", action="store_true", help="use bundled testnet fixtures")
    ap.add_argument("-n", type=int, default=2)
    a = ap.parse_args()
    client = PredictClient.offline() if a.offline else PredictClient()
    tracker = RoundTracker(client)
    print(json.dumps([tracker.schedule(t, a.n) for t in a.targets], indent=2, default=str))


if __name__ == "__main__":
    main()
