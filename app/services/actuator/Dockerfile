# Actuator image: the uv workspace with only the actuator member (and rcagent-core) installed.
# Build context: app/ (compose: `context: .`, `dockerfile: services/actuator/Dockerfile`).
# Every workspace member's pyproject is copied so uv sees the same workspace the lock was made from.

# ---------------------------------------------------------------- build
FROM python:3.12.15-slim-bookworm AS build
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/
WORKDIR /app

# Dependency layer: manifests only, so code changes do not reinstall everything.
COPY pyproject.toml uv.lock ./
COPY libs/rcagent_core/pyproject.toml libs/rcagent_core/pyproject.toml
COPY services/runner/pyproject.toml services/runner/pyproject.toml
COPY services/actuator/pyproject.toml services/actuator/pyproject.toml
COPY services/brain/pyproject.toml services/brain/pyproject.toml
COPY web/pyproject.toml web/pyproject.toml
RUN mkdir -p libs/rcagent_core/src/rcagent_core services/actuator/src/rcagent_actuator \
 && touch libs/rcagent_core/src/rcagent_core/__init__.py services/actuator/src/rcagent_actuator/__init__.py \
 && uv sync --frozen --no-dev --package rcagent-actuator --no-install-workspace

COPY libs/rcagent_core ./libs/rcagent_core
COPY services/actuator ./services/actuator
RUN uv sync --frozen --no-dev --package rcagent-actuator

# ---------------------------------------------------------------- runtime
FROM python:3.12.15-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH" CONFIGS_DIR=/app/configs
RUN groupadd --system --gid 10001 actuator \
 && useradd --system --uid 10001 --gid actuator --no-create-home --shell /usr/sbin/nologin actuator
WORKDIR /app
# Same paths as in the build stage: the venv holds editable links to the workspace sources.
COPY --from=build --chown=root:root /app/.venv /app/.venv
COPY --from=build --chown=root:root /app/libs/rcagent_core /app/libs/rcagent_core
COPY --from=build --chown=root:root /app/services/actuator /app/services/actuator
COPY configs ./configs
USER actuator
EXPOSE 8011
# Graceful stop: uvicorn waits for an in-flight (synchronous) action; compose gives it 6 minutes.
CMD ["uvicorn", "rcagent_actuator.app:app", "--host", "0.0.0.0", "--port", "8011"]
