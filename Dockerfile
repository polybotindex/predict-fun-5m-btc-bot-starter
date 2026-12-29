# Minimal zero-dependency Docker image for Glama.ai & stdio MCP runners
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY mcp/server.py /app/mcp/server.py
COPY fee_ev.py /app/fee_ev.py
COPY LICENSE /app/LICENSE

# Run as non-root user for hardened MCP sandbox execution
RUN useradd --create-home --shell /usr/sbin/nologin mcpuser
USER mcpuser

ENTRYPOINT ["python3", "/app/mcp/server.py"]
