#!/usr/bin/env python3
"""Protocol-aware fee & EV math for 5m / 15m prediction-market bots (stdlib only).

Predict.fun runs TWO protocols side by side since 2026-12-17 (dev.predict.fun/predict/migration):

  PREDICT protocol (new markets, incl. up/down rounds):
      fee = rateBps / 10000 * (p * (1 - p)) ** feeExponent * shares
      -> 100 shares @ 0.50, 200 bps, exp 1 = 0.50 USDT (1.00% of notional)
      source: https://dev.predict.fun/predict/trading/fees

  LEGACY protocol (older markets):
      fee = rateBps / 10000 * min(p, 1 - p) * shares
      -> 100 shares @ 0.50, 200 bps = 1.00 USDT (2.00% of notional), taken in shares on buys
      source: https://dev.predict.fun/legacy/trading/fees

  Referral discount (any valid code): taker rate lowered by the discount, rounded UP to a whole bp
      (200 bps * 0.9 = 180 bps).

Non-Predict venues are MODELS (not live reads) — verify against their official docs before deploying capital.

CLI:
    python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
    python3 fee_ev.py --ev --price 0.52 --prob 0.56 --size 50 --venue predict --role taker
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

PREDICT_DEFAULT_RATE_BPS = 200
PREDICT_DEFAULT_EXPONENT = 1
REFERRAL_DISCOUNT = 0.10

VENUES = ("predict", "polymarket", "limitless", "opinion")
ROLES = ("taker", "maker")
PROTOCOLS = ("PREDICT", "LEGACY")

VENUE_DOCS = {
    "predict": "https://dev.predict.fun/predict/trading/fees",
    "predict_legacy": "https://dev.predict.fun/legacy/trading/fees",
    "polymarket": "https://docs.polymarket.com/polymarket-learn/trading/fees",
    "limitless": "https://docs.limitless.exchange/user-guide/fees",
    "opinion": "https://docs.opinion.trade/",
}


def _clamp_price(price: float) -> float:
    p = float(price)
    if not (0.0 < p < 1.0):
        raise ValueError(f"price must be strictly between 0 and 1, got {price}")
    return p


def predict_taker_rate_bps(fee_rate_bps: float = PREDICT_DEFAULT_RATE_BPS, referral: bool = False,
                           discount: float = REFERRAL_DISCOUNT) -> int:
    """Market taker rate after an optional referral discount, rounded UP to a whole bp (per docs)."""
    rate = float(fee_rate_bps)
    if not referral or discount <= 0:
        return int(round(rate))
    return int(math.ceil(rate * (1.0 - discount) - 1e-9))


def predict_protocol_fee(price: float, shares: float, rate_bps: float, exponent: float = 1) -> float:
    """PREDICT protocol fee in USDT: rate/1e4 * (p(1-p))^exp * shares. Paid on top of a bid, taken from an ask."""
    p = _clamp_price(price)
    exp = max(1.0, min(10.0, float(exponent)))
    return float(rate_bps) / 10_000.0 * (p * (1.0 - p)) ** exp * float(shares)


def legacy_protocol_fee(price: float, shares: float, rate_bps: float) -> float:
    """LEGACY protocol fee in USDT value: rate/1e4 * min(p, 1-p) * shares. Taken in shares on buys."""
    p = _clamp_price(price)
    return float(rate_bps) / 10_000.0 * min(p, 1.0 - p) * float(shares)


def venue_taker_fee(venue: str, price: float, shares: float, *, protocol: str = "PREDICT",
                    fee_rate_bps: float = PREDICT_DEFAULT_RATE_BPS, fee_exponent: float = PREDICT_DEFAULT_EXPONENT,
                    referral: bool = False) -> float:
    """Taker fee in USDT for one fill. Predict uses live market params; other venues are documented models."""
    p = _clamp_price(price)
    notional = p * float(shares)
    v = venue.lower()
    if v == "predict":
        rate = predict_taker_rate_bps(fee_rate_bps, referral)
        if protocol.upper() == "LEGACY":
            return legacy_protocol_fee(p, shares, rate)
        return predict_protocol_fee(p, shares, rate, fee_exponent)
    if v == "polymarket":  # 5m/15m crypto taker curve model: 0.05 * p(1-p) per share
        return float(shares) * 0.05 * p * (1.0 - p)
    if v == "limitless":  # COLLATERAL books model: 5% * (1 - p) of notional
        return notional * 0.05 * (1.0 - p)
    if v == "opinion":  # $0.25 floor model
        return max(0.25, notional * 0.01)
    raise ValueError(f"unknown venue {venue!r}; expected one of {VENUES}")


@dataclass
class EVResult:
    venue: str
    protocol: str
    role: str
    price: float
    prob: float
    size_usd: float
    shares: float
    fee_usd: float
    fee_pct_of_notional: float
    gross_ev_usd: float
    net_ev_usd: float
    net_ev_pct: float
    breakeven_prob: float
    gross_edge_bps: float
    net_edge_bps: float
    note: str

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, float):
                d[k] = round(v, 6)
        return d


def estimate_ev(price: float, prob: float, size_usd: float, venue: str = "predict", role: str = "taker", *,
                protocol: str = "PREDICT", fee_rate_bps: float = PREDICT_DEFAULT_RATE_BPS,
                fee_exponent: float = PREDICT_DEFAULT_EXPONENT, maker_fee_bps: float = 0.0,
                referral: bool = False, maker_rebate_usd: float = 0.0) -> EVResult:
    """EV of BUYING an outcome at `price` when you believe it wins with probability `prob`.

    To trade the other side (e.g. Down), pass its own price (1 - yes_price) and prob (1 - p_up).
    taker: pays the venue taker fee. maker: pays maker fee (0 on Predict today) and assumes the fill happens at
    `price` (it ignores adverse selection / fill probability — haircut `prob` yourself).
    """
    p = _clamp_price(price)
    q = float(prob)
    if not (0.0 <= q <= 1.0):
        raise ValueError("prob must be within [0, 1]")
    size = float(size_usd)
    if size <= 0:
        raise ValueError("size_usd must be > 0")
    v = venue.lower()
    r = role.lower()
    proto = protocol.upper()
    if v not in VENUES:
        raise ValueError(f"unknown venue {venue!r}; expected one of {VENUES}")
    if r not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    if proto not in PROTOCOLS:
        raise ValueError(f"protocol must be one of {PROTOCOLS}")

    shares = size / p
    gross = shares * (q - p)
    note = ""
    if r == "maker":
        if v == "predict" and proto == "PREDICT" and maker_fee_bps:
            fee = predict_protocol_fee(p, shares, maker_fee_bps, fee_exponent)
        else:
            fee = 0.0
        fee -= float(maker_rebate_usd)
        ev_fee = fee
        breakeven = p + fee / shares
        note = "maker: assumes fill at price; no adverse-selection haircut"
    else:
        fee = venue_taker_fee(v, p, shares, protocol=proto, fee_rate_bps=fee_rate_bps,
                              fee_exponent=fee_exponent, referral=referral)
        if v == "predict" and proto == "LEGACY":
            # Legacy buys pay the fee in shares: you receive shares - fee/p, each worth `prob` in expectation.
            ev_fee = fee / p * q
            denom = shares - fee / p
            breakeven = (shares * p / denom) if denom > 0 else 1.0
            note = "LEGACY: fee taken in shares on buys"
        else:
            ev_fee = fee
            breakeven = p + fee / shares
            if v == "predict":
                note = "PREDICT: fee paid in USDT on top of a bid"
            else:
                note = "venue fee is a documented model, not a live read"
    net = gross - ev_fee
    return EVResult(
        venue=v, protocol=proto if v == "predict" else "-", role=r, price=p, prob=q, size_usd=size,
        shares=shares, fee_usd=fee, fee_pct_of_notional=fee / size * 100.0, gross_ev_usd=gross,
        net_ev_usd=net, net_ev_pct=net / size * 100.0, breakeven_prob=min(1.0, breakeven),
        gross_edge_bps=(q - p) / p * 10_000.0, net_edge_bps=net / size * 10_000.0, note=note,
    )


# Short-round targets compare_venues() understands. Interval matters only for display / clips cap.
MARKET_TARGETS = {
    "btc-5m": 300, "eth-5m": 300, "btc-15m": 900, "eth-15m": 900,
    "nvda-15m": 900, "msft-15m": 900, "spy-15m": 900, "avgo-15m": 900,
}


def compare_venues(market: str = "btc-5m", price: float = 0.50, prob: Optional[float] = None,
                   size_usd: float = 100.0, clips_per_day: int = 200, *,
                   fee_rate_bps: float = PREDICT_DEFAULT_RATE_BPS, fee_exponent: float = PREDICT_DEFAULT_EXPONENT
                   ) -> Dict[str, Any]:
    """Side-by-side taker cost + EV for the same clip across venues. prob defaults to price (zero edge)."""
    key = market.lower()
    if key not in MARKET_TARGETS:
        raise ValueError(f"unknown market {market!r}; expected one of {sorted(MARKET_TARGETS)}")
    q = price if prob is None else prob
    max_clips = 86_400 // MARKET_TARGETS[key]
    clips = int(clips_per_day)
    rows = []
    specs = [
        ("Predict.fun PREDICT (base)", "predict", "PREDICT", False),
        ("Predict.fun PREDICT (-10% referral)", "predict", "PREDICT", True),
        ("Predict.fun LEGACY (base)", "predict", "LEGACY", False),
        ("Polymarket crypto (model)", "polymarket", "PREDICT", False),
        ("Limitless COLLATERAL (model)", "limitless", "PREDICT", False),
        ("Opinion Trade (model)", "opinion", "PREDICT", False),
    ]
    for label, venue, proto, ref in specs:
        res = estimate_ev(price, q, size_usd, venue, "taker", protocol=proto, fee_rate_bps=fee_rate_bps,
                          fee_exponent=fee_exponent, referral=ref)
        rows.append({
            "venue": label,
            "fee_per_clip_usd": round(res.fee_usd, 4),
            "fee_pct_of_notional": round(res.fee_pct_of_notional, 4),
            "breakeven_prob": round(res.breakeven_prob, 4),
            "net_ev_per_clip_usd": round(res.net_ev_usd, 4),
            "monthly_fee_usd": round(res.fee_usd * clips * 30, 2),
            "monthly_net_ev_usd": round(res.net_ev_usd * clips * 30, 2),
            "docs": VENUE_DOCS["predict_legacy" if proto == "LEGACY" and venue == "predict" else venue],
        })
    rows.sort(key=lambda x: x["fee_per_clip_usd"])
    return {
        "market": key,
        "inputs": {"price": price, "prob": q, "size_usd": size_usd, "clips_per_day": clips,
                   "predict_fee_rate_bps": fee_rate_bps, "predict_fee_exponent": fee_exponent},
        "warnings": ([f"clips_per_day {clips} > {max_clips} rounds/day for {key}"] if clips > max_clips else []),
        "venues": rows,
        "note": "Predict rows use the official dev.predict.fun formulas with the market's feeRateBps/feeExponent "
                "(read them live via get_book). Other venues are documented models.",
    }


def monthly_table(clips: int, size: float, price: float, edge_bps: float,
                  fee_rate_bps: float = PREDICT_DEFAULT_RATE_BPS, fee_exponent: float = PREDICT_DEFAULT_EXPONENT
                  ) -> List[Dict[str, Any]]:
    prob = price * (1.0 + edge_bps / 10_000.0)  # edge expressed as % of notional
    out = compare_venues("btc-5m", price, min(prob, 0.999), size, clips,
                         fee_rate_bps=fee_rate_bps, fee_exponent=fee_exponent)
    return out["venues"]


def main() -> None:
    ap = argparse.ArgumentParser(description="Protocol-aware 5m bot fee & EV calculator (Predict.fun vs others)")
    ap.add_argument("--clips", type=int, default=200, help="taker clips per day (default 200)")
    ap.add_argument("--size", type=float, default=100.0, help="USD notional per clip (default 100)")
    ap.add_argument("--price", type=float, default=0.50, help="entry price 0.01..0.99 (default 0.50)")
    ap.add_argument("--edge-bps", type=float, default=210.0, help="gross edge in bps of notional (default 210)")
    ap.add_argument("--fee-rate-bps", type=float, default=PREDICT_DEFAULT_RATE_BPS, help="Predict market feeRateBps")
    ap.add_argument("--exponent", type=float, default=PREDICT_DEFAULT_EXPONENT, help="Predict market feeExponent")
    ap.add_argument("--ev", action="store_true", help="single-trade EV mode (use --prob/--venue/--role)")
    ap.add_argument("--prob", type=float, default=None, help="your win probability for --ev")
    ap.add_argument("--venue", choices=VENUES, default="predict")
    ap.add_argument("--role", choices=ROLES, default="taker")
    ap.add_argument("--protocol", choices=PROTOCOLS, default="PREDICT")
    ap.add_argument("--referral", action="store_true", help="apply -10%% referral taker discount")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.ev:
        prob = a.prob if a.prob is not None else a.price
        res = estimate_ev(a.price, prob, a.size, a.venue, a.role, protocol=a.protocol,
                          fee_rate_bps=a.fee_rate_bps, fee_exponent=a.exponent, referral=a.referral)
        print(json.dumps(res.to_dict(), indent=2))
        return

    rows = monthly_table(a.clips, a.size, a.price, a.edge_bps, a.fee_rate_bps, a.exponent)
    if a.json:
        print(json.dumps(rows, indent=2))
        return
    vol = a.clips * a.size * 30
    print(f"\n=== 5m bot taker audit: {a.clips} clips/day x ${a.size:.0f} @ {a.price:.2f} = ${vol:,.0f}/mo | "
          f"gross edge {a.edge_bps / 100:.2f}% | Predict feeRateBps={a.fee_rate_bps:g} exp={a.exponent:g} ===\n")
    print(f"{'Venue':38} | {'Fee %':>6} | {'$/clip':>7} | {'Fee/mo':>10} | {'Net EV/mo':>11} | {'BE prob':>7}")
    print("-" * 96)
    for r in rows:
        print(f"{r['venue']:38} | {r['fee_pct_of_notional']:5.2f}% | ${r['fee_per_clip_usd']:6.3f} | "
              f"${r['monthly_fee_usd']:9,.0f} | ${r['monthly_net_ev_usd']:10,.0f} | {r['breakeven_prob']:.4f}")
    print("\nPredict rows: official dev.predict.fun formulas. Others: documented models — verify before going live.")
    print("Interactive calculator: https://polybotindex.com/bot-ev-calculator/\n")


if __name__ == "__main__":
    main()
