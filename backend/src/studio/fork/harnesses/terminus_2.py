"""terminus-2 harness module.

terminus-2 runs inside the harbor process, and harbor 0.25.0 cannot start it from a recorded
conversation, so a subclass fills the `Chat` up to the fork point and runs harbor's loop
(`_run_agent_loop`) as is. This is the only module in the package that imports harbor.

The conversation is rebuilt from ATIF: responses from the "Analysis/Plan" text and calls,
observations from the next user message, and copied steps verbatim. When the original rollout
kept the raw conversation (`store_all_messages`), the raw messages up to the fork point replace
the rebuilt ones, which also covers records that drifted from ATIF after a failed summary.

Rejected: a different harness version or a non-json parser, a missing summary question record,
and a fork point that cannot be rebuilt faithfully. Replay sends the recorded keystrokes through
`TmuxSession.send_keys` and does not compare the screen.

`Terminus2WithResponseIds`, shared with the normal-run adapter, also records each step's response
id, call window, tool intervals and sent messages, and the summary calls harbor leaves unrecorded
when a full summary fails.
"""

from __future__ import annotations

import copy
import inspect
import json
import shutil
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harbor.agents.terminus_2 import Terminus2
from harbor.agents.terminus_2.terminus_2 import Command
from harbor.agents.terminus_2.terminus_json_plain_parser import TerminusJSONPlainParser
from harbor.agents.terminus_2.tmux_session import TmuxSession
from harbor.environments.base import ExecResult
from harbor.llms.base import LLMResponse
from harbor.llms.chat import Chat
from harbor.llms.lite_llm import LiteLLM
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Agent, Observation, ObservationResult, Trajectory
from harbor.models.trajectories import Step as AtifStep
from harbor.models.trial.paths import EnvironmentPaths
from harbor.utils.trajectory_utils import format_trajectory_json

from studio.fork.environment import Environment
from studio.fork.harnesses import request_messages
from studio.fork.harnesses.contract import HarnessRejected, InstalledHarness, OriginalRollout
from studio.fork.plan import ForkPlan
from studio.fork.record import Conversation
from studio.fork.replay import Outcome
from studio.fork.spec import AgentRef
from studio.fork.trajectory import ToolCall, ToolResult

NAME = "terminus-2"
BASH = "bash_command"
COMPLETE = "mark_task_complete"
# The original loop caps a response's duration here (harbor 0.25.0 `_handle_llm_interaction`).
MAX_WAIT_SEC = 60
PARSE_ERROR = "Previous response had parsing errors:"
QUESTIONS = "-questions.json"
# What harbor returns in place of the model when both summaries fail (`Terminus2._query_llm`).
HARBOR_MADE = "Technical difficulties. Please continue with the task."
SHORT_SUMMARY = "Briefly continue this task: "
# Shaped like harbor's summary subagent names (`terminus-2-summarization-summary`).
SHORT_SUMMARY_AGENT = "terminus-2-summarization-short"
# The `extra.studio` keys below match agent-studio `harbor/spans.py`.
EXTRA_NAMESPACE = "studio"
EXTRA_RESPONSE_ID = "response_id"
EXTRA_INPUT = "input"
EXTRA_INPUT_CONTINUES = "input_continues"
EXTRA_START = "start"
EXTRA_END = "end"


