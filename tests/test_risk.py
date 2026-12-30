import json

import pytest

from risk import (KillSwitch, OrderGateway, OrderIntent, RiskConfig, RiskManager, make_client_order_id,
                  salt_from_client_order_id)


def mk(cfg=None, clock=None):
    cfg = cfg or RiskConfig(kill_file="")
    rm = RiskManager(cfg, KillSwitch(kill_file="", env={}), clock=clock or (lambda: 1_800_000_000.0))
    return rm, OrderGateway(rm, log=lambda m: None)


def intent(**kw):
    base = dict(market_id=1, side="BUY", price=0.5, size_usd=10, strategy="t", round_key="r1")
    base.update(kw)
    return OrderIntent(**base)


def test_dry_run_is_the_default_everywhere():
    assert RiskConfig().dry_run is True
    assert RiskConfig.from_env({}).dry_run is True
    assert RiskConfig.from_env({"LIVE_TRADING": "true"}).dry_run is True  # only the exact "1" flips it
    assert RiskConfig.from_env({"LIVE_TRADING": "1"}).dry_run is False


def test_dry_run_never_touches_the_network():
    class Boom:
        def post_signed_order(self, *a, **k):
            raise AssertionError("network called in dry-run")

    rm = RiskManager(RiskConfig(kill_file=""), KillSwitch("", env={}))
    gw = OrderGateway(rm, client=Boom(), signer=lambda i, s: {}, log=lambda m: None)
    assert gw.submit(intent())["status"] == "PAPER_ACCEPTED"


def test_client_order_id_is_deterministic_and_salt_stable():
    a = make_client_order_id("s", 1, "buy", 0.5, 10, "r1")
    b = make_client_order_id("s", 1, "BUY", 0.5, 10, "r1")
    c = make_client_order_id("s", 1, "BUY", 0.5, 10, "r2")
    assert a == b != c and a.startswith("pfb-")
    assert salt_from_client_order_id(a) == salt_from_client_order_id(b)
    assert salt_from_client_order_id(a).isdigit()


def test_idempotent_submit_does_not_double_place():
    rm, gw = mk()
    r1 = gw.submit(intent())
    r2 = gw.submit(intent())
    assert r1["status"] == "PAPER_ACCEPTED" and r2.get("idempotent_replay") is True
    assert len(rm.open_orders) == 1


def test_order_size_and_position_limits():
    rm, gw = mk(RiskConfig(max_order_usd=25, max_position_usd=40, kill_file=""))
    assert gw.submit(intent(size_usd=30))["status"] == "REJECTED_BY_RISK"
    assert gw.submit(intent(size_usd=25))["status"] == "PAPER_ACCEPTED"
    blocked = gw.submit(intent(size_usd=20, strategy="other"))
    assert blocked["status"] == "REJECTED_BY_RISK" and any("max_position_usd" in r for r in blocked["reasons"])
    # selling reduces exposure -> allowed
    assert gw.submit(intent(side="SELL", size_usd=20, strategy="flat"))["status"] == "PAPER_ACCEPTED"


def test_gross_exposure_and_open_order_caps():
    rm, gw = mk(RiskConfig(max_open_orders=2, max_gross_exposure_usd=1000, kill_file=""))
    gw.submit(intent(market_id=1))
    gw.submit(intent(market_id=2))
    r = gw.submit(intent(market_id=3))
    assert any("open orders" in x for x in r["reasons"])
    rm2, gw2 = mk(RiskConfig(max_gross_exposure_usd=15, kill_file=""))
    gw2.submit(intent(market_id=1))
    assert any("gross exposure" in x for x in gw2.submit(intent(market_id=2))["reasons"])


def test_order_rate_limit():
    rm, gw = mk(RiskConfig(max_orders_per_minute=2, max_open_orders=99, max_gross_exposure_usd=1e9,
                           max_position_usd=1e9, kill_file=""))
    gw.submit(intent(market_id=1))
    gw.submit(intent(market_id=2))
    assert any("order rate" in x for x in gw.submit(intent(market_id=3))["reasons"])


