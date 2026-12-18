"""Run the runner image's harbor 0.25.0 `ClaudeCode` as is, but stop the agent after a timeout.

This is a baseline runtime, so the run command is upstream's. It adds three things.

  - `HaltOnCancel`, since upstream keeps the agent running while grading starts.
  - Tool result success: upstream's `tool_result_is_error` inverted into `extra.studio.ok`.
    Results without a flag stay empty rather than false.
  - The tools sent with each model call, which exist only in request bodies. claude writes them
    under `/tmp` with `OTEL_LOG_RAW_API_BODIES=file:<dir>` (2.1.316), and
    `request_tools/claude_code.mjs` keeps the tools and new messages per call, then deletes the
    bodies, which hold the system prompt and whole conversation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harbor.agents.installed.claude_code import ClaudeCode
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from spans import EXTRA_NAMESPACE, EXTRA_OK, TRAJECTORY_FILE

from agents import atif_dump
from agents.halt_on_cancel import HaltOnCancel

# Key upstream's converter uses for a tool result's failure flag (harbor 0.25.0 `claude_code.py`).
UPSTREAM_ERROR_KEY = "tool_result_is_error"

REQUEST_TOOLS_SCRIPT = Path(__file__).parent / "request_tools" / "claude_code.mjs"
REQUEST_TOOLS_REMOTE = "/opt/agent-studio/claude-code-request-tools.mjs"
# Must sit next to the script under this name, which imports it as `./messages.mjs`.
MESSAGES_SCRIPT = Path(__file__).parent / "request_tools" / "messages.mjs"
MESSAGES_REMOTE = "/opt/agent-studio/messages.mjs"
# Outside `/logs/agent`, the only directory harbor downloads.
REQUEST_BODIES_DIR = "/tmp/agent-studio-request-bodies"
REQUEST_TOOLS_FILE = "claude-code-request-tools.jsonl"
# Also runs in cleanup after a timeout, where a hanging exec would keep the trial from ending.
REQUEST_TOOLS_TIMEOUT_SEC = 60

# Found only in upstream's agent command, not its install and setup commands.
AGENT_COMMAND = "claude --verbose --output-format=stream-json "


class ClaudeCodeAgent(HaltOnCancel, ClaudeCode):
    """`claude-code` that halts after a timeout and puts tool result success and the tools sent
    with each call where spans read them."""

    # `printf ... | claude ... | tee`: claude's tool commands start two levels below the shell.
    HALT_TREE_DEPTH = 1

    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the tools extraction script after upstream installs."""
        await super().install(environment)
        # Not guarded: a failed upload means the image lacks that directory.
        await environment.upload_file(REQUEST_TOOLS_SCRIPT, REQUEST_TOOLS_REMOTE)
        await environment.upload_file(MESSAGES_SCRIPT, MESSAGES_REMOTE)

    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        """After the upstream run ends or is cancelled, extract tools from request bodies and
        delete the bodies."""
        try:
            await super().run(instruction, environment, context)
        finally:
            await self._record_request_tools(environment)

    async def _record_request_tools(self, environment: BaseEnvironment) -> None:
        output = f"/logs/agent/{REQUEST_TOOLS_FILE}"
        try:
            await self.exec_as_agent(
                environment,
                command=f"node {REQUEST_TOOLS_REMOTE} {REQUEST_BODIES_DIR} {output}",
                timeout_sec=REQUEST_TOOLS_TIMEOUT_SEC,
            )
        except Exception:
            self.logger.debug("Could not record the request tools (non-fatal)", exc_info=True)

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """For the agent command, make claude write request bodies to `REQUEST_BODIES_DIR`."""
        if AGENT_COMMAND in command:
            env = {**(env or {}), "OTEL_LOG_RAW_API_BODIES": f"file:{REQUEST_BODIES_DIR}"}
        return await super().exec_as_agent(
            environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec
        )

    def populate_context_post_run(self, context: AgentContext) -> None:
        """After upstream writes ATIF, copy result failure flags to `extra.studio.ok` and attach the
        tools sent with each call to the steps."""
        super().populate_context_post_run(context)
        path = self.logs_dir / TRAJECTORY_FILE
        atif_dump.write(self.logs_dir, lambda: _patched(path))
        requests = self.logs_dir / REQUEST_TOOLS_FILE
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_called_requests(path, atif_dump.read_events(requests)),
        )


def _patched(path: Path) -> dict[str, Any] | None:
    """Set `ok` on each result in `path`'s ATIF with a failure flag. None when nothing changes."""
    if not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for step in trajectory.get("steps") or []:
        if not isinstance(step, dict):
            continue
        observation = step.get("observation")
        results = observation.get("results") if isinstance(observation, dict) else None
        for result in results if isinstance(results, list) else []:
            if not isinstance(result, dict):
                continue
            error = _upstream_error(step, result)
            if error is None:
                continue
            extra = result.get("extra")
            if not isinstance(extra, dict):
                extra = result["extra"] = {}
            ours = extra.get(EXTRA_NAMESPACE)
            if not isinstance(ours, dict):
                ours = extra[EXTRA_NAMESPACE] = {}
            ours[EXTRA_OK] = not error
            changed = True
    return trajectory if changed else None


def _upstream_error(step: dict[str, Any], result: dict[str, Any]) -> bool | None:
    """The failure flag upstream left for this result, or None.

    For a result whose call compaction cut off, upstream puts the flag on the step; it is taken
    only when the step has one call and one result pointing to it.
    """
    extra = result.get("extra")
    if isinstance(extra, dict) and isinstance(extra.get(UPSTREAM_ERROR_KEY), bool):
        return extra[UPSTREAM_ERROR_KEY]
    step_extra = step.get("extra")
    if not isinstance(step_extra, dict) or not isinstance(step_extra.get(UPSTREAM_ERROR_KEY), bool):
        return None
    calls = step.get("tool_calls") or []
    results = (step.get("observation") or {}).get("results") or []
    if len(calls) != 1 or len(results) != 1 or not isinstance(calls[0], dict):
        return None
    if result.get("source_call_id") != calls[0].get("tool_call_id"):
        return None
    return step_extra[UPSTREAM_ERROR_KEY]