class Terminus2Module:
    name = NAME
    installed_by_base = False

    def __init__(self, original: OriginalRollout, logs_dir: Path) -> None:
        self._original = original
        self._kwargs: dict[str, Any] = dict(original.agent.kwargs)
        self._all_messages: list[dict[str, Any]] | None = original.metadata.get("all_messages")
        self.conversation: Conversation | None = None
        self._logs_dir = logs_dir
        self._session: TmuxSession | None = None

    @property
    def tools(self) -> _Terminus2Tools:
        return _Terminus2Tools(self._started())

    def check(self, plan: ForkPlan, target: AgentRef | None) -> None:
        if target is not None:
            raise HarnessRejected("terminus-2 를 다른 판으로 이어 가는 길은 아직 없다(#363)")
        version = Terminus2.version(Terminus2.__new__(Terminus2))
        recorded = (self._original.agent.name, self._original.agent.version)
        if recorded != (NAME, version):
            raise HarnessRejected(
                f"기록된 하네스 {recorded} 가 지금 판 ({NAME!r}, {version!r}) 과 다르다"
            )
        parser = (self._original.trajectory[0]["agent"].get("extra") or {}).get("parser")
        if parser != "json":
            raise HarnessRejected(
                f"parser {parser!r} 의 응답을 다시 짓는 길이 없다. json 만 받는다"
            )
        for call in plan.live:
            if call.function_name not in (BASH, COMPLETE):
                raise HarnessRejected(f"terminus-2 에 없는 tool 이다: {call.function_name!r}")
            if call.function_name == BASH and not _valid_command(call.arguments):
                raise HarnessRejected(
                    f"{BASH} 호출에는 글자 keystrokes 와 수 duration 이 있어야 한다"
                )
        _, prompt, _ = conversation(
            plan.session, self._all_messages, appended=_appended(plan), files=self._original.files
        )
        if prompt is None and not _edited(_point(plan)):
            raise HarnessRejected("지점 다음에 모델에 보낼 사용자 글이 없다")

    async def install(
        self,
        environment: Environment,
        target: AgentRef | None,
        *,
        installed: InstalledHarness | None = None,
    ) -> None:
        """Start the same tmux session as `Terminus2.setup`.

        The harness env and agent user come from the backend, which sets them on every exec.
        """
        record = self._kwarg("record_terminal_session")
        self._session = TmuxSession(
            session_name=NAME,
            environment=_HarborEnvironment(environment),  # type: ignore[arg-type]
            logging_path=EnvironmentPaths.agent_dir / "terminus_2.pane",
            local_asciinema_recording_path=None,
            remote_asciinema_recording_path=(
                EnvironmentPaths.agent_dir / "recording.cast" if record else None
            ),
            pane_width=self._kwarg("tmux_pane_width"),
            pane_height=self._kwarg("tmux_pane_height"),
        )
        await self._session.start()
        # Read once like `Terminus2.run`, so screen diffs start from the same baseline.
        await self._session.get_incremental_output()

    async def resume(
        self, environment: Environment, plan: ForkPlan, instruction: str, model: str | None
    ) -> dict[str, Any]:
        session = self._started()
        messages, prompt, self.conversation = conversation(
            plan.session, self._all_messages, appended=_appended(plan), files=self._original.files
        )
        agent = _ForkedTerminus2(
            logs_dir=self._logs_dir,
            model_name=model or self._original.agent.model,
            **(self._kwargs | {"store_all_messages": True}),
        )
        steps = [AtifStep.model_validate(raw) for raw in plan.session]
        appended = _appended(plan)
        point = len(steps) - 1 - appended
        agent._remove_metrics_from_copied_steps(steps[: point + 1])
        _copy_summaries(steps[: point + 1], self._original.files, self._logs_dir)

        edited = _edited(plan.session[point])
        pending = _pending(plan.session[:point] if edited else plan.session)
        if edited:
            # With every call removed, the screen is still read, as in the original loop.
            observation, done, pending = await _run_edited_calls(agent, session, plan.live, pending)
            bash = [call for call in plan.live if call.function_name == BASH]
            steps[point].observation = Observation(
                results=[
                    ObservationResult(
                        source_call_id=bash[0].tool_call_id if len(bash) == 1 else None,
                        content=observation,
                    )
                ]
            )
            if done and not appended:
                # An appended user message continues past the second completion.
                return agent.finish(messages, steps)
            if prompt is None:
                prompt = observation
            else:
                messages.append({"role": "user", "content": observation})
        if prompt is None:
            raise RuntimeError("check 를 거친 계획이면 다음 사용자 글이 있다")
        return await agent.continue_from(session, messages, prompt, pending, steps, instruction)

    def _started(self) -> TmuxSession:
        if self._session is None:
            raise RuntimeError("install 전에는 tmux 세션이 없다")
        return self._session

    def _kwarg(self, name: str) -> Any:
        """Value the original rollout passed, else the `Terminus2.__init__` default."""
        if name in self._kwargs:
            return self._kwargs[name]
        return inspect.signature(Terminus2.__init__).parameters[name].default


