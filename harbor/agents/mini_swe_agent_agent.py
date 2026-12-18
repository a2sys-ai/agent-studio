"""Run harbor 0.25.0's `MiniSweAgent` as is, but stop the agent after a timeout.

This is a baseline runtime, so upstream is used as is with these additions.

  - `HaltOnCancel`, since upstream keeps the agent running while grading starts.
  - Tool results linked to calls with success, filled from the original dump, since upstream's
    converter drops `tool_call_id` and `extra.returncode`.
  - The step model is the model that served the call (`served_model`), as router runs differ per
    call, plus the call's response id.
  - The tools sent with each call and the session's definitions (`requested_tools`).
  - The submission's `-c` list (`config_specs`); see "Config" below.
  - A model class that removes litellm's `provider_specific_fields` from sent messages, written
    after install and selected as `model.model_class`.
  - Reading the image's `~/.bashrc` before the run command, so SWE-bench's `conda activate testbed`
    reaches the agent's `/bin/sh` commands.

Success means `returncode` 0, as pi's bash tool does. The -1 of the finishing
`echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`, followed by a `Submitted` exit, counts as success.

Results are matched in order by retracing upstream's attach rule (`convert_mini_swe_agent_to_atif`);
if step count, result count or content differs, nothing is changed.

## Config

The submission's list goes after upstream's `-c mini` and model class file, so it is laid over
`mini.yaml` (2.4.6 `recursive_merge`). `--environment-class local` is added too, since
`swebench` sets `docker` and CLI arguments win over the list.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

from harbor.agents.installed.mini_swe_agent import (
    MiniSweAgent,
    MiniSweAgentOptions,
    _normalize_content,
)
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from spans import EXTRA_NAMESPACE, EXTRA_OK, TRAJECTORY_FILE

from agents import atif_dump
from agents.halt_on_cancel import HaltOnCancel
from studio.fork.harnesses.mini_swe_agent import (
    MODEL_CLASS,
    PATH_SETUP,
    READ_BASHRC,
    call_requests,
    call_windows,
    model_install_command,
    requested_tools,
    response_id,
    served_model,
)

DUMP_FILE = "mini-swe-agent.trajectory.json"

# From harbor 0.25.0 `MiniSweAgent.run`: only the run command uses `--yolo`, and the task text is
# before `--output=`.
RUN_COMMAND = "mini-swe-agent --yolo "
LAST_FLAG = "--exit-immediately"


class MiniSweAgentAgentOptions(MiniSweAgentOptions):
    """Upstream kwargs plus the `config_specs` Studio passes; harbor rejects unknown names."""

    config_specs: list[str] | None = None


class MiniSweAgentAgent(HaltOnCancel, MiniSweAgent):
    """`mini-swe-agent` that halts after a timeout and links tool results to calls with success."""

    # `mini-swe-agent ... | tee`: tool commands start two levels below in their own sessions.
    HALT_TREE_DEPTH = 1

    options_model = MiniSweAgentAgentOptions

    @staticmethod
    def _is_litellm_config(config: dict[str, Any] | None) -> bool:
        """Count `MODEL_CLASS` as upstream's `litellm` class too; it subclasses `LitellmModel`.

        Otherwise upstream writes keys into the config file as plain text, logged at DEBUG.
        """
        model_class = ((config or {}).get("model") or {}).get("model_class")
        return model_class == MODEL_CLASS or MiniSweAgent._is_litellm_config(config)

    def __init__(self, *args: Any, config_specs: list[str] | None = None, **kwargs: Any) -> None:
        # A `config` or `config_file` given explicitly is left as is. All 2.x releases accept an
        # import path as `model_class`.
        if kwargs.get("config") is None and kwargs.get("config_file") is None:
            kwargs["config"] = {"model": {"model_class": MODEL_CLASS}}
        super().__init__(*args, **kwargs)
        self._config_specs = list(config_specs or [])

    async def install(self, environment: BaseEnvironment) -> None:
        """After upstream install, write `MODEL_CLASS`'s module where mini-swe-agent's python finds
        it, with the uv upstream installed in `$HOME/.local/bin`."""
        await super().install(environment)
        await self.exec_as_agent(
            environment, command=f"set -eu; {PATH_SETUP}; {model_install_command()}"
        )

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """For the run command, read `.bashrc` and add the submission's `-c` list. Install commands
        pass unchanged."""
        if RUN_COMMAND in command:
            command = READ_BASHRC + self._with_config_specs(command)
        return await super().exec_as_agent(
            environment,
            command=command,
            env=env,
            cwd=cwd,
            timeout_sec=timeout_sec,
        )

    def _with_config_specs(self, command: str) -> str:
        """Insert the list and `--environment-class local` after upstream's `-c` and before
        `--exit-immediately`.

        Only text after `--output=` is edited, leaving the task alone. Raises when the fragments
        are missing, rather than run without the chosen config.
        """
        if not self._config_specs or RUN_COMMAND not in command:
            return command
        head, output, tail = command.partition(f"--output={self._mini_swe_agent_trajectory_path} ")
        if not output or LAST_FLAG not in tail:
            raise RuntimeError("the upstream mini-swe-agent command has no place for config specs")
        flags = "".join(f"-c {shlex.quote(spec)} " for spec in self._config_specs)
        flags += "--environment-class local "
        return head + output + tail.replace(LAST_FLAG, flags + LAST_FLAG, 1)

    def populate_context_post_run(self, context: AgentContext) -> None:
        """After upstream fills tokens and cost and writes ATIF, fill results with call ids and
        success."""
        super().populate_context_post_run(context)
        atif_dump.write(
            self.logs_dir,
            lambda: _patched(self.logs_dir / TRAJECTORY_FILE, self.logs_dir / DUMP_FILE),
        )


def _patched(atif_path: Path, dump_path: Path) -> dict[str, Any] | None:
    """Fill ATIF's result links, step models, per-call tools and response ids from the original
    dump, each decided separately. None when nothing changes."""
    if not atif_path.exists() or not dump_path.exists():
        return None
    trajectory = json.loads(atif_path.read_text(encoding="utf-8"))
    dump = json.loads(dump_path.read_text(encoding="utf-8"))
    steps = [
        step
        for step in trajectory.get("steps") or []
        if isinstance(step, dict) and step.get("source") == "agent"
    ]
    paired = _paired(steps, _attached(dump.get("messages") or []))
    served = _served(steps, dump.get("messages") or [])
    requested = _requested(trajectory, steps, dump)
    messages = dump.get("messages") or []
    windows = call_windows(messages)
    sent = call_requests(messages)
    responded = atif_dump.with_ordered_calls(
        trajectory,
        steps,
        [
            {
                "response_id": response_id(message),
                "window": windows.get(index),
                "input": sent.get(index),
            }
            for index, message in enumerate(messages)
            if _is_call(message)
        ],
    )
    return trajectory if paired or served or requested or responded else None


def _served(steps: list[dict[str, Any]], messages: list[Any]) -> bool:
    """Replace each agent step's model with its call's response model. False when nothing changed or
    the step count differs from the calls."""
    calls = _calls(messages)
    if len(calls) != len(steps):
        return False
    changed = False
    for step, message in zip(steps, calls, strict=True):
        model = served_model(message, step.get("model_name") or "")
        if model and model != step.get("model_name"):
            step["model_name"] = model
            changed = True
    return changed


def _calls(messages: list[Any]) -> list[dict[str, Any]]:
    """Original messages that each open one agent step: `assistant` and Responses API `response`."""
    return [m for m in messages if _is_call(m)]


def _is_call(message: Any) -> bool:
    return isinstance(message, dict) and (
        message.get("role") == "assistant" or message.get("object") == "response"
    )


def _requested(
    trajectory: dict[str, Any], steps: list[dict[str, Any]], dump: dict[str, Any]
) -> bool:
    """Put the tools format and names each call sent on every agent step, and the session's
    definitions on `agent`. An unknown model class adds nothing."""
    requested, definitions = requested_tools(dump)
    if not requested:
        return False
    for step in steps:
        atif_dump.studio_extra(step).update(requested)
    agent = trajectory.get("agent")
    if definitions and isinstance(agent, dict) and not agent.get("tool_definitions"):
        agent["tool_definitions"] = definitions
    return True


def _paired(
    steps: list[dict[str, Any]], attached: list[list[tuple[str | None, str, bool | None]]]
) -> bool:
    """Fill results with call ids and success. False when nothing changed or results differ."""
    if len(steps) != len(attached):
        return False

    pairs = []
    for step, originals in zip(steps, attached, strict=True):
        observation = step.get("observation")
        results = observation.get("results") if isinstance(observation, dict) else None
        results = results if isinstance(results, list) else []
        if len(results) != len(originals):
            return False
        calls = {
            call.get("tool_call_id")
            for call in step.get("tool_calls") or []
            if isinstance(call, dict)
        }
        for result, (call_id, content, ok) in zip(results, originals, strict=True):
            if not isinstance(result, dict) or result.get("content") != content:
                return False
            if call_id is not None and call_id in calls:
                pairs.append((result, call_id, ok))

    changed = False
    for result, call_id, ok in pairs:
        if result.get("source_call_id") not in (None, "", call_id):
            continue
        if not result.get("source_call_id"):
            result["source_call_id"] = call_id
            changed = True
        if ok is not None:
            extra = result.get("extra")
            if not isinstance(extra, dict):
                extra = result["extra"] = {}
            ours = extra.get(EXTRA_NAMESPACE)
            if not isinstance(ours, dict):
                ours = extra[EXTRA_NAMESPACE] = {}
            ours[EXTRA_OK] = ok
            changed = True
    return changed


def _attached(messages: list[Any]) -> list[list[tuple[str | None, str, bool | None]]]:
    """Original messages upstream attaches as results, per agent step in order.

    Each is (call id, content, success)."""
    attached: list[list[tuple[str | None, str, bool | None]]] = []
    last_is_agent = False
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        following = messages[index + 1] if index + 1 < len(messages) else None
        extra = message.get("extra") if isinstance(message.get("extra"), dict) else {}
        if role == "system" or (role == "user" and index == 1):
            last_is_agent = False
            continue
        if role == "user":
            original = (None, _normalize_content(message.get("content")), None)
        elif role == "tool":
            original = (
                message.get("tool_call_id") or None,
                _normalize_content(message.get("content")),
                _ok(extra.get("returncode"), following),
            )
        elif message.get("type") == "function_call_output":
            original = (
                message.get("call_id") or None,
                _output(message, extra),
                _ok(extra.get("returncode"), following),
            )
        elif role == "assistant" or message.get("object") == "response":
            attached.append([])
            last_is_agent = True
            continue
        else:
            continue
        if last_is_agent:
            attached[-1].append(original)
    return attached


def _output(message: dict[str, Any], extra: dict[str, Any]) -> str:
    """Content of `function_call_output`: `output` as upstream does, else `extra.raw_output`."""
    output = message.get("output")
    if isinstance(output, str):
        return output
    if output is not None:
        return _normalize_content(output)
    return extra.get("raw_output") or ""


def _ok(returncode: Any, following: Any) -> bool | None:
    """Exit code 0 is success. -1 followed right away by `Submitted` is the finish signal, so
    success."""
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return None
    if returncode == -1 and _submitted(following):
        return True
    return returncode == 0


def _submitted(message: Any) -> bool:
    """Whether this is mini-swe-agent's `exit` message saying the agent submitted and finished."""
    if not isinstance(message, dict) or message.get("role") != "exit":
        return False
    extra = message.get("extra")
    return isinstance(extra, dict) and extra.get("exit_status") == "Submitted"
