from datetime import datetime, timezone

import pytest

from client import PredictClient, fixtures_captured_at
from round_lifecycle import (AutoRedeemer, Round, RoundTracker, computed_rounds, fair_up_prob, find_series,
                             group_redemptions, in_us_equity_session, measure_resolve_lag, position_engine,
                             resolve_up_down, tie_rule, us_eastern_offset_hours)


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


# --- tie rules ------------------------------------------------------------------------------------------------

def test_predict_flat_round_resolves_up_legacy_is_draw():
    assert resolve_up_down(100.0, 100.0, "PREDICT") == "UP"
    assert resolve_up_down(100.0, 100.0, "LEGACY") == "DRAW"
    assert resolve_up_down(100.0, 99.99, "PREDICT") == "DOWN"
    assert resolve_up_down(100.0, 100.01, "LEGACY") == "UP"
    assert tie_rule("predict") == "UP"
    with pytest.raises(ValueError):
        resolve_up_down(1.0, 1.0, "UNKNOWN")


def test_fair_up_prob_includes_flat_mass():
    assert fair_up_prob(0.49, 0.02, "PREDICT") == pytest.approx(0.51)
    assert fair_up_prob(0.49, 0.02, "LEGACY") == pytest.approx(0.50)


# --- schedules ------------------------------------------------------------------------------------------------

def test_computed_5m_rounds_are_epoch_aligned():
    now = ts("2026-12-30T10:07:13Z")
    rs = computed_rounds("BTC", 300, now, n=3)
    assert [r.slug for r in rs][0] == f"btc-updown-5m-{int(ts('2026-12-30T10:05:00Z'))}"
    assert all(r.ends_at - r.starts_at == 300 for r in rs)
    assert rs[0].phase(now) == "OPEN" and rs[1].phase(now) == "UPCOMING"
    assert rs[0].phase(rs[0].ends_at - 5) == "CLOSING"
    assert rs[0].phase(rs[0].ends_at + 1) == "AWAITING_RESOLUTION"


def test_gtd_two_minute_rule_in_timings():
    r = computed_rounds("BTC", 300, ts("2026-12-30T10:00:10Z"), n=1)[0]
    assert r.timings(ts("2026-12-30T10:02:00Z"))["gtd_can_expire_before_end"] is True
    late = r.timings(ts("2026-12-30T10:03:30Z"))
    assert late["gtd_can_expire_before_end"] is False and "IOC/FOK" in late["order_hint"]


def test_us_dst_offsets():
    assert us_eastern_offset_hours(datetime(2026, 12, 30, 15, tzinfo=timezone.utc)) == -5
    assert us_eastern_offset_hours(datetime(2026, 7, 1, 15, tzinfo=timezone.utc)) == -4
    # 2026 DST starts Sun Mar 8 07:00 UTC, ends Sun Nov 1 06:00 UTC
    assert us_eastern_offset_hours(datetime(2026, 3, 8, 6, 59, tzinfo=timezone.utc)) == -5
    assert us_eastern_offset_hours(datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc)) == -4
    assert us_eastern_offset_hours(datetime(2026, 11, 1, 5, 59, tzinfo=timezone.utc)) == -4
    assert us_eastern_offset_hours(datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc)) == -5


def test_equity_session_and_15m_stock_rounds_skip_closed_hours():
    assert in_us_equity_session(ts("2026-12-30T14:30:00Z"))  # 09:30 EST
    assert not in_us_equity_session(ts("2026-12-30T14:29:59Z"))
    assert not in_us_equity_session(ts("2026-12-30T21:00:00Z"))  # 16:00 EST
    assert not in_us_equity_session(ts("2027-01-02T15:00:00Z"))  # Saturday
    rs = computed_rounds("NVDA", 900, ts("2026-12-30T10:11:00Z"), n=2, asset_class="equity")
    assert rs[0].starts_at == ts("2026-12-30T14:30:00Z") and rs[1].starts_at == ts("2026-12-30T14:45:00Z")
    fri = computed_rounds("SPY", 900, ts("2027-01-08T20:50:00Z"), n=1, asset_class="equity")  # Fri 15:50 ET
    assert fri[0].starts_at == ts("2027-01-08T20:45:00Z")
    weekend = computed_rounds("SPY", 900, ts("2027-01-09T12:00:00Z"), n=1, asset_class="equity")
    assert weekend[0].starts_at == ts("2027-01-11T14:30:00Z")  # Monday open (no holiday calendar: API first)