class _Terminus2Tools:
    """terminus-2's tools: calls run as harbor tmux input, unchanged."""

    def __init__(self, session: TmuxSession) -> None:
        self._session = session

    async def execute(self, call: ToolCall) -> Outcome | None:
        if call.function_name != BASH:
            return None
        # Calls edited in a fork are recorded uncapped, so cap them like the original loop.
        await self._session.send_keys(
            call.arguments["keystrokes"],
            block=False,
            min_timeout_sec=min(call.arguments["duration"], MAX_WAIT_SEC),
        )
        # Reading per call leaves the same diff baseline at the end of the step.
        return Outcome(exit_code=None, output=await self._session.get_incremental_output())

    def recorded(self, call: ToolCall, result: ToolResult | None) -> Outcome | None:
        return None

    def normalize(self, output: str) -> str:
        return output


class _HarborEnvironment:
    """Provides the harbor environment operations `TmuxSession` uses on an `Environment`."""

    session_id = "fork"

    def __init__(self, environment: Environment) -> None:
        self._environment = environment

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        result = await self._environment.exec(
            command,
            cwd=cwd,
            env=env,
            user=None if user is None else str(user),
            timeout=timeout_sec,
        )
        return ExecResult(stdout=result.stdout, stderr=result.stderr, return_code=result.exit_code)

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        await self._environment.write_file(target_path, Path(source_path).read_bytes())


class _RespondingLiteLLM(LiteLLM):
    """`LiteLLM` that keeps the last chat response's `id`, call window and sent messages.

    harbor 0.25.0 fills `LLMResponse.response_id` only on the Responses API path. Setting it on
    the chat path would send it as `previous_response_id`, which some routers reject with 400.
    Sent messages are taken before `cache_control` marks are added, since those move each call.
    """

    seen_id: str | None = None
    seen_window: tuple[float, float] | None = None
    seen_request: list[Any] | None = None

    def _extract_usage_info(self, response: Any) -> Any:
        value = response.get("id") if hasattr(response, "get") else getattr(response, "id", None)
        self.seen_id = value if isinstance(value, str) and value else None
        return super()._extract_usage_info(response)

    async def call(self, *args: Any, **kwargs: Any) -> LLMResponse:
        self.seen_id = None
        self.seen_window = None
        self.seen_request = _sent_request(*args, **kwargs)
        started = time.time()
        response = await super().call(*args, **kwargs)
        self.seen_window = (started, time.time())
        return response


def _sent_request(
    prompt: Any = None, message_history: Any = (), *_: Any, **kwargs: Any
) -> list[Any] | None:
    """Messages a call will send, from `LiteLLM.call` arguments, in the UI's shape; None if not
    convertible."""
    prompt = kwargs.get("prompt", prompt)
    history = kwargs.get("message_history", message_history)
    if not isinstance(prompt, str) or not isinstance(history, list | tuple):
        return None
    messages = [
        item.model_dump() if hasattr(item, "model_dump") else copy.deepcopy(item)
        for item in history
    ]
    return request_messages.chat_messages([*messages, {"role": "user", "content": prompt}])


class _ShortSummaryWatch:
    """Wraps a model and passes the request, response and window of the short summary call
    (`SHORT_SUMMARY`) to `seen`.

    harbor makes that call directly with `self._llm.call`, so this wrapper is the only hook. It is
    told apart by its request prefix and the absence of `message_history`.
    """

    def __init__(self, llm: Any, seen: Any) -> None:
        self._inner = llm
        self._seen = seen

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def call(self, *args: Any, **kwargs: Any) -> LLMResponse:
        started = time.time()
        response = await self._inner.call(*args, **kwargs)
        prompt = kwargs.get("prompt", args[0] if args else None)
        if (
            kwargs.get("message_history") is None
            and isinstance(prompt, str)
            and prompt.startswith(SHORT_SUMMARY)
        ):
            self._seen(prompt, response, (started, time.time()))
        return response


