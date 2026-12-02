"""Runtime settings shared by all services.

Values come from the environment (docker compose injects ../.env). Nothing here is
a secret of the thesis itself; credentials are read, never written.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore", frozen=True)

    prometheus_url: str = Field(alias="PROMETHEUS_URL", default="http://localhost:9090")
    jaeger_url: str = Field(alias="JAEGER_URL", default="http://localhost:16686")
    ingress_user: str | None = Field(alias="INGRESS_USER", default=None)
    ingress_password: str | None = Field(alias="INGRESS_PASSWORD", default=None)

    kubeconfig_runner: Path = Field(
        alias="KUBECONFIG_RUNNER", default=Path("infra/kubeconfigs/runner-rw.kubeconfig")
    )
    kubeconfig_brain: Path = Field(
        alias="KUBECONFIG_BRAIN", default=Path("infra/kubeconfigs/brain-ro.kubeconfig")
    )
    kubeconfig_admin: Path = Field(
        alias="KUBECONFIG_ADMIN", default=Path("infra/kubeconfigs/admin.kubeconfig")
    )

    boutique_namespace: str = Field(alias="BOUTIQUE_NAMESPACE", default="boutique")
    results_dir: Path = Field(alias="RESULTS_DIR", default=Path("../results"))
    configs_dir: Path = Field(alias="CONFIGS_DIR", default=Path("configs"))

    @property
    def prometheus_auth(self) -> tuple[str, str] | None:
        """Basic-auth pair for endpoints published through the Traefik ingress."""
        if self.ingress_user and self.ingress_password:
            return (self.ingress_user, self.ingress_password)
        return None
