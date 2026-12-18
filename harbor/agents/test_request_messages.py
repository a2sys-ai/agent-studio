#!/usr/bin/env python3
"""Offline regression tests for putting the messages a model call sent on llm spans.

The rules exist in Python, JS (`messages.mjs`) and the hermes plugin, and must give the same
value. The JS checks run with node; without node only those checks are a SKIP.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_request_messages.py
"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402

from agents import atif_dump  # noqa: E402
from studio.fork.harnesses import request_messages  # noqa: E402

MESSAGES = HERE / "request_tools" / "messages.mjs"
HERMES = HERE / "hermes_request_tools" / "__init__.py"

CHAT = [
    {"role": "system", "content": "s", "name": "ignored"},
    {"role": "user", "content": [{"type": "text", "text": "task"}]},
    {
        "role": "assistant",
        "content": None,
        "reasoning_content": "think",
        "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "run", "arguments": {"a": 1}}},
            {"id": "c2", "function": {"name": "run", "arguments": '{"b": 2}'}},
        ],
        "refusal": None,
    },
    {"role": "tool", "content": "ok", "tool_call_id": "c1"},
    {"role": "assistant", "content": "done", "reasoning": "fine"},
    {"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
    {
        "role": "user",
        "content": [{"type": "text", "text": "c"}, {"type": "image_url", "image_url": {}}],
    },
]


def _js(function: str, *args) -> object:
    """Calls a `messages.mjs` function with node and returns its result."""
    script = (
        f"import * as m from {json.dumps(MESSAGES.as_uri())};\n"
        "const args = JSON.parse(process.argv[2]);\n"
        f"process.stdout.write(JSON.stringify(m.{function}(...args)));\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        driver = Path(tmp) / "driver.mjs"
        driver.write_text(script)
        ran = subprocess.run(
            ["node", str(driver), json.dumps(list(args))], capture_output=True, text=True
        )
    if ran.returncode != 0:
        raise RuntimeError(f"node 가 {function} 에서 실패했다: {ran.stderr[-2000:]}")
    return json.loads(ran.stdout)


def _hermes():
    spec = importlib.util.spec_from_file_location("hermes_request_tools_under_test", HERMES)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parity(node: bool) -> list[str]:
    failures = []
    python = request_messages.chat_messages(CHAT)
    wanted = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "reasoning": "think",
            "tool_calls": [
                {"id": "c1", "function": {"name": "run", "arguments": '{"a":1}'}},
                {"id": "c2", "function": {"name": "run", "arguments": '{"b": 2}'}},
            ],
        },
        {"role": "tool", "content": "ok", "tool_call_id": "c1"},
        {"role": "assistant", "content": "done", "reasoning": "fine"},
        {"role": "user", "content": "a\n\nb"},
        {
            "role": "user",
            "content": [{"type": "text", "text": "c"}, {"type": "image_url", "image_url": {}}],
        },
    ]
    if python != wanted:
        failures.append(f"Python 이 chat messages 를 {python!r} 로 옮긴다")
    if _hermes()._messages(CHAT) != wanted:
        failures.append("hermes 플러그인이 chat messages 를 Python 과 다르게 옮긴다")
    if request_messages.chat_messages([*CHAT, "broken"]) is not None:
        failures.append("Python 이 메시지가 아닌 항목을 건너뛰고 옮긴다")
    pairs = [
        (None, wanted),
        ([], wanted),
        (wanted[:2], wanted),
        (wanted, wanted),
        (wanted[1:3], wanted),
        (wanted, wanted[:2]),
    ]
    hermes = _hermes()
    for previous, current in pairs:
        got = request_messages.new_messages(previous, current)
        if hermes._new(previous, current) != got:
            failures.append(f"hermes 플러그인의 새 messages 가 Python 과 다르다: {previous!r}")
        if node and tuple(_js("newMessages", previous, current)) != got:
            failures.append(f"JS 의 새 messages 가 Python 과 다르다: {previous!r}")
    if request_messages.new_messages(wanted[:2], wanted) != (wanted[2:], True):
        failures.append("앞 요청을 잇는 요청의 새 messages 가 그 뒤가 아니다")
    if request_messages.new_messages(wanted[1:3], wanted) != (wanted, False):
        failures.append("앞부분이 다른 요청이 전체를 싣지 않는다")
    if node and _js("chatMessages", CHAT) != wanted:
        failures.append("JS 가 chat messages 를 Python 과 다르게 옮긴다")
    return failures


def _provider_shapes() -> list[str]:
    failures = []
    marked = {"type": "ephemeral"}
    anthropic = {
        "system": [{"type": "text", "text": "s", "cache_control": marked}],
        "messages": [
            {"role": "user", "content": "task"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "think", "signature": "x"},
                    {"type": "redacted_thinking", "data": "y"},
                    {"type": "text", "text": "run it"},
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"c": "ls"}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": "a.txt"},
                    {"type": "text", "text": "go on", "cache_control": marked},
                ],
            },
        ],
    }
    wanted = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "content": "run it",
            "reasoning": "think",
            "tool_calls": [{"id": "t1", "function": {"name": "Bash", "arguments": '{"c":"ls"}'}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "a.txt"},
        {"role": "user", "content": "go on"},
    ]
    if _js("anthropicMessages", anthropic) != wanted:
        failures.append(f"Anthropic 요청이 {_js('anthropicMessages', anthropic)!r} 로 옮겨진다")
    # Move `cache_control` to the last message, as a following call does; the marker is ignored.
    following = json.loads(json.dumps(anthropic))
    del following["messages"][2]["content"][1]["cache_control"]
    following["messages"].append(
        {"role": "user", "content": [{"type": "text", "text": "next", "cache_control": marked}]}
    )
    first, second = _js("anthropicMessages", anthropic), _js("anthropicMessages", following)
    if _js("newMessages", first, second) != [[{"role": "user", "content": "next"}], True]:
        failures.append("cache_control 이 옮겨 간 Anthropic 요청이 앞 요청을 잇지 않는다")

    responses = {
        "instructions": "s",
        "input": [
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "task"}],
            },
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "think"}]},
            {
                "type": "reasoning",
                "summary": [],
                "content": [{"type": "reasoning_text", "text": "plan"}],
                "encrypted_content": None,
            },
            {"type": "reasoning", "summary": [], "encrypted_content": "x"},
            {"type": "function_call", "call_id": "c1", "name": "exec", "arguments": '{"c":"ls"}'},
            {"type": "function_call_output", "call_id": "c1", "output": "a.txt"},
            {"type": "web_search_call", "id": "w1", "status": "completed"},
        ],
    }
    wanted = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "reasoning": "think"},
        {"role": "assistant", "reasoning": "plan"},
        {"role": "reasoning", "content": {"type": "reasoning", "summary": []}},
        {
            "role": "assistant",
            "tool_calls": [{"id": "c1", "function": {"name": "exec", "arguments": '{"c":"ls"}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "a.txt"},
        {
            "role": "web_search_call",
            "content": {"type": "web_search_call", "id": "w1", "status": "completed"},
        },
    ]
    if _js("responsesMessages", responses) != wanted:
        failures.append(f"Responses 요청이 {_js('responsesMessages', responses)!r} 로 옮겨진다")

    genai = [
        {"role": "user", "parts": [{"type": "text", "content": "task"}]},
        {
            "role": "assistant",
            "parts": [
                {"type": "reasoning", "content": "think"},
                {"type": "tool_call", "id": "o1", "name": "exec", "arguments": {"c": "ls"}},
            ],
        },
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "o1", "response": "a"}]},
    ]
    wanted = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "reasoning": "think",
            "tool_calls": [{"id": "o1", "function": {"name": "exec", "arguments": '{"c":"ls"}'}}],
        },
        {"role": "tool", "tool_call_id": "o1", "content": "a"},
    ]
    instructions = [{"type": "text", "content": "s"}]
    if _js("genaiMessages", genai, instructions) != wanted:
        failures.append(f"GenAI 메시지가 {_js('genaiMessages', genai, instructions)!r} 로 옮겨진다")
    return failures


def _joined(rows: list[dict]) -> dict[str, list | None]:
    """Full messages each span sent, joining span rows in start order; None when the previous span
    is unknown. Same rule Studio reads with (`PrefixedInputs` in `providers/gcp/span.py`)."""
    whole: dict[str, list | None] = {}
    for row in rows:
        sent = json.loads(row["input"]) if row["input"] else None
        prefix = json.loads(row["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID)
        if sent is not None and prefix is not None:
            sent = None if whole.get(prefix) is None else whole[prefix] + sent
        whole[row["span_id"]] = sent
    return whole


def _called_lines() -> list[str]:
    """Lines the recorder wrote (new messages after the previous line), attached to steps by tool
    call id and joined in Trace, give each step the full messages its call sent."""
    system = {"role": "system", "content": "s"}
    user = {"role": "user", "content": "task"}
    reply = {"role": "assistant", "content": "r"}
    first = [system, user]
    third = [system, user, reply, {"role": "tool", "tool_call_id": "a", "content": "x"}]
    fourth = [*third, reply]
    lines = [
        {"calls": ["a", "b"], "input": first, "input_continues": False},
        {"calls": ["d"], "input": third, "input_continues": False},
        {"calls": ["e"], "input": [reply], "input_continues": True},
        # A line whose previous line is unknown, like one after a failed write; not sent in full.
        {"calls": ["f"], "input": [reply], "input_continues": True, "thread": "other"},
    ]
    steps = [
        {"step_id": 1, "source": "user", "message": "task"},
        {"step_id": 2, "source": "agent", "tool_calls": [{"tool_call_id": "a"}]},
        {"step_id": 3, "source": "agent", "tool_calls": [{"tool_call_id": "b"}]},
        {"step_id": 4, "source": "agent", "tool_calls": [{"tool_call_id": "c"}]},
        {"step_id": 5, "source": "agent", "tool_calls": [{"tool_call_id": "d"}]},
        {"step_id": 6, "source": "agent", "tool_calls": [{"tool_call_id": "e"}]},
        {"step_id": 7, "source": "agent", "tool_calls": [{"tool_call_id": "f"}]},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"agent": {}, "steps": steps}), encoding="utf-8")
        trajectory = atif_dump.with_called_requests(path, lines)
    if trajectory is None:
        return ["기록 줄을 스텝에 싣지 않았다"]
    rows = [r for r in spans.from_atif(trajectory, "t" * 32, floor=0.0) if r["type"] == "llm"]
    whole = _joined(rows)
    got = [whole[row["span_id"]] for row in rows]
    wanted = [first, first, None, third, fourth, None]
    return [] if got == wanted else [f"스텝마다 이은 messages 가 {got!r} 다"]


def main() -> int:
    node = shutil.which("node") is not None
    failures = _parity(node)
    if node:
        failures.extend(_provider_shapes())
    else:
        print("SKIP: node 가 없어 JS 규칙을 돌리지 못했다")
    failures.extend(_called_lines())
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 세 벌 규칙의 같은 값, provider 요청의 모양, 기록 줄을 이은 스텝별 messages, "
        "앞 span 가리키기"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
