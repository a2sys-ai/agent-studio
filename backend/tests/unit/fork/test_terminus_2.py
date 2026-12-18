"""terminus-2 module: the five shared fork tests, plus conversation restoring and refusals specific
to terminus-2."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import common
import pytest

pytest.importorskip("harbor")
from fakes import FIXTURES, steps
from harbor.agents.terminus_2 import Terminus2, tmux_session
from harbor.agents.terminus_2.tmux_session import TmuxSession
from harbor.llms.base import BaseLLM, ContextLengthExceededError, LLMResponse
from harbor.models.agent.context import AgentContext
from litellm.utils import token_counter

from studio.fork import (
    EditToolCall,
    ForkPoint,
    ForkSpec,
    ToolCall,
    load_trajectory,
    plan_fork,
    replay,
)
from studio.fork.environment import ExecResult
from studio.fork.harnesses import MODULES, AgentSetup, HarnessRejected, OriginalRollout
from studio.fork.harnesses.terminus_2 import (
    HARBOR_MADE,
    Terminus2Module,
    _HarborEnvironment,
    _Terminus2Tools,
    conversation,
)
from studio.fork.record import Conversation
from studio.fork.spec import AgentRef
from studio.fork.trajectory import Step, StepRef

# A response declaring completion. The loop ends after one more confirmation.
DONE = json.dumps({"analysis": "", "plan": "", "commands": [], "task_complete": True})
RECORDED_AGENT = {"name": "terminus-2", "version": "2.0.0", "extra": {"parser": "json"}}


class FakeLLM(BaseLLM):
    """Records the received message list and returns a completion declaration."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[list[dict[str, Any]]] = []

    async def call(self, prompt: str, message_history: list | None = None, **kwargs) -> LLMResponse:
        self.calls.append(
            [*copy.deepcopy(message_history or []), {"role": "user", "content": prompt}]
        )
        return LLMResponse(content=DONE)

    def get_model_context_limit(self) -> int:
        return 1_000_000

    def get_model_output_limit(self) -> int | None:
        return None


class FakeTerminal:
    """An environment that mimics tmux commands. Sent keystrokes pile up on the screen as is."""

    def __init__(self) -> None:
        self.screen: list[str] = []
        self.commands: list[str] = []
        self.files: dict[str, bytes] = {}

    async def exec(
        self, command, *, cwd=None, env=None, user=None, timeout=None, halt=None
    ) -> ExecResult:
        self.commands.append(command)
        if "send-keys" in command:
            self.screen.append(command)
        if "capture-pane" in command:
            return ExecResult(exit_code=0, stdout="\n".join(self.screen), stderr="")
        return ExecResult(exit_code=0, stdout="", stderr="")

    async def read_file(self, path: str) -> bytes:
        return self.files[path]

    async def write_file(self, path: str, content: str | bytes) -> None:
        self.files[path] = content.encode() if isinstance(content, str) else content


class _NoWait:
    """asyncio for tmux_session. Does not wait; only records the duration."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)


def original_rollout(
    root: Path,
    parts: list[dict],
    all_messages: list | None = None,
    kwargs: dict | None = None,
    agent: dict | None = None,
) -> OriginalRollout:
    """Builds the original rollout record from a fixture, restoring its ATIF agent block (or
    `agent`)."""
    recorded = agent if agent is not None else RECORDED_AGENT
    first = parts[0] | {"agent": recorded | {"model_name": "recorded/model"}}
    files = root / "original-files"
    files.mkdir(exist_ok=True)
    return OriginalRollout(
        trajectory=(first, *parts[1:]),
        agent=AgentSetup(
            name=recorded.get("name", ""),
            version=recorded.get("version"),
            ref=None,
            model="recorded/model",
            kwargs=kwargs or {},
        ),
        metadata={} if all_messages is None else {"all_messages": all_messages},
        files=files,
    )


class Terminus2Kit:
    def __init__(self, original: OriginalRollout, part: int, point: int, monkeypatch) -> None:
        self.original = original
        self.trajectory = load_trajectory(list(original.trajectory))
        self.part = part
        self.point = point
        self.llm = FakeLLM()
        self.models: list[str] = []
        self.llm_kwargs: list[dict] = []
        self.agents: list[Terminus2] = []
        self.terminal = FakeTerminal()
        self.clock = _NoWait()

        def init_llm(agent, **kwargs):
            self.agents.append(agent)
            self.models.append(kwargs["model_name"])
            self.llm_kwargs.append(kwargs)
            return self.llm

        monkeypatch.setattr(Terminus2, "_init_llm", init_llm)
        monkeypatch.setattr(tmux_session, "asyncio", self.clock)

    def module(self, logs_dir: Path, original: OriginalRollout | None = None) -> Terminus2Module:
        self._first_call = len(self.llm.calls)
        return Terminus2Module(original or self.original, logs_dir)

    def environment(self) -> FakeTerminal:
        return self.terminal

    def received(self) -> list[dict[str, Any]]:
        return self.llm.calls[self._first_call]

    def model(self) -> str:
        return self.models[-1]

    def observation(self, step: dict[str, Any]) -> str:
        return step["observation"]["results"][0]["content"]

    def edited(self, call, command: str) -> dict[str, Any]:
        return {"keystrokes": f"{command}\n", "duration": 0.1}

    def last_point(self, trajectory: Sequence[Step]) -> StepRef:
        return trajectory[-1].ref

    def responses(self, session: Sequence[Step]) -> int:
        """Summarizing restarts responses from a single question, so this equals the agent step
        count."""
        summaries = [i for i, s in enumerate(session) if s.source == "system"]
        after = session[summaries[-1] + 1 :] if summaries else session
        return bool(summaries) + sum(s.source == "agent" for s in after)


def fixture_kit(
    fixture: str, point: int, tmp_path: Path, monkeypatch, kwargs: dict | None = None
) -> Terminus2Kit:
    parts = json.loads((FIXTURES / f"{fixture}.json").read_text())
    return Terminus2Kit(original_rollout(tmp_path, parts, kwargs=kwargs), 0, point, monkeypatch)


POINTS = [("terminus-2-success", 3), ("terminus-2-failure", 5)]


@pytest.mark.parametrize(("fixture", "point"), POINTS)
@pytest.mark.parametrize("check", common.CHECKS, ids=lambda check: check.__name__)
async def test_common_fork(fixture, point, check, tmp_path, monkeypatch):
    await check(fixture_kit(fixture, point, tmp_path, monkeypatch), tmp_path)


def _command(keystrokes: str) -> str:
    return json.dumps(
        {"analysis": "", "plan": "", "commands": [{"keystrokes": keystrokes, "duration": 0.1}]}
    )


# The call after the second response overflows the context and summarizes.
SUMMARIZED = [_command(f"echo {n}\n") for n in range(1, 5)] + [DONE, DONE]
OVERFLOW_AFTER = 2


class SummarizingLLM(FakeLLM):
    """The original run's model, going through one summarization on context overflow. The three
    summary subagents get fixed text."""

    def __init__(self) -> None:
        super().__init__()
        self.replies = 0
        self.overflowed = False

    async def call(self, prompt: str, message_history: list | None = None, **kwargs) -> LLMResponse:
        await super().call(prompt, message_history, **kwargs)
        for head, reply in SUBAGENT_REPLIES.items():
            if prompt.startswith(head):
                return LLMResponse(content=reply)
        if self.replies == OVERFLOW_AFTER and not self.overflowed:
            self.overflowed = True
            raise ContextLengthExceededError
        self.replies += 1
        return LLMResponse(content=SUMMARIZED[self.replies - 1])


# Request heads and responses of the summary subagents (harbor 0.25.0 `Terminus2._summarize`).
SUBAGENT_REPLIES = {
    "You are about to hand off": "요약",
    "You are picking up work": "질문들",
    "The next agent has a few questions": "답들",
}


class ShortSummaryLLM(SummarizingLLM):
    """The original run's model, which fails the full summary so harbor falls back
    (`Terminus2._query_llm`): `short_fails`, `send_fails` and `unwinds` pick the fallback path.
    """

    def __init__(
        self, *, send_fails: bool = False, short_fails: bool = False, unwinds: bool = False
    ) -> None:
        super().__init__()
        self.send_fails = send_fails
        self.short_fails = short_fails
        self.unwinds = unwinds
        self.limit = super().get_model_context_limit()

    async def call(self, prompt: str, message_history: list | None = None, **kwargs) -> LLMResponse:
        # The limit shrinks only while unwinding right after the overflow.
        self.limit = super().get_model_context_limit()
        short = prompt.startswith("Briefly continue this task")
        failing = (
            prompt.startswith("You are about to hand off")
            or (short and self.short_fails)
            or (self.send_fails and prompt.startswith(FALLBACK))
        )
        if failing or short:
            await FakeLLM.call(self, prompt, message_history, **kwargs)
            if failing:
                raise RuntimeError("요약 실패")
            return LLMResponse(content="짧은 요약")
        try:
            return await super().call(prompt, message_history, **kwargs)
        except ContextLengthExceededError:
            if self.unwinds:
                # A limit that leaves harbor's desired 4000 free tokens once one pair is removed.
                kept = (message_history or [])[:-2]
                self.limit = token_counter(model="recorded/model", messages=kept) + 4000
            raise

    def get_model_context_limit(self) -> int:
        return self.limit


FALLBACK = "과제 지시문\n\n"


async def run_harbor(
    logs_dir: Path,
    llm: BaseLLM,
    monkeypatch,
    kwargs: dict,
    agent_class: type[Terminus2] = Terminus2,
) -> AgentContext:
    """Runs harbor's terminus-2 loop (`agent_class`) to the end with a fake terminal and `llm`."""
    monkeypatch.setattr(Terminus2, "_init_llm", lambda agent, **_: llm)
    monkeypatch.setattr(tmux_session, "asyncio", _NoWait())
    session = TmuxSession(
        session_name="terminus-2",
        environment=_HarborEnvironment(FakeTerminal()),
        logging_path=Path("/logs/agent/terminus_2.pane"),
        local_asciinema_recording_path=None,
        remote_asciinema_recording_path=None,
    )
    await session.start()
    agent = agent_class(logs_dir=logs_dir, model_name="recorded/model", **kwargs)
    agent._session = session
    context = AgentContext()
    await agent.run("과제 지시문", None, context)  # type: ignore[arg-type]
    return context


