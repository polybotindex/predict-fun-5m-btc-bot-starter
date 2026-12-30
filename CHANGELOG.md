# Changelog

## 2.0.0 — 2026-12-30

Production upgrade. Every protocol fact re-verified against dev.predict.fun and the live API.

### Added
- `client.py` — stdlib REST client: `RateLimit-Reset` + structured `RateLimit` parsing, 429/5xx retries with jitter, proactive budget pause, LEGACY vs PREDICT `ContractProfile`, `OrderBook` with derived No side, offline fixture transport, guarded write helpers.
- `risk.py` — dry-run default, deterministic `client_order_id` → order `salt`, position / gross / daily-loss / open-order / rate limits, kill-switch, `OrderGateway` with cancel-on-disconnect.
- `round_lifecycle.py` — series discovery for 5m BTC/ETH and 15m NVDA/MSFT/SPY/AVGO, round phases and timings, GTD 2-minute rule, tie rule per protocol, US equity session, measured resolve lag, auto-redeem plan.
- `demo.py` + `Makefile` (`make demo`, `make test`, `make mcp-e2e`, `make check`, `make docker-smoke`).
- MCP tools `get_book`, `get_round_schedule`, `estimate_ev`, `compare_venues`, `get_fee_tape`; tool annotations (`readOnlyHint`), protocol-version negotiation, JSON-RPC batches.
- `fixtures/testnet/` (real public testnet responses), `data/fee-tape.example.json` (fee-tape schema v1).
- 86 pytest tests, stdio MCP E2E (`tests/mcp_smoke.py`), GitHub Actions (py3.9–3.13, websockets 12, Docker smoke, daily live-testnet canary).

### Changed
- `ws_stream.py` rewritten: verified deflate negotiation, heartbeat echo, `system` reconnect notices, docs backoff schedule, snapshot ordering + REST resync, `on_disconnect` hooks; works with websockets 12 → 17.
- `fee_ev.py`: Predict.fun fees now follow the market's protocol. **PREDICT markets** (incl. up/down rounds) use `rate × (p(1−p))^exp`, i.e. 1.00% of notional at 0.50 for 200 bps — v1 applied the LEGACY `min(p, 1−p)` curve (2.00%) everywhere. Referral discount rounds up to a whole bp.
- Tie rule corrected: PREDICT up/down rounds resolve Up on a flat price (never 50/50); only LEGACY rounds resolve 50/50.
- WebSocket compression wording: the server currently warns (`compression_required` notice) and will refuse uncompressed handshakes with HTTP 400 from the announced date.
- `requirements.txt` → `websockets` only (requests / python-dotenv no longer needed).
- Referral handling: one disclosure line in the README, `REF_CODE` in `.env.example`, explicit confirmation in `preflight.py --bind-ref`; MCP checklist no longer defaults to any code.
