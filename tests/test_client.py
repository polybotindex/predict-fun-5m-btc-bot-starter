import json
import random
import time

import pytest

from client import (FixtureTransport, OrderBook, PredictAPIError, PredictClient, WritesDisabled, contract_profile,
                    parse_rate_limit_reset, parse_structured_ratelimit, resolve_network)


# --- RateLimit-Reset parsing (Predict.fun sends no Retry-After) -----------------------------------------------

def test_delta_seconds_is_what_predict_sends():
    assert parse_rate_limit_reset({"RateLimit-Reset": "39"}) == 39.0


def test_header_names_are_case_insensitive():
    assert parse_rate_limit_reset({"ratelimit-reset": "7"}) == 7.0


def test_epoch_seconds_and_millis_tolerated():
    now = 1_800_000_000.0
    assert parse_rate_limit_reset({"RateLimit-Reset": str(now + 12)}, now=now) == pytest.approx(12)
    assert parse_rate_limit_reset({"RateLimit-Reset": str((now + 3) * 1000)}, now=now) == pytest.approx(3)
    assert parse_rate_limit_reset({"RateLimit-Reset": str(now - 50)}, now=now) == 0.0


def test_structured_header_picks_the_exhausted_limit():
    # order placement: rps exhausted (1 s) while rpm still has budget -> wait for the rps window
    h = {"RateLimit": '"rps";r=0;t=1, "rpm";r=120;t=39', "RateLimit-Reset": "39"}
    assert parse_rate_limit_reset(h) == 1.0
    h2 = {"RateLimit": '"rps";r=0;t=1, "rpm";r=0;t=39'}
    assert parse_rate_limit_reset(h2) == 39.0
    assert parse_structured_ratelimit('"rpm";r=239;t=10') == [{"name": "rpm", "r": 239.0, "t": 10.0}]


def test_fallbacks_and_caps():
    assert parse_rate_limit_reset({}) == 1.0
    assert parse_rate_limit_reset({}, default=5) == 5.0
    assert parse_rate_limit_reset({"RateLimit-Reset": "garbage"}) == 1.0
    assert parse_rate_limit_reset({"X-RateLimit-Reset": "4"}) == 4.0
    assert parse_rate_limit_reset({"Retry-After": "2"}) == 2.0
    assert parse_rate_limit_reset({"RateLimit-Reset": "9999"}, max_wait=120) == 120.0


# --- retry behaviour with a fake transport --------------------------------------------------------------------

class SeqTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def ok_body(data):
    return json.dumps({"success": True, "data": data}).encode()


def test_429_waits_ratelimit_reset_plus_jitter_then_succeeds():
    slept = []
    t = SeqTransport([
        (429, {"RateLimit-Reset": "3", "RateLimit-Remaining": "0"}, b'{"success":false,"code":429}'),
        (200, {"RateLimit-Remaining": "200", "RateLimit-Reset": "50"}, ok_body([{"id": 1}])),
    ])
    c = PredictClient(base_url="https://x", api_key="", transport=t, sleep=slept.append, rng=random.Random(1))
    assert c.get_markets() == [{"id": 1}]
    assert len(slept) == 1 and 3.0 <= slept[0] < 4.0  # reset + U(0,1) jitter, no Retry-After needed
    assert c.stats["retries_429"] == 1
    assert c.budget.remaining == 200


def test_429_gives_up_after_max_retries():
    t = SeqTransport([(429, {"RateLimit-Reset": "1"}, b"{}")] * 3)
    c = PredictClient(base_url="https://x", api_key="", transport=t, sleep=lambda s: None, max_retries=2)
    with pytest.raises(PredictAPIError) as e:
        c.get_markets()
    assert e.value.status == 429 and len(t.calls) == 3


def test_5xx_and_network_errors_back_off_exponentially():
    slept = []
    t = SeqTransport([OSError("reset"), (503, {}, b"{}"), (200, {}, ok_body({"id": 7}))])
    c = PredictClient(base_url="https://x", api_key="", transport=t, sleep=slept.append, rng=random.Random(0),
                      backoff_base=0.5, backoff_cap=10)
    assert c.get_market(7) == {"id": 7}
    assert len(slept) == 2 and slept[0] <= 0.5 and slept[1] <= 1.0


def test_4xx_raises_with_api_error_code():
    t = SeqTransport([(400, {}, b'{"success":false,"code":400,"error":"bad_request","message":"nope","trace":"t1"}')])
    c = PredictClient(base_url="https://x", api_key="", transport=t, sleep=lambda s: None)
    with pytest.raises(PredictAPIError) as e:
        c.get_markets()
    assert e.value.code == "bad_request" and e.value.trace == "t1"