async def summarized_rollout(
    root: Path,
    monkeypatch,
    *,
    linear: bool,
    llm: SummarizingLLM | None = None,
    agent_class: type[Terminus2] = Terminus2,
) -> tuple[OriginalRollout, SummarizingLLM]:
    """Records with harbor the original rollout that went through one summarization. Also returns
    the original model."""
    files = root / "original-files"
    files.mkdir(parents=True)
    kwargs = {
        "store_all_messages": True,
        "record_terminal_session": False,
        "trajectory_config": {"linear_history": linear},
    }
    llm = llm or SummarizingLLM()
    context = await run_harbor(files, llm, monkeypatch, kwargs, agent_class)
    paths = [files / "trajectory.json"] + sorted(
        files.glob("trajectory.cont-*.json"),
        key=lambda path: int(path.stem.removeprefix("trajectory.cont-")),
    )
    parts = [json.loads(path.read_text()) for path in paths]
    original = OriginalRollout(
        trajectory=tuple(parts),
        agent=AgentSetup(
            name=parts[0]["agent"]["name"],
            version=parts[0]["agent"]["version"],
            ref=None,
            model="recorded/model",
            kwargs=kwargs,
        ),
        metadata=context.metadata or {},
        files=files,
    )
    return original, llm


# (linear_history, point segment, point). The second agent step after the summary.
SUMMARIZED_POINTS = [(False, 0, 7), (True, 1, 6)]
SUMMARIZED_IDS = ["one-file", "split"]


@pytest.mark.parametrize(("linear", "part", "point"), SUMMARIZED_POINTS, ids=SUMMARIZED_IDS)
@pytest.mark.parametrize("check", common.CHECKS, ids=lambda check: check.__name__)
async def test_common_fork_after_a_summary(linear, part, point, check, tmp_path, monkeypatch):
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=linear)
    await check(Terminus2Kit(original, part, point, monkeypatch), tmp_path)


async def test_the_recorded_summary_shapes(tmp_path, monkeypatch):
    """With `linear_history` off one segment keeps the summary steps; on, it splits at the summary
    system step and the later segment starts with copies."""
    one, _ = await summarized_rollout(tmp_path / "one", monkeypatch, linear=False)
    split, _ = await summarized_rollout(tmp_path / "split", monkeypatch, linear=True)

    def shape(part: dict) -> list[tuple[str, bool]]:
        return [(s["source"], bool(s.get("is_copied_context"))) for s in part["steps"]]

    agent, user, system = ("agent", False), ("user", False), ("system", False)
    assert [shape(part) for part in one.trajectory] == [
        [user, agent, agent, system, user, agent, agent, agent, agent]
    ]
    # The first message of the post-summary conversation is the first user step as is.
    first = one.trajectory[0]["steps"][0]["message"]
    assert one.metadata["all_messages"][0] == {"role": "user", "content": first}
    copied = [("user", True), ("user", True), ("agent", True), ("user", True)]
    assert [shape(part) for part in split.trajectory] == [
        [user, agent, agent, system],
        [*copied, agent, agent, agent, agent],
    ]


def _plan(fixture: str, point: int, edits=()):
    spec = ForkSpec(forked_from=ForkPoint("rollout-1", 0, point), edits=tuple(edits))
    return plan_fork(steps(fixture), spec)


async def test_replay_sends_the_recorded_keystrokes_and_waits(tmp_path, monkeypatch):
    """Sends the recorded keystrokes in the same order and waits the recorded time. Screens are not
    compared."""
    kit = fixture_kit("terminus-2-failure", 5, tmp_path, monkeypatch)
    plan = _plan("terminus-2-failure", kit.point)
    module = kit.module(tmp_path)
    await module.install(kit.terminal, None)
    sent_before = len(kit.terminal.screen)
    kit.clock.waits.clear()

    report = await replay(plan, kit.terminal, module.tools)

    calls = [r.call for r in plan.replay if r.call.function_name == "bash_command"]
    assert report.status == "unchecked"
    assert report.replayed_calls == len(calls)
    sent = kit.terminal.screen[sent_before:]
    assert len(sent) == len(calls)
    for command, call in zip(sent, calls, strict=True):
        assert call.arguments["keystrokes"] in command
    assert kit.clock.waits == pytest.approx([c.arguments["duration"] for c in calls], abs=0.05)


