# Predict.fun 5m bot starter — zero-friction targets. `make demo` = 2-minute tour on public testnet data.
PY ?= python3
VENV ?= .venv
BIN := $(VENV)/bin
VPY := $(BIN)/python
PIP := $(VPY) -m pip install -q --disable-pip-version-check
IMAGE ?= predict-fun-5m-mcp

.DEFAULT_GOAL := help
.PHONY: help install dev demo demo-offline test compile mcp-e2e mcp-e2e-live check preflight ev rounds stream docker-build docker-smoke clean

help: ## list targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  make %-14s %s\n", $$1, $$2}'

$(BIN)/.installed: requirements.txt
	$(PY) -m venv $(VENV)
	$(PIP) -r requirements.txt
	@touch $@

install: $(BIN)/.installed ## venv + runtime deps (websockets only)

$(BIN)/.dev: $(BIN)/.installed requirements-dev.txt
	$(PIP) -r requirements-dev.txt
	@touch $@

dev: $(BIN)/.dev ## + pytest

demo: install ## live testnet demo: fees, rounds, books, WS deflate stream, risk dry-run (no key, ~30s)
	$(VPY) demo.py

demo-offline: ## same tour on bundled real testnet snapshots (stdlib only, no network)
	$(PY) demo.py --offline

test: dev ## pytest unit + stdio MCP tests
	$(VPY) -m pytest -q

compile: ## py_compile every module
	$(PY) -m py_compile client.py ws_stream.py risk.py round_lifecycle.py fee_ev.py preflight.py demo.py mcp/server.py tests/*.py

mcp-e2e: ## stdio JSON-RPC end-to-end check of mcp/server.py (offline fixtures)
	$(PY) tests/mcp_smoke.py

mcp-e2e-live: ## same, against live testnet
	$(PY) tests/mcp_smoke.py --live

check: compile test mcp-e2e demo-offline ## everything CI runs

preflight: install ## REST/WS/rate-limit/protocol checks (+ optional --bind-ref step)
	$(VPY) preflight.py

ev: ## fee & EV table (stdlib)
	$(PY) fee_ev.py

rounds: ## active/next rounds for 5m BTC/ETH + 15m stocks (stdlib)
	$(PY) round_lifecycle.py

stream: install ## stream a book: make stream MARKET=<id>
	$(VPY) ws_stream.py --market-id $(MARKET) --duration $(or $(DURATION),60)

docker-build: ## build the Glama-compatible MCP image
	docker build -t $(IMAGE) .

docker-smoke: docker-build ## initialize + tools/list through the container
	printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | docker run -i --rm -e PREDICT_OFFLINE=1 $(IMAGE)

clean:
	rm -rf $(VENV) .pytest_cache __pycache__ */__pycache__
