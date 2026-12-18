"""Fake environment and harness tool maps for tests.

Fixture commands and outputs are placeholders, so the fake environment only returns preset results.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from studio.fork import Bash, Outcome, ToolCall, ToolResult, load_trajectory
from studio.fork.environment import ExecResult
from studio.fork.trajectory import Step

FIXTURES = Path(__file__).parent / "fixtures"


def steps(name: str) -> tuple[Step, ...]:
    return load_trajectory(json.loads((FIXTURES / f"{name}.json").read_text()))


class FakeEnvironment:
    """Returns the preset result for each command and records the calls it receives in order."""

    def __init__(self, results: dict[str, ExecResult] | None = None) -> None:
        self.results = results or {}
        self.files: dict[str, bytes] = {}
        self.commands: list[str] = []
        self.options: list[dict[str, Any]] = []
        self.fail_on: str | None = None

    async def exec(
        self, command, *, cwd=None, env=None, user=None, timeout=None, halt=None
    ) -> ExecResult:
        self.commands.append(command)
        self.options.append({"cwd": cwd, "env": env, "timeout": timeout})
        if command == self.fail_on:
            raise ConnectionError("pod 이 사라졌다")
        return self.results.get(command, ExecResult(exit_code=0, stdout="", stderr=""))

    async def read_file(self, path: str) -> bytes:
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    async def write_file(self, path: str, content: str | bytes) -> None:
        self.files[path] = content.encode() if isinstance(content, str) else content


class MiniSweAgentTools:
    """mini-swe-agent: a single `bash{command}`.

    The observation carries `{"returncode", "output"}` as text.
    """

    def primitives(self, call: ToolCall) -> Sequence[Bash] | None:
        return [Bash(call.arguments["command"])]

    def recorded(self, call: ToolCall, result: ToolResult | None) -> Outcome | None:
        if result is None:
            return None
        payload = json.loads(result.content)
        return Outcome(exit_code=payload["returncode"], output=payload["output"])

    def normalize(self, output: str) -> str:
        return output


class Terminus2Tools:
    """terminus-2: `bash_command{keystrokes}` sent to tmux. Screen results cannot be compared."""

    def primitives(self, call: ToolCall) -> Sequence[Bash] | None:
        if call.function_name == "mark_task_complete":
            return None
        return [Bash(call.arguments["keystrokes"])]

    def recorded(self, call: ToolCall, result: ToolResult | None) -> Outcome | None:
        return None

    def normalize(self, output: str) -> str:
        return output


def recorded_environment(trajectory: Sequence[Step]) -> FakeEnvironment:
    """An environment that returns the recorded results from the mini-swe-agent fixture."""
    tools = MiniSweAgentTools()
    results = {}
    for step in trajectory:
        for call in step.tool_calls:
            expected = tools.recorded(call, step.result_of(call.tool_call_id))
            if expected is not None:
                results[call.arguments["command"]] = ExecResult(
                    exit_code=expected.exit_code, stdout=expected.output, stderr=""
                )
    return FakeEnvironment(results)
