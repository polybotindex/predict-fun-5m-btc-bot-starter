"""In-process JSON-RPC tests for mcp/server.py + the stdio E2E session (tests/mcp_smoke.py)."""

import json
import os

import pytest

import server  # mcp/server.py (tests/conftest.py puts mcp/ on sys.path)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("PREDICT_OFFLINE", "1")
    monkeypatch.delenv("FEE_TAPE_URL", raising=False)
    monkeypatch.delenv("FEE_TAPE_PATH", raising=False)


def rpc(method, params=None, i=1):
    return server.handle_request({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}})


def call(name, args):
    r = rpc("tools/call", {"name": name, "arguments": args})["result"]
    assert r["isError"] is False, r
    return json.loads(r["content"][0]["text"])


def test_initialize_negotiates_supported_versions():
    assert rpc("initialize", {"protocolVersion": "2024-11-05"})["result"]["protocolVersion"] == "2024-11-05"
    assert rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    assert rpc("initialize")["result"]["serverInfo"]["version"] == "2.0.0"


def test_notifications_get_no_response_and_unknown_method_errors():
    assert server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc("nope/nope")["error"]["code"] == -32601
    assert rpc("resources/list")["result"] == {"resources": []}


def test_all_tools_are_read_only_and_schemas_valid():
    tools = rpc("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == set(server.HANDLERS)
    for t in tools:
        assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["destructiveHint"] is False
        assert t["inputSchema"]["type"] == "object"
        for req in t["inputSchema"].get("required", []):
            assert req in t["inputSchema"]["properties"]


def test_server_never_builds_a_writable_client():
    c = server._client()
    assert c.allow_writes is False and c.jwt == ""


def test_mainnet_without_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("PREDICT_OFFLINE")
    monkeypatch.delenv("PREDICT_API_KEY", raising=False)
    monkeypatch.setenv("PREDICT_NETWORK", "testnet")
    r = rpc("tools/call", {"name": "get_book", "arguments": {"market_id": 1, "network": "mainnet"}})["result"]
    assert r["isError"] is True and "PREDICT_API_KEY" in r["content"][0]["text"]


def test_estimate_ev_matches_fee_module():
    d = call("estimate_ev", {"price": 0.5, "prob": 0.55, "size": 100})
    assert d["fee_usd"] == pytest.approx(1.0) and d["verdict"].startswith("positive")
    leg = call("estimate_ev", {"price": 0.5, "prob": 0.5, "size": 100, "protocol": "LEGACY"})
    assert leg["fee_usd"] == pytest.approx(2.0) and leg["verdict"].startswith("no trade")


def test_compare_venues_and_v1_calculator():
    cv = call("compare_venues", {"market": "btc-5m", "price": 0.5})
    assert len(cv["venues"]) == 6
    v1 = call("calculate_5m_bot_ev", {"clips_per_day": 200, "size_usd": 100, "price": 0.5, "taker_share": 0.5})
    pred = next(v for v in v1["venues"] if v["venue"] == "Predict.fun PREDICT (base)")
    assert pred["monthly_fee_usd"] == pytest.approx(3000)


def test_get_book_offline_legacy_and_predict():
    legacy = call("get_book", {"market_id": 437, "depth": 2})
    assert legacy["contract"]["protocol"] == "LEGACY" and len(legacy["yes_book"]["bids"]) == 2
    assert legacy["no_book"]["best_bid"] == pytest.approx(1 - legacy["yes_book"]["best_ask"])
    assert "taker_buy_yes_at_ask" in legacy
    up = call("get_book", {"market_id": 5638522})
    assert up["contract"]["protocol"] == "PREDICT" and up["contract"]["tie_rule"] == "UP"


def test_get_round_schedule_offline():
    d = call("get_round_schedule", {"targets": ["btc-1h", "btc-5m", "spy-15m"], "rounds": 1})
    src = {s["target"]: s["source"] for s in d["schedules"]}
    assert src == {"btc-1h": "api", "btc-5m": "computed", "spy-15m": "computed"}


def test_fee_tape_example_and_custom_file(tmp_path, monkeypatch):
    d = call("get_fee_tape", {})
    assert d["verified_count"] == 0 and d["status"].startswith("example")
    tape = {"schema": "polybotindex.fee-tape/v1", "entries": [
        {"venue": "predict", "protocol": "PREDICT", "price": 0.5, "shares": 100, "fee_usdt": 0.45, "fee_rate_bps": 200,
         "fee_exponent": 1, "referral": True, "tx_hash": "0xabc", "verified": True},
        {"venue": "polymarket", "price": 0.5, "shares": 100, "fee_usdt": 1.30, "verified": False}]}
    p = tmp_path / "tape.json"
    p.write_text(json.dumps(tape))
    monkeypatch.setenv("FEE_TAPE_PATH", str(p))
    d = call("get_fee_tape", {})
    assert d["verified_count"] == 1
    assert d["rows"][0]["model_fee_usdt"] == pytest.approx(0.45)  # 180 bps after referral
    assert d["rows"][0]["deviation_bps_of_notional"] == pytest.approx(0.0)
    assert d["rows"][1]["deviation_bps_of_notional"] == pytest.approx((1.30 - 1.25) / 50 * 1e4)
    only = call("get_fee_tape", {"venue": "polymarket"})
    assert len(only["rows"]) == 1


def test_fee_tape_url_must_be_https(monkeypatch):
    monkeypatch.setenv("FEE_TAPE_URL", "http://insecure.example/tape.json")
    r = rpc("tools/call", {"name": "get_fee_tape", "arguments": {}})["result"]
    assert r["isError"] is True


def test_checklist_is_neutral_by_default():
    d = call("get_fresh_wallet_checklist", {})
    assert "0FTJU" not in json.dumps(d) and "<OPTIONAL_CODE>" in d["optional_referral_snippet"]
    d2 = call("get_fresh_wallet_checklist", {"referral_code": "MYCODE"})
    assert "MYCODE" in d2["optional_referral_snippet"]


def test_stdio_end_to_end_session():
    import mcp_smoke  # tests/mcp_smoke.py

    assert mcp_smoke.main(live=False) == 0
