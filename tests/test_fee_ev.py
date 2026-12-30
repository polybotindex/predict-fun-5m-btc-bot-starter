import math

import pytest

from fee_ev import (compare_venues, estimate_ev, legacy_protocol_fee, monthly_table, predict_protocol_fee,
                    predict_taker_rate_bps, venue_taker_fee)


# --- official worked examples (dev.predict.fun) -------------------------------------------------------------

@pytest.mark.parametrize("price,fee", [(0.50, 0.50), (0.90, 0.18)])
def test_predict_protocol_docs_examples(price, fee):
    # dev.predict.fun/predict/trading/fees: 100 shares, 200 bps, exponent 1
    assert predict_protocol_fee(price, 100, 200, 1) == pytest.approx(fee)


@pytest.mark.parametrize("price,fee", [(0.50, 1.00), (0.99, 0.02)])
def test_legacy_protocol_docs_examples(price, fee):
    # dev.predict.fun/legacy/trading/fees: 100 shares, 200 bps
    assert legacy_protocol_fee(price, 100, 200) == pytest.approx(fee)


def test_exponent_flattens_fee_towards_edges():
    assert predict_protocol_fee(0.9, 100, 200, 2) < predict_protocol_fee(0.9, 100, 200, 1)
    assert predict_protocol_fee(0.5, 100, 200, 2) == pytest.approx(200 / 1e4 * 0.0625 * 100)


@pytest.mark.parametrize("rate,expected", [(200, 180), (185, 167), (150, 135), (1, 1)])
def test_referral_discount_rounds_up_to_whole_bp(rate, expected):
    assert predict_taker_rate_bps(rate, referral=True) == expected
    assert predict_taker_rate_bps(rate, referral=False) == rate


def test_price_bounds():
    for bad in (0, 1, -0.1, 1.2):
        with pytest.raises(ValueError):
            predict_protocol_fee(bad, 10, 200)


# --- EV ------------------------------------------------------------------------------------------------------

def test_taker_ev_predict_protocol():
    r = estimate_ev(0.50, 0.55, 100, "predict", "taker")
    assert r.shares == pytest.approx(200)
    assert r.fee_usd == pytest.approx(1.0)  # 0.02 * 0.25 * 200
    assert r.gross_ev_usd == pytest.approx(10.0)
    assert r.net_ev_usd == pytest.approx(9.0)
    assert r.breakeven_prob == pytest.approx(0.505)


def test_breakeven_prob_gives_zero_ev():
    for venue, proto in (("predict", "PREDICT"), ("predict", "LEGACY"), ("polymarket", "PREDICT"),
                         ("limitless", "PREDICT"), ("opinion", "PREDICT")):
        r = estimate_ev(0.37, 0.5, 50, venue, "taker", protocol=proto)
        r0 = estimate_ev(0.37, r.breakeven_prob, 50, venue, "taker", protocol=proto)
        assert r0.net_ev_usd == pytest.approx(0.0, abs=1e-9), (venue, proto)


def test_legacy_fee_paid_in_shares_is_valued_at_prob():
    r = estimate_ev(0.50, 0.60, 100, "predict", "taker", protocol="LEGACY")
    fee = 0.02 * 0.5 * 200  # 2 USDT value = 4 shares lost
    assert r.fee_usd == pytest.approx(fee)
    assert r.net_ev_usd == pytest.approx(200 * 0.10 - (fee / 0.5) * 0.60)


def test_maker_ev_has_no_taker_fee_and_rebate_helps():
    m = estimate_ev(0.50, 0.52, 100, "predict", "maker")
    t = estimate_ev(0.50, 0.52, 100, "predict", "taker")
    assert m.fee_usd == 0.0 and m.net_ev_usd == pytest.approx(m.gross_ev_usd)
    assert m.net_ev_usd > t.net_ev_usd
    reb = estimate_ev(0.50, 0.50, 100, "predict", "maker", maker_rebate_usd=0.2)
    assert reb.net_ev_usd == pytest.approx(0.2)
    assert reb.breakeven_prob < 0.50


def test_referral_lowers_fee_by_ten_percent_at_200bps():
    base = estimate_ev(0.5, 0.5, 100, "predict", "taker")
    ref = estimate_ev(0.5, 0.5, 100, "predict", "taker", referral=True)
    assert ref.fee_usd == pytest.approx(base.fee_usd * 0.9)


def test_venue_models():
    assert venue_taker_fee("polymarket", 0.5, 200) == pytest.approx(2.5)  # 2.50% of $100
    assert venue_taker_fee("limitless", 0.1, 1000) == pytest.approx(100 * 0.05 * 0.9)
    assert venue_taker_fee("opinion", 0.5, 10) == pytest.approx(0.25)  # $5 clip hits the floor
    with pytest.raises(ValueError):
        venue_taker_fee("nope", 0.5, 1)


def test_bad_inputs():
    with pytest.raises(ValueError):
        estimate_ev(0.5, 1.2, 10)
    with pytest.raises(ValueError):
        estimate_ev(0.5, 0.5, 0)
    with pytest.raises(ValueError):
        estimate_ev(0.5, 0.5, 10, role="sniper")
    with pytest.raises(ValueError):
        estimate_ev(0.5, 0.5, 10, protocol="V3")


def test_compare_venues_sorted_and_warns():
    res = compare_venues("btc-5m", 0.5, 0.52, 100, 300)
    fees = [r["fee_per_clip_usd"] for r in res["venues"]]
    assert fees == sorted(fees)
    assert res["venues"][0]["venue"] == "Predict.fun PREDICT (-10% referral)"
    assert res["warnings"] and "288" in res["warnings"][0]
    with pytest.raises(ValueError):
        compare_venues("doge-1m")


def test_monthly_table_scales_with_clips():
    rows = {r["venue"]: r for r in monthly_table(200, 100, 0.5, 210)}
    assert rows["Predict.fun PREDICT (base)"]["monthly_fee_usd"] == pytest.approx(6000)
    assert rows["Predict.fun LEGACY (base)"]["monthly_fee_usd"] == pytest.approx(12000)
    assert math.isclose(rows["Polymarket crypto (model)"]["monthly_fee_usd"], 15000)