async def test_replay_waits_no_longer_than_the_original_loop(tmp_path, monkeypatch):
    """Forking a fork, replay still waits at most 60 seconds for an edited call, like the original
    loop."""
    kit = fixture_kit("terminus-2-failure", 5, tmp_path, monkeypatch)
    module = kit.module(tmp_path)
    await module.install(kit.terminal, None)
    kit.clock.waits.clear()

    await module.tools.execute(
        ToolCall("call_0_1", "bash_command", {"keystrokes": "sleep 200\n", "duration": 120})
    )

    assert kit.clock.waits == pytest.approx([60], abs=0.05)


async def test_second_completion_in_an_edited_call_ends_without_the_model(tmp_path, monkeypatch):
    """After completion at step 4, an edited completion at step 5 ends there like the original
    loop."""
    kit = fixture_kit("terminus-2-success", 5, tmp_path, monkeypatch)
    point = next(s for s in kit.trajectory if s.ref.step_id == 5)
    call = point.tool_calls[0]
    plan = _plan("terminus-2-success", 5, [EditToolCall(call.tool_call_id, call.function_name, {})])
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    module = kit.module(logs_dir)
    await module.install(kit.terminal, None)

    await module.resume(kit.terminal, plan, "과제 지시문", None)

    assert kit.llm.calls == []
    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    assert len(written) == 5
    assert written[-1]["observation"]["results"][0]["content"]


def _module(tmp_path: Path, agent: dict | None = None, all_messages=None) -> Terminus2Module:
    parts = json.loads((FIXTURES / "terminus-2-failure.json").read_text())
    original = original_rollout(tmp_path, parts, all_messages, agent=agent)
    return Terminus2Module(original, tmp_path / "logs")


@pytest.mark.parametrize(
    "agent",
    [
        RECORDED_AGENT | {"version": "1.0.0"},
        RECORDED_AGENT | {"name": "terminus"},
        RECORDED_AGENT | {"extra": {"parser": "xml"}},
    ],
    ids=["version", "name", "xml-parser"],
)
def test_a_different_harness_version_is_rejected(tmp_path, agent):
    with pytest.raises(HarnessRejected):
        _module(tmp_path, agent).check(_plan("terminus-2-failure", 5), None)


def test_continuing_on_another_harness_version_is_rejected(tmp_path):
    with pytest.raises(HarnessRejected, match="#363"):
        _module(tmp_path).check(_plan("terminus-2-failure", 5), AgentRef("package", "2.1.0"))


@pytest.mark.parametrize(
    "arguments",
    [{"keystrokes": "ls\n"}, {"keystrokes": "ls\n", "duration": "1"}, {"duration": 1.0}],
    ids=["no-duration", "text-duration", "no-keystrokes"],
)
def test_an_edited_keystroke_that_harbor_cannot_run_is_rejected(tmp_path, arguments):
    """Refuses before starting the environment. The changed call runs only at `resume`."""
    point = next(s for s in steps("terminus-2-failure") if s.ref.step_id == 5)
    call = point.tool_calls[0]
    edit = EditToolCall(call.tool_call_id, "bash_command", arguments)

    with pytest.raises(HarnessRejected, match="duration"):
        _module(tmp_path).check(_plan("terminus-2-failure", 5, [edit]), None)


async def test_the_recorded_harness_arguments_are_kept(tmp_path, monkeypatch):
    """Starts tmux and terminus-2 with the original harness arguments, plus keeping the raw
    conversation."""
    kwargs = {
        "tmux_pane_width": 200,
        "temperature": 0.3,
        "trajectory_config": {"raw_content": False},
    }
    kit = fixture_kit("terminus-2-failure", 5, tmp_path, monkeypatch, kwargs)
    logs_dir = await common.fork(kit, tmp_path)

    assert any("-x 200" in command for command in kit.terminal.commands)
    assert kit.llm_kwargs[-1]["temperature"] == 0.3
    assert kit.agents[-1].options.trajectory_config == {"raw_content": False}
    assert json.loads((logs_dir / "trajectory.json").read_text())["agent"]["extra"] == {
        "parser": "json",
        "temperature": 0.3,
    }


def _agent_step(step_id: int, keystrokes: str, screen: str) -> dict[str, Any]:
    return {
        "step_id": step_id,
        "source": "agent",
        "message": f"Analysis: 분석 {step_id}\nPlan: 계획 {step_id}",
        "tool_calls": [
            {
                "tool_call_id": f"call_{step_id}_1",
                "function_name": "bash_command",
                "arguments": {"keystrokes": keystrokes, "duration": 0.1},
            }
        ],
        "observation": {"results": [{"source_call_id": f"call_{step_id}_1", "content": screen}]},
    }


# A conversation without a summary does not read subagent records.
NO_FILES = Path("no-files")

SESSION = [
    {"step_id": 1, "source": "user", "message": "첫 사용자 글"},
    _agent_step(2, "ls\n", "화면 2"),
    _agent_step(3, "make\n", "화면 3"),
]


def test_responses_are_rebuilt_from_analysis_plan_and_calls():
    messages, prompt, _ = conversation(SESSION, None, appended=False, files=NO_FILES)

    assert prompt == "화면 3"
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert json.loads(messages[1]["content"]) == {
        "analysis": "분석 2",
        "plan": "계획 2",
        "commands": [{"keystrokes": "ls\n", "duration": 0.1}],
    }


def _raw(n: int, keystrokes: str) -> str:
    """The raw response of `_agent_step`, in a form unlike rebuilt JSON."""
    command = {"keystrokes": keystrokes, "duration": 0.1}
    return json.dumps({"analysis": f"분석 {n}", "plan": f"계획 {n}", "commands": [command]})


def _chat(*contents: str) -> list[dict[str, str]]:
    """A conversation alternating user text and responses."""
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": content}
        for i, content in enumerate(contents)
    ]


RECORDED = _chat("첫 사용자 글", _raw(2, "ls\n"), "화면 2", _raw(3, "make\n"), "화면 3")


def test_recorded_messages_replace_rebuilt_responses_when_they_line_up():
    """When the point's response is found in the raw conversation, the raw text is used up to
    there."""
    messages, prompt, how = conversation(SESSION, RECORDED, appended=False, files=NO_FILES)

    assert messages == RECORDED[:4]
    assert prompt == "화면 3"
    assert how == Conversation("recorded")

    _, _, how = conversation(SESSION, None, appended=False, files=NO_FILES)
    assert (how.source, how.reason) == ("rebuilt", "원래 trial 이 대화 원문을 남기지 않았다")


def test_recorded_messages_keep_what_harbor_inserted_for_an_overlong_response():
    """What harbor inserts on output length overflow is not in ATIF but is kept from the raw
    conversation."""
    recorded = _chat(
        "첫 사용자 글",
        _raw(2, "ls\n"),
        "화면 2",
        '{"analysis": "잘',
        "ERROR!! 다시 보내라",
        _raw(3, "make\n"),
    )

    messages, prompt, how = conversation(SESSION, recorded, appended=False, files=NO_FILES)

    assert messages == recorded
    assert prompt == "화면 3"
    assert how == Conversation("recorded")


