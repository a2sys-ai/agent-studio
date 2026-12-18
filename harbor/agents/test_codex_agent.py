#!/usr/bin/env python3
"""Offline regression tests for CodexAgent's model id passing and tool success.

Upstream `Codex.run` runs as is and its command is inspected. Success is checked on the sample
(`samples/codex/agent/`) rollout, edited for failures; sub-agents on a real trial that spawned two
(`request_tools_samples/codex/`, codex 0.158.0).

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_codex_agent.py
"""

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.codex import Codex
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Trajectory
from harbor.models.trial.config import AgentConfig

from agents import codex_agent  # noqa: E402
from agents.codex_agent import (  # noqa: E402
    ITEM_COMPLETED,
    SESSION_META,
    TOKEN_USAGE_RECORD,
    CodexAgent,
    _calls,
)

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "codex" / "agent"
TRACE = "0" * 32
SPAWNED = "01a0f000-ffff-7000-8000-000000000000"
# The trial that spawned two sub-agents, its parent, and the `spawn_agent` call ids with the
# sub-agent thread ids.
SUBAGENT_SAMPLE = Path(__file__).resolve().parent / "request_tools_samples" / "codex"
PARENT = "01a1f3b2-496c-74a3-8e5a-483ef082fd6a"
CHILDREN = {
    "chatcmpl-tool-bbaf3cce714f213f": "01a1f3b2-4e81-7510-ab9d-38c69e1be6e3",
    "chatcmpl-tool-a5335f07ece3c39a": "01a1f3b2-5165-7de1-9aa0-c212edacd678",
}
# Sum of the last `token_count` totals (input, cache read, output) of that trial's three rollouts.
SUBAGENT_TOKENS = (63430 + 12339 + 12303, 48000 + 5120 + 10240, 674 + 134 + 99)
# Last `token_count` reasoning token totals of the same three rollouts (parent, two sub-agents).
SUBAGENT_REASONING = (96, 44, 0)


class _StubEnv:
    """Mimics only what the adapter calls and records exec commands."""

    default_user = "root"

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command=None, env=None, **_kw):
        self.commands.append(command or "")
        # Upstream `Codex._ensure_agent_owned_dir` asks for uid/gid; answer as a shell would.
        if "CODEX_RUNTIME_ID" in (command or ""):
            return ExecResult(stdout="\nCODEX_RUNTIME_ID 0 0\n", return_code=0)
        return ExecResult(stdout="", return_code=0)

    async def upload_file(self, source_path, target_path):
        pass

    async def download_dir(self, *_a, **_kw):
        pass


def _model_flag(model_name: str) -> str:
    """Runs upstream `run` and returns the `--model` value the `codex exec` command received."""
    with tempfile.TemporaryDirectory() as tmp:
        agent = CodexAgent(
            logs_dir=Path(tmp),
            model_name=model_name,
            extra_env={"OPENAI_API_KEY": "sk-not-a-real-key"},
        )
        env = _StubEnv()
        asyncio.run(agent.run("fix it", env, AgentContext()))
    command = next(c for c in env.commands if "codex exec " in c)
    return command.split("--model ", 1)[1].split(" ", 1)[0]


def _preflight() -> list[str]:
    """Runs harbor's job preflight with the kwargs studio sets for codex: the version and a
    `config` holding the window size."""
    config = AgentConfig(
        name="agents.codex_agent:CodexAgent",
        model_name="litellm/z-ai/glm-5.2",
        kwargs={"version": "0.162.1", "config": {"model_context_window": 200000}},
        env={
            "OPENAI_API_KEY": "sk-not-a-real-key",
            "OPENAI_BASE_URL": "https://gateway.invalid/v1",
        },
    )
    try:
        AgentFactory.run_preflight(config)
    except ValueError as exc:
        return [f"job preflight 가 studio 의 kwargs 를 거절한다: {exc}"]
    return []


