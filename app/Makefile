# Experiment stand control. All targets run from app/.
# Requires: tofu (OpenTofu >= 1.7), helm >= 3.14, kubectl >= 1.30, uv, ssh.
# Secrets live in ../.env (AWS keys, region) — never in git.

SHELL := /bin/bash
.ONESHELL:
.SHELLFLAGS := -eu -o pipefail -c

TF            ?= tofu
TF_DIR        := infra/terraform/aws
ENV_FILE      := ../.env
AWS_REGION    ?= eu-north-1
KUBECONFIG_ADMIN := infra/kubeconfigs/admin.kubeconfig
export KUBECONFIG := $(CURDIR)/$(KUBECONFIG_ADMIN)
UV            := uv run --project .
# compose runs the actuator as the operator's uid/gid so it can read its 0600 kubeconfig.
export HOST_UID := $(shell id -u)
export HOST_GID := $(shell id -g)

# Load ../.env into the environment of every recipe.
define load_env
set -a; [ -f $(ENV_FILE) ] && . $(ENV_FILE); set +a
endef

.DEFAULT_GOAL := help

.PHONY: help
help: ## List targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- cloud

.PHONY: tf-init tf-plan tf-apply tf-destroy tf-output
tf-init: ## Init OpenTofu providers
	$(load_env); cd $(TF_DIR) && $(TF) init -upgrade

tf-plan: ## Show cloud changes
	$(load_env); cd $(TF_DIR) && $(TF) plan

tf-apply: ## Create / update cloud resources (paid)
	$(load_env); cd $(TF_DIR) && $(TF) apply -auto-approve

tf-destroy: ## Destroy all cloud resources
	$(load_env); cd $(TF_DIR) && $(TF) destroy

tf-output: ## Print outputs
	$(load_env); cd $(TF_DIR) && $(TF) output

.PHONY: cloud-start cloud-stop cloud-status
cloud-start: ## Start both instances (k3s comes up by itself)
	$(load_env); $(UV) python infra/scripts/cloud_power.py start

cloud-stop: ## Stop both instances (EBS kept, billing for EBS only)
	$(load_env); $(UV) python infra/scripts/cloud_power.py stop

cloud-status: ## Instance states and public IPs
	$(load_env); $(UV) python infra/scripts/cloud_power.py status

.PHONY: budget
budget: ## Create AWS Budgets alerts ($50, $90) — also earns free-plan credit
	$(load_env); $(UV) python infra/scripts/cloud_power.py budget

# ---------------------------------------------------------------- cluster

.PHONY: kubeconfig
kubeconfig: ## Fetch admin kubeconfig from the k3s server
	$(load_env); bash infra/scripts/fetch-kubeconfig.sh

.PHONY: stack
stack: ## Observability + Chaos Mesh + ingress (Helm + manifests)
	$(load_env); bash infra/scripts/deploy-stack.sh

.PHONY: boutique
boutique: ## Online Boutique with tracing, fixed load, frontend-proxy
	kubectl apply -k infra/manifests/boutique/overlay
	kubectl apply -f infra/manifests/boutique/frontend-proxy
	kubectl -n boutique rollout status deploy --timeout=600s

.PHONY: rbac
rbac: ## ServiceAccounts, Roles, per-service kubeconfigs
	$(load_env); kubectl apply -f infra/manifests/rbac
	$(load_env); $(UV) python infra/scripts/make_sa_kubeconfigs.py

.PHONY: verify
verify: ## End-to-end smoke test of the stand
	$(load_env); $(UV) python infra/scripts/verify.py

.PHONY: up down
up: tf-apply kubeconfig stack boutique rbac verify ## Everything from zero
down: tf-destroy ## Tear down the cloud

# ---------------------------------------------------------------- control plane (local)

.PHONY: web-migrate web-fixture web-dev web-import ui-dev compose-up compose-down actuator-dev brain-dev services-up
web-migrate: ## Django migrations + seed configs (sqlite in dev)
	$(load_env); cd web && CHANNEL_LAYER=memory uv run python manage.py migrate --noinput && CHANNEL_LAYER=memory uv run python manage.py seed_configs

web-fixture: ## Regenerate synthetic cluster fixtures (ADR-028) in web/fixtures/; serve them with CLUSTER_SOURCE=fixture make web-dev
	cd web && uv run python scripts/make_cluster_fixture.py