def test_recorded_messages_are_used_after_a_short_summary():
    """After a short summary, which ATIF lacks, the raw text is used if the point's response is
    found, else it is refused."""
    session = [*SESSION, _agent_step(4, "pwd\n", "화면 4")]
    recorded = _chat(
        "첫 사용자 글", _raw(2, "ls\n"), "과제 지시문\n\nSummary: 짧은 요약", _raw(3, "make\n")
    )

    messages, prompt, how = conversation(session[:3], recorded, appended=False, files=NO_FILES)
    assert messages == recorded
    assert prompt == "화면 3"
    assert how == Conversation("recorded")

    with pytest.raises(HarnessRejected, match="스텝 3 에서 모델이 받은 대화가 ATIF 와 달라졌는데"):
        conversation(session, recorded, appended=False, files=NO_FILES)


def test_a_point_missing_from_the_record_without_a_trace_is_rebuilt():
    """If the point's response is missing from the raw conversation because of a later full summary,
    the conversation up to the point equals ATIF."""
    recorded = [
        {"role": "user", "content": "첫 사용자 글"},
        {"role": "user", "content": "질문 요청"},
        {"role": "assistant", "content": "질문들"},
        {"role": "user", "content": "넘김 글"},
        {"role": "assistant", "content": _raw(9, "ls\n")},
    ]

    messages, _, how = conversation(SESSION, recorded, appended=False, files=NO_FILES)

    assert messages == conversation(SESSION, None, appended=False, files=NO_FILES)[0]
    assert (how.source, how.reason) == ("rebuilt", "원문에서 지점의 응답을 찾지 못했다")


HARBOR_MADE_STEP = {
    "step_id": 3,
    "source": "agent",
    "message": HARBOR_MADE,
    "observation": {"results": [{"content": "Previous response had parsing errors:\nERROR: 없음"}]},
}


def test_a_response_harbor_made_after_a_failed_summary_is_rejected_as_a_point():
    """Continuing at a response harbor made up in place of the model is refused, with or without raw
    text."""
    session = [*SESSION[:2], HARBOR_MADE_STEP]

    for recorded in (None, RECORDED):
        with pytest.raises(HarnessRejected, match="harbor 가 요약 실패 뒤에 지은 응답이다"):
            conversation(session, recorded, appended=False, files=NO_FILES)


def test_a_response_harbor_made_before_the_point_needs_the_point_in_the_record():
    session = [*SESSION[:2], HARBOR_MADE_STEP, _agent_step(4, "make\n", "화면 4")]
    recorded = _chat(
        "첫 사용자 글", _raw(2, "ls\n"), "Previous response had parsing errors:\nERROR: 없음"
    )
    recorded += _chat("", _raw(4, "make\n"))[1:]

    messages, _, how = conversation(session, recorded, appended=False, files=NO_FILES)
    assert messages == recorded
    assert how == Conversation("recorded")

    with pytest.raises(HarnessRejected, match="원문에서 스텝 4 의 응답을 찾지 못했다"):
        conversation(session, RECORDED, appended=False, files=NO_FILES)
    with pytest.raises(HarnessRejected, match="원래 trial 이 대화 원문을 남기지 않아"):
        conversation(session, None, appended=False, files=NO_FILES)


def test_a_long_wait_edited_by_an_earlier_fork_still_matches_the_record():
    """An edited wait over 60 seconds is clipped on both sides before comparing."""
    long_wait = copy.deepcopy(SESSION)
    long_wait[-1]["tool_calls"][0]["arguments"]["duration"] = 120
    response = json.loads(_raw(3, "make\n"))
    response["commands"][0]["duration"] = 120
    recorded = [*RECORDED[:3], {"role": "assistant", "content": json.dumps(response)}]

    messages, _, how = conversation(long_wait, recorded, appended=False, files=NO_FILES)

    assert messages == recorded
    assert how == Conversation("recorded")


def _waiting(step_id: int) -> dict[str, Any]:
    """Responses waiting for a build: the same response at every step, different screens."""
    return _agent_step(step_id, "", f"화면 {step_id}") | {"message": "Analysis: 기다린다"}


WAIT = json.dumps(
    {"analysis": "기다린다", "plan": "", "commands": [{"keystrokes": "", "duration": 0.1}]}
)


def test_identical_responses_are_matched_in_order():
    """A repeated response pairs with its first occurrence after the previous step's, never a later
    one."""
    session = [SESSION[0], _waiting(2), _waiting(3)]

    full = _chat("첫 사용자 글", WAIT, "화면 2", WAIT, "화면 3", WAIT)
    messages, prompt, how = conversation(session, full, appended=False, files=NO_FILES)
    assert messages == full[:4]
    assert prompt == "화면 3"
    assert how == Conversation("recorded")

    short = _chat("첫 사용자 글", WAIT, FALLBACK + "Summary: " + "짧은 요약", WAIT, "화면 2", WAIT)
    messages, _, how = conversation(session, short, appended=False, files=NO_FILES)
    assert messages == short[:4]
    assert how == Conversation("recorded")


def test_recorded_responses_are_kept_when_the_point_result_is_edited_and_a_message_appended():
    """Even if a result change makes the point observation differ from the record, responses up to
    the point use the raw text."""
    edited = copy.deepcopy(SESSION)
    edited[-1]["observation"]["results"][0]["content"] = "바꾼 화면 3"
    added = {
        "step_id": 4,
        "source": "user",
        "message": "더한 글",
        "extra": {"fork_edit": "append_user_message"},
    }

    messages, prompt, _ = conversation([*edited, added], RECORDED, appended=True, files=NO_FILES)

    assert messages == [*RECORDED[:4], {"role": "user", "content": "바꾼 화면 3"}]
    assert prompt == "더한 글"


def test_recorded_messages_stop_before_an_edited_point_response():
    """The response at a point whose call was changed was built from the changed call, so the raw
    text is used only up to before it."""
    edited = copy.deepcopy(SESSION)
    edited[-1]["tool_calls"][0]["arguments"]["keystrokes"] = "바꾼 명령\n"
    del edited[-1]["observation"]

    messages, prompt, how = conversation(edited, RECORDED, appended=False, files=NO_FILES)

    assert messages[:3] == RECORDED[:3]
    assert "바꾼 명령" in messages[3]["content"]
    assert prompt is None
    assert how == Conversation("recorded")


def test_copied_context_after_a_summary_is_used_as_is():
    """The later segment's copied front is the post-summary `Chat`'s raw messages."""
    copied = [
        {"step_id": 1, "source": "user", "message": "첫 사용자 글", "is_copied_context": True},
        {"step_id": 2, "source": "user", "message": "질문 요청", "is_copied_context": True},
        {"step_id": 3, "source": "agent", "message": "질문들", "is_copied_context": True},
        {"step_id": 4, "source": "user", "message": "답과 넘김", "is_copied_context": True},
    ]

    messages, prompt, _ = conversation(
        [*copied, _agent_step(5, "ls\n", "화면 5")], None, appended=False, files=NO_FILES
    )

    contents = [m["content"] for m in messages[:4]]
    assert contents == ["첫 사용자 글", "질문 요청", "질문들", "답과 넘김"]
    assert prompt == "화면 5"


