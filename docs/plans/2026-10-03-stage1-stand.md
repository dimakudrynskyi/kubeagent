# Stage 1 — Cloud Stand Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bring up the reproducible experiment stand in AWS eu-north-1: k3s (2 nodes), Online Boutique v0.10.7 with tracing and fixed Locust load, kube-prometheus-stack, OTel Collector (spanmetrics), Jaeger v2, Chaos Mesh, Envoy edge proxy, Traefik ingress with basic auth, 4 scoped ServiceAccounts — all as code, verified by `make verify`.

**Architecture:** OpenTofu creates SG, key pair, EIP and two `m7i-flex.large` instances in the default VPC; cloud-init runs `bootstrap-k3s.sh` (server on node-1 with label `role=control`, agent on node-2 with `role=workload`). Helm + kustomize deploy the stack from the laptop over the admin kubeconfig. Local services later use per-ServiceAccount kubeconfigs and HTTP endpoints published through Traefik.

**Tech Stack:** OpenTofu 1.7 + AWS provider 5.x, cloud-init, k3s v1.37.1+k3s1, Helm 3.14, kubectl 1.32 (built-in kustomize), Python 3.12 + uv (boto3, kubernetes, requests) for helper scripts, GNU make.

**Verified constraints (ADR-001):** region `eu-north-1` only; AMI from SSM `/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id`; vCPU quota 16; allowed CIDR `<operator-ip>/32` (laptop, 03.10.2026) — variable, not hard-coded.

---

## File map

| Path | Responsibility |
|---|---|
| `app/Makefile` | Entry points: `tf-*`, `cloud-start/stop`, `kubeconfig`, `stack`, `boutique`, `rbac`, `verify`, `up`, `down` |
| `app/pyproject.toml` | uv project for helper scripts (`boto3`, `kubernetes`, `requests`, `pyyaml`) |
| `app/infra/terraform/aws/{providers,variables,main,outputs}.tf` | Network/SG/key/EIP/instances |
| `app/infra/terraform/aws/terraform.tfvars.example` | Documented variables; real `terraform.tfvars` git-ignored |
| `app/infra/scripts/bootstrap-k3s.sh` | cloud-init payload: install k3s server or agent (templated) |
| `app/infra/scripts/cloud_power.py` | start/stop both instances by tag (boto3) |
| `app/infra/scripts/fetch-kubeconfig.sh` | admin kubeconfig from server over SSH → `app/infra/kubeconfigs/admin.kubeconfig` |
| `app/infra/scripts/deploy-stack.sh` | Helm installs: kube-prometheus-stack, chaos-mesh; manifests: otel-collector, jaeger, ingress |
| `app/infra/helm/kube-prometheus-stack.values.yaml` | retention, scrape interval, nodeSelector, no alertmanager |
| `app/infra/helm/chaos-mesh.values.yaml` | containerd socket for k3s, dashboard off |
| `app/infra/manifests/observability/{namespace,otel-collector,jaeger,servicemonitor}.yaml` | observability namespace objects |
| `app/infra/manifests/boutique/base/kubernetes-manifests.yaml` | vendored Online Boutique v0.10.7 release manifest |
| `app/infra/manifests/boutique/overlay/{kustomization,tracing-patch,load-patch,nodeselector-patch}.yaml` | tracing env, fixed load, workload node |
| `app/infra/manifests/boutique/frontend-proxy/{envoy-config,deployment,service}.yaml` | Envoy edge proxy with local rate limit |
| `app/infra/manifests/ingress/{middleware-basicauth,ingress}.yaml` | Traefik basic auth + routes (nip.io hosts) |
| `app/infra/manifests/rbac/{namespace,serviceaccounts,roles,rolebindings,tokens}.yaml` | 4 ServiceAccounts with scoped Roles |
| `app/infra/scripts/make_sa_kubeconfigs.py` | kubeconfig per ServiceAccount from token Secrets |
| `app/infra/scripts/verify.py` | end-to-end smoke test (DoD of Stage 1) |

---

### Task 1: Repository scaffold for `app/`

**Files:** Create `app/Makefile`, `app/pyproject.toml`, `app/.python-version`, `app/infra/kubeconfigs/.gitkeep`; Modify `.gitignore` (add `app/infra/kubeconfigs/*.kubeconfig`, `app/infra/terraform/**/terraform.tfvars`, `app/infra/terraform/**/.terraform.lock.hcl` kept).