def test_daily_loss_trips_kill_switch_and_resets_next_utc_day():
    now = [1_800_000_000.0]
    rm, gw = mk(RiskConfig(max_daily_loss_usd=15, kill_file=""), clock=lambda: now[0])
    rm.on_settlement(1, -10)
    assert gw.submit(intent(strategy="a"))["status"] == "PAPER_ACCEPTED"
    rm.on_settlement(2, -6)
    assert rm.kill.tripped and "daily loss" in rm.kill.reason
    assert gw.submit(intent(strategy="b"))["status"] == "REJECTED_BY_RISK"
    now[0] += 86_400
    assert gw.submit(intent(strategy="c", market_id=5))["status"] == "PAPER_ACCEPTED"
    assert not rm.kill.tripped


def test_fees_count_towards_daily_loss():
    rm, gw = mk(RiskConfig(max_daily_loss_usd=1, kill_file=""))
    r = gw.submit(intent())
    rm.on_fill(r["client_order_id"], 10, fee_usd=1.5)
    assert rm.kill.tripped and rm.positions[1] == 10 and not rm.open_orders


def test_kill_switch_file_env_and_manual(tmp_path):
    f = tmp_path / "KILL"
    ks = KillSwitch(str(f), env={})
    assert not ks.tripped
    f.write_text("stop")
    assert ks.tripped and "kill file" in ks.reason
    assert KillSwitch("", env={"KILL_SWITCH": "1"}).tripped
    rm, gw = mk()
    gw.submit(intent())
    res = gw.kill("manual test")
    assert res["count"] == 1 and not rm.open_orders
    assert gw.submit(intent(strategy="x"))["status"] == "REJECTED_BY_RISK"


def test_cancel_on_disconnect_clears_paper_orders(tmp_path):
    rm, gw = mk()
    gw.journal_path = str(tmp_path / "j.jsonl")
    gw.submit(intent(market_id=1))
    gw.submit(intent(market_id=2))
    res = gw.on_disconnect("ws_disconnect")
    assert res["count"] == 2 and res["mode"] == "dry-run" and not rm.open_orders
    lines = [json.loads(l) for l in open(gw.journal_path)]
    assert lines[-1]["event"] == "cancel_all" and lines[-1]["reason"] == "ws_disconnect"


def test_unknown_protocol_is_refused():
    rm, gw = mk()
    r = gw.submit(intent(), protocol_known=False)
    assert r["status"] == "REJECTED_BY_RISK" and any("UNKNOWN" in x for x in r["reasons"])


def test_live_mode_requires_signer():
    rm = RiskManager(RiskConfig(dry_run=False, kill_file=""), KillSwitch("", env={}))
    gw = OrderGateway(rm, client=object(), signer=None, log=lambda m: None)
    assert gw.submit(intent())["status"] == "REJECTED_NO_SIGNER"


def test_live_mode_duplicate_means_already_placed_and_cancel_routes_by_protocol():
    class Dup(Exception):
        code = "create_order_duplicate_order"

    class FakeClient:
        def __init__(self):
            self.removed = []
            self.posted = 0

        def post_signed_order(self, payload, protocol):
            self.posted += 1
            if self.posted == 1:
                return {"success": True, "data": {"orderId": "123456789012345678901", "orderHash": "0xabc"}}
            raise Dup("dup")

        def remove_orders(self, ids, protocol):
            self.removed.append((protocol, ids))
            return {"removed": ids}

    fc = FakeClient()
    seen = []
    rm = RiskManager(RiskConfig(dry_run=False, kill_file=""), KillSwitch("", env={}))
    gw = OrderGateway(rm, client=fc, signer=lambda i, salt: seen.append(salt) or {"order": {"salt": salt}},
                      log=lambda m: None)
    r1 = gw.submit(intent())
    assert r1["status"] == "LIVE_ACCEPTED" and gw.exchange_ids[r1["client_order_id"]] == "123456789012345678901"
    r2 = gw.submit(intent(strategy="other"))
    assert r2["status"] == "LIVE_DUPLICATE_ALREADY_PLACED"
    gw.cancel_all("test")
    assert fc.removed == [("PREDICT", ["123456789012345678901"])]


def test_intent_validation():
    with pytest.raises(ValueError):
        intent(side="LONG")
    with pytest.raises(ValueError):
        intent(price=1.0)
    with pytest.raises(ValueError):
        intent(time_in_force="GTC")
