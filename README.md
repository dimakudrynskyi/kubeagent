# kubeagent

Source code of the master's thesis "Method for Automated Fault Localization and Remediation in Microservice
Architectures Based on Neural Networks" (Igor Sikorsky Kyiv Polytechnic Institute, Department of Computer
Engineering, 2026).

The method is a loop on a Kubernetes cluster:

1. An anomaly detector (BOCPD over service metrics) notices an SLO violation.
2. The structured localizer BARO (from the RCAEval package) ranks the suspect services.
3. An LLM agent checks the top-k candidates against live cluster data with read-only tools only.
4. The agent requests one typed action from a fixed vocabulary: restart pod, rollback deployment, scale up,
   traffic limit. A separate actuator executes the action after the safety policy accepts it.
5. A serial SLO check confirms recovery. If the check fails, the actuator rolls the action back automatically.

The reference application is Google Online Boutique under a fixed Locust load. Chaos Mesh injects CPU stress,
memory stress and network delay; a bad deployment is injected by patching the Deployment.

## Repository layout

| Path | Contents |
|---|---|
| `app/infra` | OpenTofu (AWS EC2, k3s), Helm values and manifests for observability, Chaos Mesh, Online Boutique, RBAC |
| `app/libs/rcagent_core` | Shared library: detector, localizer adapter, agent loop, read-only tools, policy, SLO check, LLM adapters |
| `app/services` | `brain` (decision loop), `actuator` (the only component that changes the cluster), `runner` (experiments) |
| `app/web`, `app/ui` | Control plane: Django API and React UI |
| `app/configs` | Experiment, policy and LLM configurations |
| `docs` | Architecture, decisions (ADR), experiment protocol, plan and status (in Ukrainian) |
| `results` | Raw run records and aggregated reports |

## Getting started

Run `make help` in `app/` for the full target list. The main entry points:

- `make up` creates the stand from zero (paid AWS resources), `make down` destroys it.
- `make compose-up` starts the control plane, brain, actuator and runner API with Docker Compose.
- `make ui-check` and `make lint` run the UI checks and the Python linters.

Copy `app/.env.example` to `.env` in the repository root and fill in the tokens and LLM API keys before
starting the services. Secrets, kubeconfigs and Terraform state are never committed.