@pytest.mark.parametrize(("linear", "part", "point"), SUMMARIZED_POINTS, ids=SUMMARIZED_IDS)
async def test_the_fork_sees_what_the_original_model_saw_after_a_summary(
    linear, part, point, tmp_path, monkeypatch
):
    """Continuing at a post-summary point without changes receives, character for character, the
    conversation the original model received in the call after the point."""
    original, recorded = await summarized_rollout(tmp_path, monkeypatch, linear=linear)
    kit = Terminus2Kit(original, part, point, monkeypatch)
    await common.fork(kit, tmp_path)

    raw = original.trajectory[part]["steps"][point - 1]
    sent = {"role": "user", "content": kit.observation(raw)}
    assert kit.received() == next(call for call in recorded.calls if call[-1] == sent)


# (fallback path arguments, point). A made-up response inserts a step, moving the point by one.
SHORT_SUMMARY_POINTS = [
    pytest.param({}, 5, id="short-summary"),
    pytest.param({"short_fails": True}, 5, id="screen-only"),
    pytest.param({"unwinds": True}, 5, id="unwound"),
    pytest.param({"send_fails": True}, 6, id="harbor-made"),
]


@pytest.mark.parametrize(("paths", "point"), SHORT_SUMMARY_POINTS)
async def test_the_fork_sees_what_the_original_model_saw_after_a_short_summary(
    paths, point, tmp_path, monkeypatch
):
    """After a short summary fallback, the fork receives what the original model received in the
    call after the point."""
    send_fails = paths.get("send_fails", False)
    llm = ShortSummaryLLM(**paths)
    original, recorded = await summarized_rollout(tmp_path, monkeypatch, linear=False, llm=llm)
    steps = original.trajectory[0]["steps"]
    assert [s["source"] for s in steps].count("system") == 0
    assert [s.get("message") == HARBOR_MADE for s in steps].count(True) == send_fails

    kit = Terminus2Kit(original, 0, point, monkeypatch)
    await common.fork(kit, tmp_path)

    sent = {"role": "user", "content": kit.observation(steps[point - 1])}
    expected = next(call for call in recorded.calls if call[-1] == sent)
    assert any(m["content"].startswith(FALLBACK) for m in expected) != send_fails
    assert kit.received() == expected


async def test_a_short_summary_trial_of_ours_forks_like_a_harbor_one(tmp_path, monkeypatch):
    """A record carrying the short summary as a sub-trajectory restores like harbor's."""
    from studio.fork.harnesses.terminus_2 import SHORT_SUMMARY_AGENT, Terminus2WithResponseIds

    original, recorded = await summarized_rollout(
        tmp_path,
        monkeypatch,
        linear=False,
        llm=ShortSummaryLLM(),
        agent_class=Terminus2WithResponseIds,
    )
    subs = original.trajectory[0].get("subagent_trajectories") or []
    assert [sub["agent"]["name"] for sub in subs] == [SHORT_SUMMARY_AGENT]
    steps = original.trajectory[0]["steps"]
    assert [s["source"] for s in steps].count("system") == 0

    kit = Terminus2Kit(original, 0, 5, monkeypatch)
    await common.fork(kit, tmp_path)

    sent = {"role": "user", "content": kit.observation(steps[4])}
    assert kit.received() == next(call for call in recorded.calls if call[-1] == sent)


def _short_summary_script(fails: str = "You are about to hand off"):
    """litellm response stand-in that overflows the context after the second main response and on
    the summary request headed `fails`, so harbor goes to the short summary."""
    import litellm

    main: list[str] = []
    overflowed: list[bool] = []

    async def acompletion(**kwargs):
        prompt = kwargs["messages"][-1]["content"]
        usage = {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}
        head = next((h for h in SUBAGENT_REPLIES if prompt.startswith(h)), None)
        if head == fails:
            raise litellm.ContextWindowExceededError("too long", "m", "openai")
        if head is not None:
            content, reply_id = SUBAGENT_REPLIES[head], f"chatcmpl-{len(main)}-sub"
        elif prompt.startswith("Briefly continue this task"):
            content, reply_id = "짧은 요약", "chatcmpl-short"
            usage = {"prompt_tokens": 321, "completion_tokens": 12, "total_tokens": 333}
        elif len(main) == OVERFLOW_AFTER and not overflowed:
            overflowed.append(True)
            raise litellm.ContextWindowExceededError("too long", "m", "openai")
        else:
            content, reply_id = SUMMARIZED[len(main)], f"chatcmpl-main-{len(main) + 1}"
            main.append(reply_id)
        return litellm.ModelResponse(
            id=reply_id,
            choices=[
                {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
            ],
            usage=usage,
        )

    return acompletion


FAILED_SUMMARIES = [
    pytest.param("You are about to hand off", [], id="summary-fails"),
    pytest.param(
        "The next agent has a few questions",
        ["terminus-2-summarization-summary", "terminus-2-summarization-questions"],
        id="answers-fails",
    ),
]


@pytest.mark.parametrize(("fails", "written"), FAILED_SUMMARIES)
@pytest.mark.parametrize("linear", [False, True], ids=["one-file", "split"])
async def test_a_short_summary_is_kept_as_a_subagent_beside_the_steps(
    linear, fails, written, tmp_path, monkeypatch
):
    """Puts the short summary call and earlier summary subagent records into `subagent_trajectories`
    of the segment harbor writes later records to (`trajectory.cont-1.json`). Its tokens add to the
    run total, and main steps equal what harbor wrote.
    """
    from harbor.llms import lite_llm

    from studio.fork.harnesses.terminus_2 import (
        SHORT_SUMMARY,
        SHORT_SUMMARY_AGENT,
        Terminus2WithResponseIds,
    )

    kwargs = {"record_terminal_session": False, "trajectory_config": {"linear_history": linear}}

    async def run(name: str, agent_class: type[Terminus2]) -> tuple[AgentContext, list[dict]]:
        files = tmp_path / name
        files.mkdir()
        monkeypatch.setattr(lite_llm.litellm, "acompletion", _short_summary_script(fails))
        llm = lite_llm.LiteLLM(model_name="openai/m")
        context = await run_harbor(files, llm, monkeypatch, kwargs, agent_class)
        paths = [files / "trajectory.json", *sorted(files.glob("trajectory.cont-*.json"))]
        return context, [json.loads(path.read_text()) for path in paths]

    plain, harbor_parts = await run("harbor", Terminus2)
    ours, our_parts = await run("ours", Terminus2WithResponseIds)

    def shape(parts: list[dict]) -> list[tuple]:
        return [(s["source"], s.get("message")) for part in parts for s in part["steps"]]

    assert shape(our_parts) == shape(harbor_parts)
    carried = [len(part.get("subagent_trajectories") or []) for part in our_parts]
    kept = len(written) + 1
    assert carried == ([0, kept] if linear else [kept])
    *partial, sub = our_parts[-1]["subagent_trajectories"]
    assert [one["agent"]["name"] for one in partial] == written
    assert len({one["trajectory_id"] for one in [*partial, sub]}) == kept
    assert sub["agent"]["name"] == SHORT_SUMMARY_AGENT
    request, reply = sub["steps"]
    assert request["source"] == "user" and request["message"].startswith(SHORT_SUMMARY)
    assert reply["message"] == "짧은 요약"
    assert (reply["metrics"]["prompt_tokens"], reply["metrics"]["completion_tokens"]) == (321, 12)
    studio = reply["extra"]["studio"]
    assert studio["response_id"] == "chatcmpl-short"
    assert studio["start"] <= studio["end"]
    assert (
        ours.n_input_tokens - plain.n_input_tokens,
        ours.n_output_tokens - plain.n_output_tokens,
    ) == (
        321,
        12,
    )


async def test_a_point_whose_response_was_unwound_is_rebuilt(tmp_path, monkeypatch):
    """A response harbor later unwound on overflow is missing from the raw conversation, so the
    point is rebuilt from ATIF."""
    llm = ShortSummaryLLM(unwinds=True)
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=False, llm=llm)
    recorded = original.metadata["all_messages"]
    trajectory = load_trajectory(list(original.trajectory))
    plan = plan_fork(trajectory, ForkSpec(forked_from=ForkPoint("rollout-1", 0, 3)))
    assert SUMMARIZED[1] not in [m["content"] for m in recorded]

    _, prompt, how = conversation(plan.session, recorded, appended=False, files=original.files)

    assert prompt == plan.session[-1]["observation"]["results"][0]["content"]
    assert how == Conversation("rebuilt", "원문에서 지점의 응답을 찾지 못했다")


