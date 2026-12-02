#!/usr/bin/env bash
# Deploy the platform stack onto the k3s cluster: kube-prometheus-stack, Jaeger,
# OTel Collector, Chaos Mesh, ingress with basic auth. Idempotent (helm upgrade --install, kubectl apply).
# Run from app/ with KUBECONFIG pointing at the admin kubeconfig (make stack does this).
set -euo pipefail

KPS_CHART_VERSION="91.9.0"
CHAOS_MESH_CHART_VERSION="2.8.4"

: "${GRAFANA_ADMIN_PASSWORD:?set GRAFANA_ADMIN_PASSWORD in ../.env}"

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm repo add chaos-mesh https://charts.chaos-mesh.org >/dev/null
helm repo update >/dev/null

echo "==> observability namespace + kube-prometheus-stack ${KPS_CHART_VERSION}"
kubectl apply -f infra/manifests/observability/namespace.yaml
helm upgrade --install kps prometheus-community/kube-prometheus-stack \
  --namespace observability \
  --version "${KPS_CHART_VERSION}" \
  -f infra/helm/kube-prometheus-stack.values.yaml \
  --set grafana.adminPassword="${GRAFANA_ADMIN_PASSWORD}" \
  --wait --timeout 15m

echo "==> jaeger + otel-collector"
kubectl apply -f infra/manifests/observability/jaeger.yaml
kubectl apply -f infra/manifests/observability/otel-collector.yaml
kubectl -n observability rollout status deploy/jaeger --timeout=300s
kubectl -n observability rollout status deploy/otel-collector --timeout=300s

echo "==> chaos-mesh ${CHAOS_MESH_CHART_VERSION}"
helm upgrade --install chaos-mesh chaos-mesh/chaos-mesh \
  --namespace chaos-mesh --create-namespace \
  --version "${CHAOS_MESH_CHART_VERSION}" \
  -f infra/helm/chaos-mesh.values.yaml \
  --wait --timeout 10m

echo "==> ingress (basic auth)"
kubectl apply -f infra/manifests/boutique/overlay/namespace.yaml
bash infra/scripts/render-ingress.sh | kubectl apply -f -

echo "stack deployed"
