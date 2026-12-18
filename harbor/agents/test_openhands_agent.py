#!/usr/bin/env python3
"""Offline regression tests for OpenHandsAgent's tool success correction.

The sample (`samples/openhands/agent/`) is one real trial's ATIF and event log. It has no
completion logs, so `_completions` builds them from the event log's response ids.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_openhands_agent.py
"""

import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from harbor.agents.installed.openhands import OpenHands  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402

from agents import atif_dump, openhands_agent  # noqa: E402
from agents.openhands_agent import (  # noqa: E402
    COMPLETIONS_DIR,
    ERROR_OBSERVATION,
    EVENTS_FILE,
    OpenHandsAgent,
)
from studio.fork.harnesses import request_messages  # noqa: E402

SAMPLE = HERE.parent / "samples" / "openhands" / "agent"
TRACE = "0" * 32


def _edited_events(logs_dir: Path) -> None:
    """Sets the first successful `run`'s exit code to 1, removes `success` from `run_ipython`, and
    turns the first `edit` into an `error` observation."""
    path = logs_dir / EVENTS_FILE
    events = json.loads(path.read_text(encoding="utf-8"))
    run = next(e for e in events if e.get("observation") == "run" and e.get("success") is True)
    run["extras"]["metadata"]["exit_code"] = 1
    del next(e for e in events if e.get("observation") == "run_ipython")["success"]
    next(e for e in events if e.get("observation") == "edit")["observation"] = ERROR_OBSERVATION
    path.write_text(json.dumps(events), encoding="utf-8")