async def test_a_response_harbor_made_in_a_harbor_record_is_rejected(tmp_path, monkeypatch):
    llm = ShortSummaryLLM(send_fails=True)
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=False, llm=llm)
    plan = plan_fork(
        load_trajectory(list(original.trajectory)),
        ForkSpec(forked_from=ForkPoint("rollout-1", 0, 4)),
    )

    with pytest.raises(HarnessRejected, match="harbor 가 요약 실패 뒤에 지은 응답이다"):
        Terminus2Module(original, tmp_path / "logs").check(plan, None)


async def test_a_point_on_the_summary_starts_from_the_summarized_conversation(
    tmp_path, monkeypatch
):
    """A point on the summary system step or the handoff user step starts from the summarized
    conversation."""
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=False)
    trajectory = load_trajectory(list(original.trajectory))
    raw = original.trajectory[0]["steps"]

    recorded = original.metadata["all_messages"]
    for step_id, expected in [(4, None), (5, raw[4]["message"])]:
        plan = plan_fork(trajectory, ForkSpec(forked_from=ForkPoint("rollout-1", 0, step_id)))
        files = original.files
        messages, prompt, how = conversation(plan.session, recorded, appended=False, files=files)

        assert [m["role"] for m in messages] == ["user", "user", "assistant"]
        assert messages[0]["content"] == raw[0]["message"]
        assert messages[2]["content"] == SUBAGENT_REPLIES["You are picking up work"]
        assert prompt == expected
        # Raw text only where it equals the head of the raw conversation.
        assert how == Conversation("recorded")
        other = recorded[:1] + recorded[3:]
        _, _, how = conversation(plan.session, other, appended=False, files=files)
        assert how == Conversation("rebuilt", "원문의 앞머리가 지점까지의 대화와 다르다")


async def test_a_summary_without_its_questions_record_is_rejected(tmp_path, monkeypatch):
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=False)
    (original.files / "trajectory.summarization-1-questions.json").unlink()
    plan = plan_fork(
        load_trajectory(list(original.trajectory)),
        ForkSpec(forked_from=ForkPoint("rollout-1", 0, 7)),
    )

    with pytest.raises(HarnessRejected, match="질문 기록"):
        Terminus2Module(original, tmp_path / "logs").check(plan, None)


async def test_summary_records_move_with_the_fork_under_their_own_names(tmp_path, monkeypatch):
    """Moved summary records are named after the summary step id, so a new summary's
    `trajectory.summarization-1-*.json` does not collide."""
    original, _ = await summarized_rollout(tmp_path, monkeypatch, linear=False)
    logs_dir = await common.fork(Terminus2Kit(original, 0, 7, monkeypatch), tmp_path)

    summary = json.loads((logs_dir / "trajectory.json").read_text())["steps"][3]
    refs = summary["observation"]["results"][0]["subagent_trajectory_ref"]
    kinds = ["summary", "questions", "answers"]
    assert [ref["trajectory_path"] for ref in refs] == [
        f"trajectory.copied-step-4-{kind}.json" for kind in kinds
    ]
    for kind in kinds:
        copied = (logs_dir / f"trajectory.copied-step-4-{kind}.json").read_text()
        assert copied == (original.files / f"trajectory.summarization-1-{kind}.json").read_text()


def test_a_message_added_by_an_earlier_fork_stays_in_the_conversation():
    """User messages added by an earlier fork also enter the conversation as is."""
    added = {
        "step_id": 3,
        "source": "user",
        "message": "더한 글",
        "extra": {"fork_edit": "append_user_message"},
    }
    session = [*SESSION[:2], added, _agent_step(4, "ls\n", "화면 4")]

    messages, prompt, _ = conversation(session, None, appended=False, files=NO_FILES)

    assert {"role": "user", "content": "더한 글"} in messages
    assert prompt == "화면 4"


def test_a_user_message_appended_after_the_point_is_the_next_prompt():
    session = [*SESSION, {"step_id": 4, "source": "user", "message": "더한 글"}]

    messages, prompt, _ = conversation(session, None, appended=True, files=NO_FILES)

    assert prompt == "더한 글"
    assert messages[-1] == {"role": "user", "content": "화면 3"}


def test_fixture_points_before_any_summary_are_accepted():
    for name in ("terminus-2-success", "terminus-2-failure"):
        trajectory = load_trajectory(json.loads((FIXTURES / f"{name}.json").read_text()))
        for step in trajectory:
            plan = _plan(name, step.ref.step_id)
            conversation(plan.session, None, appended=False, files=NO_FILES)


# Each response differs in form from rebuilt JSON, to show the raw text was used.
SCRIPT = [
    '{"analysis": "a1",  "plan": "p1", "commands": [{"keystrokes": "ls\\n", "duration": 0.1}]}',
    'Some preface\n{"analysis": "a2", "plan": "p2",\n'
    ' "commands": [{"keystrokes": "make\\n", "duration": 1}]}',
    '{"analysis":"a3","plan":"p3","commands":[],"task_complete":true}',
    '{"analysis":"a4","plan":"p4","commands":[],"task_complete":true}',
]


class ScriptedLLM(FakeLLM):
    async def call(self, prompt: str, message_history: list | None = None, **kwargs) -> LLMResponse:
        await super().call(prompt, message_history, **kwargs)
        return LLMResponse(content=SCRIPT[len(self.calls) - 1])


