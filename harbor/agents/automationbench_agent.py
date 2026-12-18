"""Adapter for the AutomationBench official harness runtime (`automationbench-parity-agent`).

The parity agent from https://github.com/harbor-framework/harbor/pull/2236 is kept byte for byte
(sha256 checked in `test_automationbench_parity_agent.py`), and changes go in this subclass:

  - Cache creation tokens, which upstream drops, go to `extra.cache_creation_input_tokens` so span
    cost does not price them as input. The gateway names them `created_cache_tokens` and litellm's
    Anthropic conversion `prompt_tokens_details.cache_write_tokens`, so both are read.
  - The tool names, response id, window and messages of each call are attached to agent steps in
    order (`atif_dump.with_calls`); nothing is attached if the counts differ.

Tool result success is not attached: the task CLI returns API errors as text with exit code 0.
"""

from __future__ import annotations

import copy
import time
from typing import Any

from spans import (
    EXTRA_REQUEST_TOOL_FORMAT,
    EXTRA_REQUEST_TOOLS,
    REQUEST_TOOL_FORMAT_NATIVE,
    TRAJECTORY_FILE,
)

from agents import atif_dump
from agents.automationbench_parity_agent import AutomationBenchParityAgent
from studio.fork.harnesses import request_messages


def _cache_write_tokens(response: Any) -> int:
    """The response's cache creation tokens: whichever of the two names has a value, else 0."""
    details = getattr(getattr(response, "usage", None), "prompt_tokens_details", None)
    written = getattr(details, "created_cache_tokens", None) or getattr(
        details, "cache_write_tokens", None
    )
    return int(written or 0)


def _response_id(response: Any) -> str | None:
    """The response's provider id. litellm keeps the upstream `id` of chat completions responses."""
    value = getattr(response, "id", None)
    return value if isinstance(value, str) and value else None


def _requested(tools: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The format and names of the tools passed to `_completion`, always `native`. None if any name
    is unreadable."""
    names = [
        (tool.get("function") or {}).get("name") if isinstance(tool, dict) else None
        for tool in tools
    ]
    if not all(isinstance(name, str) for name in names):
        return None
    return {EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE, EXTRA_REQUEST_TOOLS: names}


class AutomationBenchAgent(AutomationBenchParityAgent):
    async def run(self, instruction, environment, context) -> None:
        # A new instance per trial, but rerunning the same instance must not mix in earlier values.
        self._cache_writes: list[int] = []
        # Values of each call that got a response (`atif_dump.with_ordered_calls`).
        self._calls: list[dict[str, Any]] = []
        await super().run(instruction, environment, context)

    async def _completion(self, messages, tools) -> Any:
        sent = request_messages.chat_messages(copy.deepcopy(messages))
        started = time.time()
        response = await super()._completion(messages, tools)
        ended = time.time()
        self._cache_writes.append(_cache_write_tokens(response))
        call = {
            "requested": _requested(tools),
            "response_id": _response_id(response),
            "window": (started, ended),
        }
        if sent is not None:
            call["input"] = sent
        self._calls.append(call)
        return response

    def _write_run_artifacts(self, *, completion_metrics, **kwargs) -> None:
        # `completion_metrics` has one entry per model call, in record order (upstream `run` loop).
        for metrics, written in zip(completion_metrics, self._cache_writes, strict=True):
            if metrics is not None and written:
                metrics.extra = {**(metrics.extra or {}), "cache_creation_input_tokens": written}
        super()._write_run_artifacts(completion_metrics=completion_metrics, **kwargs)
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_calls(self.logs_dir / TRAJECTORY_FILE, self._calls),
        )