def test_find_series_by_symbol_and_interval():
    series = [{"slug": "btc-updown-1h", "symbol": "BTC", "intervalSeconds": 3600},
              {"slug": "nvda-updown-15m", "symbol": "NVDA", "intervalSeconds": 900},
              {"slug": "weird-eth-5", "symbol": "ETH", "intervalSeconds": 300}]
    assert find_series(series, "btc", 3600) == "btc-updown-1h"
    assert find_series(series, "NVDA", 900) == "nvda-updown-15m"
    assert find_series(series, "ETH", 300) == "weird-eth-5"
    assert find_series(series, "BTC", 300) is None


# --- real testnet fixtures ------------------------------------------------------------------------------------

def test_tracker_on_fixtures_lists_live_round_and_measures_resolve_lag():
    t = RoundTracker(PredictClient.offline(), now=fixtures_captured_at)
    s = t.schedule("btc-1h", n=2)
    assert s["source"] == "api" and s["series_slug"] == "btc-updown-1h"
    r0 = s["rounds"][0]
    assert r0["market_id"] == 5638522 and r0["protocol"] == "PREDICT" and r0["timings"]["phase"] == "OPEN"
    assert r0["timings"]["tie_rule"] == "UP" and r0["speed_bump_ms"] == 250
    assert 1.0 <= s["measured_resolve_lag_s"] <= 10.0
    assert {x["winner"] for x in s["last_ended"]} <= {"Up", "Down"}


def test_tracker_falls_back_to_computed_for_missing_5m_and_stock_series():
    t = RoundTracker(PredictClient.offline(), now=fixtures_captured_at)
    btc5 = t.schedule("btc-5m", n=2)
    assert btc5["source"] == "computed" and btc5["rounds"][0]["market_id"] == 0
    nvda = t.schedule("nvda-15m", n=1)
    assert nvda["rounds"][0]["starts_at"] == "2026-12-30T14:30:00Z"
    with pytest.raises(ValueError):
        t.schedule("doge-1m")


def test_round_from_api_reads_resolution():
    import json
    from client import FIXTURES_DIR

    ended = json.loads((FIXTURES_DIR / "rounds_btc-updown-1h_ENDED.json").read_text())["data"]
    rounds = [Round.from_api(r, "BTC", 3600) for r in ended]
    for r in rounds:
        expected = "Up" if r.end_price >= r.start_price else "Down"
        assert r.winner == expected and r.phase(r.ends_at + 60) == "RESOLVED"
    assert measure_resolve_lag(rounds) is not None


# --- redeem skeleton ------------------------------------------------------------------------------------------

def test_position_engine_bits_and_grouping():
    binary = (1 << 240) | 12345
    negrisk = (2 << 240) | 999
    assert position_engine(binary) == 1 and position_engine(str(negrisk)) == 2
    g = group_redemptions([{"positionId": str(binary), "amount": "10"}, {"positionId": str(negrisk), "amount": "5"},
                           {"positionId": str(binary + 1), "amount": "3"}])
    assert g["engines"] == ["1", "2"]
    assert g["positionIds"][0] == [str(binary), str(binary + 1)] and g["amounts"][1] == ["5"]


def test_auto_redeemer_only_redeems_resolved_and_dry_runs():
    pid = str((1 << 240) | 7)
    plan = AutoRedeemer(log=lambda m: None).plan(
        [{"positionId": pid, "amount": "100", "marketId": 1}, {"positionId": pid, "amount": "1", "marketId": 2},
         {"positionId": pid, "amount": "0", "marketId": 1}],
        {1: "RESOLVED", 2: "REGISTERED"})
    assert len(plan.eligible) == 1 and len(plan.skipped) == 2
    assert AutoRedeemer(log=lambda m: None).execute(plan)["status"] == "DRY_RUN"
    with pytest.raises(NotImplementedError):
        AutoRedeemer(dry_run=False).execute(plan)