class Terminus2WithResponseIds(Terminus2):
    """terminus-2 that puts each agent step's response id, window and sent messages in
    `extra.studio`.

    harbor appends the step only after the call, so the values are held and put on the last step
    right before the next call or a dump. Summary calls harbor leaves unrecorded after a failed
    full summary are recorded too.
    """

    _response_id: str | None = None
    _window: tuple[float, float] | None = None
    _request: list[Any] | None = None
    _sent: list[Any] | None = None
    # (part number, sub-trajectory) to embed when dumping. Replaced, never mutated, so instances
    # never share it.
    _unreferenced: tuple[tuple[int, dict[str, Any]], ...] = ()

    def _init_llm(self, *args: Any, **kwargs: Any) -> Any:
        llm = super()._init_llm(*args, **kwargs)
        if type(llm) is LiteLLM:
            llm.__class__ = _RespondingLiteLLM
        return llm

    def _reset_per_run_state(self) -> None:
        super()._reset_per_run_state()
        self._unreferenced = ()
        self._sent = None

    async def _summarize(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super()._summarize(*args, **kwargs)
        except BaseException:
            self._keep_partial_summary()
            raise

    def _keep_partial_summary(self) -> None:
        """Keep the summary subagent records a failed full summary wrote so far as sub-trajectories.

        harbor references them only when all three summary calls finish, though their tokens are
        already counted.
        """
        index = self._summarization_count
        part = index if self._linear() else 0
        for kind in ("summary", "questions", "answers"):
            path = self.logs_dir / f"trajectory.summarization-{index}-{kind}.json"
            try:
                written = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            written["trajectory_id"] = f"summarization-{index}-{kind}"
            self._unreferenced = (*self._unreferenced, (part, written))

    def _short_summary(
        self, prompt: str, response: LLMResponse, window: tuple[float, float]
    ) -> None:
        """Keep one short summary call as a sub-trajectory and add its tokens to summary subagent
        usage, both of which harbor skips.

        It stays out of main steps, since forks require a question record for every system step.
        """
        self._update_subagent_metrics(response.usage)
        index = self._summarization_count
        steps = [
            AtifStep(
                step_id=1,
                timestamp=datetime.fromtimestamp(window[0], UTC).isoformat(),
                source="user",
                message=prompt,
            )
        ]
        self._append_subagent_response_step(steps, 2, response, response.usage, "short summary")
        ours: dict[str, Any] = {EXTRA_START: window[0], EXTRA_END: window[1]}
        response_id = response.response_id or getattr(self._llm, "seen_id", None)
        if response_id:
            ours[EXTRA_RESPONSE_ID] = response_id
        steps[1].extra = {**(steps[1].extra or {}), EXTRA_NAMESPACE: ours}
        trajectory = Trajectory(
            trajectory_id=f"summarization-{index}-short",
            session_id=f"{self._session_id}-summarization-{index}-short",
            agent=Agent(
                name=SHORT_SUMMARY_AGENT,
                version=self.version() or "unknown",
                model_name=self._model_name,
                extra={"parent_session_id": self._session_id, "summarization_index": index},
            ),
            steps=steps,
        )
        part = index if self._linear() else 0
        self._unreferenced = (*self._unreferenced, (part, trajectory.to_json_dict()))

    def _embed_unreferenced(self, continuation_index: int) -> None:
        """Embed the part's kept summary call records in the record file harbor just wrote."""
        linear = self._linear()
        part = continuation_index if linear else 0
        embedded = [trajectory for at, trajectory in self._unreferenced if at == part]
        if not embedded:
            return
        name = (
            f"trajectory.cont-{continuation_index}.json"
            if linear and continuation_index > 0
            else "trajectory.json"
        )
        path = self.logs_dir / name
        try:
            written = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        written["subagent_trajectories"] = embedded
        path.write_text(format_trajectory_json(written), encoding="utf-8")

    def _linear(self) -> bool:
        """Whether `linear_history` splits parts at each summary (read as harbor does)."""
        return bool((self.options.trajectory_config or {}).get("linear_history", False))

    async def _query_llm(self, *args: Any, **kwargs: Any) -> LLMResponse:
        self._carry_call()
        if isinstance(self._llm, _RespondingLiteLLM):
            self._llm.seen_id = None
            self._llm.seen_window = None
        # The short summary is only called inside this query.
        llm = self._llm
        self._llm = _ShortSummaryWatch(llm, self._short_summary)
        try:
            response = await super()._query_llm(*args, **kwargs)
        finally:
            self._llm = llm
        self._response_id = response.response_id or getattr(self._llm, "seen_id", None)
        self._window = getattr(self._llm, "seen_window", None)
        self._request = getattr(self._llm, "seen_request", None)
        return response

    def _append_subagent_response_step(
        self, steps: list[AtifStep], *args: Any, **kwargs: Any
    ) -> None:
        """Put the messages a summary subagent or short summary call sent on its response step."""
        super()._append_subagent_response_step(steps, *args, **kwargs)
        sent = getattr(self._llm, "seen_request", None)
        if sent is None or not steps or steps[-1].source != "agent":
            return
        extra = dict(steps[-1].extra or {})
        ours = dict(extra.get(EXTRA_NAMESPACE) or {})
        ours[EXTRA_INPUT], ours[EXTRA_INPUT_CONTINUES] = sent, False
        extra[EXTRA_NAMESPACE] = ours
        steps[-1].extra = extra

    def _dump_trajectory_with_continuation_index(self, continuation_index: int) -> None:
        self._carry_call()
        super()._dump_trajectory_with_continuation_index(continuation_index)
        self._embed_unreferenced(continuation_index)

    def _carry_call(self) -> None:
        """Put the held response id, call window and sent messages on the last step if it is an
        agent step without them, then drop them."""
        steps = getattr(self, "_trajectory_steps", None) or []
        held = (self._response_id, self._window, self._request)
        if all(value is None for value in held) or not steps:
            return
        last = steps[-1]
        if last.source != "agent" or last.is_copied_context:
            return
        extra = dict(last.extra or {})
        ours = dict(extra.get(EXTRA_NAMESPACE) or {})
        if EXTRA_RESPONSE_ID in ours or EXTRA_END in ours:
            return
        if self._response_id is not None:
            ours[EXTRA_RESPONSE_ID] = self._response_id
        if self._window is not None:
            ours[EXTRA_START], ours[EXTRA_END] = self._window
            _time_tools(last, self._window[1])
        if self._request is not None:
            sent, continues = request_messages.new_messages(self._sent, self._request)
            ours[EXTRA_INPUT], ours[EXTRA_INPUT_CONTINUES] = sent, continues
            self._sent = self._request
        extra[EXTRA_NAMESPACE] = ours
        last.extra = extra
        self._response_id = None
        self._window = None
        self._request = None


def _time_tools(step: AtifStep, called: float) -> None:
    """Put the call's end to the step time in `extra.studio.start`, `end` for each command (harbor
    0.25.0 `Terminus2` stamps the step after its commands); completion gets zero width there."""
    ran = datetime.fromisoformat(step.timestamp).timestamp() if step.timestamp else None
    if ran is None or ran < called:
        return
    for call in step.tool_calls or []:
        extra = dict(call.extra or {})
        opened = called if call.function_name == BASH else ran
        ours = {**(extra.get(EXTRA_NAMESPACE) or {}), EXTRA_START: opened, EXTRA_END: ran}
        extra[EXTRA_NAMESPACE] = ours
        call.extra = extra


class _ForkedTerminus2(Terminus2WithResponseIds):
    """terminus-2 starting from a recorded conversation, with harbor's loop and recording as is."""

    async def continue_from(
        self,
        session: TmuxSession,
        messages: list[dict[str, Any]],
        prompt: str,
        pending: bool,
        steps: list[AtifStep],
        instruction: str,
    ) -> dict[str, Any]:
        """Like `Terminus2.run`, but fill the conversation and steps up to the point first.

        Returns what `Terminus2.run` leaves in `AgentContext.metadata`. Not harbor's `resume`.
        """
        self._reset_per_run_state()
        self._session = session
        self._chat = Chat(self._llm, interleaved_thinking=self.options.interleaved_thinking)
        self._chat.messages.extend(messages)
        self._context = AgentContext()
        self._trajectory_steps = steps
        self._pending_completion = pending
        try:
            await self._run_agent_loop(
                initial_prompt=prompt, chat=self._chat, original_instruction=instruction
            )
        finally:
            context = self._context
            context.n_input_tokens = (
                self._chat.total_input_tokens + self._subagent_metrics.total_prompt_tokens
            )
            context.n_output_tokens = (
                self._chat.total_output_tokens + self._subagent_metrics.total_completion_tokens
            )
            context.n_cache_tokens = (
                self._chat.total_cache_tokens + self._subagent_metrics.total_cached_tokens
            )
            cost = self._chat.total_cost + self._subagent_metrics.total_cost_usd
            context.cost_usd = cost if cost > 0 else None
            self._dump_trajectory()
        return self._metadata()

    def finish(self, messages: list[dict[str, Any]], steps: list[AtifStep]) -> dict[str, Any]:
        """Record only the steps up to the point, without calling the model again."""
        self._chat = Chat(self._llm, interleaved_thinking=self.options.interleaved_thinking)
        self._chat.messages.extend(messages)
        self._context = AgentContext(n_input_tokens=0, n_output_tokens=0, n_cache_tokens=0)
        self._trajectory_steps = steps
        self._dump_trajectory()
        return self._metadata()

    def _metadata(self) -> dict[str, Any]:
        """What `Terminus2.run` leaves in `AgentContext.metadata` when it finishes."""
        assert self._chat is not None
        metadata: dict[str, Any] = {
            "n_episodes": self._n_episodes,
            "api_request_times_msec": self._api_request_times,
            "summarization_count": self._summarization_count,
        }
        if self.options.store_all_messages:
            metadata["all_messages"] = self._chat.messages
        return metadata


async def _run_edited_calls(
    agent: _ForkedTerminus2, session: TmuxSession, calls: tuple[ToolCall, ...], pending: bool
) -> tuple[str, bool, bool]:
    """Run the edited calls the way the original loop does and build the observation.

    Returns (observation, whether it ends here, pending completion state).
    """
    commands = [
        Command(
            keystrokes=c.arguments["keystrokes"],
            duration_sec=min(c.arguments["duration"], MAX_WAIT_SEC),
        )
        for c in calls
        if c.function_name == BASH
    ]
    _, output = await agent._execute_commands(commands, session)
    if any(c.function_name == COMPLETE for c in calls):
        if pending:
            return output, True, True
        return agent._get_completion_confirmation_message(output), False, True
    return agent._limit_output_length(output), False, False


def _appended(plan: ForkPlan) -> bool:
    """Whether the last step of `session` is a user message appended after the point."""
    return plan.session[-1]["step_id"] != plan.point.step_id


def _point(plan: ForkPlan) -> dict[str, Any]:
    return plan.session[-2] if _appended(plan) else plan.session[-1]


def _edited(step: dict[str, Any]) -> bool:
    """Whether this is a fork-point step whose observation a tool call edit removed."""
    return (
        step["source"] == "agent"
        and not step.get("is_copied_context")
        and "observation" not in step
    )


def _valid_command(arguments: dict[str, Any]) -> bool:
    duration = arguments.get("duration")
    return (
        isinstance(arguments.get("keystrokes"), str)
        and isinstance(duration, int | float)
        and not isinstance(duration, bool)
    )


def conversation(
    session: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    all_messages: list[dict[str, Any]] | None,
    *,
    appended: bool,
    files: Path,
) -> tuple[list[dict[str, Any]], str | None, Conversation]:
    """Build the `Chat` message list and the next user text from ATIF steps up to the point.

    Raw messages from `all_messages` replace the rebuilt ones when the point's response is found.
    `files` holds the subagent records summary system steps refer to. The next user text is None
    when a tool call edit removed the point's observation.
    """
    messages: list[dict[str, Any]] = []
    replies: dict[int, int] = {}
    prompts: dict[int, str] = {}
    summarized = 0
    for i, step in enumerate(session):
        source = step["source"]
        if source == "system":
            # The last observation before a summary never reached the model.
            messages = [messages[0], *_questions(step, files)]
            replies.clear()
            prompts.clear()
            summarized = i + 1
            continue
        if _chat_copy(step):
            role = "assistant" if source == "agent" else "user"
            if role == "assistant":
                replies[i] = len(messages)
            messages.append({"role": role, "content": step["message"]})
            continue
        if source == "user":
            messages.append({"role": "user", "content": step["message"]})
            continue
        observation = _observation(step)
        if messages[-1]["role"] == "user":
            prompts[i] = messages[-1]["content"]
        replies[i] = len(messages)
        messages.append({"role": "assistant", "content": _response(step, observation)})
        if observation is not None:
            messages.append({"role": "user", "content": observation})

    point = len(session) - 1 - appended
    prompt = messages.pop()["content"] if messages[-1]["role"] == "user" else None
    restored, how = _restore(
        messages,
        session,
        _Rebuilt(replies, prompts, summarized, point, _edited(session[point])),
        all_messages,
    )
    return restored, prompt, how


@dataclass(frozen=True)
class _Rebuilt:
    """Positions in the conversation `conversation` rebuilt, to compare with the raw one."""

    replies: dict[int, int]
    prompts: dict[int, str]
    # A summary replaces the whole conversation, so nothing before it is compared.
    summarized: int
    point: int
    edited: bool


def _restore(
    messages: list[dict[str, Any]],
    session: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    rebuilt: _Rebuilt,
    recorded: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], Conversation]:
    """Replace the rebuilt conversation with the raw original one.

    harbor only appends, trims the end or replaces it all on a summary, so what precedes the
    point's response in the final raw conversation is what the model had. Without that response
    the rebuild is used, unless it drifted after the last summary (failed summary, output overflow).
    """
    point = rebuilt.point
    made = [i for i in range(rebuilt.summarized, point + 1) if _harbor_made(session[i])]
    if point in made:
        raise HarnessRejected(
            f"스텝 {session[point]['step_id']} 은 모델이 아니라 harbor 가 요약 실패 뒤에 지은"
            " 응답이다"
        )
    if recorded is None:
        if made:
            raise HarnessRejected(
                f"스텝 {session[made[0]]['step_id']} 에서 모델이 받은 대화가 ATIF 와 달라졌는데,"
                " 원래 trial 이 대화 원문을 남기지 않아 지점의 대화를 확인할 수 없다"
            )
        return messages, Conversation("rebuilt", "원래 trial 이 대화 원문을 남기지 않았다")
    anchor = max(rebuilt.replies, default=None)
    if anchor is None:
        # No response to compare; use the raw conversation only if its head matches.
        head = recorded[: len(messages)]
        if [(m.get("role"), m.get("content")) for m in head] == [
            (m["role"], m["content"]) for m in messages
        ]:
            return [copy.deepcopy(dict(m)) for m in head], Conversation("recorded")
        return messages, Conversation("rebuilt", "원문의 앞머리가 지점까지의 대화와 다르다")
    found = _matches(session, rebuilt, recorded)
    if anchor in found:
        at = found[anchor][0]
        through = 0 if rebuilt.edited else 1
        head = [copy.deepcopy(dict(m)) for m in recorded[: at + through]]
        return head + messages[rebuilt.replies[anchor] + through :], Conversation("recorded")
    traces = sorted(made + [i for i, (_, agrees) in found.items() if not agrees])
    if traces:
        raise HarnessRejected(_unrestorable(session, traces[0], point))
    return messages, Conversation("rebuilt", "원문에서 지점의 응답을 찾지 못했다")


