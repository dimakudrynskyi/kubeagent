# Runner API image: the uv workspace with the runner member (and its workspace dependencies).
# Build context: app/ (compose: `context: .`, `dockerfile: infra/docker/runner.Dockerfile`).
# Lives outside services/runner/ while that package is being written; may move there later.
# Every workspace member's pyproject is copied so uv sees the same workspace the lock was made from.

# ---------------------------------------------------------------- build
FROM python:3.12.15-slim-bookworm AS build
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/
WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY libs/rcagent_core/pyproject.toml libs/rcagent_core/pyproject.toml
COPY services/runner/pyproject.toml services/runner/pyproject.toml
COPY services/actuator/pyproject.toml services/actuator/pyproject.toml
COPY services/brain/pyproject.toml services/brain/pyproject.toml
COPY web/pyproject.toml web/pyproject.toml
RUN uv sync --frozen --no-dev --package rcagent-runner --no-install-workspace

COPY libs/rcagent_core ./libs/rcagent_core
COPY services/runner ./services/runner
COPY services/brain ./services/brain
COPY services/actuator ./services/actuator
RUN uv sync --frozen --no-dev --package rcagent-runner

# ---------------------------------------------------------------- runtime
FROM python:3.12.15-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" \
    CONFIGS_DIR=/app/configs RESULTS_DIR=/results BRAIN_DB=sqlite:////data/runner-brain.db
# compose runs the container as the operator's uid (HOST_UID) to read the 0600 kubeconfig; /data is
# world-writable (sticky) so a fresh named volume, initialised from this directory, is writable by it.
RUN mkdir -p /data && chmod 1777 /data
WORKDIR /app
COPY --from=build --chown=root:root /app/.venv /app/.venv
COPY --from=build --chown=root:root /app/libs/rcagent_core /app/libs/rcagent_core
COPY --from=build --chown=root:root /app/services /app/services
COPY configs ./configs
USER 10001:10001
EXPOSE 8013
CMD ["uvicorn", "rcagent_runner.api:app", "--host", "0.0.0.0", "--port", "8013"]
