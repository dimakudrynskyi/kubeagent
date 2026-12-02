"""Write one kubeconfig per ServiceAccount token Secret in ns rcagent.

Output: infra/kubeconfigs/<serviceaccount>.kubeconfig (git-ignored).
Server URL = the admin kubeconfig's server (public EIP). Run from app/ via `make rbac`.
"""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path

import yaml
from kubernetes import client, config

SERVICE_ACCOUNTS = ("viewer", "brain-ro", "actuator-rw", "runner-rw")
NAMESPACE = "rcagent"
OUT_DIR = Path("infra/kubeconfigs")


def main() -> None:
    admin_path = os.environ["KUBECONFIG"]
    config.load_kube_config(config_file=admin_path)
    server = yaml.safe_load(Path(admin_path).read_text())["clusters"][0]["cluster"]["server"]
    v1 = client.CoreV1Api()

    for sa in SERVICE_ACCOUNTS:
        secret = None
        for _ in range(30):  # token controller fills the secret asynchronously
            secret = v1.read_namespaced_secret(f"{sa}-token", NAMESPACE)
            if secret.data and "token" in secret.data:
                break
            time.sleep(1)
        if not secret or not secret.data or "token" not in secret.data:
            raise SystemExit(f"token for {sa} not populated")

        token = base64.b64decode(secret.data["token"]).decode()
        ca = secret.data["ca.crt"]
        kubeconfig = {
            "apiVersion": "v1",
            "kind": "Config",
            "clusters": [
                {"name": "kpi-thesis", "cluster": {"server": server, "certificate-authority-data": ca}}
            ],
            "users": [{"name": sa, "user": {"token": token}}],
            "contexts": [
                {"name": sa, "context": {"cluster": "kpi-thesis", "user": sa, "namespace": "boutique"}}
            ],
            "current-context": sa,
        }
        out = OUT_DIR / f"{sa}.kubeconfig"
        out.write_text(yaml.safe_dump(kubeconfig))
        out.chmod(0o600)
        print(f"written {out}")


if __name__ == "__main__":
    main()