def _edited_rollout(logs_dir: Path) -> None:
    """Sets the sample rollout's first command to exit code 1 and removes the second's exit code."""
    rollout = next(logs_dir.glob("sessions/**/*.jsonl"))
    events = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
    commands = [
        event["payload"]["item"]
        for event in events
        if event.get("payload", {}).get("type") == ITEM_COMPLETED
        and "exit_code" in event["payload"]["item"]
    ]
    commands[0]["exit_code"] = 1
    del commands[1]["exit_code"]
    rollout.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")


def _spawned_rollout(logs_dir: Path, day: str) -> str:
    """Turns the sample rollout into a sub-agent rollout, stored under `day` with a larger name,
    with every exit code 1. Returns the parent's thread id."""
    sample = next(logs_dir.glob("sessions/**/*.jsonl"))
    events = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]
    parent = ""
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if event.get("type") == SESSION_META:
            parent = payload["id"]
            payload["id"] = SPAWNED
            payload["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}}
        elif payload.get("type") == ITEM_COMPLETED and "exit_code" in payload["item"]:
            payload["item"]["exit_code"] = 1
    name = f"rollout-{day.replace('/', '-')}T23-59-59-{SPAWNED}.jsonl"
    target = logs_dir / "sessions" / day / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    return parent


def _main_rollout_chosen() -> list[str]:
    """Builds and corrects ATIF from the parent rollout even with sub-agent rollouts mixed in,
    including one only in the next day's directory, which has no parent."""
    failures = []
    for day in ("2026/09/30", "2026/10/01"):
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
            parent = _spawned_rollout(Path(tmp), day)
            CodexAgent(
                logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2"
            ).populate_context_post_run(AgentContext())
            path = Path(tmp) / spans.TRAJECTORY_FILE
            trajectory = json.loads(path.read_text(encoding="utf-8"))
        # Sub-agents go into `subagent_trajectories`, so only the root's tool spans are counted.
        own = {key: value for key, value in trajectory.items() if key != "subagent_trajectories"}
        rows = spans.from_atif(own, TRACE, floor=0.0)
        oks = Counter(row["ok"] for row in rows if row["type"] == "tool")
        if trajectory.get("session_id") != parent or oks != Counter({True: 11}):
            failures.append(
                f"{day} 에 하위 에이전트 rollout 이 있으면 trajectory 가 "
                f"{trajectory.get('session_id')!r} 이고 tool ok 가 {dict(oks)!r} 다"
            )
    return failures


def _with_subagents(edit=None) -> tuple[dict, AgentContext]:
    """ATIF and context after post-run processing of the trial that spawned sub-agents."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SUBAGENT_SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        context = AgentContext()
        CodexAgent(
            logs_dir=Path(tmp), model_name="openai/example/glm-5.3-flash"
        ).populate_context_post_run(context)
        path = Path(tmp) / spans.TRAJECTORY_FILE
        return json.loads(path.read_text(encoding="utf-8")), context


def _subagents() -> list[str]:
    """The two sub-agents go into the parent's `subagent_trajectories`, the spawning `spawn_agent`
    results point to their `trajectory_id`, and each turn sits under the `spawn_agent` tool span
    that spawned it (`spans.from_atif`)."""
    trajectory, context = _with_subagents()
    failures = []
    try:
        Trajectory.model_validate(trajectory)
    except ValueError as exc:
        failures.append(f"하위 에이전트를 실은 ATIF 가 harbor 검증을 통과하지 못한다: {exc}")
    subs = [sub.get("trajectory_id") for sub in trajectory.get("subagent_trajectories") or []]
    if trajectory.get("session_id") != PARENT or subs != list(CHILDREN.values()):
        failures.append(f"부모 {trajectory.get('session_id')!r} 아래 하위 에이전트가 {subs!r} 다")
    refs = {
        result.get("source_call_id"): [ref.get("trajectory_id") for ref in result[key]]
        for step in trajectory["steps"]
        for result in (step.get("observation") or {}).get("results") or []
        for key in ["subagent_trajectory_ref"]
        if key in result
    }
    if refs != {call_id: [thread] for call_id, thread in CHILDREN.items()}:
        failures.append(f"spawn_agent 결과의 ref 가 {refs!r} 다")
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    calls = {
        row["span_id"]: json.loads(row["attrs"]).get("tool_call_id")
        for row in rows
        if row["type"] == "tool"
    }
    under = [calls.get(row["parent_span_id"]) for row in rows if row["type"] == "turn"]
    if under != [None, *CHILDREN]:
        failures.append(f"turn 이 선 tool span 의 호출 id 가 {under!r} 다 ({list(CHILDREN)!r})")
    got = (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens)
    final = trajectory.get("final_metrics") or {}
    folded = (
        final.get("total_prompt_tokens"),
        final.get("total_cached_tokens"),
        final.get("total_completion_tokens"),
    )
    if got != SUBAGENT_TOKENS or folded != SUBAGENT_TOKENS:
        failures.append(f"context 토큰이 {got!r}, 뿌리 합계가 {folded!r} 다 ({SUBAGENT_TOKENS!r})")
    return failures


def _reasoning_tokens() -> list[str]:
    """On every parent and sub-agent llm span, the reasoning tokens upstream wrote to
    `reasoning_output_tokens` go into `completion_tokens_details`. Calls without reasoning get 0."""
    trajectory, _ = _with_subagents()
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    by_turn: dict[str, list] = {row["span_id"]: [] for row in rows if row["type"] == "turn"}
    # Each llm sits under its agent step's step span, which sits under the turn.
    turn_of = {row["span_id"]: row["parent_span_id"] for row in rows if row["type"] == "step"}
    for row in rows:
        if row["type"] == "llm":
            raw = json.loads(row["attrs"]).get("usage_raw") or {}
            by_turn[turn_of[row["parent_span_id"]]].append(
                (raw.get("completion_tokens_details") or {}).get("reasoning_tokens")
            )
    got = tuple(sum(value or 0 for value in values) for values in by_turn.values())
    missing = sum(value is None for values in by_turn.values() for value in values)
    if got != SUBAGENT_REASONING or missing:
        return [
            f"trajectory 마다 llm span 의 추론 토큰 합이 {got!r} 이고 빈 span 이 {missing}개다 "
            f"({SUBAGENT_REASONING!r})"
        ]
    return []


def _subagent_requests() -> list[str]:
    """Parent llm spans carry the parent's lines that sent `multi_agent_v1`, and sub-agent llm spans
    carry their own lines without it. Every step that called a tool gets a line."""
    trajectory, _ = _with_subagents()
    failures = []
    for label, owner, sent in (
        ("부모", trajectory, True),
        *(("하위 에이전트", sub, False) for sub in trajectory.get("subagent_trajectories") or []),
    ):
        for step in owner["steps"]:
            if step.get("source") != "agent" or not step.get("tool_calls"):
                continue
            tools = ((step.get("extra") or {}).get("studio") or {}).get("request_tools")
            if not tools or ("multi_agent_v1" in tools) != sent:
                failures.append(f"{label} 스텝 {step['step_id']} 의 request_tools 가 {tools!r} 다")
    return failures


def _subagent_definitions() -> list[str]:
    """Tool definitions also come from that thread's lines: the parent's have `multi_agent_v1`
    and the sub-agents' do not. The sample's nameless `web_search` is removed first."""

    def without_search(logs_dir: Path) -> None:
        path = logs_dir / codex_agent.REQUEST_TOOLS_FILE
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for line in lines:
            line["tools"] = [name for name in line["tools"] if name != "web_search"]
            if "definitions" in line:
                line["definitions"] = [d for d in line["definitions"] if d.get("name")]
        path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")

    def names(trajectory: dict) -> list[str]:
        defined = (trajectory.get("agent") or {}).get("tool_definitions") or []
        return [definition["function"]["name"] for definition in defined]

    trajectory, _ = _with_subagents(without_search)
    failures = []
    if "multi_agent_v1" not in names(trajectory):
        failures.append(f"부모의 세션 정의가 {names(trajectory)!r} 다")
    changed = [
        step["step_id"]
        for step in trajectory["steps"]
        if spans.EXTRA_TOOL_DEFINITIONS in ((step.get("extra") or {}).get("studio") or {})
    ]
    if changed:
        failures.append(f"정의가 그대로인 부모 스텝 {changed!r} 에 바뀐 정의가 실린다")
    for sub in trajectory.get("subagent_trajectories") or []:
        if not names(sub) or "multi_agent_v1" in names(sub):
            failures.append(f"하위 에이전트의 세션 정의가 {names(sub)!r} 다")
    return failures


def _string_subagent() -> list[str]:
    """A sub-agent whose `source.subagent` is a string (`compact` and so on) is a sub-agent too.
    The parent rollout stays the trajectory even when the sub-agent's name is larger, and the
    sub-agent rollout, with no spawning call, is nested under the root without a ref."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        sample = next(Path(tmp).glob("sessions/**/*.jsonl"))
        events = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]
        parent = ""
        for event in events:
            if event.get("type") == SESSION_META:
                parent = event["payload"]["id"]
                event["payload"]["id"] = SPAWNED
                event["payload"]["source"] = {"subagent": "compact"}
        later = sample.with_name(f"rollout-2026-09-30T23-59-59-{SPAWNED}.jsonl")
        later.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            AgentContext()
        )
        path = Path(tmp) / spans.TRAJECTORY_FILE
        trajectory = json.loads(path.read_text(encoding="utf-8"))
    nested = [sub.get("trajectory_id") for sub in trajectory.get("subagent_trajectories") or []]
    if trajectory.get("session_id") != parent or nested != [SPAWNED]:
        return [
            f"글자 source.subagent 가 있으면 trajectory 가 {trajectory.get('session_id')!r}, "
            f"하위 에이전트가 {nested!r} 다"
        ]
    return []