- [ ] Step 1: write `pyproject.toml` with `[project] name="rcagent-infra"` deps `boto3>=1.40`, `kubernetes>=31`, `requests>=2.32`, `pyyaml>=6`; `uv sync` → `.venv` created.
- [ ] Step 2: write `Makefile` with targets listed in the file map, `TF ?= tofu`, `AWS_REGION ?= eu-north-1`, `KUBECONFIG_ADMIN := infra/kubeconfigs/admin.kubeconfig`.
- [ ] Step 3: `make help` prints targets. Commit `chore: scaffold app/ with Makefile and uv project`.

### Task 2: OpenTofu — network, key, EIP, two instances

**Files:** Create the four `.tf` files, `terraform.tfvars.example`, `bootstrap-k3s.sh`.

- [ ] Step 1: generate SSH key `ssh-keygen -t ed25519 -f ~/.ssh/kpi-thesis -N "" -C kpi-thesis` if absent.
- [ ] Step 2: `providers.tf`: `required_version >= 1.7`, `aws ~> 5.60`, `random ~> 3.6`; provider region `var.region`; default tags `Project=kpi-thesis`.
- [ ] Step 3: `variables.tf`: `region` (eu-north-1), `allowed_cidr`, `instance_type` (m7i-flex.large), `root_volume_gb` (40), `ssh_public_key_path`, `k3s_version` (v1.37.1+k3s1), `az` (eu-north-1a).
- [ ] Step 4: `main.tf`: data default VPC + subnet in `var.az`; SSM AMI data; `aws_key_pair`; `aws_security_group` ingress 22/6443/80/443 from `allowed_cidr`, all traffic `self = true`, egress all; `random_password.k3s_token`; `aws_eip.server`; `aws_instance.server` (user_data = templatefile(bootstrap, role=server, token, tls_san=EIP, version)); `aws_eip_association`; `aws_instance.agent` (user_data role=agent, server private IP, token). Both: gp3 root `root_volume_gb`, `monitoring=false`, tags `Name=kpi-k3s-server|agent`, `Role=control|workload`.
- [ ] Step 5: `outputs.tf`: `server_public_ip`, `agent_private_ip`, `ssh_server`, `instance_ids`.
- [ ] Step 6: `bootstrap-k3s.sh` (bash, templated vars `ROLE`, `K3S_TOKEN`, `K3S_VERSION`, `SERVER_IP`, `TLS_SAN`): apt update, install curl; server: `INSTALL_K3S_VERSION … sh -s - server --write-kubeconfig-mode 644 --node-label role=control --tls-san $TLS_SAN`; agent: wait until `nc -z $SERVER_IP 6443`, then `… sh -s - agent --server https://$SERVER_IP:6443 --token $K3S_TOKEN --node-label role=workload`; mark `/var/lib/k3s-bootstrap.done`.
- [ ] Step 7: `tofu init && tofu validate && tofu plan` → plan shows 8–9 resources, no errors. `tofu apply -auto-approve`. Expected: 2 instances running, EIP associated.
- [ ] Step 8: `make kubeconfig` (`fetch-kubeconfig.sh`: `ssh -o StrictHostKeyChecking=accept-new ubuntu@EIP sudo cat /etc/rancher/k3s/k3s.yaml`, replace `127.0.0.1` → EIP). `kubectl --kubeconfig … get nodes` → 2 nodes Ready with labels `role=control` / `role=workload` (allow up to 5 min).
- [ ] Step 9: `cloud_power.py stop|start|status` by tag `Project=kpi-thesis`; test `status`. Commit `feat(infra): tofu k3s cluster in eu-north-1`.

### Task 3: Observability stack

**Files:** `helm/kube-prometheus-stack.values.yaml`, `manifests/observability/*.yaml`, `deploy-stack.sh` (first half).

