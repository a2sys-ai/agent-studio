"""mini-swe-agent harness module.

The original record (`mini-swe-agent.trajectory.json`, format `mini-swe-agent-1.1`) keeps the raw
messages and the agent, model and environment config, so a fork continues from the raw messages
with only the model changed (`mini_swe_agent_resume.py`). ATIF steps follow harbor 0.25.0
`convert_mini_swe_agent_to_atif`, plus call ids and success on tool results.

Replay runs commands through mini-swe-agent's own environment code (`mini_swe_agent_execute.py`)
and compares the raw output and exit code. Install matches harbor `MiniSweAgent.install`, so
replay and continuation run on the same system tools as the original trial.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import shlex
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

from studio.fork.environment import Environment, Halt
from studio.fork.harnesses import request_messages
from studio.fork.harnesses.contract import HarnessRejected, InstalledHarness, OriginalRollout
from studio.fork.plan import ForkPlan
from studio.fork.record import Conversation
from studio.fork.replay import Outcome
from studio.fork.spec import AgentRef
from studio.fork.trajectory import ToolCall, ToolResult

NAME = "mini-swe-agent"
RECORD = "mini-swe-agent.trajectory.json"
# The `extra.studio` keys below match agent-studio `harbor/spans.py`.
EXTRA_NAMESPACE = "studio"
EXTRA_OK = "ok"
EXTRA_REQUEST_TOOL_FORMAT = "request_tool_format"
EXTRA_REQUEST_TOOLS = "request_tools"
EXTRA_RESPONSE_ID = "response_id"
EXTRA_START = "start"
EXTRA_END = "end"
EXTRA_INPUT = "input"
EXTRA_INPUT_CONTINUES = "input_continues"
FORMAT = "mini-swe-agent-1.1"
BASH = "bash"
# `exception_info` mini-swe-agent 2.4.6 puts in results of calls it did not run.
NOT_EXECUTED = "action was not executed"
RUN = "run"
REPLAYED = "replayed"
# Marks the finishing command in a record filled from replay output, so a later fork knows the
# calls after it never ran.
SUBMITTED = "submitted"
# Tools each model class sends (mini-swe-agent 2.4.6). The record keeps only the class, in
# `info.config.model_type`, and each class sends one fixed list.
_BASH_PARAMETERS = {
    "type": "object",
    "properties": {"command": {"type": "string", "description": "The bash command to execute"}},
    "required": ["command"],
}
BASH_TOOL = {
    "type": "function",
    "function": {
        "name": BASH,
        "description": "Execute a bash command",
        "parameters": _BASH_PARAMETERS,
    },
}
BASH_TOOL_RESPONSE_API = {
    "type": "function",
    "name": BASH,
    "description": "Execute a bash command",
    "parameters": _BASH_PARAMETERS,
}
_MODELS = "minisweagent.models."
NATIVE_TOOLS = {
    f"{_MODELS}litellm_model.LitellmModel": BASH_TOOL,
    f"{_MODELS}portkey_model.PortkeyModel": BASH_TOOL,
    f"{_MODELS}openrouter_model.OpenRouterModel": BASH_TOOL,
    f"{_MODELS}requesty_model.RequestyModel": BASH_TOOL,
    f"{_MODELS}litellm_response_model.LitellmResponseModel": BASH_TOOL_RESPONSE_API,
    f"{_MODELS}portkey_response_model.PortkeyResponseAPIModel": BASH_TOOL_RESPONSE_API,
    f"{_MODELS}openrouter_response_model.OpenRouterResponseModel": BASH_TOOL_RESPONSE_API,
}
# Subclasses `LitellmModel` without changing `_query`, so it sends the same tools.
MODEL_MODULE = "mini_swe_agent_model"
MODEL_CLASS = f"{MODEL_MODULE}.CanonicalLitellmModel"
NATIVE_TOOLS[MODEL_CLASS] = BASH_TOOL
TEXT_MODELS = {
    f"{_MODELS}litellm_textbased_model.LitellmTextbasedModel",
    f"{_MODELS}openrouter_textbased_model.OpenRouterTextbasedModel",
}
# Versions tested to have the `DefaultAgent.run` shape the resume script relies on.
TESTED_VERSIONS = {"2.4.6"}
WORKDIR = "/tmp/agent-studio-fork"
# Same env as harbor `MiniSweAgent.run`.
RUN_ENV = {"MSWEA_CONFIGURED": "true", "MSWEA_COST_TRACKING": "ignore_errors"}
# Same as `MiniSweAgentAgent.HALT_TREE_DEPTH` for normal runs.
HALT = Halt(depth=1)
# The same install as harbor 0.25.0 `MiniSweAgent.install`.
UV_INSTALL = "curl -LsSf https://astral.sh/uv/install.sh | sh"
PYTHON_VERSION = "3.12"
PATH_SETUP = (
    'if [ -f "$HOME/.local/bin/env" ]; then . "$HOME/.local/bin/env"; fi; '
    'export PATH="$HOME/.local/bin:$PATH"'
)
PYTHON = '"$(uv tool dir)/mini-swe-agent/bin/python"'
# SWE-bench images run `conda activate testbed` in `~/.bashrc`; agent commands need that PATH.
READ_BASHRC = 'if [ -f "$HOME/.bashrc" ]; then . "$HOME/.bashrc"; fi; '
# A test checks the module source never contains this heredoc marker.
MODEL_EOF = "MINI_SWE_AGENT_MODEL_EOF"
# Equal to harbor 0.25.0 `BaseInstalledAgent.SYSTEM_PACKAGES`, as a test checks.
SYSTEM_PACKAGES: dict[str, tuple[tuple[str, ...], dict[str, tuple[str, ...]]]] = {
    name: ((name,), {manager: (name,) for manager in ("apt-get", "dnf", "yum", "apk")})
    for name in ("curl", "bash")
} | {
    "build_tools": (
        ("gcc", "make"),
        {
            "apt-get": ("build-essential",),
            "dnf": ("gcc", "gcc-c++", "make"),
            "yum": ("gcc", "gcc-c++", "make"),
            "apk": ("build-base",),
        },
    ),
    "git": (("git",), {manager: ("git",) for manager in ("apt-get", "dnf", "yum", "apk")}),
}
INSTALL_COMMANDS = {
    "apt-get": "DEBIAN_FRONTEND=noninteractive apt-get update"
    " && DEBIAN_FRONTEND=noninteractive apt-get install -y",
    "dnf": "dnf install -y",
    "yum": "yum install -y",
    "apk": "apk add --no-cache",
}


class MiniSweAgentModule:
    name = NAME
    installed_by_base = False

    def __init__(self, original: OriginalRollout, logs_dir: Path) -> None:
        self._original = original
        self._logs_dir = logs_dir
        path = original.files / RECORD
        self._record: dict[str, Any] | None = (
            json.loads(path.read_text()) if path.is_file() else None
        )
        self.conversation: Conversation | None = None
        self._environment: Environment | None = None
        # Replay output for calls with no result in the original record, by (step index, call id).
        self._replayed: dict[tuple[int, str], dict[str, Any]] = {}

    @property
    def tools(self) -> _MiniSweAgentTools:
        return _MiniSweAgentTools(self._recorded(), self._environment, self._replayed)

    def check(self, plan: ForkPlan, target: AgentRef | None) -> None:
        if target is not None:
            raise HarnessRejected("mini-swe-agent 를 다른 판으로 이어 가는 길은 아직 없다(#363)")
        record = self._recorded()
        if record.get("trajectory_format") != FORMAT:
            raise HarnessRejected(f"원래 기록의 형식이 {FORMAT!r} 가 아니다")
        version = record["info"].get("mini_version")
        if version not in TESTED_VERSIONS:
            raise HarnessRejected(f"시험하지 않은 mini-swe-agent 판이다: {version!r}")
        if any(m.get("object") == "response" for m in record["messages"]):
            raise HarnessRejected(
                "Responses API 모양의 기록은 이어 가지 못한다. chat-completions 만 받는다"
            )
        for call in plan.live:
            command = call.arguments.get("command")
            if call.function_name != BASH or not isinstance(command, str):
                raise HarnessRejected(f"바꾼 호출은 글자 command 를 가진 {BASH} 여야 한다")
        _cut(record["messages"], plan)

    async def install(
        self,
        environment: Environment,
        target: AgentRef | None,
        *,
        installed: InstalledHarness | None = None,
    ) -> None:
        """Install like harbor `MiniSweAgent.install`, then write our model class's module."""
        version = self._recorded()["info"]["mini_version"]
        await _must(environment, system_install(), user="root", timeout=600)
        await _must(
            environment,
            "set -eu; if ! command -v uv >/dev/null 2>&1; then "
            f"{UV_INSTALL}; fi; {PATH_SETUP}; uv python install {PYTHON_VERSION} && "
            f"uv tool install --python {PYTHON_VERSION} mini-swe-agent=={shlex.quote(version)} "
            "--with litellm --with orjson --with fastapi",
            timeout=600,
        )
        # Continuation re-imports the model class the original trial chose.
        await _must(environment, f"set -eu; {PATH_SETUP}; {model_install_command()}", timeout=60)
        script = files("studio.fork.harnesses").joinpath("mini_swe_agent_execute.py")
        await environment.write_file(f"{WORKDIR}/execute.py", script.read_text())
        self._environment = environment

    async def resume(
        self, environment: Environment, plan: ForkPlan, instruction: str, model: str | None
    ) -> dict[str, Any]:
        record = self._recorded()
        prefix, point_results, append = _cut(record["messages"], plan)
        outputs = None
        if point_results == REPLAYED:
            outputs = self._replayed_outputs(prefix[-1], plan.point.step_id - 1)
        self.conversation = Conversation("recorded")
        config = copy.deepcopy(record["info"]["config"])
        headers = config["model"].get("model_kwargs", {}).get("extra_headers", {})
        headers.pop("X-Session-ID", None)
        output = config["agent"]["output_path"]
        payload = {
            "config": config,
            "model_name": model or config["model"]["model_name"],
            "messages": prefix,
            "n_calls": sum(1 for m in prefix if m.get("role") == "assistant"),
            "cost": _cost(prefix),
            "run_point": point_results == RUN,
            "outputs": outputs,
            "append": append,
            "task": instruction,
        }
        script = files("studio.fork.harnesses").joinpath("mini_swe_agent_resume.py")
        await environment.write_file(f"{WORKDIR}/resume.py", script.read_text())
        await environment.write_file(
            f"{WORKDIR}/payload.json", json.dumps(payload, ensure_ascii=False)
        )
        # A harness left running after a timeout would overlap verification, so cancellation
        # stops it one level below the shell, as in the normal-run `MiniSweAgentAgent`.
        try:
            result = await environment.exec(
                f"{READ_BASHRC}{PATH_SETUP}; {PYTHON} {WORKDIR}/resume.py {WORKDIR}/payload.json",
                env=RUN_ENV,
                halt=HALT,
            )
        except asyncio.CancelledError:
            # mini-swe-agent saves its record every step, so a timed-out fork keeps its Trace.
            with contextlib.suppress(FileNotFoundError):
                await self._keep(environment, output, copied=len(prefix))
            raise
        try:
            await self._keep(environment, output, copied=len(prefix))
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"mini-swe-agent 가 기록을 남기지 못했다({result.exit_code}): "
                f"{(result.stdout + result.stderr)[-2000:]}"
            ) from exc
        if result.exit_code != 0:
            raise RuntimeError(
                f"mini-swe-agent 가 {result.exit_code} 로 끝났다: "
                f"{(result.stdout + result.stderr)[-2000:]}"
            )
        return {}

    async def _keep(self, environment: Environment, output: str, *, copied: int) -> None:
        """Write mini-swe-agent's record and its ATIF to this rollout's record location."""
        finished = json.loads((await environment.read_file(output)).decode())
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        (self._logs_dir / RECORD).write_text(json.dumps(finished, ensure_ascii=False, indent=2))
        atif = to_atif(finished, session_id=f"fork-{datetime.now(UTC).isoformat()}", copied=copied)
        (self._logs_dir / "trajectory.json").write_text(
            json.dumps(atif, ensure_ascii=False, indent=2)
        )

    def _replayed_outputs(self, message: dict[str, Any], step: int) -> list[dict[str, Any]]:
        """Replay output for each call of the fork-point step, up to the finishing command."""
        outputs = []
        for action in (message.get("extra") or {}).get("actions") or []:
            output = self._replayed.get((step, action.get("tool_call_id")))
            if output is None:
                break
            outputs.append(output)
        return outputs

    def _recorded(self) -> dict[str, Any]:
        if self._record is None:
            raise HarnessRejected(f"원래 기록 {RECORD} 가 없다")
        return self._record