def _unrestorable(session: Sequence[dict[str, Any]], trace: int, point: int) -> str:
    return (
        f"스텝 {session[trace]['step_id']} 에서 모델이 받은 대화가 ATIF 와 달라졌는데"
        f"(요약 실패나 출력 길이 초과), 원문에서 스텝 {session[point]['step_id']} 의 응답을"
        " 찾지 못했다"
    )


def _matches(
    session: Sequence[dict[str, Any]], rebuilt: _Rebuilt, recorded: list[dict[str, Any]]
) -> dict[int, tuple[int, bool]]:
    """For each response step, its position in the raw conversation and whether the user text
    before it matches ATIF.

    Steps pair in order with the first equal response after the previous pair, which is what tells
    repeated responses apart.
    """
    answers = [
        (k, m.get("content") or "", _parsed(m.get("content") or ""))
        for k, m in enumerate(recorded)
        if m.get("role") == "assistant"
    ]

    def same(i: int, content: str, parsed: tuple[str, list[Any]] | None) -> bool:
        step = session[i]
        if step.get("message") == content:
            return True
        if parsed is None or _chat_copy(step):
            return False
        message = step.get("message") or ""
        if i == rebuilt.point and rebuilt.edited:
            return parsed[0] == message
        return parsed == (message, _calls(step))

    found: dict[int, tuple[int, bool]] = {}
    after = -1
    for i in sorted(rebuilt.replies):
        later = (k for k, content, parsed in answers if k > after and same(i, content, parsed))
        k = next(later, None)
        if k is None:
            continue
        prompt = rebuilt.prompts.get(i)
        found[i] = (k, prompt is None or (k > 0 and recorded[k - 1].get("content") == prompt))
        after = k
    return found