def _other_session_not_nested() -> list[str]:
    """A rollout that is not a sub-agent (an earlier exec session) is not nested as one."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        sample = next(Path(tmp).glob("sessions/**/*.jsonl"))
        events = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]
        for event in events:
            if event.get("type") == SESSION_META:
                event["payload"]["id"] = SPAWNED
        older = sample.with_name(f"rollout-2026-09-30T00-00-00-{SPAWNED}.jsonl")
        older.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            AgentContext()
        )
        path = Path(tmp) / spans.TRAJECTORY_FILE
        trajectory = json.loads(path.read_text(encoding="utf-8"))
    nested = [sub.get("trajectory_id") for sub in trajectory.get("subagent_trajectories") or []]
    if nested:
        return [f"하위 에이전트가 아닌 rollout 이 하위 에이전트 {nested!r} 로 실린다"]
    return []


def _nested_parent() -> list[str]:
    """A sub-agent spawned by a sub-agent is nested under that sub-agent; checked by making the
    first the second's parent. A ref on a call the parent made does not point to a trajectory that
    is not directly under the parent."""
    first, second = CHILDREN.values()

    def reparent(logs_dir: Path) -> None:
        rollout = next(logs_dir.glob(f"sessions/**/*{second}.jsonl"))
        events = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
        for event in events:
            if event.get("type") == SESSION_META:
                spawn = event["payload"]["source"]["subagent"]["thread_spawn"]
                spawn["parent_thread_id"] = first
        rollout.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")

    trajectory, _ = _with_subagents(reparent)
    tree = {
        sub.get("trajectory_id"): [
            nested.get("trajectory_id") for nested in sub.get("subagent_trajectories") or []
        ]
        for sub in trajectory.get("subagent_trajectories") or []
    }
    refs = [
        ref.get("trajectory_id")
        for step in trajectory["steps"]
        for result in (step.get("observation") or {}).get("results") or []
        for ref in result.get("subagent_trajectory_ref") or []
    ]
    if tree != {first: [second]} or refs != [first]:
        return [f"하위 에이전트의 하위 에이전트가 {tree!r}, 부모의 ref 가 {refs!r} 로 실린다"]
    return []


def _tool_oks(edit=None) -> tuple[Counter, AgentContext]:
    """`ok` distribution of tool spans after the adapter's post-run processing, and the context."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        context = AgentContext()
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            context
        )
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    return Counter(row["ok"] for row in rows if row["type"] == "tool"), context