class _MiniSweAgentTools:
    """mini-swe-agent's only tool, `bash{command}`."""

    def __init__(
        self,
        record: dict[str, Any],
        environment: Environment | None,
        replayed: dict[tuple[int, str], dict[str, Any]],
    ) -> None:
        self._results = {
            m["tool_call_id"]: m.get("extra") or {}
            for m in record["messages"]
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        # Replay passes calls in record order, and a fork may reuse an earlier step's call id,
        # so steps are found by position (`_place`), not by id.
        self._order: list[tuple[int, str, bool, bool]] = []
        for number, step in enumerate(_steps(record["messages"])):
            message = record["messages"][step[0]]
            if message.get("role") != "assistant":
                continue
            results = {
                m.get("tool_call_id"): m.get("extra") or {}
                for m in (record["messages"][i] for i in step[1:])
            }
            # interactive marks the finishing command and the calls after it "not executed".
            boundary = False
            for tool_call in message.get("tool_calls") or []:
                call_id = tool_call.get("id")
                extra = results.get(call_id, {})
                info = extra.get("exception_info")
                ran = call_id in results and info != NOT_EXECUTED
                self._order.append((number, call_id, ran, boundary))
                boundary = boundary or info == NOT_EXECUTED or bool(extra.get(SUBMITTED))
        self._at = 0
        self._submitted: int | None = None
        config = record["info"]["config"]
        self._recorded_environment = {
            "environment_type": config["environment_type"],
            "environment": config["environment"],
        }
        self._environment = environment
        self._replayed = replayed

    async def execute(self, call: ToolCall) -> Outcome | None:
        """Run the command with the original environment class and config.

        Like `DefaultAgent.execute_actions`, calls after a finishing command in the same step do
        not run.
        """
        step, ran, after_submit = self._place(call.tool_call_id)
        if after_submit or (step is not None and step == self._submitted and not ran):
            return None
        self._submitted = None
        if call.function_name != BASH:
            return None
        if self._environment is None:
            raise RuntimeError("install 전에는 replay 하지 못한다")
        payload = self._recorded_environment | {"command": call.arguments.get("command", "")}
        await self._environment.write_file(
            f"{WORKDIR}/call.json", json.dumps(payload, ensure_ascii=False)
        )
        result = await self._environment.exec(
            f"{READ_BASHRC}{PATH_SETUP}; {PYTHON} {WORKDIR}/execute.py "
            f"{WORKDIR}/call.json {WORKDIR}/output.json",
            env=RUN_ENV,
            halt=HALT,
        )
        if result.exit_code != 0:
            raise RuntimeError(
                f"replay 진입점이 {result.exit_code} 로 끝났다: "
                f"{(result.stdout + result.stderr)[-2000:]}"
            )
        output = json.loads((await self._environment.read_file(f"{WORKDIR}/output.json")).decode())
        submitted = bool(output.pop("submitted", False)) and not ran
        if submitted:
            self._submitted = step
        # Only the fork-point step's calls need their results filled.
        if step is not None and not ran:
            self._replayed[(step, call.tool_call_id)] = (
                output | {"extra": (output.get("extra") or {}) | {SUBMITTED: True}}
                if submitted
                else output
            )
        if (output.get("extra") or {}).get("exception_type") == "TimeoutExpired":
            return Outcome(exit_code=None, output=None, timed_out=True)
        return Outcome(exit_code=output.get("returncode"), output=output.get("output"))

    def recorded(self, call: ToolCall, result: ToolResult | None) -> Outcome | None:
        """Raw output and exit code from the original record; the observation truncates output."""
        extra = self._results.get(call.tool_call_id)
        if extra is None or "returncode" not in extra:
            return None
        if extra.get("exception_type") == "TimeoutExpired":
            return Outcome(exit_code=None, output=None, timed_out=True)
        if extra.get("exception_info"):
            # Calls after a finishing command are "not executed" (returncode -1), with no output.
            return None
        return Outcome(exit_code=extra["returncode"], output=extra.get("raw_output"))

    def normalize(self, output: str) -> str:
        return output

    def _place(self, call_id: str) -> tuple[int | None, bool, bool]:
        """(step index, whether it originally ran, whether it follows a finishing command)."""
        for at in range(self._at, len(self._order)):
            step, call_id_at, ran, after_submit = self._order[at]
            if call_id_at == call_id:
                self._at = at + 1
                return step, ran, after_submit
        return None, True, False


def system_install() -> str:
    """Command installing missing system tools, like harbor `ensure_system_dependencies`."""
    checks = "; ".join(
        f"need_{name}=; "
        + " && ".join(f"command -v {c} >/dev/null 2>&1" for c in commands)
        + f" || need_{name}=1"
        for name, (commands, _) in SYSTEM_PACKAGES.items()
    )
    branches = []
    for manager, install in INSTALL_COMMANDS.items():
        picks = "; ".join(
            f'[ -z "$need_{name}" ] || packages="$packages {" ".join(by[manager])}"'
            for name, (_, by) in SYSTEM_PACKAGES.items()
        )
        branches.append(
            f"command -v {manager} >/dev/null 2>&1; then packages=; {picks}; {install}$packages"
        )
    needed = "".join(f"$need_{name}" for name in SYSTEM_PACKAGES)
    return f'{checks}; if [ -n "{needed}" ]; then if {"; elif ".join(branches)}; fi; fi'


async def _must(environment: Environment, command: str, **kwargs: Any) -> None:
    result = await environment.exec(command, **kwargs)
    if result.exit_code != 0:
        raise RuntimeError(
            f"설치가 {result.exit_code} 로 끝났다: {(result.stdout + result.stderr)[-2000:]}"
        )


def _steps(messages: list[dict[str, Any]]) -> list[list[int]]:
    """Positions of the original messages making up each ATIF step, following harbor's rule."""
    steps: list[list[int]] = []
    sources: list[str] = []
    for i, message in enumerate(messages):
        role = message.get("role")
        if role == "system" or (role == "user" and i == 1) or role == "assistant":
            steps.append([i])
            sources.append("agent" if role == "assistant" else role)
        elif role in ("user", "tool") and sources and sources[-1] == "agent":
            steps[-1].append(i)
    return steps


def _cut(
    messages: list[dict[str, Any]], plan: ForkPlan
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    """Apply the edits to the original messages up to the fork point.

    Returns (messages, how to fill the fork-point step's results or None, next user message).
    """
    steps = _steps(messages)
    if plan.point.part != 0 or not 1 <= plan.point.step_id <= len(steps):
        raise HarnessRejected(f"지점 {plan.point} 가 원래 기록에 없다")
    places = steps[plan.point.step_id - 1]
    prefix = copy.deepcopy(messages[: places[-1] + 1])
    appended = plan.session[-1]["step_id"] != plan.point.step_id
    point = plan.session[-2] if appended else plan.session[-1]
    append = plan.session[-1]["message"] if appended else None

    if point["source"] == "agent" and "observation" not in point:
        if point.get("tool_calls") and not plan.live:
            # DefaultAgent leaves no result message for the finishing step, so replay output
            # fills it instead of running the calls again.
            return prefix, REPLAYED, append
        prefix = prefix[: places[0] + 1]
        _replace_calls(prefix[-1], point.get("tool_calls") or [])
        return prefix, RUN, append
    if point["source"] == "agent":
        results = point["observation"].get("results") or []
        for place, result in zip(places[1:], results, strict=False):
            prefix[place]["content"] = result["content"]
    if append is not None:
        prefix.append({"role": "user", "content": append})
    return prefix, None, None


def _replace_calls(message: dict[str, Any], calls: list[dict[str, Any]]) -> None:
    """Replace the message's `tool_calls` and `extra.actions`; unedited calls keep their shape."""
    original = {c["id"]: c for c in message.get("tool_calls") or []}
    tool_calls, actions = [], []
    for call in calls:
        arguments = call.get("arguments") or {}
        kept = original.get(call["tool_call_id"])
        if kept is not None and _arguments(kept["function"].get("arguments", "{}")) == arguments:
            tool_calls.append(kept)
        else:
            tool_calls.append(
                {
                    "id": call["tool_call_id"],
                    "type": "function",
                    "function": {
                        "name": call["function_name"],
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }
            )
        actions.append({"command": arguments["command"], "tool_call_id": call["tool_call_id"]})
    message["tool_calls"] = tool_calls
    message.setdefault("extra", {})["actions"] = actions


def _cost(messages: list[dict[str, Any]]) -> float:
    return sum((m.get("extra") or {}).get("cost", 0.0) for m in messages)


def to_atif(record: dict[str, Any], *, session_id: str, copied: int = 0) -> dict[str, Any]:
    """Convert the original record (chat-completions shape) to ATIF.

    Matches harbor 0.25.0 `convert_mini_swe_agent_to_atif`, plus call ids and success on tool
    results. Steps from messages before `copied` are `is_copied_context`, left out of totals.
    """
    info = record.get("info") or {}
    config = info.get("config") or {}
    model_name = (config.get("model") or {}).get("model_name") or "unknown"
    messages = record.get("messages") or []
    own = messages[copied:]
    total_completion = sum(_usage(m)["completion_tokens"] for m in own)
    total_cost = (info.get("model_stats") or {}).get("instance_cost") or 0.0
    total_cost = max(total_cost - _cost(messages[:copied]), 0.0)
    totals = {"prompt": 0, "cached": 0, "reasoning": 0}
    steps: list[dict[str, Any]] = []
    requested, definitions = requested_tools(record)
    windows = call_windows(messages, copied)
    requests = call_requests(messages)
    # Copied steps are not uploaded, so a fork's first call has nothing before it to compare with.
    previous: list[Any] | None = None

    for i, message in enumerate(messages):
        role = message.get("role")
        content = _content(message.get("content"))
        timestamp = _timestamp(message)
        usage = _usage(message)
        cached = usage["prompt_tokens_details"].get("cached_tokens") or 0
        if i >= copied:
            totals["prompt"] += usage["prompt_tokens"]
            totals["cached"] += cached
            totals["reasoning"] += usage["completion_tokens_details"].get("reasoning_tokens") or 0

        if role == "system" or (role == "user" and i == 1):
            step = {"step_id": len(steps) + 1, "source": role, "message": content}
            steps.append(_with(step, timestamp=timestamp, is_copied_context=i < copied or None))
        elif role in ("user", "tool"):
            if steps and steps[-1]["source"] == "agent":
                last = steps[-1]
                if timestamp and last.get("timestamp") is None:
                    last["timestamp"] = timestamp
                last.setdefault("observation", {"results": []})["results"].append(
                    _result(message, content, last, messages[i + 1 : i + 2])
                )
        elif role == "assistant":
            calls = _calls(message, len(steps) + 1)
            step = {
                "step_id": len(steps) + 1,
                "source": "agent",
                "model_name": served_model(message, model_name),
                "message": content,
                # harbor treats text in tool-call mode as reasoning and puts it in both fields.
                "reasoning_content": content or None,
                "tool_calls": calls,
                "llm_call_count": 1,
            }
            ours = dict(requested)
            if response_id(message):
                ours[EXTRA_RESPONSE_ID] = response_id(message)
            opened, closed = windows.get(i) or (None, None)
            if closed is not None:
                ours[EXTRA_END] = closed
                if opened is not None and opened <= closed:
                    ours[EXTRA_START] = opened
            sent = requests.get(i)
            if sent is not None:
                ours[EXTRA_INPUT], ours[EXTRA_INPUT_CONTINUES] = request_messages.new_messages(
                    None if i < copied else previous, sent
                )
            previous = sent if i >= copied else None
            if ours:
                step["extra"] = {EXTRA_NAMESPACE: ours}
            if i < copied:
                step["is_copied_context"] = True
            else:
                step["metrics"] = _metrics(usage, cached, total_cost, total_completion)
            steps.append(_with(step, timestamp=timestamp))

    final: dict[str, Any] = {
        "total_prompt_tokens": totals["prompt"],
        "total_completion_tokens": total_completion,
        "total_cached_tokens": totals["cached"] or None,
        "total_cost_usd": total_cost or None,
        "total_steps": len(steps),
        "extra": {"total_reasoning_tokens": totals["reasoning"]} if totals["reasoning"] else None,
    }
    return {
        "schema_version": "ATIF-v1.7",
        "session_id": session_id,
        "agent": {
            "name": NAME,
            "version": info.get("mini_version") or "unknown",
            "model_name": model_name,
            **({"tool_definitions": definitions} if definitions else {}),
            "extra": {
                "original_format": record.get("trajectory_format", "unknown"),
                "agent_config": config.get("agent") or {},
            },
        },
        "steps": steps,
        "notes": "Converted from mini-swe-agent trajectory format to ATIF",
        "final_metrics": _with(final),
    }


def model_install_command() -> str:
    """Shell command writing the `MODEL_CLASS` module into the mini-swe-agent tool's site-packages.

    `PYTHONPATH` would also reach the python of task commands the agent starts.
    """
    source = files("studio.fork.harnesses").joinpath(f"{MODEL_MODULE}.py").read_text()
    return (
        f"site=$({PYTHON} -c 'import sysconfig; print(sysconfig.get_paths()[\"purelib\"])'); "
        f"cat > \"$site/{MODEL_MODULE}.py\" <<'{MODEL_EOF}'\n{source}{MODEL_EOF}\n"
    )


def requested_tools(record: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """(Format and name list, session definitions), the same for every model call in the record.

    Both are empty for an unknown model class rather than made up.
    """
    config = (record.get("info") or {}).get("config") or {}
    model_type = config.get("model_type")
    if not isinstance(model_type, str):
        return {}, None
    if model_type in TEXT_MODELS:
        return {EXTRA_REQUEST_TOOL_FORMAT: "text"}, None
    if model_type not in NATIVE_TOOLS:
        return {}, None
    # ATIF requires the OpenAI function calling shape; the Responses shape holds the same fields.
    return {EXTRA_REQUEST_TOOL_FORMAT: "native", EXTRA_REQUEST_TOOLS: [BASH]}, [BASH_TOOL]


def _result(
    message: dict[str, Any], content: str, step: dict[str, Any], following: list[dict[str, Any]]
) -> dict[str, Any]:
    """One observation of an agent step, with call id and success for a tool message."""
    call_id = message.get("tool_call_id") if message.get("role") == "tool" else None
    if call_id not in {call["tool_call_id"] for call in step.get("tool_calls") or []}:
        return {"content": content}
    result: dict[str, Any] = {"source_call_id": call_id, "content": content}
    ok = _ok((message.get("extra") or {}).get("returncode"), following[0] if following else None)
    if ok is not None:
        result["extra"] = {EXTRA_NAMESPACE: {EXTRA_OK: ok}}
    return result


def _ok(returncode: Any, following: dict[str, Any] | None) -> bool | None:
    """-1 right before an `exit` message with `Submitted` is the finish signal, so also success."""
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return None
    if returncode == -1 and following is not None and following.get("role") == "exit":
        return (following.get("extra") or {}).get("exit_status") == "Submitted"
    return returncode == 0


def _with(data: dict[str, Any], **more: Any) -> dict[str, Any]:
    """Drop None fields, as harbor's ATIF serialization does."""
    return {k: v for k, v in (data | more).items() if v is not None}


def served_model(message: dict[str, Any], default: str) -> str:
    """Model that served the call: the response's `model`, else `default` (the configured model).

    Behind a router each call may be served by a different model, which pricing needs.
    """
    if message.get("object") == "response":
        response: Any = message
    else:
        response = (message.get("extra") or {}).get("response")
    model = response.get("model") if isinstance(response, dict) else None
    return model if isinstance(model, str) and model else default


def call_windows(messages: list[Any], copied: int = 0) -> dict[int, tuple[float | None, float]]:
    """(start, end) epoch seconds of each model call, keyed by the call message's position.

    mini-swe-agent 2.4.6 stamps `extra.timestamp` after the response arrives, so it is the end;
    the start is the last earlier timed message. Times before `copied` belong to the original run.
    """
    windows: dict[int, tuple[float | None, float]] = {}
    previous: float | None = None
    for index, message in enumerate(messages):
        if index == copied:
            previous = None
        if not isinstance(message, dict):
            continue
        stamp = (message.get("extra") or {}).get("timestamp")
        if not isinstance(stamp, int | float) or isinstance(stamp, bool):
            stamp = None
        called = message.get("role") == "assistant" or message.get("object") == "response"
        if called and stamp is not None:
            windows[index] = (previous, stamp)
        if stamp is not None:
            previous = stamp
    return windows


def call_requests(messages: list[Any]) -> dict[int, list[Any]]:
    """Full messages each model call sent, keyed by the call message's position.

    mini-swe-agent 2.4.6 sends the whole message list so far on every call, so everything before
    the response message is that call's request.
    """
    found: dict[int, list[Any]] = {}
    for index, message in enumerate(messages):
        called = isinstance(message, dict) and (
            message.get("role") == "assistant" or message.get("object") == "response"
        )
        request = request_messages.chat_messages(messages[:index]) if called else None
        if request is not None:
            found[index] = request
    return found


def response_id(message: dict[str, Any]) -> str | None:
    """Provider response id of the call; None when missing or empty.

    Responses API messages give none: LiteLLM 1.105.1 base64-wraps that id.
    """
    if message.get("object") == "response":
        return None
    response = (message.get("extra") or {}).get("response")
    value = response.get("id") if isinstance(response, dict) else None
    return value if isinstance(value, str) and value else None


def _content(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return "\n".join(
            (p.get("text", str(p)) or "") if isinstance(p, dict) else str(p) for p in raw
        )
    return str(raw)


def _timestamp(message: dict[str, Any]) -> str | None:
    for value in (
        message.get("created_at"),
        message.get("timestamp"),
        message.get("completed_at"),
        (message.get("extra") or {}).get("timestamp"),
    ):
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value, tz=UTC).isoformat()
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
            except ValueError:
                continue
    return None


def _usage(message: dict[str, Any]) -> dict[str, Any]:
    usage = ((message.get("extra") or {}).get("response") or {}).get("usage") or {}
    return {
        "prompt_tokens": usage.get("prompt_tokens") or 0,
        "completion_tokens": usage.get("completion_tokens") or 0,
        "prompt_tokens_details": usage.get("prompt_tokens_details") or {},
        "completion_tokens_details": usage.get("completion_tokens_details") or {},
    }


def _calls(message: dict[str, Any], step_id: int) -> list[dict[str, Any]] | None:
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        calls.append(
            {
                "tool_call_id": call.get("id", f"call_{step_id}_{len(calls) + 1}"),
                "function_name": function.get("name", BASH),
                "arguments": _arguments(function.get("arguments", "{}")),
            }
        )
    return calls or None


def _arguments(raw: Any) -> dict[str, Any]:
    """Convert raw arguments from a model response to ATIF arguments; non-JSON is the command."""
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return {"command": raw}
    return arguments if isinstance(arguments, dict) else {"command": str(raw)}


def _metrics(
    usage: dict[str, Any], cached: int, total_cost: float, total_completion: int
) -> dict[str, Any] | None:
    prompt, completion = usage["prompt_tokens"], usage["completion_tokens"]
    if prompt == 0 and completion == 0:
        return None
    cost = None
    if total_cost > 0 and total_completion > 0 and completion > 0:
        cost = completion / total_completion * total_cost
    extra = {
        k: v
        for k, v in (
            ("prompt_tokens_details", usage["prompt_tokens_details"]),
            ("completion_tokens_details", usage["completion_tokens_details"]),
        )
        if v
    }
    return _with(
        {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cached_tokens": cached if cached > 0 else None,
            "cost_usd": cost if cost and cost > 0 else None,
            "extra": extra or None,
        }
    )