def _parsed(content: str) -> tuple[str, list[Any]] | None:
    """Build the text and calls the original loop would record from a raw response; None on a
    parse error."""
    result = TerminusJSONPlainParser().parse_response(content)
    if result.error:
        return None
    parts = [f"Analysis: {result.analysis}"] if result.analysis else []
    if result.plan:
        parts.append(f"Plan: {result.plan}")
    calls: list[Any] = [
        (BASH, {"keystrokes": c.keystrokes, "duration": min(c.duration, MAX_WAIT_SEC)})
        for c in result.commands
    ]
    if result.is_task_complete:
        calls.append((COMPLETE, {}))
    return "\n".join(parts), calls


def _calls(step: dict[str, Any]) -> list[Any]:
    """Calls of an ATIF step, with durations capped as in `_parsed`."""
    calls: list[Any] = []
    for call in step.get("tool_calls") or []:
        arguments = call["arguments"]
        if call["function_name"] == BASH:
            arguments = arguments | {"duration": min(arguments["duration"], MAX_WAIT_SEC)}
        calls.append((call["function_name"], arguments))
    return calls


def _harbor_made(step: dict[str, Any]) -> bool:
    """Whether this is a response step harbor made up for the model after a failed summary."""
    return (
        step["source"] == "agent"
        and step.get("message") == HARBOR_MADE
        and not step.get("tool_calls")
    )


