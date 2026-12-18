"""Rerun recorded tool calls to rebuild the environment at the fork point, and note where it
differs from the record.

Tool calls are translated into primitives by the harness's tool map (`PrimitiveTools`), or run
the harness's own way through `execute` (`ExecutingTools`, terminus-2's tmux input).

- `Bash{command}`: runs a shell command.
- `WriteFile{path, content}`: writes a file, overwriting an existing one.
- `StrReplace{path, old_str, new_str}`: replaces only when there is exactly one match, and
  otherwise returns a failure.

Mismatches: the exit code and a hash of the normalized output are compared where the record has
them (`ToolMap` decides). With `strict`, replay stops at the first mismatch. If calls reran but
none could be compared (terminus-2's screen record), the result is `unchecked`.

A raising environment call is an infrastructure failure, never a mismatch, so it does not mix with
scores. For primitives, a missing or non-text file for `str_replace` and a timed-out command are
call results. For `ExecutingTools` every exception is an infrastructure failure, so `execute`
reports a timeout by returning `Outcome(timed_out=True)`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from studio.fork.environment import Environment
from studio.fork.plan import ForkPlan
from studio.fork.trajectory import StepRef, ToolCall, ToolResult


@dataclass(frozen=True)
class Bash:
    command: str
    timeout: float | None = None
    # Directory and env the harness ran commands with (mini-swe-agent's environment config);
    # None uses the environment default.
    cwd: str | None = None
    env: dict[str, str] | None = None


@dataclass(frozen=True)
class WriteFile:
    path: str
    content: str


@dataclass(frozen=True)
class StrReplace:
    path: str
    old_str: str
    new_str: str


Primitive = Bash | WriteFile | StrReplace


@dataclass(frozen=True)
class Outcome:
    """Result of running one call; expected values taken from the record share the shape. Unknown
    fields are None."""

    exit_code: int | None
    output: str | None
    # Call cut off at its time limit; exit code and output vary per run, so they are not compared.
    timed_out: bool = False


class _Comparison(Protocol):
    def recorded(self, call: ToolCall, result: ToolResult | None) -> Outcome | None:
        """Take the values to compare from the recorded result; None if nothing to compare."""
        ...

    def normalize(self, output: str) -> str:
        """Remove values that vary per run (times, temporary paths) from output before comparing."""
        ...


class PrimitiveTools(_Comparison, Protocol):
    """Tool map translating calls into primitives, for harnesses with only shell and file tools."""

    def primitives(self, call: ToolCall) -> Sequence[Primitive] | None:
        """Translate the call into primitives; None if it does not change the environment."""
        ...


class ExecutingTools(_Comparison, Protocol):
    """Tool map running calls directly the harness's way (terminus-2's tmux input)."""

    async def execute(self, call: ToolCall) -> Outcome | None:
        """Run the call; a call that does not change the environment is not run and gives None."""
        ...


# Tool map a harness module provides; the engine uses `execute` if present, else `primitives`.
ToolMap = PrimitiveTools | ExecutingTools


class ReplayInfraError(RuntimeError):
    """An environment call raised an exception."""


@dataclass(frozen=True)
class Mismatch:
    ref: StepRef
    tool_call_id: str
    expected: Outcome
    actual: Outcome


@dataclass(frozen=True)
class ReplayReport:
    # matched: every compared call matches the record. diverged: some differ, but all ran.
    # unchecked: calls reran but none could be compared.
    # failed: stopped at the first mismatch under strict, or the environment raised.
    status: Literal["matched", "diverged", "unchecked", "failed"]
    replayed_calls: int
    mismatches: tuple[Mismatch, ...]
    # Reason for failed; tells a strict stop from an environment failure.
    error: str | None = None
    infra: bool = False


def output_sha256(output: str) -> str:
    return hashlib.sha256(output.encode()).hexdigest()


async def run_call(environment: Environment, tool_map: ToolMap, call: ToolCall) -> Outcome | None:
    """Run one call; a call that does not change the environment is not run and gives None.

    Primitives run in order, stopping at the first nonzero exit; outputs are concatenated.
    """
    execute = getattr(tool_map, "execute", None)
    if execute is not None:
        try:
            return await execute(call)
        except Exception as exc:  # noqa: BLE001 - any environment failure is an infrastructure failure
            raise ReplayInfraError(f"{type(exc).__name__}: {exc}") from exc
    primitives = tool_map.primitives(call)
    if primitives is None:
        return None
    exit_code, outputs = 0, []
    for primitive in primitives:
        try:
            exit_code, output = await _run(environment, primitive)
        except TimeoutError:
            # A command over its time limit is that call's result; the environment was usable.
            return Outcome(exit_code=None, output=None, timed_out=True)
        except Exception as exc:  # noqa: BLE001 - any environment failure is an infrastructure failure
            raise ReplayInfraError(f"{type(exc).__name__}: {exc}") from exc
        outputs.append(output)
        if exit_code != 0:
            break
    return Outcome(exit_code=exit_code, output="".join(outputs))


async def _run(environment: Environment, primitive: Primitive) -> tuple[int, str]:
    if isinstance(primitive, Bash):
        result = await environment.exec(
            primitive.command, cwd=primitive.cwd, env=primitive.env, timeout=primitive.timeout
        )
        return result.exit_code, result.stdout + result.stderr
    if isinstance(primitive, WriteFile):
        await environment.write_file(primitive.path, primitive.content)
        return 0, ""
    try:
        text = (await environment.read_file(primitive.path)).decode()
    except (FileNotFoundError, UnicodeDecodeError) as exc:
        # A missing or non-text file is a failure of the call; the environment is usable.
        return 1, f"str_replace: {primitive.path} 를 글로 읽지 못했다({type(exc).__name__})"
    count = text.count(primitive.old_str)
    if count != 1:
        return (
            1,
            f"str_replace: old_str 가 {primitive.path} 에 {count}곳 있다. 한 곳에만 있어야 한다",
        )
    await environment.write_file(primitive.path, text.replace(primitive.old_str, primitive.new_str))
    return 0, ""


async def replay(plan: ForkPlan, environment: Environment, tool_map: ToolMap) -> ReplayReport:
    """Replay the plan's calls; stops at the first mismatch when `plan.strict`."""
    replayed, checked, mismatches = 0, 0, []
    for item in plan.replay:
        try:
            actual = await run_call(environment, tool_map, item.call)
        except ReplayInfraError as exc:
            return ReplayReport("failed", replayed, tuple(mismatches), str(exc), infra=True)
        if actual is None:
            continue
        replayed += 1
        expected = tool_map.recorded(item.call, item.recorded)
        if expected is None:
            continue
        checked += 1
        if _same(expected, actual, tool_map):
            continue
        mismatches.append(Mismatch(item.ref, item.call.tool_call_id, expected, actual))
        if plan.strict:
            where = f"조각 {item.ref.part} 스텝 {item.ref.step_id} 호출 {item.call.tool_call_id}"
            return ReplayReport(
                "failed", replayed, tuple(mismatches), f"strict replay: {where} 에서 어긋남"
            )
    if mismatches:
        return ReplayReport("diverged", replayed, tuple(mismatches))
    return ReplayReport("unchecked" if replayed and not checked else "matched", replayed, ())


def _same(expected: Outcome, actual: Outcome, tool_map: ToolMap) -> bool:
    if expected.timed_out or actual.timed_out:
        return expected.timed_out == actual.timed_out
    if expected.exit_code is not None and expected.exit_code != actual.exit_code:
        return False
    if expected.output is None:
        return True
    return tool_map.normalize(expected.output) == tool_map.normalize(actual.output or "")