def _tool_oks(edit=None) -> tuple[Counter, AgentContext]:
    """(name, `ok`) distribution of tool spans after the adapter's post-run step, and context."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        context = AgentContext()
        agent = OpenHandsAgent(logs_dir=Path(tmp), model_name="openrouter/upstage/solar-pro4")
        agent.populate_context_post_run(context)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    return Counter((row["name"], row["ok"]) for row in rows if row["type"] == "tool"), context


def _completions(logs_dir: Path) -> dict[str, list[str] | None]:
    """Writes one completion log per response in the event log and returns the names sent per id.

    The first response is sent without tools (None) and the last writes no log.
    """
    events = json.loads((logs_dir / EVENTS_FILE).read_text(encoding="utf-8"))
    order: list[str] = []
    for event in events:
        response = ((event.get("tool_call_metadata") or {}).get("model_response") or {}).get("id")
        if response and response not in order:
            order.append(response)
    folder = logs_dir / COMPLETIONS_DIR
    folder.mkdir()
    sent: dict[str, list[str] | None] = {}
    for index, response in enumerate(order[:-1]):
        names = None if index == 0 else ["execute_bash", f"tool_{index}"]
        kwargs = {} if names is None else {"tools": [{"function": {"name": n}} for n in names]}
        completion = {"kwargs": kwargs, "response": {"id": response}}
        (folder / f"m-{index}.json").write_text(json.dumps(completion), encoding="utf-8")
        sent[response] = names
    return sent


def _requested() -> list[str]:
    """The tools on each sample agent step match the completion log of the response behind it, and
    the response id is that response's. Response ids are set even without a completion log."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        sent = _completions(Path(tmp))
        agent = OpenHandsAgent(logs_dir=Path(tmp), model_name="openrouter/upstage/solar-pro4")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        events = json.loads((Path(tmp) / EVENTS_FILE).read_text(encoding="utf-8"))
    responses = {
        e["tool_call_metadata"]["tool_call_id"]: e["tool_call_metadata"]["model_response"]["id"]
        for e in events
        if (e.get("tool_call_metadata") or {}).get("model_response")
    }
    steps = [s for s in trajectory["steps"] if s.get("source") == "agent"]
    keys = (spans.EXTRA_REQUEST_TOOL_FORMAT, spans.EXTRA_REQUEST_TOOLS, spans.EXTRA_RESPONSE_ID)
    rows = [
        {k: v for k, v in json.loads(row["attrs"]).items() if k in keys}
        for row in spans.from_atif(trajectory, TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    failures = []
    seen = Counter()
    for step, attrs in zip(steps, rows, strict=True):
        found = {responses.get(c["tool_call_id"]) for c in step.get("tool_calls") or []}
        response = found.pop() if len(found) == 1 else None
        if response not in sent:
            expected = {}
        elif sent[response] is None:
            expected = {"request_tool_format": "text"}
        else:
            expected = {"request_tool_format": "native", "request_tools": sent[response]}
        seen[expected.get("request_tool_format", "none")] += 1
        if response is not None:
            expected["response_id"] = response
        if attrs != expected:
            failures.append(f"스텝 {step['step_id']} 의 tools 가 {attrs!r} 다 ({expected!r})")
    if set(seen) != {"native", "text", "none"}:
        failures.append(f"샘플이 세 경우를 다 갖지 않는다: {dict(seen)!r}")
    return failures


def _inputs() -> list[str]:
    """Each step carries the messages its response's completion log sent, and Trace joining with the
    previous span gives all of them, even with condenser summary logs in between."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        _completions(Path(tmp))
        folder = Path(tmp) / COMPLETIONS_DIR
        base = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
        wanted: dict[str, list] = {}
        for index, path in enumerate(sorted(folder.glob("m-*.json"))):
            completion = json.loads(path.read_text(encoding="utf-8"))
            messages = base + [
                message
                for turn in range(index)
                for message in (
                    {"role": "assistant", "content": f"r{turn}"},
                    {"role": "tool", "content": f"o{turn}", "tool_call_id": f"c{turn}"},
                )
            ]
            completion["messages"] = messages
            path.write_text(json.dumps(completion), encoding="utf-8")
            wanted[completion["response"]["id"]] = request_messages.chat_messages(messages)
        condensed = {
            "kwargs": {},
            "messages": [*base, {"role": "user", "content": "summarize"}],
            "response": {"id": "condenser-1"},
        }
        (folder / "m-1a.json").write_text(json.dumps(condensed), encoding="utf-8")
        agent = OpenHandsAgent(logs_dir=Path(tmp), model_name="openrouter/upstage/solar-pro4")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = [row for row in spans.from_atif(trajectory, TRACE, floor=0.0) if row["type"] == "llm"]
    whole: dict[str, list | None] = {}
    checked = 0
    failures = []
    for row in rows:
        attrs = json.loads(row["attrs"])
        sent = json.loads(row["input"]) if row["input"] else None
        prefix = attrs.get(spans.INPUT_PREFIX_SPAN_ID)
        if sent is not None and prefix is not None:
            sent = None if whole.get(prefix) is None else whole[prefix] + sent
        whole[row["span_id"]] = sent
        response = attrs.get(spans.EXTRA_RESPONSE_ID)
        if response in wanted:
            checked += 1
            if sent != wanted[response]:
                failures.append(f"응답 {response} 의 스텝에서 이은 messages 가 보낸 것과 다르다")
    if checked < 3:
        failures.append(f"messages 를 견준 스텝이 {checked} 개뿐이다")
    return failures


def _split_inputs() -> list[str]:
    """A step split later from one response adds no new messages. A step after one with an unknown
    request carries everything."""
    user = {"role": "user", "content": "task"}
    call = {"role": "assistant", "content": "r"}
    result = {"role": "tool", "content": "o", "tool_call_id": "c1"}
    steps = [
        {"source": "agent", "tool_calls": [{"tool_call_id": "c1"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c2"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c3"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c4"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c5"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c6"}]},
        {"source": "agent", "tool_calls": [{"tool_call_id": "c7"}]},
    ]
    # c6 is a step with an unknown response id.
    responses = {"c1": "r1", "c2": "r1", "c3": "r2", "c4": "r3", "c5": "r4", "c7": "r5"}
    requests = {
        "r1": {atif_dump.SENT: [user]},
        "r2": {atif_dump.SENT: [user, call, result]},
        "r4": {atif_dump.SENT: [user, call, result, call, result]},
        "r5": {atif_dump.SENT: [user, call, result, call, result, call, result]},
    }
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        written = atif_dump.with_requested(path, responses, requests) or {"steps": []}
    got = [
        (
            ((s.get("extra") or {}).get("studio") or {}).get(spans.EXTRA_INPUT),
            ((s.get("extra") or {}).get("studio") or {}).get(spans.EXTRA_INPUT_CONTINUES),
        )
        for s in written["steps"]
    ]
    wanted = [
        ([user], False),
        ([], True),
        ([call, result], True),
        (None, None),
        ([user, call, result, call, result], False),
        (None, None),
        ([user, call, result, call, result, call, result], False),
    ]
    return [] if got == wanted else [f"나뉜 스텝과 요청 없는 스텝 다음의 messages 가 {got!r} 다"]


def _malformed_tools() -> list[str]:
    """Logs whose `tools` is not a list are skipped; only an empty list means "no tools sent"."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, tools in {"none": None, "dict": {}, "empty": [], "bad": [{"x": 1}]}.items():
            completion = {"kwargs": {"tools": tools}, "response": {"id": name}}
            (Path(tmp) / f"{name}.json").write_text(json.dumps(completion), encoding="utf-8")
        found = openhands_agent._requests(Path(tmp))
    expected = {"empty": {"request_tool_format": "native", "request_tools": []}}
    if found != expected:
        return [f"모양이 맞지 않는 tools 의 처리가 다르다: {found!r}"]

    # An unhashable call id empties only that step, as does one whose calls span two responses.
    text = {"request_tool_format": "text"}
    steps = [
        {"step_id": 1, "source": "agent", "tool_calls": [{"tool_call_id": ["x"]}]},
        {"step_id": 2, "source": "agent", "tool_calls": [{"tool_call_id": "c2"}]},
        {
            "step_id": 3,
            "source": "agent",
            "tool_calls": [{"tool_call_id": "c3a"}, {"tool_call_id": "c3b"}],
        },
    ]
    responses = {"c2": "r2", "c3a": "r3a", "c3b": "r3b"}
    requests = {"r2": expected["empty"], "r3a": expected["empty"], "r3b": text}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        written = atif_dump.with_requested(path, responses, requests)
    got = [(s.get("extra") or {}).get("studio") for s in (written or {}).get("steps", [])]
    if got != [None, {"response_id": "r2", **expected["empty"]}, None]:
        return [f"해시할 수 없는 호출 id 나 둘로 갈린 응답의 처리가 다르다: {got!r}"]
    return []


def _shared_call_id() -> list[str]:
    """A tool call id that appears in different responses is dropped from the pairing."""

    def event(call_id: str, response_id: str) -> dict:
        return {
            "tool_call_metadata": {"tool_call_id": call_id, "model_response": {"id": response_id}}
        }

    events = [event("c1", "r1"), event("c1", "r1"), event("c2", "r2"), event("c1", "r3")]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / EVENTS_FILE
        path.write_text(json.dumps(events), encoding="utf-8")
        found = openhands_agent._responses(path)
    if found != {"c2": "r2"}:
        return [f"겹친 호출 id 의 처리가 다르다: {found!r}"]
    return []


def _fill_tokens(self, context: AgentContext) -> None:
    context.n_input_tokens = 123


def _reply_without_tools() -> list[str]:
    """A step that called no tool gets the id of the response with the same text.

    Text found in two responses is ambiguous, so both steps stay empty.
    """

    def completion(response_id: str, content: str, calls: list | None = None) -> dict:
        message = {"content": content, "tool_calls": calls}
        response = {"id": response_id, "choices": [{"message": message}]}
        return {"kwargs": {"tools": []}, "response": response}

    logs = {
        "a": completion("r1", "Done!"),
        "b": completion("r2", "again"),
        "c": completion("r3", "again"),
        "d": completion("r4", "edit", [{"id": "c4"}]),
        "e": completion("r5", "later"),
    }
    steps = [
        {"step_id": 1, "source": "agent", "message": "Done!"},
        {"step_id": 2, "source": "agent", "message": "again"},
        {
            "step_id": 3,
            "source": "agent",
            "message": "Done!",
            "tool_calls": [{"tool_call_id": "c4"}],
        },
        {"step_id": 4, "source": "agent", "message": "later"},
        {"step_id": 5, "source": "agent", "message": "later"},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        for name, log in logs.items():
            (Path(tmp) / f"{name}.json").write_text(json.dumps(log), encoding="utf-8")
        replies = openhands_agent._replies(Path(tmp))
        path = Path(tmp) / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        written = atif_dump.with_requested(path, {"c4": "r4"}, {}, replies)
    got = [
        ((s.get("extra") or {}).get("studio") or {}).get("response_id")
        for s in (written or {}).get("steps", [])
    ]
    if got != ["r1", None, "r4", None, None]:
        return [f"tool 을 부르지 않은 스텝의 응답 id 가 다르다: {got!r}"]
    return []


def _reasoning() -> list[str]:
    """A response's reasoning goes only on the first step joined to that response.

    Reasoning upstream filled is not overwritten.
    """
    failures = []

    def completion(response_id: str, content: str, reasoning: str, calls=None) -> dict:
        message = {"content": content, "tool_calls": calls, "reasoning_content": reasoning}
        return {"kwargs": {}, "response": {"id": response_id, "choices": [{"message": message}]}}

    logs = {
        "a": completion("r1", "", "plan", [{"id": "c1a"}, {"id": "c1b"}]),
        "b": completion("r2", "", "", [{"id": "c2"}]),
        "c": completion("r3", "Done!", "wrap up"),
        "d": completion("r4", "again", "first again"),
        "e": completion("r5", "again", "second again"),
        "f": completion("r6", "", "not upstream", [{"id": "c6"}]),
    }
    steps = [
        {"step_id": 1, "source": "agent", "tool_calls": [{"tool_call_id": "c1a"}]},
        {"step_id": 2, "source": "agent", "tool_calls": [{"tool_call_id": "c1b"}]},
        {"step_id": 3, "source": "agent", "tool_calls": [{"tool_call_id": "c2"}]},
        {"step_id": 4, "source": "agent", "message": "Done!"},
        {"step_id": 5, "source": "agent", "message": "again"},
        {"step_id": 6, "source": "agent", "message": "again"},
        {
            "step_id": 7,
            "source": "agent",
            "reasoning_content": "upstream",
            "tool_calls": [{"tool_call_id": "c6"}],
        },
    ]
    responses = {"c1a": "r1", "c1b": "r1", "c2": "r2", "c6": "r6"}
    with tempfile.TemporaryDirectory() as tmp:
        for name, log in logs.items():
            (Path(tmp) / f"{name}.json").write_text(json.dumps(log), encoding="utf-8")
        reasonings = openhands_agent._reasonings(Path(tmp))
        replies = openhands_agent._replies(Path(tmp))
        path = Path(tmp) / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        written = atif_dump.with_requested(path, responses, {}, replies, reasonings)
    got = [s.get("reasoning_content") for s in (written or {}).get("steps", [])]
    if got != ["plan", None, None, "wrap up", None, None, "upstream"]:
        failures.append(f"응답의 추론이 실린 스텝이 다르다: {got!r}")

    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        sent = _completions(Path(tmp))
        response = list(sent)[1]
        log = next(Path(tmp, COMPLETIONS_DIR).glob("m-1.json"))
        written_log = json.loads(log.read_text(encoding="utf-8"))
        written_log["response"]["choices"] = [{"message": {"reasoning_content": "think"}}]
        log.write_text(json.dumps(written_log), encoding="utf-8")
        agent = OpenHandsAgent(logs_dir=Path(tmp), model_name="openrouter/upstage/solar-pro4")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    shown = [
        (json.loads(row["attrs"]).get(spans.EXTRA_RESPONSE_ID), output["reasoning"])
        for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
        if row["type"] == "llm"
        for output in [json.loads(row["output"] or "null")]
        if isinstance(output, dict)
    ]
    if shown != [(response, "think")]:
        failures.append(f"샘플 llm span 의 추론이 completion 로그와 다르다: {shown!r}")
    return failures


def _call_windows() -> list[str]:
    """An llm span is its call's window, from the event before the response to its first event.

    Upstream's step time is the action time, which would shift every call by one.
    """
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        agent = OpenHandsAgent(logs_dir=Path(tmp), model_name="openrouter/upstage/solar-pro4")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = [row for row in spans.from_atif(trajectory, TRACE, floor=0.0) if row["type"] == "llm"]

    def at(clock: str) -> float:
        return datetime.fromisoformat(f"2026-09-28T05:{clock}").timestamp()

    wanted = {
        0: (at("41:02.309812"), at("41:04.265827")),
        1: (at("41:04.306618"), at("41:05.382614")),
        len(rows) - 1: (at("48:06.270486"), at("48:12.075896")),
    }
    got = {index: (rows[index]["start"], rows[index]["end"]) for index in wanted}
    if got != wanted:
        return [f"llm span 구간이 {got!r} 다 ({wanted!r})"]
    return []


def main() -> int:
    failures = []

    # `run` 49 (exit 0 for 41, 1 for 7, 127 for 1), `run_ipython` 1 (success), `edit` 8 and
    # `read` 5 (no exit code), `finish` empty.
    bash, ipython, editor = "execute_bash", "execute_ipython_cell", "str_replace_editor"
    sample = Counter({(bash, True): 41, (bash, False): 8, (ipython, True): 1})
    sample += Counter({(editor, None): 13, ("finish", None): 1})
    edited = sample - Counter({(bash, True): 1, (ipython, True): 1, (editor, None): 1})
    edited += Counter({(bash, False): 1, (ipython, None): 1, (editor, False): 1})
    for label, edit, expected in (("샘플", None, sample), ("고친 샘플", _edited_events, edited)):
        oks, _ = _tool_oks(edit)
        if oks != expected:
            failures.append(f"{label}의 tool span ok 분포가 {dict(oks)!r} 다 ({dict(expected)!r})")

    with (
        mock.patch.object(OpenHands, "populate_context_post_run", _fill_tokens),
        mock.patch.object(openhands_agent, "_oks", side_effect=ValueError("boom")),
    ):
        _, context = _tool_oks()
    if context.n_input_tokens != 123:
        failures.append(f"보정이 실패하면 상류의 토큰이 {context.n_input_tokens!r} 로 바뀐다")
    failures.extend(_requested())
    failures.extend(_malformed_tools())
    failures.extend(_shared_call_id())
    failures.extend(_reply_without_tools())
    failures.extend(_call_windows())
    failures.extend(_reasoning())
    failures.extend(_inputs())
    failures.extend(_split_inputs())

    for line in failures:
        print(f"FAIL: {line}")
    if not failures:
        print(
            "OK: 종료 코드 우선의 tool ok, success 와 빈 값, 보정 실패 뒤 토큰 유지, "
            "completion 로그의 호출별 tools 와 응답 id, 겹친 호출 id 빼기, "
            "tool 없는 응답의 본문 짝, 호출 구간, 응답마다 한 번의 추론"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    os.chdir(HERE.parent)
    sys.exit(main())
