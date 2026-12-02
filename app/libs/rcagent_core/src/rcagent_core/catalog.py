"""Static catalogue of the Online Boutique v0.10.7 services on the stand.

`traced` reflects which services export OTLP spans in v0.10.7 (see
infra/manifests/boutique/base/SOURCE.md). For untraced services latency and errors are
observed from callers' client spans; the callee is identified by the gRPC service name.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ServiceInfo:
    name: str
    traced: bool
    grpc_service: str | None  # e.g. "hipstershop.CartService"; None for non-gRPC workloads
    container: str = "server"


SERVICES: tuple[ServiceInfo, ...] = (
    ServiceInfo("frontend", True, None),
    ServiceInfo("checkoutservice", True, "hipstershop.CheckoutService"),
    ServiceInfo("productcatalogservice", True, "hipstershop.ProductCatalogService"),
    ServiceInfo("currencyservice", True, "hipstershop.CurrencyService"),
    ServiceInfo("paymentservice", True, "hipstershop.PaymentService"),
    ServiceInfo("emailservice", True, "hipstershop.EmailService"),
    ServiceInfo("recommendationservice", True, "hipstershop.RecommendationService"),
    ServiceInfo("cartservice", False, "hipstershop.CartService"),
    ServiceInfo("shippingservice", False, "hipstershop.ShippingService"),
    ServiceInfo("adservice", False, "hipstershop.AdService"),
    ServiceInfo("redis-cart", False, None, container="redis"),
    ServiceInfo("loadgenerator", False, None, container="main"),
)

SERVICE_NAMES: tuple[str, ...] = tuple(s.name for s in SERVICES)
TRACED: frozenset[str] = frozenset(s.name for s in SERVICES if s.traced)
# Services that can be the target of a fault or an action (workloads of the application itself).
ACTIONABLE: tuple[str, ...] = tuple(s.name for s in SERVICES if s.name != "loadgenerator")

_GRPC_TO_SERVICE: dict[str, str] = {s.grpc_service: s.name for s in SERVICES if s.grpc_service}


def by_name(name: str) -> ServiceInfo:
    for s in SERVICES:
        if s.name == name:
            return s
    raise KeyError(name)


def callee_to_service(callee: str | None) -> str | None:
    """Map a gRPC service name (`hipstershop.CartService`) or a full method
    (`hipstershop.CartService/GetCart`) to the Kubernetes service name."""
    if not callee:
        return None
    grpc_service = callee.split("/", 1)[0]
    return _GRPC_TO_SERVICE.get(grpc_service)
