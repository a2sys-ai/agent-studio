"""Shared handling of gateway models when adapters pass them to agents.

Studio passes the model as one `provider/model id` string; the splitting rule and the
`models.json` command live here so adapters cannot drift apart.
"""

from __future__ import annotations

import json
import posixpath
import shlex
from typing import Any

from harbor.agents.agent_auth_resolution import parse_model_name

# Dollars per token, as JSON. `harbor/plugins/progress.py` reads the same name without a shared
# import.
PRICING_ENV = "HARBOR_MODEL_PRICING"


def split_model(model_name: str) -> tuple[str, str]:
    """`provider/model id` to (provider, model id), split at the first `/` only.

    Model ids may contain `/`, such as a gateway's `z-ai/glm-5.2`. Without `/`, both parts are the
    whole name, which some callers rely on.
    """
    provider, slash, model_id = model_name.partition("/")
    return provider, (model_id if slash else model_name)


def parse_gateway_model_name(
    model_name: str, *, skip_model_parsing: bool = False
) -> tuple[str | None, str]:
    """Split only `slug/model id` names that litellm does not know at the first `/`, in harbor's
    model name parsing, which passes them whole with no provider (harbor 0.25.0)."""
    provider, model_id = parse_model_name(model_name, skip_model_parsing=skip_model_parsing)
    if provider is None and "/" in model_name:
        return split_model(model_name)
    return provider, model_id


# The names on the left come from `_span_pricing` in `services/runs.py`.
_COST_NAMES = {
    "input": "input",
    "output": "output",
    "cache_read": "cacheRead",
    "cache_write": "cacheWrite",
}


def model_cost(pricing: str) -> dict[str, float] | None:
    """Per-token price JSON (`PRICING_ENV`) to `models.json` `cost` (per million tokens). Returned
    only when both input and output are present.

    Unknown prices are left out, since 0 would claim a free run.
    """
    try:
        per_token = json.loads(pricing)
    except ValueError:
        return None
    if not isinstance(per_token, dict):
        return None
    if per_token.get("input") is None or per_token.get("output") is None:
        return None
    return {
        ours: float(per_token[theirs]) * 1_000_000
        for theirs, ours in _COST_NAMES.items()
        if per_token.get(theirs) is not None
    }


def models_json_command(
    path: str,
    provider: str,
    model_id: str,
    base_url: str,
    api_key: str,
    cost: dict[str, float] | None = None,
    context_window: int | None = None,
    max_output_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> str:
    """A shell command that writes the gateway as the agent's user provider, creating the directory
    and overwriting the file.

    Used by pi and prime-agent, which read the base URL only from this file. `api_key` is the
    exact text to write, never the key value. Optional fields are left out when not given.
    Without `reasoning` pi ignores `--thinking` (pi-ai 1.8.0).
    """
    model: dict[str, Any] = {"id": model_id}
    if cost:
        model["cost"] = cost
    if context_window:
        model["contextWindow"] = context_window
    if max_output_tokens:
        model["maxTokens"] = max_output_tokens
    if reasoning_effort and reasoning_effort != "off":
        model["reasoning"] = True
        if reasoning_effort in ("xhigh", "max"):
            model["thinkingLevelMap"] = {reasoning_effort: reasoning_effort}
    entry = {
        "baseUrl": base_url,
        "api": "openai-completions",
        "apiKey": api_key,
        "models": [model],
    }
    body = shlex.quote(json.dumps({"providers": {provider: entry}}))
    return f"mkdir -p {posixpath.dirname(path)} && printf '%s' {body} > {path}"
