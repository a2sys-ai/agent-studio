"""Decides a model's token limits and maps them to the settings each runtime's harness reads.

Harnesses look the model up in their own catalog, then the user-configured value, then their own
default. Gateway models are in no catalog, so Studio fills the configured slot in job.yaml with
what the run's destination reports; per-model values are not kept in the repository.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from studio.providers.llm.openai_compatible import ModelLimits

# Name under which agent repositories read the window size; passed as is in the env.
AGENT_CONTEXT_SIZE_KEY = "AGENT_CONTEXT_SIZE"

LimitField = Literal["context_window", "max_output_tokens"]


@dataclass(frozen=True)
class BoundLimits:
    """Harness settings carrying the limits, added to job.yaml's `agents[].kwargs` and
    `agents[].env`.

    `kwargs` holds every key this binding uses, None for unknown fields (left out of job.yaml), so a
    fork can clear the original trial's values (`model_kwargs` in `harbor/agents/fork_agent.py`).
    """

    kwargs: dict[str, Any]
    env: dict[str, str]


@dataclass(frozen=True)
class LimitBinding:
    """How limits map to one runtime's harness settings.

    `reads` lists the limit fields it uses; an unknown one is logged at submission. Some harnesses
    ignore the values on runs against official endpoints.
    """

    reads: tuple[LimitField, ...]
    apply: Callable[[ModelLimits], BoundLimits]


def _agent_sdk(limits: ModelLimits) -> BoundLimits:
    """Takes the window size through the env. The output share is left to the agent."""
    if limits.context_window is None:
        return BoundLimits(kwargs={}, env={})
    return BoundLimits(kwargs={}, env={AGENT_CONTEXT_SIZE_KEY: str(limits.context_window)})


def _litellm_model_info(limits: ModelLimits) -> BoundLimits:
    """Terminus-2 and OpenHands take a `model_info` kwarg shaped like litellm model info, with the
    window size as is.

    OpenHands gets the two fields as `LLM_MAX_INPUT_TOKENS` and `LLM_MAX_OUTPUT_TOKENS`; an output
    limit at or above the window is not passed (`_model_limits` in `services/runs.py`).
    """
    info = {
        key: value
        for key, value in (
            ("max_input_tokens", limits.context_window),
            ("max_output_tokens", limits.max_output_tokens),
        )
        if value is not None
    }
    return BoundLimits(kwargs={"model_info": info or None}, env={})


def _models_json(limits: ModelLimits) -> BoundLimits:
    """pi and prime-agent take `contextWindow` and `maxTokens` in `models.json`
    (`models_json_command` in `harbor/agents/gateway_model.py`)."""
    return BoundLimits(
        kwargs={
            "context_window": limits.context_window,
            "max_output_tokens": limits.max_output_tokens,
        },
        env={},
    )


def _openclaw(limits: ModelLimits) -> BoundLimits:
    """OpenClaw takes only the output limit (`harbor/agents/openclaw_agent.py`)."""
    output = limits.max_output_tokens
    return BoundLimits(
        kwargs={"max_output_tokens": None if output is None else str(output)}, env={}
    )


def _codex(limits: ModelLimits) -> BoundLimits:
    """codex takes the window size as `model_context_window` in `config.toml`, which harbor builds
    from the `config` kwarg (`_load_base_config` in harbor's `agents/installed/codex.py`)."""
    window = limits.context_window
    return BoundLimits(
        kwargs={"config": None if window is None else {"model_context_window": window}}, env={}
    )


def _claude_code(limits: ModelLimits) -> BoundLimits:
    """The window size is passed to Claude Code as `CLAUDE_CODE_MAX_CONTEXT_TOKENS`. This env goes
    to the task container's exec environment (`_agent_config` in `services/bench.py`).
    """
    window = limits.context_window
    if window is None:
        return BoundLimits(kwargs={}, env={})
    return BoundLimits(kwargs={}, env={"CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(window)})


def _hermes(limits: ModelLimits) -> BoundLimits:
    """hermes takes `model.context_length` from `config.yaml`. Our adapter writes it only on runs
    given an address (`_build_config_yaml` in `harbor/agents/hermes_agent.py`)."""
    return BoundLimits(kwargs={"context_window": limits.context_window}, env={})


AGENT_SDK = LimitBinding(reads=("context_window",), apply=_agent_sdk)
TERMINUS_2 = LimitBinding(reads=("context_window", "max_output_tokens"), apply=_litellm_model_info)
OPENHANDS = LimitBinding(reads=("context_window", "max_output_tokens"), apply=_litellm_model_info)
MODELS_JSON = LimitBinding(reads=("context_window", "max_output_tokens"), apply=_models_json)
OPENCLAW = LimitBinding(reads=("max_output_tokens",), apply=_openclaw)
CODEX = LimitBinding(reads=("context_window",), apply=_codex)
CLAUDE_CODE = LimitBinding(reads=("context_window",), apply=_claude_code)
HERMES = LimitBinding(reads=("context_window",), apply=_hermes)


def unknown(binding: LimitBinding, limits: ModelLimits) -> tuple[LimitField, ...]:
    """Limit fields this binding uses that are unknown."""
    return tuple(field for field in binding.reads if getattr(limits, field) is None)
