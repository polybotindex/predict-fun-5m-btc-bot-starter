# Read-only MCP server image for Glama.ai & any stdio MCP runner. Stdlib only — no pip install.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY client.py fee_ev.py round_lifecycle.py LICENSE /app/
COPY mcp/server.py /app/mcp/server.py
COPY fixtures /app/fixtures
COPY data/fee-tape.example.json /app/data/fee-tape.example.json

# Non-root, no secrets baked in. Optional env at runtime: PREDICT_NETWORK, PREDICT_API_KEY (read-only key),
# PREDICT_OFFLINE=1, FEE_TAPE_URL.
RUN useradd --create-home --shell /usr/sbin/nologin mcpuser && python3 -m py_compile /app/*.py /app/mcp/server.py
USER mcpuser

ENTRYPOINT ["python3", "/app/mcp/server.py"]