web-import: ## Import run records from ../results/raw into the control plane DB
	$(load_env); cd web && CHANNEL_LAYER=memory uv run python manage.py import_runs

web-dev: ## Django dev server (ASGI, port 8000)
	$(load_env); cd web && DJANGO_DEBUG=1 CHANNEL_LAYER=memory uv run python manage.py runserver 0.0.0.0:8000

ui-dev: ## Vite dev server (port 5173, proxies /api to Django)
	cd ui && npm run dev

ui-check: ## UI type-check, tests, build
	cd ui && npx tsc -p tsconfig.app.json --noEmit && npx vitest run && npm run build

compose-up: ## full stack: postgres redis web control-loop ui actuator brain runner-api (tokens from ../.env)
	$(load_env); mkdir -p ../results/raw/.budget; docker compose up --build -d

compose-down: ## stop the compose stack
	docker compose down

actuator-dev: ## Actuator API on :8011 (sqlite in .dev/, actuator-rw kubeconfig; ACTUATOR_TOKEN from ../.env or env)
	$(load_env); : "$${ACTUATOR_TOKEN:?set ACTUATOR_TOKEN in ../.env}"; mkdir -p .dev; \
	ACTUATOR_DB=sqlite:///$(CURDIR)/.dev/actuator.db \
	KUBECONFIG_ACTUATOR=$(CURDIR)/infra/kubeconfigs/actuator-rw.kubeconfig \
	uv run uvicorn rcagent_actuator.app:app --host 127.0.0.1 --port 8011

brain-dev: ## Brain API on :8012 (sqlite in .dev/, brain-ro kubeconfig; BRAIN_TOKEN, ACTUATOR_TOKEN from ../.env)
	$(load_env); : "$${BRAIN_TOKEN:?set BRAIN_TOKEN in ../.env}"; mkdir -p .dev; \
	BRAIN_DB=sqlite:///$(CURDIR)/.dev/brain.db \
	KUBECONFIG_BRAIN=$(CURDIR)/infra/kubeconfigs/brain-ro.kubeconfig \
	ACTUATOR_URL=$${ACTUATOR_URL:-http://127.0.0.1:8011} \
	uv run uvicorn rcagent_brain.app:app --host 127.0.0.1 --port 8012

.PHONY: runner-api
runner-api: ## Runner API on :8013 (in-process brain in .dev/runner-brain.db; RUNNER_TOKEN, ACTUATOR_TOKEN from ../.env)
	$(load_env); : "$${RUNNER_TOKEN:?set RUNNER_TOKEN in ../.env}"; mkdir -p .dev; \
	BRAIN_DB=sqlite:///$(CURDIR)/.dev/runner-brain.db \
	KUBECONFIG_RUNNER=$(CURDIR)/infra/kubeconfigs/runner-rw.kubeconfig \
	KUBECONFIG_BRAIN=$(CURDIR)/infra/kubeconfigs/brain-ro.kubeconfig \
	ACTUATOR_URL=$${ACTUATOR_URL:-http://127.0.0.1:8011} \
	BRAIN_URL=$${BRAIN_URL:-http://127.0.0.1:8012} \
	DJANGO_URL=$${DJANGO_URL:-http://127.0.0.1:8000} \
	uv run uvicorn rcagent_runner.api:app --host 127.0.0.1 --port 8013

services-up: ## web + control-loop + ui + actuator + brain via docker compose (tokens from ../.env)
	$(load_env); mkdir -p ../results/raw/.budget; docker compose up --build -d web control-loop ui actuator brain

# ---------------------------------------------------------------- code quality

.PHONY: lint typecheck test test-live check
lint: ## ruff lint + format check
	uv run ruff check . && uv run ruff format --check .

fmt: ## ruff format
	uv run ruff format . && uv run ruff check --fix .

typecheck: ## mypy strict
	CHANNEL_LAYER=memory uv run mypy

test: ## unit tests (no cluster)
	CHANNEL_LAYER=memory uv run pytest

test-live: ## tests against the live cluster (needs ../.env and kubeconfigs)
	$(load_env); uv run pytest -m live

check: lint typecheck test ## all Python quality gates (UI: make ui-check)

.PHONY: soak
soak: ## 30-minute node resource log under load → ../results/raw/stand/
	$(load_env); $(UV) python infra/scripts/verify.py --soak 30