def _observation(step: dict[str, Any]) -> str | None:
    if "observation" not in step:
        return None
    results = step["observation"].get("results") or []
    if len(results) != 1:
        raise HarnessRejected(f"스텝 {step['step_id']} 의 관찰이 {len(results)}개다. 하나여야 한다")
    return results[0]["content"]


def _response(step: dict[str, Any], observation: str | None) -> str:
    """Rebuild terminus-2's JSON response from an ATIF agent step."""
    if observation is not None and observation.startswith(PARSE_ERROR):
        return step["message"]
    analysis, plan = _analysis_and_plan(step.get("message") or "")
    calls = step.get("tool_calls") or []
    response: dict[str, Any] = {
        "analysis": analysis,
        "plan": plan,
        "commands": [
            {"keystrokes": c["arguments"]["keystrokes"], "duration": c["arguments"]["duration"]}
            for c in calls
            if c["function_name"] == BASH
        ],
    }
    if any(c["function_name"] == COMPLETE for c in calls):
        response["task_complete"] = True
    return json.dumps(response, ensure_ascii=False, indent=2)


def _analysis_and_plan(message: str) -> tuple[str, str]:
    """Split the "Analysis: ...\\nPlan: ..." text built by `Terminus2._run_agent_loop` in two."""
    if message.startswith("Plan: "):
        return "", message.removeprefix("Plan: ")
    if not message.startswith("Analysis: "):
        return message, ""
    analysis, _, plan = message.removeprefix("Analysis: ").partition("\nPlan: ")
    return analysis, plan