def _wrapped(response_id: str) -> str:
    """A Responses API id as LiteLLM 1.105.1 wraps it (`_build_responses_api_response_id`)."""
    inner = f"litellm:custom_llm_provider:hosted_vllm;model_id:m1;response_id:{response_id}"
    return "resp_" + base64.b64encode(inner.encode()).decode()


def _call_windows() -> list[str]:
    """An llm span is its call's window: from the `token_count` that closed the previous call (the
    last user message for the first call) to that call's `token_usage_record` time."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            AgentContext()
        )
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    got = [(row["start"], row["end"]) for row in rows if row["type"] == "llm"][:3]

    def at(clock: str) -> float:
        return datetime.fromisoformat(f"2026-09-30T01:{clock}+00:00").timestamp()

    wanted = [
        (at("48:51.977"), at("48:53.170")),
        (at("48:53.212"), at("49:13.638")),
        (at("49:13.988"), at("49:48.842")),
    ]
    if got != wanted:
        return [f"llm span 구간이 {got!r} 다 ({wanted!r})"]
    # Tools keep the step's window, or they would start before the call ends.
    agents = [s for s in trajectory["steps"] if s.get("source") == "agent"]
    first = next(index for index, row in enumerate(rows) if row["type"] == "llm")
    tools = []
    for row in rows[first + 1 :]:
        if row["type"] != "tool":
            break
        tools.append(row["start"])
    if not tools or set(tools) != {spans.epoch(agents[0]["timestamp"])}:
        return [f"첫 스텝의 tool span 시작이 스텝 시각이 아니다: {tools!r}"]
    return []


def _call_boundaries() -> list[str]:
    """Boundary rules of `_calls`. Without `token_usage_record` the last output item is the end, and
    with it later output items do not move the end. A user message interjected after output starts
    does not move the start."""

    def at(seconds: float) -> str:
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat()

    def item(seconds: float, **payload) -> dict:
        return {"timestamp": at(seconds), "type": "response_item", "payload": payload}

    def count(seconds: float) -> dict:
        return {"timestamp": at(seconds), "type": "event_msg", "payload": {"type": "token_count"}}

    events = [
        item(1.0, type="message", role="user"),
        item(10.0, type="message", role="assistant"),
        item(12.0, type="function_call", call_id="c1"),
        count(13.0),
        item(20.0, type="message", role="assistant"),
        item(21.0, type="message", role="user"),
        {"timestamp": at(22.0), "type": TOKEN_USAGE_RECORD, "payload": {"response_id": "r2"}},
        item(22.5, type="function_call", call_id="c2"),
        count(23.0),
    ]
    got = [call["window"] for call in _calls(events)]
    if got != [(1.0, 12.0), (13.0, 22.0)]:
        return [f"호출 경계가 다르다: {got!r}"]
    return []


def _reasoning() -> list[str]:
    """Per-call reasoning. Only `reasoning_text` within that call is joined; reasoning of calls that
    did not become steps and unreadable `encrypted_content` are not recorded. In the sample it
    becomes the llm span reasoning."""
    failures = []

    def thought(*texts: str, encrypted: str | None = None) -> dict:
        content = [{"type": "reasoning_text", "text": text} for text in texts] or None
        payload = {"type": "reasoning", "summary": [], "content": content}
        payload["encrypted_content"] = encrypted
        return {"type": "response_item", "payload": payload}

    def output(call_id: str) -> dict:
        return {"type": "response_item", "payload": {"type": "function_call", "call_id": call_id}}

    count = {"type": "event_msg", "payload": {"type": "token_count"}}
    events = [
        thought("first", "second"),
        output("c1"),
        count,
        thought("no output"),
        count,
        thought(encrypted="gAAAA"),
        output("c2"),
        count,
        thought("third"),
        output("c3"),
        count,
    ]
    got = [call["reasoning"] for call in _calls(events)]
    if got != ["first\nsecond", None, "third"]:
        failures.append(f"호출마다의 추론이 {got!r} 다")

    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            AgentContext()
        )
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        rollout = next(Path(tmp).glob("sessions/**/*.jsonl"))
        sent = [
            part["text"]
            for line in rollout.read_text(encoding="utf-8").splitlines()
            for event in [json.loads(line)]
            if event.get("type") == "response_item" and event["payload"].get("type") == "reasoning"
            for part in event["payload"].get("content") or []
        ]
    shown = [
        output["reasoning"]
        for row in spans.from_atif(trajectory, TRACE, floor=0.0)
        if row["type"] == "llm"
        for output in [json.loads(row["output"] or "null")]
        if isinstance(output, dict)
    ]
    if not sent or shown != sent:
        failures.append(f"샘플 llm span 의 추론이 rollout 과 다르다: {len(shown)}/{len(sent)}건")
    return failures


def _response_ids() -> list[str]:
    """Edits the sample rollout's `token_usage_record` to check the response id on each llm span."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        rollout = next(Path(tmp).glob("sessions/**/*.jsonl"))
        events = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
        records = [e for e in events if e.get("type") == TOKEN_USAGE_RECORD]
        for index, record in enumerate(records):
            record["payload"]["response_id"] = _wrapped(f"resp_{index:016x}")
        # An unwrapped id is kept as is, and calls missing the record stay empty.
        records[1]["payload"]["response_id"] = "chatcmpl-raw"
        events.remove(records[2])
        rollout.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
        CodexAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2").populate_context_post_run(
            AgentContext()
        )
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    got = [
        json.loads(row["attrs"]).get(spans.EXTRA_RESPONSE_ID)
        for row in spans.from_atif(trajectory, TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    expected = [f"resp_{index:016x}" for index in range(len(records))]
    expected[1], expected[2] = "chatcmpl-raw", None
    if got != expected:
        return [f"llm span 의 응답 id 가 {got!r} 다 ({expected!r})"]
    return []


def _fill_tokens(self, context: AgentContext) -> None:
    context.n_input_tokens = 123


def main() -> int:
    failures = []
    for model_name, expected in [
        ("litellm/z-ai/glm-5.2", "z-ai/glm-5.2"),
        ("openai/gpt-5", "gpt-5"),
    ]:
        got = _model_flag(model_name)
        if got != expected:
            failures.append(f"{model_name!r} 가 --model {got!r} 로 나간다 ({expected!r} 여야 한다)")
    failures.extend(_preflight())

    for label, edit, expected in (
        ("샘플", None, Counter({True: 11})),
        ("종료 코드 1 과 빈 종료 코드", _edited_rollout, Counter({True: 9, False: 1, None: 1})),
    ):
        oks, _ = _tool_oks(edit)
        if oks != expected:
            failures.append(f"{label}의 tool span ok 분포가 {dict(oks)!r} 다 ({dict(expected)!r})")

    failures.extend(_response_ids())
    failures.extend(_call_windows())
    failures.extend(_call_boundaries())
    failures.extend(_reasoning())
    failures.extend(_main_rollout_chosen())
    failures.extend(_subagents())
    failures.extend(_reasoning_tokens())
    failures.extend(_subagent_requests())
    failures.extend(_subagent_definitions())
    failures.extend(_nested_parent())
    failures.extend(_other_session_not_nested())
    failures.extend(_string_subagent())

    with (
        mock.patch.object(Codex, "populate_context_post_run", _fill_tokens),
        mock.patch.object(CodexAgent, "_oks", side_effect=ValueError("boom")),
    ):
        _, context = _tool_oks()
    if context.n_input_tokens != 123:
        failures.append(f"보정이 실패하면 상류의 토큰이 {context.n_input_tokens!r} 로 바뀐다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 슬러그만 뗀 모델 id 전달, LiteLLM 이 아는 슬러그는 상류와 같음, studio kwargs 의 "
        "preflight 통과, 종료 코드의 tool ok, "
        "감싼 응답 id 풀기, 호출 구간, 호출마다의 추론, 보정 실패 뒤 토큰 유지, "
        "하위 에이전트 rollout 대신 부모 rollout, 하위 에이전트의 subagent_trajectories 와 ref, "
        "하위 에이전트 토큰 합계, 호출마다의 추론 토큰, thread 별 request_tools 와 정의, "
        "하위 에이전트의 하위 에이전트, "
        "하위 에이전트가 아닌 rollout 제외, 글자 source.subagent"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
