#!/usr/bin/env python3
"""Offline test that the official harness adapter fits harbor 0.25.0.

The parity agent file is vendored byte for byte and fixes go in `automationbench_agent.py`, so
this checks the harbor contract that file relies on. Usage is built with litellm's `Usage`, so a
field renamed in litellm fails here.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_automationbench_parity_agent.py
"""

import asyncio
import copy
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from litellm.types.utils import Usage

from agents import atif_dump
from agents import automationbench_parity_agent as parity
from agents.automationbench_agent import (
    AutomationBenchAgent,
    _cache_write_tokens,
    _requested,
)
from studio.fork.harnesses import request_messages

# `adapters/automationbench/automationbench_parity_agent.py` at head
# `c1d9675afe5e4ab9b2763ce887d78de781fed811` of
# https://github.com/harbor-framework/harbor/pull/2236.
UPSTREAM_SHA256 = "3132d10e6af7bd3fba3e95f6fc8496df07b3374f28337f55d096646a38b40943"

MODEL = "litellm_proxy/z-ai/glm-5.2"
TOOL = {
    "type": "function",
    "function": {"name": "gmail_send", "parameters": {"type": "object", "properties": {}}},
}

failures: list[str] = []


class FakeEnvironment:
    """The task container. Records commands the agent runs and returns the CLI's responses."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int | None = None, **_: object) -> ExecResult:
        self.commands.append(command)
        if "describe-tools" in command:
            return ExecResult(stdout=json.dumps([TOOL]), stderr="", return_code=0)
        if "automationbench_steps" in command:
            return ExecResult(stdout=json.dumps({"used": 1}), stderr="", return_code=0)
        return ExecResult(stdout="ok", stderr="", return_code=0)


def _usage(
    prompt: int, completion: int, read: int, write: int, shape: Literal["gateway", "anthropic"]
) -> Usage:
    """Usage exactly as litellm builds it, from a gateway `usage` as received or the cache write
    count of a converted Anthropic response."""
    total = prompt + completion
    if shape == "gateway":
        details = {"cached_tokens": read, "created_cache_tokens": write}
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            prompt_tokens_details=details,
        )
    return Usage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        cache_creation_input_tokens=write,
        cache_read_input_tokens=read,
    )


def _response(
    tool_calls: list[dict] | None,
    prompt: int,
    completion: int,
    *,
    read: int = 0,
    write: int = 0,
    shape: Literal["gateway", "anthropic"] = "gateway",
    response_id: str | None = None,
) -> SimpleNamespace:
    message = {"role": "assistant", "content": "done" if not tool_calls else None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    usage = _usage(prompt, completion, read, write, shape)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage, id=response_id)


RESPONSES = [
    _response(
        [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "gmail_send", "arguments": "{}"},
            }
        ],
        prompt=100,
        completion=10,
        response_id="chatcmpl-1",
    ),
    _response(None, prompt=3100, completion=20, read=2000, write=1000),
]

# Second call in millionths of a dollar: 100 * 3 + 1000 * 3.75 + 2000 * 0.30 + 20 * 15 = 4950.
PRICING = {"input": 3e-6, "cache_write": 3.75e-6, "cache_read": 0.3e-6, "output": 15e-6}
EXPECTED_SECOND_COST = 0.00495


def _unpaired() -> None:
    """Nothing is set when step and call counts differ, and steps of unreadable calls stay empty."""
    if _requested([TOOL, {"type": "function", "function": {}}]) is not None:
        failures.append("이름 없는 tool 이 섞인 호출의 이름을 실었다")
    named = _requested([TOOL])
    steps = [{"step_id": i, "source": "agent", "message": ""} for i in (1, 2)]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "trajectory.json"
        path.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        if atif_dump.with_calls(path, [{"requested": named}] * 3) is not None:
            failures.append("agent step 2개에 호출 3번의 이름을 짝지었다")
        made = atif_dump.with_calls(path, [{"requested": None}, {"requested": named}]) or {
            "steps": []
        }
    got = [(s.get("extra") or {}).get(spans.EXTRA_NAMESPACE) for s in made["steps"]]
    if got != [None, named]:
        failures.append(f"이름을 못 읽은 호출의 step 에 이름이 실렸다: {got}")


def main() -> None:
    _unpaired()

    # An Anthropic response converted by litellm must read to the same values as the gateway's.
    for shape in ("gateway", "anthropic"):
        got = _cache_write_tokens(_response(None, 3100, 20, read=2000, write=1000, shape=shape))
        if got != 1000:
            failures.append(f"{shape} 응답의 캐시 생성 토큰을 읽지 못했다: {got}")

    shipped = Path(parity.__file__).read_bytes()
    if hashlib.sha256(shipped).hexdigest() != UPSTREAM_SHA256:
        failures.append(
            "가져온 파일이 상류 sha256 과 다르다. 고쳤다면 그 차이를 남기고 이 값을 바꾼다"
        )

    calls: list[dict] = []

    def fake_completion(**kwargs):
        calls.append(copy.deepcopy(kwargs))
        return RESPONSES[len(calls) - 1]

    # `OPENAI_*` is in the env so the check fails if upstream passes a key regardless of prefix.
    env = {
        "LITELLM_PROXY_API_KEY": "sk-under-test",
        "LITELLM_PROXY_API_BASE": "https://g/v1",
        "OPENAI_API_KEY": "sk-openai-under-test",
        "OPENAI_BASE_URL": "https://openai.invalid/v1",
    }
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(parity, "completion", fake_completion),
        mock.patch.dict(os.environ, env),
    ):
        logs = Path(tmp)
        agent = AutomationBenchAgent(logs_dir=logs, model_name=MODEL)
        if agent._max_steps != 50:
            failures.append(f"기본 step 이 50 이 아니다: {agent._max_steps}")

        environment = FakeEnvironment()
        context = AgentContext()
        asyncio.run(agent.run("## Task\nsend the mail", environment, context))

        if len(calls) != 2:
            failures.append(f"모델을 두 번 부르지 않았다: {len(calls)}")
        for kwargs in calls:
            if kwargs["model"] != MODEL:
                failures.append(f"모델 이름이 바뀌었다: {kwargs['model']!r}")
            leaked = {"api_key", "api_base"} & set(kwargs)
            if leaked:
                failures.append(f"게이트웨이 모델에 키를 인자로 넘겼다: {sorted(leaked)}")

        if not any("automationbench_cli.py" in c and "invoke" in c for c in environment.commands):
            failures.append(f"도구를 CLI 로 부르지 않았다: {environment.commands}")

        path = logs / "trajectory.json"
        if not path.exists():
            failures.append("trajectory.json 이 쓰이지 않았다")
        else:
            steps = json.loads(path.read_text(encoding="utf-8"))["steps"]
            measured = [
                s["metrics"] for s in steps if s.get("source") == "agent" and s.get("metrics")
            ]
            tokens = [(m.get("prompt_tokens"), m.get("completion_tokens")) for m in measured]
            if tokens != [(100, 10), (3100, 20)]:
                failures.append(f"모델 호출마다 토큰을 단 step 이 아니다: {tokens}")

            sent = [
                {
                    spans.EXTRA_REQUEST_TOOL_FORMAT: spans.REQUEST_TOOL_FORMAT_NATIVE,
                    spans.EXTRA_REQUEST_TOOLS: [t["function"]["name"] for t in kwargs["tools"]],
                }
                for kwargs in calls
            ]
            recorded = [
                {
                    key: (s.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {}).get(key)
                    for key in (spans.EXTRA_REQUEST_TOOL_FORMAT, spans.EXTRA_REQUEST_TOOLS)
                }
                for s in steps
                if s.get("source") == "agent"
            ]
            if recorded != sent:
                failures.append(
                    f"agent step 의 tool 이름이 보낸 tools 와 다르다: {recorded} != {sent}"
                )
            responded = [
                json.loads(row["attrs"]).get(spans.EXTRA_RESPONSE_ID)
                for row in spans.from_atif(
                    json.loads(path.read_text(encoding="utf-8")), "0" * 32, floor=0
                )
                if row["type"] == "llm"
            ]
            if responded != ["chatcmpl-1", None]:
                failures.append(f"llm span 의 응답 id 가 호출마다 받은 id 와 다르다: {responded}")
            joined: list = []
            for row, kwargs in zip(
                [
                    row
                    for row in spans.from_atif(
                        json.loads(path.read_text(encoding="utf-8")), "0" * 32, floor=0
                    )
                    if row["type"] == "llm"
                ],
                calls,
                strict=False,
            ):
                prefix = json.loads(row["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID)
                joined = (joined if prefix else []) + json.loads(row["input"])
                if joined != request_messages.chat_messages(kwargs["messages"]):
                    failures.append(f"llm span 의 messages 를 이은 값이 보낸 것과 다르다: {joined}")
            # Upstream steps carry no timestamps, so these come from the measured window.
            windows = [
                (row["start"], row["end"])
                for row in spans.from_atif(
                    json.loads(path.read_text(encoding="utf-8")), "0" * 32, floor=0
                )
                if row["type"] == "llm"
            ]
            if (
                len(windows) != 2
                or not all(0 < start <= end for start, end in windows)
                or windows[0][1] > windows[1][0]
            ):
                failures.append(f"llm span 이 호출마다 잰 구간이 아니다: {windows}")

            built = spans.priced(
                spans.from_atif(json.loads(path.read_text(encoding="utf-8")), "0" * 32, floor=0),
                PRICING,
            )
            costs = [
                json.loads(span["attrs"])["usage"]["cost"]
                for span in built
                if span["type"] == "llm"
            ]
            if len(costs) != 2 or abs(costs[1] - EXPECTED_SECOND_COST) > 1e-12:
                failures.append(f"캐시 생성 토큰이 span 비용에 맞게 세어지지 않았다: {costs}")

        if (context.n_input_tokens, context.n_output_tokens) != (3200, 30):
            failures.append(
                f"토큰 합계가 다르다: {(context.n_input_tokens, context.n_output_tokens)}"
            )


main()
if failures:
    for failure in failures:
        print(f"FAIL: {failure}")
    sys.exit(1)
print(
    "OK: 상류와 같은 바이트, BaseAgent 생성과 run 완주, 호출마다 metrics 를 단 trajectory, "
    "캐시 생성 토큰의 span 비용, 호출마다 보낸 tool 이름과 응답 id 와 구간, "
    "짝 없는 호출의 빈 기록, "
    "게이트웨이 키를 env 에 맡김, CLI 도구 실행, 기본 50 step"
)
