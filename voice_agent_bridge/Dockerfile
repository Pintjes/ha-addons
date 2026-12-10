FROM python:3.14-slim

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG CLAUDE_CODE_VERSION=2.1.322
ARG HA_MCP_VERSION=9.5.0
# Given by the Supervisor when it builds the app; empty otherwise (the gateway then asks the Supervisor)
ARG BUILD_VERSION=""

ENV PATH="/root/.local/bin:${PATH}" \
    APP_VERSION="${BUILD_VERSION}" \
    DISABLE_AUTOUPDATER=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_CODE_VERSION}" \
    && claude --version \
    && pip install --no-cache-dir "ha-mcp==${HA_MCP_VERSION}"

COPY gateway.py memory.py prompts.py config_files.py position.py mcp_proxy.py scheduler.py blocked.py /app/
COPY web /app/web
COPY LICENSE /LICENSE
WORKDIR /app

LABEL \
    io.hass.name="Domaestro" \
    io.hass.description="Talk to Claude through Assist and your voice satellites" \
    io.hass.type="addon" \
    io.hass.arch="amd64|aarch64" \
    org.opencontainers.image.title="Domaestro" \
    org.opencontainers.image.authors="Pintjes" \
    org.opencontainers.image.source="https://github.com/Pintjes/ha-addons" \
    org.opencontainers.image.licenses="LicenseRef-Proprietary"

CMD [ "python3", "-u", "/app/gateway.py" ]
