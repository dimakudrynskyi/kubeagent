#!/usr/bin/env bash
# Render ingress objects for the current server IP: basic-auth Secret + Traefik Middleware + Ingress rules.
# Hosts use nip.io so no DNS setup is needed: <name>.<EIP>.nip.io.
# Requires INGRESS_USER / INGRESS_PASSWORD in the environment (from ../.env). Prints YAML to stdout.
set -euo pipefail

TF="${TF:-tofu}"
IP="$(cd infra/terraform/aws && "$TF" output -raw server_public_ip)"
: "${INGRESS_USER:?}" "${INGRESS_PASSWORD:?}"

HTPASSWD="$(printf '%s:%s' "$INGRESS_USER" "$(openssl passwd -apr1 "$INGRESS_PASSWORD")" | base64)"

cat <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: ingress-basic-auth
  namespace: observability
type: Opaque
data:
  users: ${HTPASSWD}
---
apiVersion: traefik.io/v1alpha1
kind: Middleware
metadata:
  name: basic-auth
  namespace: observability
spec:
  basicAuth:
    secret: ingress-basic-auth
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: observability
  namespace: observability
  annotations:
    traefik.ingress.kubernetes.io/router.middlewares: observability-basic-auth@kubernetescrd
spec:
  ingressClassName: traefik
  rules:
    - host: prometheus.${IP}.nip.io
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: kps-prometheus
                port:
                  number: 9090
    - host: jaeger.${IP}.nip.io
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: jaeger
                port:
                  number: 16686
    - host: grafana.${IP}.nip.io
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: kps-grafana
                port:
                  number: 80
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: shop
  namespace: boutique
spec:
  ingressClassName: traefik
  rules:
    - host: shop.${IP}.nip.io
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: frontend-proxy
                port:
                  number: 80
EOF
