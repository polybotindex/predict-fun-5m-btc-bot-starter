#!/usr/bin/env python3
"""4-Venue 5-Minute Crypto Bot Fee & Break-Even EV Calculator (zero dependencies).

Usage:
    python3 fee_ev.py --clips 200 --size 100 --price 0.50 --edge-bps 210
"""

import argparse
from dataclasses import dataclass


@dataclass
class VenueResult:
    name: str
    fee_per_clip: float
    eff_rate_pct: float
    monthly_fee: float
    monthly_net_ev: float
    breakeven_edge_pct: float
    note: str


def compute_venues(clips_per_day: int, clip_usd: float, price: float, gross_edge_bps: float) -> list[VenueResult]:
    p = max(0.01, min(0.99, price))
    shares = clip_usd / p
    monthly_clips = clips_per_day * 30
    monthly_vol = monthly_clips * clip_usd
    gross_monthly_pnl = monthly_vol * (gross_edge_bps / 10_000.0)

    pf_ref_clip = shares * 0.02 * min(p, 1.0 - p) * 0.9
    pf_base_clip = shares * 0.02 * min(p, 1.0 - p)
    pm_5m_clip = shares * 0.05 * p * (1.0 - p)
    lim_clip = clip_usd * 0.05 * (1.0 - p)
    op_clip = max(0.25, clip_usd * 0.01)

    raw = [
        ("Predict.fun (-10% ref 0FTJU)", pf_ref_clip, "0% maker + 25-30% auto rebates from $0 + Venus yield"),
        ("Predict.fun (no ref code)", pf_base_clip, "Missing POST /v1/account/referral before trade #1"),
        ("Polymarket 5m (0.05 curve)", pm_5m_clip, "0% maker; $0 maker rebates below $200k 30d wV"),
        ("Limitless (COLLATERAL)", lim_clip, "Run strictly 0% maker-only on COLLATERAL books"),
        ("Opinion Trade ($0.25 floor)", op_clip, "$0.25 min fee floor destroys sub-$25 clips"),
    ]

    results = []
    for name, fee_clip, note in raw:
        eff_pct = (fee_clip / clip_usd) * 100.0
        m_fee = fee_clip * monthly_clips
        results.append(
            VenueResult(
                name=name,
                fee_per_clip=fee_clip,
                eff_rate_pct=eff_pct,
                monthly_fee=m_fee,
                monthly_net_ev=gross_monthly_pnl - m_fee,
                breakeven_edge_pct=eff_pct,
                note=note,
            )
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="4-Venue 5m BTC Bot Fee & EV Calculator")
    parser.add_argument("--clips", type=int, default=200, help="Taker clips per day (default: 200)")
    parser.add_argument("--size", type=float, default=100.0, help="Notional USD per clip (default: 100)")
    parser.add_argument("--price", type=float, default=0.50, help="Entry share price 0.01..0.99 (default: 0.50)")
    parser.add_argument("--edge-bps", type=float, default=210.0, help="Gross strategy edge in bps (default: 210 = 2.10%%)")
    args = parser.parse_args()

    monthly_vol = args.clips * args.size * 30
    results = compute_venues(args.clips, args.size, args.price, args.edge_bps)

    print(f"\n=== 5-Minute Bot EV Audit ({args.clips} clips/day x ${args.size:.0f} @ ${args.price:.2f} = ${monthly_vol:,.0f}/mo | Gross Edge: {args.edge_bps/100:.2f}%) ===\n")
    print(f"{'Venue':30} | {'Fee %':>6} | {'$/Clip':>7} | {'Monthly Fee':>12} | {'Net EV/Mo':>12} | Notes")
    print("-" * 120)
    for r in results:
        sign = "+" if r.monthly_net_ev >= 0 else ""
        print(
            f"{r.name:30} | {r.eff_rate_pct:5.2f}% | ${r.fee_per_clip:6.2f} | "
            f"${r.monthly_fee:11,.0f} | {sign}${r.monthly_net_ev:10,.0f} | {r.note}"
        )

    saved_vs_base = results[1].monthly_fee - results[0].monthly_fee
    saved_vs_pm = results[2].monthly_fee - results[0].monthly_fee
    print(f"\nPredict.fun -10% API ref savings: ${saved_vs_base:,.0f}/mo vs Predict base | ${saved_vs_pm:,.0f}/mo vs Polymarket 5m")
    print("Live interactive calculator: https://polybotindex.com/bot-ev-calculator/\n")


if __name__ == "__main__":
    main()
