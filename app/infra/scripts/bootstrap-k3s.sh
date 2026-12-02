#!/usr/bin/env bash
# cloud-init user-data for k3s nodes. Rendered by OpenTofu templatefile():
#   role        = "server" | "agent"
#   k3s_version = k3s release, e.g. v1.37.1+k3s1
#   k3s_token   = shared cluster token
#   server_ip   = private IP of the server (agent only)
#   tls_san     = public IP added to the API server certificate (server only)
# Idempotent: a completed run leaves /var/lib/k3s-bootstrap.done and exits early.
set -euo pipefail

ROLE="${role}"
K3S_VERSION="${k3s_version}"
K3S_TOKEN="${k3s_token}"
SERVER_IP="${server_ip}"
TLS_SAN="${tls_san}"

if [ -f /var/lib/k3s-bootstrap.done ]; then
  echo "bootstrap already done"; exit 0
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y curl netcat-openbsd

# Kernel settings for Prometheus / Envoy / many pods
cat >/etc/sysctl.d/90-k3s.conf <<'SYSCTL'
fs.inotify.max_user_instances = 8192
fs.inotify.max_user_watches = 1048576
vm.max_map_count = 262144
SYSCTL
sysctl --system >/dev/null

if [ "$ROLE" = "server" ]; then
  curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="$K3S_VERSION" K3S_TOKEN="$K3S_TOKEN" sh -s - server \
    --write-kubeconfig-mode 644 \
    --node-label role=control \
    --tls-san "$TLS_SAN" \
    --kube-controller-manager-arg bind-address=0.0.0.0 \
    --kube-scheduler-arg bind-address=0.0.0.0
else
  echo "waiting for server $SERVER_IP:6443"
  until nc -z "$SERVER_IP" 6443; do sleep 5; done
  curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="$K3S_VERSION" K3S_TOKEN="$K3S_TOKEN" \
    K3S_URL="https://$SERVER_IP:6443" sh -s - agent \
    --node-label role=workload
fi

touch /var/lib/k3s-bootstrap.done
echo "bootstrap finished: role=$ROLE"
