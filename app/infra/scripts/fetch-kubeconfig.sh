#!/usr/bin/env bash
# Copy the k3s admin kubeconfig from the server and point it at the public IP.
# Output: infra/kubeconfigs/admin.kubeconfig (git-ignored). Run from app/.
set -euo pipefail

TF_DIR="infra/terraform/aws"
OUT="infra/kubeconfigs/admin.kubeconfig"
TF="${TF:-tofu}"

IP="$(cd "$TF_DIR" && "$TF" output -raw server_public_ip)"
echo "server public ip: $IP"

for attempt in $(seq 1 30); do
  if ssh -i ~/.ssh/kpi-thesis -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 \
      "ubuntu@$IP" 'test -f /etc/rancher/k3s/k3s.yaml' 2>/dev/null; then
    break
  fi
  echo "k3s not ready yet (attempt $attempt/30), waiting 20s"
  sleep 20
done

ssh -i ~/.ssh/kpi-thesis -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new "ubuntu@$IP" 'cat /etc/rancher/k3s/k3s.yaml' \
  | sed "s/127.0.0.1/$IP/g; s/default/kpi-thesis/g" > "$OUT"
chmod 600 "$OUT"
echo "written $OUT"
KUBECONFIG="$OUT" kubectl get nodes -o wide
