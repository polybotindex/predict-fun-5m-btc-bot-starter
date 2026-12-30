#!/usr/bin/env python3
"""Risk layer for short-round bots: dry-run by default, idempotent client order ids, limits, kill-switch,
cancel-on-disconnect. Stdlib only.

Two keys are needed to send anything real:
    1. LIVE_TRADING=1 in the environment (default 0 = dry-run / paper),
    2. a signer callback you wire yourself (official Predict SDK builds + signs the EIP-712 order).
Without both, OrderGateway only journals PAPER orders and never touches the network.

Idempotency: client_order_id is a deterministic hash of (strategy, market, side, price, size, round). The order
`salt` is derived from it, so a retried submit produces the SAME signed order hash and Predict answers
`create_order_duplicate_order` instead of placing twice (dev.predict.fun/predict/resources/errors).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

SIDES = ("BUY", "SELL")
TIME_IN_FORCE = ("GTD", "IOC", "FOK")


def _env_float(env: Mapping[str, str], key: str, default: float) -> float:
    try:
        return float(env.get(key, "") or default)
    except ValueError:
        return default


@dataclass
class RiskConfig:
    dry_run: bool = True
    max_order_usd: float = 25.0
    max_position_usd: float = 100.0  # per market, absolute
    max_gross_exposure_usd: float = 300.0  # all markets
    max_daily_loss_usd: float = 50.0  # realized + fees, UTC day
    max_open_orders: int = 10
    max_orders_per_minute: int = 30
    allow_unknown_protocol: bool = False
    kill_file: str = "KILL"  # `touch KILL` in the working dir halts new orders

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "RiskConfig":
        env = os.environ if env is None else env
        return cls(
            dry_run=(env.get("LIVE_TRADING", "0").strip() != "1"),
            max_order_usd=_env_float(env, "RISK_MAX_ORDER_USD", cls.max_order_usd),
            max_position_usd=_env_float(env, "RISK_MAX_POSITION_USD", cls.max_position_usd),
            max_gross_exposure_usd=_env_float(env, "RISK_MAX_GROSS_USD", cls.max_gross_exposure_usd),
            max_daily_loss_usd=_env_float(env, "RISK_MAX_DAILY_LOSS_USD", cls.max_daily_loss_usd),
            max_open_orders=int(_env_float(env, "RISK_MAX_OPEN_ORDERS", cls.max_open_orders)),
            max_orders_per_minute=int(_env_float(env, "RISK_MAX_ORDERS_PER_MIN", cls.max_orders_per_minute)),
            kill_file=env.get("RISK_KILL_FILE", cls.kill_file),
        )


def make_client_order_id(strategy: str, market_id: int, side: str, price: float, size_usd: float,
                         round_key: str = "", nonce: int = 0) -> str:
    """Deterministic id: the same decision in the same round always maps to the same id."""
    raw = f"{strategy}|{int(market_id)}|{side.upper()}|{price:.6f}|{size_usd:.6f}|{round_key}|{int(nonce)}"
    return "pfb-" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def salt_from_client_order_id(client_order_id: str) -> str:
    """Order salt (decimal string) derived from the client order id -> retries re-sign the same hash."""
    return str(int(hashlib.sha256(client_order_id.encode()).hexdigest()[:15], 16))


@dataclass
class OrderIntent:
    market_id: int
    side: str  # BUY / SELL of the outcome below
    price: float
    size_usd: float
    protocol: str = "PREDICT"
    outcome_index: int = 1  # indexSet: 1 = Yes/Up, 2 = No/Down
    time_in_force: str = "GTD"
    post_only: bool = False
    strategy: str = "default"
    round_key: str = ""
    client_order_id: str = ""

    def __post_init__(self) -> None:
        self.side = self.side.upper()
        if self.side not in SIDES:
            raise ValueError(f"side must be one of {SIDES}")
        if self.time_in_force not in TIME_IN_FORCE:
            raise ValueError(f"time_in_force must be one of {TIME_IN_FORCE}")
        if not (0.0 < float(self.price) < 1.0):
            raise ValueError("price must be in (0, 1)")
        if not self.client_order_id:
            self.client_order_id = make_client_order_id(self.strategy, self.market_id, self.side, self.price,
                                                        self.size_usd, self.round_key)

    @property
    def signed_exposure(self) -> float:
        return self.size_usd if self.side == "BUY" else -self.size_usd


@dataclass
class RiskDecision:
    ok: bool
    reasons: List[str] = field(default_factory=list)


class KillSwitch:
    def __init__(self, kill_file: str = "KILL", env: Optional[Mapping[str, str]] = None):
        self.kill_file = kill_file
        self.env = os.environ if env is None else env
        self._reason: Optional[str] = None

    def trip(self, reason: str) -> None:
        if not self._reason:
            self._reason = reason

    def reset(self) -> None:
        self._reason = None

    @property
    def reason(self) -> Optional[str]:
        if self._reason:
            return self._reason
        if self.env.get("KILL_SWITCH", "0").strip() == "1":
            return "env KILL_SWITCH=1"
        if self.kill_file and Path(self.kill_file).exists():
            return f"kill file {self.kill_file!r} present"
        return None

    @property
    def tripped(self) -> bool:
        return self.reason is not None


class RiskManager:
    def __init__(self, config: Optional[RiskConfig] = None, kill_switch: Optional[KillSwitch] = None,
                 clock: Callable[[], float] = time.time):
        self.cfg = config or RiskConfig()
        self.kill = kill_switch or KillSwitch(self.cfg.kill_file)
        self.clock = clock
        self.positions: Dict[int, float] = {}  # market -> signed USD exposure
        self.open_orders: Dict[str, OrderIntent] = {}
        self.realized_pnl_today = 0.0
        self._day = self._utc_day()
        self._order_times: List[float] = []
        self._lock = threading.Lock()

    def _utc_day(self) -> str:
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc).strftime("%Y-%m-%d")

    def _roll_day(self) -> None:
        day = self._utc_day()
        if day != self._day:
            self._day, self.realized_pnl_today = day, 0.0
            if self.kill.reason and self.kill.reason.startswith("daily loss"):
                self.kill.reset()

    @property
    def gross_exposure(self) -> float:
        return sum(abs(v) for v in self.positions.values())

    def check(self, intent: OrderIntent, protocol_known: bool = True) -> RiskDecision:
        with self._lock:
            self._roll_day()
            reasons: List[str] = []
            if self.kill.tripped:
                reasons.append(f"kill-switch: {self.kill.reason}")
            if intent.size_usd <= 0:
                reasons.append("size must be > 0")
            if intent.size_usd > self.cfg.max_order_usd:
                reasons.append(f"order ${intent.size_usd:.2f} > max_order_usd ${self.cfg.max_order_usd:.2f}")
            pending = sum(o.signed_exposure for o in self.open_orders.values() if o.market_id == intent.market_id)
            new_pos = self.positions.get(intent.market_id, 0.0) + pending + intent.signed_exposure
            if abs(new_pos) > self.cfg.max_position_usd + 1e-9:
                reasons.append(f"position ${abs(new_pos):.2f} would exceed max_position_usd ${self.cfg.max_position_usd:.2f}")
            gross = self.gross_exposure + sum(o.size_usd for o in self.open_orders.values()) + intent.size_usd
            if gross > self.cfg.max_gross_exposure_usd + 1e-9:
                reasons.append(f"gross exposure ${gross:.2f} > ${self.cfg.max_gross_exposure_usd:.2f}")
            if len(self.open_orders) >= self.cfg.max_open_orders:
                reasons.append(f"open orders {len(self.open_orders)} >= {self.cfg.max_open_orders}")
            now = self.clock()
            self._order_times = [t for t in self._order_times if now - t < 60]
            if len(self._order_times) >= self.cfg.max_orders_per_minute:
                reasons.append(f"order rate >= {self.cfg.max_orders_per_minute}/min")
            if -self.realized_pnl_today >= self.cfg.max_daily_loss_usd:
                reasons.append(f"daily loss ${-self.realized_pnl_today:.2f} >= ${self.cfg.max_daily_loss_usd:.2f}")
            if not protocol_known and not self.cfg.allow_unknown_protocol:
                reasons.append("market protocol UNKNOWN (LEGACY vs PREDICT) — refusing to trade")
            return RiskDecision(ok=not reasons, reasons=reasons)

    def on_order_accepted(self, intent: OrderIntent) -> None:
        with self._lock:
            self.open_orders[intent.client_order_id] = intent
            self._order_times.append(self.clock())

    def on_order_closed(self, client_order_id: str) -> None:
        with self._lock:
            self.open_orders.pop(client_order_id, None)

    def on_fill(self, client_order_id: str, filled_usd: float, fee_usd: float = 0.0) -> None:
        with self._lock:
            intent = self.open_orders.get(client_order_id)
            if intent is None:
                return
            sign = 1.0 if intent.side == "BUY" else -1.0
            self.positions[intent.market_id] = self.positions.get(intent.market_id, 0.0) + sign * filled_usd
            self.realized_pnl_today -= fee_usd
            if filled_usd >= intent.size_usd - 1e-9:
                self.open_orders.pop(client_order_id, None)
        self._check_loss()

    def on_settlement(self, market_id: int, pnl_usd: float) -> None:
        with self._lock:
            self._roll_day()
            self.realized_pnl_today += pnl_usd
            self.positions.pop(market_id, None)
        self._check_loss()

    def _check_loss(self) -> None:
        if -self.realized_pnl_today >= self.cfg.max_daily_loss_usd:
            self.kill.trip(f"daily loss ${-self.realized_pnl_today:.2f} >= limit ${self.cfg.max_daily_loss_usd:.2f}")


Signer = Callable[[OrderIntent, str], Dict[str, Any]]  # (intent, salt) -> signed payload for POST /v2/orders


class OrderGateway:
    """The ONLY path to the exchange. Dry-run journals paper orders; live mode needs LIVE_TRADING=1 + signer."""

    def __init__(self, risk: RiskManager, client: Any = None, signer: Optional[Signer] = None,
                 journal_path: Optional[str] = None, log: Callable[[str], None] = print):
        self.risk, self.client, self.signer, self.log = risk, client, signer, log
        self.journal_path = journal_path
        self.records: Dict[str, Dict[str, Any]] = {}
        self.exchange_ids: Dict[str, str] = {}  # client_order_id -> exchange orderId

    @property
    def live(self) -> bool:
        return not self.risk.cfg.dry_run

    def _journal(self, rec: Dict[str, Any]) -> None:
        if self.journal_path:
            with open(self.journal_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")

    def submit(self, intent: OrderIntent, protocol_known: bool = True) -> Dict[str, Any]:
        cid = intent.client_order_id
        if cid in self.records:  # idempotent: same decision twice -> same result, no second order
            rec = dict(self.records[cid])
            rec["idempotent_replay"] = True
            return rec
        decision = self.risk.check(intent, protocol_known=protocol_known)
        base = {"client_order_id": cid, "ts": time.time(), "intent": asdict(intent),
                "salt": salt_from_client_order_id(cid)}
        if not decision.ok:
            rec = {**base, "status": "REJECTED_BY_RISK", "reasons": decision.reasons}
            self.log(f"[RISK] blocked {cid}: {'; '.join(decision.reasons)}")
            self._journal(rec)
            return rec  # not cached: a later retry may pass once limits allow
        if not self.live:
            rec = {**base, "status": "PAPER_ACCEPTED", "mode": "dry-run"}
            self.risk.on_order_accepted(intent)
            self.records[cid] = rec
            self._journal(rec)
            self.log(f"[PAPER] {intent.side} {intent.size_usd:.2f}$ @ {intent.price} m={intent.market_id} cid={cid}")
            return rec
        if self.signer is None or self.client is None:
            rec = {**base, "status": "REJECTED_NO_SIGNER",
                   "reasons": ["LIVE_TRADING=1 but no signer/client wired — see README 'Going live'"]}
            self._journal(rec)
            return rec
        payload = self.signer(intent, base["salt"])
        try:
            resp = self.client.post_signed_order(payload, intent.protocol)
            status = "LIVE_ACCEPTED"
        except Exception as exc:  # duplicate = it was already placed by an earlier attempt
            if getattr(exc, "code", "") == "create_order_duplicate_order":
                resp, status = {"duplicate": True}, "LIVE_DUPLICATE_ALREADY_PLACED"
            else:
                rec = {**base, "status": "LIVE_ERROR", "error": str(exc)}
                self._journal(rec)
                return rec
        data = resp.get("data", resp) if isinstance(resp, dict) else {}
        if isinstance(data, dict) and data.get("orderId"):
            self.exchange_ids[cid] = str(data["orderId"])
        rec = {**base, "status": status, "response": data}
        self.risk.on_order_accepted(intent)
        self.records[cid] = rec
        self._journal(rec)
        return rec

    def cancel_all(self, reason: str = "manual") -> Dict[str, Any]:
        """Cancel every open order. Registered as the WS on_disconnect hook (cancel-on-disconnect)."""
        open_ids = list(self.risk.open_orders)
        result: Dict[str, Any] = {"reason": reason, "count": len(open_ids), "mode": "live" if self.live else "dry-run"}
        if self.live and self.client is not None:
            by_proto: Dict[str, List[str]] = {}
            for cid in open_ids:
                xid = self.exchange_ids.get(cid)
                if xid:
                    by_proto.setdefault(self.risk.open_orders[cid].protocol, []).append(xid)
            result["exchange"] = {}
            for proto, ids in by_proto.items():
                for i in range(0, len(ids), 100):  # API removes up to 100 ids per call
                    try:
                        result["exchange"][proto] = self.client.remove_orders(ids[i:i + 100], proto)
                    except Exception as exc:
                        result.setdefault("errors", []).append(f"{proto}: {exc}")
        for cid in open_ids:
            self.risk.on_order_closed(cid)
            if cid in self.records:
                self.records[cid]["status"] += "|CANCELLED"
        self.log(f"[CANCEL-ALL] {reason}: {len(open_ids)} order(s) ({result['mode']})")
        self._journal({"event": "cancel_all", **result, "ts": time.time()})
        return result

    def on_disconnect(self, reason: str = "ws_disconnect") -> Dict[str, Any]:
        return self.cancel_all(reason)

    def kill(self, reason: str) -> Dict[str, Any]:
        self.risk.kill.trip(reason)
        return self.cancel_all(f"kill-switch: {reason}")
