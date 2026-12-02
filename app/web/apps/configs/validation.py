"""Validation of config versions before they are published.

`policy` and `llm` are validated with the pydantic models the services load (`PolicyConfig`,
`LLMsFile`) and stored in their normalized JSON form (defaults filled, dates as ISO strings), so
what the UI saves is exactly what the brain and actuator will accept. `detector` and `experiment`
keep the plain-object check. LLM configs must never carry credentials: API keys live only in
Secrets / ../.env, so any key (at any depth) whose word segments name a credential (key, token,
secret, password, auth, bearer, credential, ...) and any string value (at any depth) that contains
a provider key or a bearer header are rejected.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

from rcagent_core.llm.base import LLMsFile
from rcagent_core.policy import PolicyConfig

SCHEMAS: dict[str, type[BaseModel]] = {"policy": PolicyConfig, "llm": LLMsFile}
# Word segments of a key that name a credential. Segments, not substrings: `max_tokens` and
# `tokens_in` are settings, `api_key` / `apiKey` / `access-token` / `client_secret` are not.
_SECRET_SEGMENTS = frozenset(
    {
        "key",
        "apikey",
        "token",
        "secret",
        "secrets",
        "password",
        "passwd",
        "pwd",
        "credential",
        "credentials",
        "auth",
        "authorization",
        "bearer",
    }
)
# Anywhere in a string value: Anthropic / Google API keys, an Authorization header value.
_SECRET_VALUE = re.compile(r"sk-ant-|AIza[0-9A-Za-z_\-]{8,}|(?i:\bbearer\s+\S+)")
_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


class ConfigInvalid(Exception):  # noqa: N818 - the condition, as the view reports it
    def __init__(self, message: str, errors: list[Any] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


def _segments(key: str) -> list[str]:
    return [m.group(0).lower() for m in _SEGMENT.finditer(key)]


def secret_paths(data: Any, path: str = "") -> list[str]:
    """JSON paths of keys naming a credential, and of values that look like API keys."""
    found: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            here = f"{path}.{k}" if path else str(k)
            if _SECRET_SEGMENTS.intersection(_segments(str(k))):
                found.append(here)
            found += secret_paths(v, here)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            found += secret_paths(v, f"{path}[{i}]")
    elif isinstance(data, str) and _SECRET_VALUE.search(data):
        found.append(path)
    return found


def validate_config(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    """The data to store for `kind`, or `ConfigInvalid`."""
    if kind == "llm":
        leaked = secret_paths(data)
        if leaked:
            raise ConfigInvalid(
                "LLM configs must not contain credentials (API keys live in Secrets / .env): "
                + ", ".join(leaked)
            )
    model = SCHEMAS.get(kind)
    if model is None:
        return data
    try:
        parsed = model.model_validate(data)
    except ValidationError as exc:
        raise ConfigInvalid(
            f"invalid {kind} config: {exc.error_count()} error(s)", json.loads(exc.json(include_url=False))
        ) from None
    return parsed.model_dump(mode="json")


def json_schema(kind: str) -> dict[str, Any] | None:
    model = SCHEMAS.get(kind)
    return model.model_json_schema() if model is not None else None
