FROM node:22-bookworm@sha256:e13726ca604184d7a91fcacab1fc09eefd642dc28e79ac34e85540dd93b78cfb AS frontend-build

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm test && npm run build

FROM ubuntu:24.04@sha256:73b999393d07f2bf65a40373778a44dc9a6d54ad7718d29247d8ff9413c4d6a8 AS runtime-common

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV PATH="/opt/venv/bin:${PATH}"
ENV PYTHONPATH="/app/services/gateway-api:/app/cli"

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    coreutils \
    curl \
    docker.io \
    findutils \
    git \
    openssh-client \
    procps \
    python3 \
    python3-pip \
    python3-venv \
    tini \
  && apt-get install -y --no-install-recommends --only-upgrade libc6=2.39-0ubuntu8.12 libc-bin=2.39-0ubuntu8.12 \
  && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 10001 appuser

WORKDIR /app

COPY requirements.txt constraints-production.txt /app/
RUN python3 -m venv /opt/venv \
  && /opt/venv/bin/pip install --no-cache-dir --upgrade pip==26.2.1 \
  && /opt/venv/bin/pip install --no-cache-dir --constraint /app/constraints-production.txt -r /app/requirements.txt

COPY pyproject.toml alembic.ini /app/
COPY .dockerignore /app/.dockerignore
COPY services /app/services
COPY cli /app/cli
COPY scripts /app/scripts
COPY configs /app/configs
COPY contracts /app/contracts
COPY docs/contracts /app/docs/contracts
COPY openapi /app/openapi
COPY asyncapi /app/asyncapi
COPY schemas /app/schemas
COPY database /app/database
COPY --from=frontend-build /frontend/dist /app/frontend/dist

RUN install -d -m 755 /etc/gateway \
  && install -m 444 /dev/null /etc/gateway/ssh_known_hosts \
  && mkdir -p /workspace /data /auth \
  && chown -R appuser:appuser /workspace /data /auth /app

EXPOSE 8000

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "gateway_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM runtime-common AS community

ENV GATEWAY_DEV_AUTH=false \
    GATEWAY_DOCKER_ENABLED=false \
    GATEWAY_SSH_KNOWN_HOSTS_POLICY=reject \
    GATEWAY_SSH_KNOWN_HOSTS_PATH=/etc/gateway/ssh_known_hosts \
    GATEWAY_SSH_COMMAND_PROFILE_DEFAULT=restricted \
    GATEWAY_AGENT_ALLOW_UNVERIFIED_GIT_CONTEXT=false \
    GATEWAY_MCP_UPSTREAM_ALLOW_PRIVATE_NETWORKS=false \
    GATEWAY_MCP_UPSTREAM_ALLOW_INSECURE_HTTP=false \
    GATEWAY_MCP_TRUSTED_INTERNAL_ENDPOINTS="" \
    GATEWAY_MCP_FEDERATION_WRITES_PAUSED=true \
    GATEWAY_LUP_ENABLED=false \
    GATEWAY_LUP_MCP_TRAFFIC_ENABLED=false \
    GATEWAY_AFFINE_PROVIDER_ENABLED=false \
    GATEWAY_AFFINE_PROVIDER_WRITE_ENABLED=false \
    GATEWAY_OBSIDIAN_PROVIDER_ENABLED=false \
    GATEWAY_OBSIDIAN_PROVIDER_WRITE_ENABLED=false \
    GATEWAY_AFFINE_APPROVAL_PROJECTION_ENABLED=false \
    GATEWAY_AFFINE_APPROVAL_VOTE_BRIDGE_ENABLED=false \
    GATEWAY_AUTONOMY_ENABLED=false \
    GATEWAY_AUTONOMY_EMERGENCY_STOP=true \
    GATEWAY_RESEARCH_PERSISTENT_WRITES_ENABLED=false \
    GATEWAY_RESEARCH_UNATTENDED_APPROVAL_ENABLED=false \
    GATEWAY_PROMPT_REGISTRY_ENABLED=false \
    GATEWAY_COLD_HISTORY_ENABLED=false

USER appuser
ENTRYPOINT ["/usr/bin/tini", "--", "python", "/app/scripts/community_entrypoint.py"]