async def test_recorded_messages_from_a_real_harbor_run_line_up(tmp_path, monkeypatch):
    """With a real harbor loop's ATIF and `store_all_messages` conversation, raw responses are used
    at every point."""
    kwargs = {"store_all_messages": True, "record_terminal_session": False}
    context = await run_harbor(tmp_path, ScriptedLLM(), monkeypatch, kwargs)

    recorded = context.metadata["all_messages"]
    trajectory = load_trajectory([json.loads((tmp_path / "trajectory.json").read_text())])
    agents = [s for s in trajectory if s.source == "agent"]
    assert len(agents) == len(SCRIPT)
    for n, step in enumerate(agents, start=1):
        spec = ForkSpec(forked_from=ForkPoint("rollout-1", 0, step.ref.step_id))
        plan = plan_fork(trajectory, spec)

        messages, _, how = conversation(plan.session, recorded, appended=False, files=NO_FILES)
        rebuilt, _, _ = conversation(plan.session, None, appended=False, files=NO_FILES)
        assert how == Conversation("recorded")

        responses = [m["content"] for m in messages if m["role"] == "assistant"]
        assert responses == SCRIPT[:n]
        assert [m["content"] for m in rebuilt if m["role"] == "assistant"] != SCRIPT[:n]


def test_the_module_list_says_terminus_2_does_not_compare_results():
    """The module list marker matches whether the tool mapping is compared; strict is refused by
    it."""
    tools = _Terminus2Tools(None)  # type: ignore[arg-type]

    compared = [
        tools.recorded(call, result)
        for step in steps("terminus-2-failure")
        for call, result in zip(step.tool_calls, step.results, strict=False)
    ]

    assert compared and all(outcome is None for outcome in compared)
    assert MODULES["terminus-2"].compares_results is False


class RespondingLLM(FakeLLM):
    """Gives each response a different id. The first response is a parse error."""

    async def call(self, prompt: str, message_history: list | None = None, **kwargs) -> LLMResponse:
        await super().call(prompt, message_history, **kwargs)
        n = len(self.calls)
        return LLMResponse(content="not json" if n == 1 else DONE, response_id=f"chatcmpl-{n}")


async def test_each_new_agent_step_carries_the_id_of_its_response(tmp_path, monkeypatch):
    """Each continued agent step carries its call's response id. Parse error steps also get their
    own call's id. Copied steps up to the point carry none."""
    kit = fixture_kit("terminus-2-success", 3, tmp_path, monkeypatch)
    kit.llm = RespondingLLM()

    logs_dir = await common.fork(kit, tmp_path)

    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    ids = [
        ((s.get("extra") or {}).get("studio") or {}).get("response_id")
        for s in written
        if s["source"] == "agent"
    ]
    copied = sum(s["source"] == "agent" and bool(s.get("is_copied_context")) for s in written)
    assert ids == [None] * copied + [f"chatcmpl-{n}" for n in range(1, len(kit.llm.calls) + 1)]
    assert len(kit.llm.calls) == 3