- [ ] Step 1: values: `alertmanager.enabled=false`, `prometheus.prometheusSpec.retention=7d`, `scrapeInterval=15s`, `serviceMonitorSelectorNilUsesHelmValues=false`, `podMonitorSelectorNilUsesHelmValues=false`, `nodeSelector role=control` for prometheus/grafana/kube-state-metrics, grafana admin password from `GRAFANA_ADMIN_PASSWORD` env, resource requests small.
- [ ] Step 2: `helm repo add prometheus-community …; helm upgrade --install kps prometheus-community/kube-prometheus-stack -n observability --create-namespace -f values --version <pinned>`.
- [ ] Step 3: `jaeger.yaml`: Deployment `jaegertracing/jaeger:2.21.0` (default all-in-one config, in-memory), Service `jaeger` ports 4317 (otlp grpc), 4318, 16686 (ui/api); nodeSelector control.
- [ ] Step 4: `otel-collector.yaml`: ConfigMap config — receivers `otlp` (4317/4318); connectors `spanmetrics` (dimensions: `rpc.method`, `http.route`, `status.code`; histogram explicit buckets 5ms…10s; `metrics_flush_interval: 15s`); exporters `otlp/jaeger` (endpoint `jaeger.observability.svc:4317`, insecure), `prometheus` (`:8889`, `resource_to_telemetry_conversion`); pipelines `traces: otlp → batch → [spanmetrics, otlp/jaeger]`, `metrics: spanmetrics → prometheus`. Deployment `otel/opentelemetry-collector-contrib:<pinned>`, Service `otel-collector` (4317, 4318, 8889), nodeSelector control.
- [ ] Step 5: `servicemonitor.yaml` for `otel-collector` port 8889 (release label `kps`).
- [ ] Step 6: apply; `kubectl -n observability get pods` all Ready; Prometheus target `otel-collector` UP. Commit `feat(infra): observability stack`.

### Task 4: Online Boutique with tracing and fixed load

**Files:** `manifests/boutique/base/kubernetes-manifests.yaml` (vendored from `https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/v0.10.7/release/kubernetes-manifests.yaml`), overlay files.

- [ ] Step 1: vendor base; record sha256 in `base/SOURCE.md`.
- [ ] Step 2: `tracing-patch.yaml`: for each of the 10 traced services (all except `adservice`, `redis-cart`, `loadgenerator`) add env `ENABLE_TRACING=1`, `COLLECTOR_SERVICE_ADDR=otel-collector.observability.svc:4317`, `OTEL_SERVICE_NAME=<name>`; remove `DISABLE_PROFILER` where present (keep profiler disabled via `DISABLE_PROFILER=1` on Go services — check per service which var it reads).
- [ ] Step 3: `load-patch.yaml`: loadgenerator env `USERS=20`, `RATE=2` (initial; calibrated in Stage 4), `nodeSelector role=workload`.
- [ ] Step 4: `nodeselector-patch.yaml`: all 12 Deployments `nodeSelector: {role: workload}`.
- [ ] Step 5: `kubectl apply -k overlay` into ns `boutique`; all pods Ready ≤ 5 min; `kubectl -n boutique port-forward svc/frontend 8080:80` → HTTP 200.
- [ ] Step 6: Jaeger `/api/services` lists ≥ 10 services; Prometheus `count(count by (service_name)(traces_span_metrics_calls_total))` ≥ 10. Commit `feat(infra): online boutique v0.10.7 with tracing and fixed load`.

### Task 5: Chaos Mesh

**Files:** `helm/chaos-mesh.values.yaml`, `deploy-stack.sh` (second half).

- [ ] Step 1: values: `chaosDaemon.runtime=containerd`, `chaosDaemon.socketPath=/run/k3s/containerd/containerd.sock`, `dashboard.create=false`, controller nodeSelector control.
- [ ] Step 2: `helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh -n chaos-mesh --create-namespace --version 2.8.4 -f values`; pods Ready (daemon on both nodes).
- [ ] Step 3: smoke StressChaos on `cartservice` (cpu 1 worker 100 %, duration 60s) → `kubectl get stresschaos` shows `AllInjected`; container CPU rises in Prometheus; delete CR. Commit `feat(infra): chaos mesh`.

### Task 6: Envoy edge proxy (`frontend-proxy`)

**Files:** `manifests/boutique/frontend-proxy/*.yaml`.

