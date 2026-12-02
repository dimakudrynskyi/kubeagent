# Vendored source

`kubernetes-manifests.yaml` is the unmodified release manifest of Google Online Boutique
**v0.10.7** (12 Deployments + Services), fetched 03.10.2026 from

https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/v0.10.7/release/kubernetes-manifests.yaml

sha256: `ae3c20181c051048e6a5cae51fa530681affa4043ba60ae95d4f39e1262f2744`

All stand-specific changes live in `../overlay` (kustomize patches); the base is never edited.

Tracing support in v0.10.7 (per upstream `kustomize/components/google-cloud-operations`):
`checkoutservice`, `currencyservice`, `emailservice`, `frontend`, `paymentservice`,
`productcatalogservice`, `recommendationservice` export OTLP traces when `ENABLE_TRACING=1`.
`adservice`, `cartservice`, `shippingservice`, `redis-cart`, `loadgenerator` do not; their latency is
observed from the client side of callers' spans (`rpc.service` dimension in spanmetrics) and from
container metrics (cAdvisor).