def test_proactive_pause_when_budget_nearly_exhausted():
    slept = []
    t = SeqTransport([(200, {"RateLimit-Remaining": "1", "RateLimit-Reset": "5"}, ok_body([])),
                      (200, {"RateLimit-Remaining": "100", "RateLimit-Reset": "5"}, ok_body([]))])
    c = PredictClient(base_url="https://x", api_key="", transport=t, sleep=slept.append, min_remaining=2)
    c.get_markets()
    c.get_markets()
    assert slept and 4.0 < slept[0] <= 5.0


def test_api_key_header_and_no_auth_by_default():
    t = SeqTransport([(200, {}, ok_body([]))])
    c = PredictClient(base_url="https://x", api_key="k123", jwt="", transport=t, sleep=lambda s: None)
    c.get_markets(first=5)
    _, url, headers, _ = t.calls[0]
    assert headers["x-api-key"] == "k123" and "Authorization" not in headers and url.endswith("first=5")


def test_writes_are_refused_on_read_only_client():
    c = PredictClient(base_url="https://x", api_key="", jwt="j", transport=SeqTransport([]))
    with pytest.raises(WritesDisabled):
        c.remove_orders(["1"], "PREDICT")
    with pytest.raises(WritesDisabled):
        c.post_signed_order({}, "PREDICT")


def test_write_endpoints_route_by_protocol():
    t = SeqTransport([(200, {}, b'{"removed":["1"]}'), (200, {}, b'{"removed":["2"]}')])
    c = PredictClient(base_url="https://x", api_key="k", jwt="j", transport=t, allow_writes=True)
    c.remove_orders(["1"], "PREDICT")
    c.remove_orders(["2"], "LEGACY")
    assert t.calls[0][1].endswith("/v2/orders/remove") and json.loads(t.calls[0][3]) == {"ids": ["1"]}
    assert t.calls[1][1].endswith("/v1/orders/remove") and json.loads(t.calls[1][3]) == {"data": {"ids": ["2"]}}
    assert t.calls[0][2]["Authorization"] == "Bearer j"


# --- protocol detection on real captured testnet payloads -----------------------------------------------------

def test_detect_legacy_and_predict_from_fixtures():
    c = PredictClient.offline()
    legacy = c.detect_contract(437)
    assert (legacy.protocol, legacy.source, legacy.fee_model, legacy.order_endpoint, legacy.tie_rule) == \
           ("LEGACY", "category", "legacy_min", "/v1/orders", "DRAW_50_50")
    assert legacy.signs_fee_rate and legacy.token_field == "onChainId"
    up = c.detect_contract(5638522)
    assert (up.protocol, up.fee_model, up.order_endpoint, up.token_field, up.tie_rule) == \
           ("PREDICT", "predict_pow", "/v2/orders", "positionId", "UP")
    assert up.speed_bump_ms == 250 and up.fee_rate_bps == 200 and up.fee_exponent == 1


def test_unknown_protocol_when_category_missing():
    prof = contract_profile({"id": 1, "feeRateBps": 200})
    assert prof.protocol == "UNKNOWN" and prof.order_endpoint == ""


def test_protocol_cache_has_ttl():
    c = PredictClient.offline(protocol_ttl_s=0.0)
    c.detect_contract(437)
    c.detect_contract(437)
    cat_calls = [p for _, p in c.transport.calls if "/categories/" in p]
    assert len(cat_calls) == 2  # ttl 0 -> re-read every time (migrated markets switch protocol)


# --- order book -----------------------------------------------------------------------------------------------

def test_orderbook_sorting_mid_spread_and_no_side():
    b = OrderBook.from_payload({"marketId": 9, "bids": [[0.30, 5], [0.33, 10]], "asks": [[0.40, 1], [0.37, 2]],
                                "updateTimestampMs": 5})
    assert (b.best_bid, b.best_ask, b.mid, b.spread) == (0.33, 0.37, 0.35, 0.04)
    no = b.no_side()
    assert no.best_bid == pytest.approx(0.63) and no.best_ask == pytest.approx(0.67)
    assert OrderBook.from_payload({"marketId": 1}).mid is None


def test_fixture_transport_is_read_only():
    t = FixtureTransport()
    status, _, _ = t("POST", "https://api-testnet.predict.fun/v2/orders", {}, b"{}", 1)
    assert status == 405


def test_resolve_network_defaults():
    assert resolve_network({})["name"] == "testnet"
    assert resolve_network({"PREDICT_API_KEY": "k"})["name"] == "mainnet"
    assert resolve_network({"PREDICT_NETWORK": "testnet", "PREDICT_API_KEY": "k"})["rest"].startswith(
        "https://api-testnet")
    with pytest.raises(ValueError):
        resolve_network({"PREDICT_NETWORK": "devnet"})
