"""Harness module test frame: checks that every module passes the same common fork tests.

Each module fills a `Kit`. A test runs the fork in contract order, then checks the first message
list the fake LLM receives after resuming.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol

from studio.fork import (
    AppendUserMessage,
    EditToolCall,
    EditToolResult,
    ForkPoint,
    ForkSpec,
    Overrides,
    ToolCall,
    load_trajectory,
    plan_fork,
    replay,
)
from studio.fork.environment import Environment
from studio.fork.harnesses import HarnessModule, InstalledHarness, OriginalRollout
from studio.fork.spec import Edit
from studio.fork.trajectory import Step, StepRef


class Kit(Protocol):
    """Puts one harness on the common tests."""

    # The fork point is an agent step with tool calls.
    trajectory: tuple[Step, ...]
    part: int
    point: int

    original: OriginalRollout

    def module(self, logs_dir: Path, original: OriginalRollout | None = None) -> HarnessModule:
        """A module that continues `original` (the fixed sample's record when missing)."""
        ...

    def environment(self) -> Environment: ...

    def received(self) -> list[dict[str, Any]]:
        """Message list the fake LLM first received after resuming, ending with the user text."""
        ...

    def model(self) -> str:
        """Model name received when the fake LLM was created."""
        ...

    def observation(self, step: dict[str, Any]) -> str:
        """Turns a recorded agent step's observation into the user text the harness sends."""
        ...

    def edited(self, call: ToolCall, command: str) -> dict[str, Any]:
        """Replaces the command in the call's arguments with `command`."""
        ...

    def install(self, environment: Environment, model: str | None) -> InstalledHarness:
        """Installs the harness in place of the run base and returns its command.

        Called only for harnesses the run base installs (`HarnessModule.installed_by_base`).
        """
        ...

    def last_point(self, trajectory: Sequence[Step]) -> StepRef:
        """Fork point to fork again in the continued rollout, usually the last step. Harnesses that
        cannot continue a finished turn pick the continuable step before it."""
        ...

    def responses(self, session: Sequence[Step]) -> int:
        """Number of responses in the conversation the model gets when continuing up to the point.

        Summarization drops the earlier responses.
        """
        ...


EDITED_RESULT = "바꾼 결과"
EDITED_COMMAND = "바꾼 명령"
APPENDED = "테스트를 한 번 더 돌려"
MODEL = "openrouter/x"


async def fork(
    kit: Kit, tmp_path: Path, edits: Sequence[Edit] = (), model: str | None = None
) -> Path:
    """Runs one fork in contract order and returns the directory of the continued record."""
    point = ForkPoint(rollout_id="rollout-1", part=kit.part, step_id=kit.point)
    spec = ForkSpec(forked_from=point, edits=tuple(edits), overrides=Overrides(model=model))
    plan = plan_fork(kit.trajectory, spec)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    module = kit.module(logs_dir)
    module.check(plan, None)
    environment = kit.environment()
    await module.install(environment, None, installed=_installed(kit, module, environment, model))
    await replay(plan, environment, module.tools)
    assert module.conversation is None
    await module.resume(environment, plan, "과제 지시문", model)
    assert module.conversation is not None
    return logs_dir


def _installed(
    kit: Kit, module: HarnessModule, environment: Environment, model: str | None
) -> InstalledHarness | None:
    """The command the Kit installed in place of the run base, if the base installs it, or None."""
    return kit.install(environment, model) if module.installed_by_base else None


def _point(kit: Kit) -> Step:
    return next(s for s in kit.trajectory if s.ref == StepRef(kit.part, kit.point))


def _user(content: str) -> dict[str, str]:
    return {"role": "user", "content": content}


def _after_last_response(
    received: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The last response and the observations after it; a step with several calls has several."""
    last = max(i for i, m in enumerate(received) if m["role"] == "assistant")
    return received[last], received[last + 1 :]


async def no_edit(kit: Kit, tmp_path: Path) -> None:
    """Gets the conversation up to the point, then the point's observation as the next user text."""
    logs_dir = await fork(kit, tmp_path)

    received = kit.received()
    point = _point(kit)
    assert received[-1] == _user(kit.observation(point.raw))
    session = [s for s in kit.trajectory if s.ref.part == kit.part and s.ref.step_id <= kit.point]
    assert sum(m["role"] == "assistant" for m in received) == kit.responses(session)
    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    assert [s.get("is_copied_context") for s in written[: kit.point]] == [True] * kit.point
    assert len(written) > kit.point
    # The run base carries the last part's totals into the run result (contract).
    continued = sorted(
        logs_dir.glob("trajectory.cont-*.json"),
        key=lambda path: int(path.stem.removeprefix("trajectory.cont-")),
    )
    last = continued[-1] if continued else logs_dir / "trajectory.json"
    metrics = json.loads(last.read_text())["final_metrics"]
    assert isinstance(metrics["total_prompt_tokens"], int)


async def edit_tool_result(kit: Kit, tmp_path: Path) -> None:
    point = _point(kit)
    await fork(kit, tmp_path, [EditToolResult(point.results[-1].call_id, EDITED_RESULT)])

    assert EDITED_RESULT in kit.received()[-1]["content"]


async def edit_tool_call(kit: Kit, tmp_path: Path) -> None:
    """The changed call goes into the response, and its real result becomes the next user text."""
    point = _point(kit)
    first = point.tool_calls[0]
    edit = EditToolCall(first.tool_call_id, first.function_name, kit.edited(first, EDITED_COMMAND))
    await fork(kit, tmp_path, [edit])

    response, observations = _after_last_response(kit.received())
    assert EDITED_COMMAND in response["content"]
    assert observations
    assert any(EDITED_COMMAND in m["content"] for m in observations)
    assert observations[-1]["content"] != kit.observation(point.raw)


async def append_user_message(kit: Kit, tmp_path: Path) -> None:
    await fork(kit, tmp_path, [AppendUserMessage(APPENDED)])

    received = kit.received()
    assert received[-1] == _user(APPENDED)
    assert received[-2] == _user(kit.observation(_point(kit).raw))


async def edit_tool_call_then_append(kit: Kit, tmp_path: Path) -> None:
    """The changed call's observation goes into the conversation, then the added user message."""
    first = _point(kit).tool_calls[0]
    edit = EditToolCall(first.tool_call_id, first.function_name, kit.edited(first, EDITED_COMMAND))
    await fork(kit, tmp_path, [edit, AppendUserMessage(APPENDED)])

    received = kit.received()
    assert received[-1] == _user(APPENDED)
    response, observations = _after_last_response(received[:-1])
    assert EDITED_COMMAND in response["content"]
    assert any(EDITED_COMMAND in m["content"] for m in observations)


async def model_override(kit: Kit, tmp_path: Path) -> None:
    await fork(kit, tmp_path, model=MODEL)

    assert kit.model() == MODEL


async def fork_of_fork(kit: Kit, tmp_path: Path) -> None:
    """Forks the continued rollout again from its last step, replaying the calls up to the original
    point."""
    first = tmp_path / "first"
    first.mkdir()
    point = ForkPoint(rollout_id="rollout-1", part=kit.part, step_id=kit.point)
    plan = plan_fork(kit.trajectory, ForkSpec(forked_from=point))
    module = kit.module(first)
    module.check(plan, None)
    environment = kit.environment()
    await module.install(environment, None, installed=_installed(kit, module, environment, None))
    await replay(plan, environment, module.tools)
    metadata = await module.resume(environment, plan, "과제 지시문", None)

    forked = json.loads((first / "trajectory.json").read_text())
    trajectory = load_trajectory([forked])
    original = replace(kit.original, trajectory=(forked,), metadata=metadata, files=first)
    last = kit.last_point(trajectory)
    plan = plan_fork(trajectory, ForkSpec(forked_from=ForkPoint("rollout-2", 0, last.step_id)))
    second = tmp_path / "second"
    second.mkdir()
    module = kit.module(second, original)
    module.check(plan, None)
    environment = kit.environment()
    await module.install(environment, None, installed=_installed(kit, module, environment, None))
    report = await replay(plan, environment, module.tools)
    await module.resume(environment, plan, "과제 지시문", None)

    upto = [s for s in trajectory if (s.ref.part, s.ref.step_id) <= (last.part, last.step_id)]
    calls = [c.tool_call_id for s in upto for c in s.tool_calls]
    assert [r.call.tool_call_id for r in plan.replay] == calls
    assert report.status != "failed"
    received = kit.received()
    assert sum(m["role"] == "assistant" for m in received) == kit.responses(upto)
    assert _user(kit.observation(_point(kit).raw)) in received


CHECKS = [
    no_edit,
    edit_tool_result,
    edit_tool_call,
    append_user_message,
    model_override,
    edit_tool_call_then_append,
    fork_of_fork,
]
