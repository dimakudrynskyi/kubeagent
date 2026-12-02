"""Brain service (ARCHITECTURE.md §3, §5 steps 4-9): the incident remediation orchestrator.

In-process use (the runner)::

    from rcagent_brain.deps import build_deps
    from rcagent_brain.models import RemediateRequest
    from rcagent_brain.orchestrator import remediate
    from rcagent_brain.stages import StageStore, db_url

    store = StageStore(db_url("/abs/path/runner-brain.db"))
    deps = build_deps(store=store, prom=..., jaeger=..., k8s=...)  # reuse the runner's clients
    result = remediate(RemediateRequest(...), deps, store=store)

HTTP use: `uvicorn rcagent_brain.app:app` (`make brain-dev`).
"""

__version__ = "0.1.0"
