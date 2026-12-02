# Control plane image: the uv workspace with the web member installed.
FROM python:3.12.15-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/
WORKDIR /app

# Dependency layer: workspace manifests only, so code changes do not reinstall everything.
COPY pyproject.toml uv.lock ./
COPY libs/rcagent_core/pyproject.toml libs/rcagent_core/pyproject.toml
COPY services/runner/pyproject.toml services/runner/pyproject.toml
COPY services/actuator/pyproject.toml services/actuator/pyproject.toml
COPY services/brain/pyproject.toml services/brain/pyproject.toml
COPY web/pyproject.toml web/pyproject.toml
RUN mkdir -p libs/rcagent_core/src/rcagent_core services/runner/src/rcagent_runner web/control web/apps \
 && touch libs/rcagent_core/src/rcagent_core/__init__.py services/runner/src/rcagent_runner/__init__.py \
          web/control/__init__.py web/apps/__init__.py \
 && uv sync --frozen --no-dev --package rcagent-web

COPY libs ./libs
COPY services ./services
COPY web ./web
COPY configs ./configs
RUN uv sync --frozen --no-dev --package rcagent-web

ENV PATH="/app/.venv/bin:$PATH" DJANGO_SETTINGS_MODULE=control.settings DJANGO_COLLECTSTATIC=1
WORKDIR /app/web
RUN DJANGO_SECRET_KEY=build CHANNEL_LAYER=memory python manage.py collectstatic --noinput
EXPOSE 8000
CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "control.asgi:application"]