def _chat_copy(step: dict[str, Any]) -> bool:
    """Whether this is a copied step carrying a `Chat` message verbatim, as at the start of a part
    after a summary; those have no calls or observation."""
    if not step.get("is_copied_context"):
        return False
    return step["source"] != "agent" or not (step.get("tool_calls") or "observation" in step)


def _questions(step: dict[str, Any], files: Path) -> list[dict[str, Any]]:
    """Read the question request and questions from the question subagent record a summary system
    step refers to."""
    paths = [
        files / ref["trajectory_path"]
        for result in step.get("observation", {}).get("results") or []
        for ref in result.get("subagent_trajectory_ref") or []
        if ref["trajectory_path"].endswith(QUESTIONS)
    ]
    if len(paths) != 1 or not paths[0].is_file():
        raise HarnessRejected(f"스텝 {step['step_id']} 의 요약 뒤 대화를 되살릴 질문 기록이 없다")
    request, questions = json.loads(paths[0].read_text())["steps"]
    return [
        {"role": "user", "content": request["message"]},
        {"role": "assistant", "content": questions["message"]},
    ]


def _copy_summaries(steps: list[AtifStep], source: Path, target: Path) -> None:
    """Copy the subagent records summary system steps refer to into the continued record's
    directory and update the references.

    Copies are named by summary step id, since harbor reuses names by summary count.
    """
    for step in steps:
        if step.source != "system" or step.observation is None:
            continue
        for result in step.observation.results:
            for ref in result.subagent_trajectory_ref or []:
                kind = ref.trajectory_path.removesuffix(".json").rpartition("-")[2]
                name = f"trajectory.copied-step-{step.step_id}-{kind}.json"
                shutil.copyfile(source / ref.trajectory_path, target / name)
                ref.trajectory_path = name


def _pending(session: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> bool:
    """Pending completion state after the steps: a first completion is confirmed in the next
    response."""
    pending = False
    for step in session:
        if step["source"] != "agent" or _chat_copy(step):
            continue
        observation = _observation(step)
        if observation is not None and observation.startswith(PARSE_ERROR):
            continue
        pending = any(c["function_name"] == COMPLETE for c in step.get("tool_calls") or [])
    return pending