def _litellm_replies(monkeypatch, contents: list[str]) -> list[dict]:
    """Returns in order the responses harbor `LiteLLM`'s chat path receives, and collects the
    arguments sent."""
    import litellm
    from harbor.llms import lite_llm

    sent: list[dict] = []

    async def acompletion(**kwargs):
        sent.append(kwargs)
        n = len(sent)
        message = {"role": "assistant", "content": contents[n - 1]}
        return litellm.ModelResponse(
            id=f"chatcmpl-{n}",
            choices=[{"message": message, "finish_reason": "stop"}],
            usage={"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        )

    monkeypatch.setattr(lite_llm.litellm, "acompletion", acompletion)
    return sent


async def test_the_litellm_chat_path_keeps_the_response_id_off_the_response(monkeypatch):
    """The subclass keeps the response `id` in `seen_id`, not `LLMResponse.response_id`, which
    harbor `Chat` would send as `previous_response_id`."""
    from harbor.llms import lite_llm

    from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds

    _litellm_replies(monkeypatch, ["hi"])
    llm = lite_llm.LiteLLM(model_name="openai/m")
    monkeypatch.setattr(Terminus2, "_init_llm", lambda agent, *a, **k: llm)
    agent = Terminus2WithResponseIds.__new__(Terminus2WithResponseIds)

    swapped = agent._init_llm()
    response = await swapped.call("hi")

    assert response.response_id is None
    assert swapped.seen_id == "chatcmpl-1"


async def test_steps_after_a_summary_carry_the_main_call_id(tmp_path, monkeypatch):
    """After a summary, agent steps still carry the main call's response id, though summary
    requests also fill `seen_id`."""
    import litellm
    from harbor.llms import lite_llm

    from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds

    sent: list[str] = []
    main: list[str] = []

    async def acompletion(**kwargs):
        prompt = kwargs["messages"][-1]["content"]
        sent.append(prompt)
        head = next((h for h in SUBAGENT_REPLIES if prompt.startswith(h)), None)
        if head is not None:
            content, reply_id = SUBAGENT_REPLIES[head], f"chatcmpl-sub-{len(sent)}"
        elif len(main) == OVERFLOW_AFTER and "overflowed" not in sent:
            sent.append("overflowed")
            raise litellm.ContextWindowExceededError("too long", "m", "openai")
        else:
            content, reply_id = SUMMARIZED[len(main)], f"chatcmpl-main-{len(main) + 1}"
            main.append(reply_id)
        message = {"role": "assistant", "content": content}
        return litellm.ModelResponse(
            id=reply_id,
            choices=[{"message": message, "finish_reason": "stop"}],
            usage={"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        )

    monkeypatch.setattr(lite_llm.litellm, "acompletion", acompletion)
    llm = lite_llm.LiteLLM(model_name="openai/m")
    kwargs = {"record_terminal_session": False}
    await run_harbor(tmp_path, llm, monkeypatch, kwargs, agent_class=Terminus2WithResponseIds)

    assert any(p.startswith(next(iter(SUBAGENT_REPLIES))) for p in sent)
    written = json.loads((tmp_path / "trajectory.json").read_text())["steps"]
    ids = [
        ((s.get("extra") or {}).get("studio") or {}).get("response_id")
        for s in written
        if s["source"] == "agent" and not s.get("is_copied_context")
    ]
    assert ids == main


async def test_steps_carry_the_new_messages_each_main_call_sent(tmp_path, monkeypatch):
    """Each agent step carries only the messages its main call newly sent; after a summary the first
    call carries all of them, and summary subagent steps carry all theirs."""
    import copy

    import litellm
    from harbor.llms import lite_llm

    from studio.fork.harnesses import request_messages
    from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds

    sent: list[str] = []
    main: list[list] = []
    summaries: list[list] = []

    async def acompletion(**kwargs):
        prompt = kwargs["messages"][-1]["content"]
        sent.append(prompt)
        head = next((h for h in SUBAGENT_REPLIES if prompt.startswith(h)), None)
        if head is not None:
            summaries.append(copy.deepcopy(kwargs["messages"]))
            content = SUBAGENT_REPLIES[head]
        elif len(main) == OVERFLOW_AFTER and "overflowed" not in sent:
            sent.append("overflowed")
            raise litellm.ContextWindowExceededError("too long", "m", "openai")
        else:
            content = SUMMARIZED[len(main)]
            main.append(copy.deepcopy(kwargs["messages"]))
        message = {"role": "assistant", "content": content}
        return litellm.ModelResponse(
            id=f"chatcmpl-{len(sent)}",
            choices=[{"message": message, "finish_reason": "stop"}],
            usage={"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        )

    monkeypatch.setattr(lite_llm.litellm, "acompletion", acompletion)
    llm = lite_llm.LiteLLM(model_name="openai/m")
    kwargs = {"record_terminal_session": False}
    await run_harbor(tmp_path, llm, monkeypatch, kwargs, agent_class=Terminus2WithResponseIds)

    written = json.loads((tmp_path / "trajectory.json").read_text())["steps"]
    studio = [
        (s.get("extra") or {}).get("studio") or {}
        for s in written
        if s["source"] == "agent" and not s.get("is_copied_context")
    ]
    joined: list = []
    got = []
    for ours in studio:
        joined = (joined if ours.get("input_continues") else []) + ours["input"]
        got.append(joined)
    assert got == [request_messages.chat_messages(messages) for messages in main]
    continues = [ours["input_continues"] for ours in studio]
    assert continues[0] is False and False in continues[1:]
    assert summaries
    files = list(tmp_path.glob("trajectory.summarization-*.json"))
    assert files
    for path in files:
        steps = json.loads(path.read_text())["steps"]
        ours = (steps[-1].get("extra") or {}).get("studio") or {}
        assert ours.get("input_continues") is False
        assert ours.get("input") in [request_messages.chat_messages(m) for m in summaries]


async def test_a_query_that_never_reaches_the_model_takes_no_earlier_id(monkeypatch):
    """A query that ended without a model call (`HARBOR_MADE`) does not take the previous
    `seen_id`."""
    from harbor.llms import lite_llm

    from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds, _RespondingLiteLLM

    llm = lite_llm.LiteLLM(model_name="openai/m")
    llm.__class__ = _RespondingLiteLLM
    llm.seen_id = "chatcmpl-earlier"
    llm.seen_window = (100.0, 101.0)

    async def made(agent, *args, **kwargs):
        return LLMResponse(content=HARBOR_MADE)

    monkeypatch.setattr(Terminus2, "_query_llm", made)
    agent = Terminus2WithResponseIds.__new__(Terminus2WithResponseIds)
    agent._llm = llm

    await agent._query_llm()

    assert agent._response_id is None
    # The previous call's window is not put on that step either.
    assert agent._window is None


async def test_a_failed_call_leaves_no_window(monkeypatch):
    """A call that got no response clears the `seen_window` left by the previous call."""
    import tenacity
    from harbor.llms import lite_llm

    from studio.fork.harnesses.terminus_2 import _RespondingLiteLLM

    async def acompletion(**kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(lite_llm.litellm, "acompletion", acompletion)
    # Keeps harbor's retry count without the waits between.
    monkeypatch.setattr(lite_llm.LiteLLM.call.retry, "wait", tenacity.wait_none())
    llm = lite_llm.LiteLLM(model_name="openai/m")
    llm.__class__ = _RespondingLiteLLM
    llm.seen_window = (100.0, 101.0)

    with pytest.raises(RuntimeError, match="provider down"):
        await llm.call("hi")

    assert llm.seen_window is None


async def test_each_new_step_carries_its_call_window(tmp_path, monkeypatch):
    """Each continued agent step carries its model call's window in `extra.studio`, since harbor's
    step time comes after tool runs. Copied steps carry none."""
    import itertools

    from harbor.llms import lite_llm

    from studio.fork.harnesses import terminus_2

    sent = _litellm_replies(monkeypatch, ["not json", DONE, DONE])
    # A clock advancing 1 second per call. Call n's window is (98 + 2n, 99 + 2n).
    monkeypatch.setattr(
        terminus_2, "time", type("Clock", (), {"time": itertools.count(100).__next__})
    )
    kit = fixture_kit("terminus-2-success", 3, tmp_path, monkeypatch)
    kit.llm = lite_llm.LiteLLM(model_name="openai/m")
    kit.llm.calls = sent

    logs_dir = await common.fork(kit, tmp_path)

    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    windows = [
        (ours.get("start"), ours.get("end"))
        for s in written
        if s["source"] == "agent"
        for ours in [(s.get("extra") or {}).get("studio") or {}]
    ]
    copied = sum(s["source"] == "agent" and bool(s.get("is_copied_context")) for s in written)
    assert windows == [(None, None)] * copied + [(100, 101), (102, 103), (104, 105)]


async def test_each_new_step_times_its_tools_from_the_call_end_to_the_step(tmp_path, monkeypatch):
    """Each command of a continued agent step spans its model call's end to the step time in
    `extra.studio.start`, `end`; completion has zero width at the step time."""
    import itertools

    from harbor.llms import lite_llm

    from studio.fork.harnesses import terminus_2

    ran = json.dumps(
        {
            "analysis": "",
            "plan": "",
            "commands": [{"keystrokes": "ls\n", "duration": 0.1}],
            "task_complete": False,
        }
    )
    sent = _litellm_replies(monkeypatch, [ran, DONE, DONE])
    monkeypatch.setattr(
        terminus_2, "time", type("Clock", (), {"time": itertools.count(100).__next__})
    )
    kit = fixture_kit("terminus-2-success", 3, tmp_path, monkeypatch)
    kit.llm = lite_llm.LiteLLM(model_name="openai/m")
    kit.llm.calls = sent

    logs_dir = await common.fork(kit, tmp_path)

    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    fresh = [s for s in written if s["source"] == "agent" and not s.get("is_copied_context")]
    timed = [
        (call["function_name"], call["extra"]["studio"]["start"], call["extra"]["studio"]["end"])
        for s in fresh
        for call in s.get("tool_calls") or []
    ]
    want = [
        (call["function_name"], opened, stamp)
        for s in fresh
        for stamp in [datetime.fromisoformat(s["timestamp"]).timestamp()]
        for call in s.get("tool_calls") or []
        for opened in [
            s["extra"]["studio"]["end"] if call["function_name"] == "bash_command" else stamp
        ]
    ]
    assert {name for name, _, _ in timed} == {"bash_command", "mark_task_complete"}
    assert timed == want


async def test_requests_through_litellm_carry_no_previous_response_id(tmp_path, monkeypatch):
    """Continuing with the real harbor `LiteLLM` and `Chat`, requests from the second on have no
    `previous_response_id`, and each agent step carries its call's response id."""
    from harbor.llms import lite_llm

    sent = _litellm_replies(monkeypatch, ["not json", DONE, DONE])
    kit = fixture_kit("terminus-2-success", 3, tmp_path, monkeypatch)
    kit.llm = lite_llm.LiteLLM(model_name="openai/m")
    # The test tool counts continued calls in this field.
    kit.llm.calls = sent

    logs_dir = await common.fork(kit, tmp_path)

    assert len(sent) == 3
    assert [kwargs.get("previous_response_id") for kwargs in sent] == [None] * 3
    written = json.loads((logs_dir / "trajectory.json").read_text())["steps"]
    ids = [
        ((s.get("extra") or {}).get("studio") or {}).get("response_id")
        for s in written
        if s["source"] == "agent"
    ]
    copied = sum(s["source"] == "agent" and bool(s.get("is_copied_context")) for s in written)
    assert ids == [None] * copied + ["chatcmpl-1", "chatcmpl-2", "chatcmpl-3"]