- [ ] Step 1: Envoy static config: listener 8080 → cluster `frontend:80`; HTTP filter `envoy.filters.http.local_ratelimit` with token bucket from ConfigMap (default: disabled = very high limit `max_tokens 100000`), response 429 on limit; admin 9901 local only.
- [ ] Step 2: Deployment `envoyproxy/envoy:v1.3x` with `--config-path` from ConfigMap, Service `frontend-proxy:80`; nodeSelector workload.
- [ ] Step 3: `curl` through proxy → 200; Stage 3 actuator will patch the ConfigMap and reload. Commit `feat(infra): envoy frontend-proxy for traffic_limit`.

### Task 7: Ingress with basic auth

**Files:** `manifests/ingress/*.yaml`, `.env` entries `INGRESS_USER`, `INGRESS_PASSWORD_HTPASSWD`.

- [ ] Step 1: Traefik `Middleware` basic-auth from Secret (htpasswd generated by `make ingress-secret` with `openssl passwd -apr1`).
- [ ] Step 2: `Ingress` objects (class `traefik`): `shop.<EIP>.nip.io → frontend-proxy:80` (no auth), `prometheus.<EIP>.nip.io → kps-prometheus:9090`, `jaeger.<EIP>.nip.io → jaeger:16686`, `grafana.<EIP>.nip.io → kps-grafana:80` (auth middleware on the three).
- [ ] Step 3: `curl -u user:pass http://prometheus.<EIP>.nip.io/-/ready` → 200; without auth → 401. Commit `feat(infra): ingress with basic auth`.

### Task 8: RBAC for the four service identities

**Files:** `manifests/rbac/*.yaml`, `make_sa_kubeconfigs.py`.

- [ ] Step 1: ns `rcagent`; ServiceAccounts `viewer`, `brain-ro`, `actuator-rw`, `runner-rw` in ns `rcagent`; Roles in ns `boutique` per ARCHITECTURE §9 (plus `viewer` ClusterRole for `nodes` get/list); RoleBindings; token Secrets `kubernetes.io/service-account-token`.
- [ ] Step 2: `make_sa_kubeconfigs.py` reads each Secret, writes `infra/kubeconfigs/<sa>.kubeconfig` (server = `https://<EIP>:6443`, CA from secret).
- [ ] Step 3: negative test: `kubectl --kubeconfig brain-ro.kubeconfig -n boutique delete pod x --dry-run=server` → Forbidden; `kubectl --kubeconfig actuator-rw.kubeconfig -n boutique get deploy` → OK; `… -n observability get pods` → Forbidden. Commit `feat(infra): scoped RBAC and per-service kubeconfigs`.

### Task 9: `make verify` and `make up`

**Files:** `scripts/verify.py`, Makefile `up`/`down`.

- [ ] Step 1: `verify.py` checks (each prints PASS/FAIL, exit 1 on any FAIL): nodes Ready = 2 with labels; all pods Ready in `boutique`, `observability`, `chaos-mesh`; Prometheus query via ingress → ≥ 10 `service_name`; Jaeger `/api/services` ≥ 10 and `/api/dependencies?endTs=now&lookback=600000` non-empty; frontend via `shop.<EIP>.nip.io` → 200; StressChaos apply → `AllInjected` within 60 s → delete; four SA kubeconfigs exist and `brain-ro` cannot delete pods.
- [ ] Step 2: `make up` = `tf-apply kubeconfig stack boutique rbac verify`; `make down` = `tofu destroy`. Run `make verify` → all PASS.
- [ ] Step 3: 30-minute soak under load: `kubectl top nodes` every 5 min logged to `results/raw/stand/soak-<date>.txt`; no OOMKilled, no CPU steal > 20 %.
- [ ] Step 4: update `docs/ARCHITECTURE.md` §13 with pinned chart/image versions, `docs/STATUS.md`; commit `docs: stage 1 stand up`.

---

## Self-review

- Spec coverage: PLAN.md Stage 1 items 1–6 → Tasks 2–9; budget alerts (ADR-001) → add to Task 2 Step 9 (`budgets` via boto3 in `cloud_power.py budget`). MFA — Dmytro, manual.
- Placeholders: pinned chart versions resolved at execution time from `helm search repo` and written back to the files and ARCHITECTURE §13.
- Names consistent: `otel-collector.observability.svc:4317`, `jaeger`, `frontend-proxy`, `kps` Helm release, ServiceAccounts `viewer`/`brain-ro`/`actuator-rw`/`runner-rw`.
