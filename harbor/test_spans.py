#!/usr/bin/env python3
"""Offline regression tests for the converter that turns agent dumps into span lines.

The dumps are harbor's ATIF trajectory and the `deepseek-harness`, `pi` and `prime-agent` dumps,
which share the second half of the conversion. Lines must pass the backend's span parser, since
nothing else ties writer and reader together: a mismatch would surface only as an empty or wrong
trace view while every run stays green.

ATIF is built with harbor's real models, so a renamed field fails here. The event dumps have no
models to import, so their fixtures are written by hand with each field's source noted, and
`_harbor_facts` cross-checks the values harbor exposes.

Run: python3 harbor/test_spans.py
"""

import inspect
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Only a missing harbor counts as SKIP; paths moved by an upgrade fail the imports below.
import spans  # noqa: E402
from agents import atif_dump, deepseek_harness_agent, prime_agent  # noqa: E402
from harbor.agents.installed.pi import Pi  # noqa: E402
from harbor.models.trajectories import (
    Agent,
    Metrics,
    Observation,
    ObservationResult,
    Step,
    SubagentTrajectoryRef,
    ToolCall,
    Trajectory,
)

from studio.models.run import SpanStep  # noqa: E402
from studio.providers.gcp.span import parse_spans  # noqa: E402

TRACE = "1f0c8f4a2b6d47e9a1c3b5d7e9f10203"

DSH_FILE = deepseek_harness_agent.EVENTS_FILE
PI_FILE = Pi._OUTPUT_FILENAME
PRIME_DIR = prime_agent.SESSION_DIR.parent.name
STARTED = "2026-09-01T04:12:33Z"


def _trajectory(name: str, steps: list[Step], model: str = "openrouter/x/y") -> Trajectory:
    return Trajectory(
        schema_version="ATIF-v1.5",
        agent=Agent(name=name, version="unknown", model_name=model),
        steps=steps,
    )


def _agent_step(step_id: int, *, timestamp: str | None = None, **kwargs) -> Step:
    # Tool-only steps come with an empty `message` (measured ATIF-v1.7 output).
    kwargs.setdefault("message", "")
    return Step(step_id=step_id, timestamp=timestamp, source="agent", **kwargs)


def _write(trial: Path, trajectory: Trajectory, name: str = spans.TRAJECTORY_FILE) -> None:
    (trial / spans.AGENT_DIR).mkdir(parents=True, exist_ok=True)
    (trial / spans.AGENT_DIR / name).write_text(json.dumps(trajectory.to_json_dict()))


def _rows(built: tuple[str, str]) -> list[dict]:
    """Converts the body to upload into the shape BigQuery REST returns: strings and null."""
    rows = []
    for line in built[1].splitlines():
        parsed = json.loads(line)
        rows.append({k: _cell(v) for k, v in parsed.items()})
    return rows


def _under_steps(nodes, turn_id: str) -> bool:
    """Whether every child of a turn is a step, user or system, and every llm and tool sits under a
    step."""
    steps = {node.span_id for node in nodes if node.kind == "step"}
    return all(
        node.parent_span_id == turn_id
        if node.kind in ("step", "user", "system")
        else node.parent_span_id in steps
        for node in nodes
        if node.kind != "turn"
    )


def _cell(value) -> str | None:
    """One field as REST response text. null stays null and BOOLEAN is lowercase, as `span.py`
    expects."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# Real shapes of the two event dumps, written by hand with the source of each field name.
# For dsh: `docs/persistence-catalog.md` of dsh-v0.1.2-rc.1 (envelope and five events),
# `packages/llm/llm/src/types.ts` (`TokenUsage`, `ContentBlock`),
# `packages/llm/llm/src/message.ts` (`ModelMessageSource`, `ToolResultMessage`).
DSH_START = 1756699954000
DSH_CALL = 1756699955000
DSH_REPLY = 1756699957000
DSH_RESULT = 1756699960000
DSH_EVENTS = [
    {
        "type": "user/message",
        "seq": 1,
        "time": 1756699953000,
        "data": {
            "role": "user",
            "source": {"kind": "user"},
            "content": [{"type": "text", "text": "이 저장소를 고쳐라"}],
        },
    },
    # Plugin context comes as the same kind and must not be taken as the instruction.
    {
        "type": "user/message",
        "seq": 2,
        "time": 1756699953500,
        "data": {
            "role": "user",
            "source": {"kind": "plugin", "plugin": "dsh-context", "form": "instructions"},
            "content": [{"type": "text", "text": "AGENTS.md 의 내용"}],
        },
    },
    {"type": "step/start", "seq": 3, "time": DSH_START, "data": {"turn": 1, "step": 1}},
    {
        "type": "assistant/message",
        "seq": 4,
        "time": DSH_REPLY,
        "data": {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "assistant",
                "source": {"kind": "model", "provider": "deepseek", "model": "deepseek-v4-flash"},
                "content": [
                    {"type": "reasoning", "text": "생각했다"},
                    {"type": "text", "text": "살펴보겠다"},
                    {"type": "tool-call", "id": "call_1", "name": "bash", "arguments": "{}"},
                ],
            },
            "usage": {
                "inputTokens": 1200,
                "outputTokens": 80,
                "totalTokens": 1376,
                "cacheReadTokens": 64,
                "cacheWriteTokens": 32,
                "reasoningTokens": 17,
            },
        },
    },
    {
        "type": "tool/call",
        "seq": 5,
        "time": DSH_CALL,
        "data": {
            "turn": 1,
            "step": 1,
            "callId": "call_1",
            "name": "bash",
            "arguments": '{"command": "git log"}',
        },
    },
    {
        "type": "tool/result",
        "seq": 6,
        "time": DSH_RESULT,
        "data": {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "user",
                "source": {"kind": "tool", "callId": "call_1"},
                "content": [
                    {
                        "type": "tool-result",
                        "toolCallId": "call_1",
                        "content": [{"type": "text", "text": "c6d9997"}],
                        "isError": False,
                    }
                ],
            },
        },
    },
    {"type": "step/end", "seq": 7, "time": 1756699961000, "data": {"turn": 1, "step": 1}},
    {
        "type": "turn/end",
        "seq": 8,
        "time": 1756699961500,
        "data": {"turn": 1, "reason": {"kind": "completed"}},
    },
]

# For pi: `docs/json.md` of pi-coding-agent 0.85.1 (event kinds and the session header on the first
# line), `dist/types.d.ts` of `@earendil-works/pi-ai` 0.85.1 (`Usage`, `AssistantMessage`,
# `ToolResultMessage`, `ToolCall`, `TextContent`, `ThinkingContent`).
PI_REPLY = 1756699954000
PI_RESULT = 1756699960000
PI_LAST = 1756699962000
PI_EVENTS = [
    {"type": "session", "version": 3, "id": "s-1", "timestamp": "...", "cwd": "/task"},
    {"type": "agent_start"},
    {"type": "turn_start"},
    # The instruction, with `content` as a single string.
    {
        "type": "message_start",
        "message": {"role": "user", "content": "이 저장소를 고쳐라", "timestamp": 1756699953000},
    },
    {
        "type": "message_end",
        "message": {"role": "user", "content": "이 저장소를 고쳐라", "timestamp": 1756699953000},
    },
    # The same message again as message_start, which must not duplicate the spans.
    {
        "type": "message_start",
        "message": {"role": "assistant", "model": "z-ai/glm-5.2", "content": []},
    },
    {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "api": "openai-completions",
            "provider": "openrouter",
            "model": "z-ai/glm-5.2",
            "content": [
                {"type": "thinking", "thinking": "생각했다"},
                {"type": "text", "text": "살펴보겠다"},
                {
                    "type": "toolCall",
                    "id": "call_1",
                    "name": "bash",
                    "arguments": {"command": "git log"},
                },
            ],
            "usage": {
                "input": 1200,
                "output": 80,
                "cacheRead": 64,
                "cacheWrite": 32,
                "reasoning": 17,
                "totalTokens": 1376,
                "cost": {
                    "input": 0.01,
                    "output": 0.002,
                    "cacheRead": 0.0,
                    "cacheWrite": 0.0,
                    "total": 0.012,
                },
            },
            "stopReason": "toolUse",
            "timestamp": PI_REPLY,
        },
    },
    {
        "type": "tool_execution_start",
        "toolCallId": "call_1",
        "toolName": "bash",
        "args": {"command": "git log"},
    },
    {
        "type": "tool_execution_end",
        "toolCallId": "call_1",
        "toolName": "bash",
        "result": {"content": [{"type": "text", "text": "c6d9997"}]},
        "isError": False,
    },
    {
        "type": "message_end",
        "message": {
            "role": "toolResult",
            "toolCallId": "call_1",
            "toolName": "bash",
            "content": [{"type": "text", "text": "c6d9997"}],
            "isError": False,
            "timestamp": PI_RESULT,
        },
    },
    {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "api": "openai-completions",
            "provider": "openrouter",
            "model": "z-ai/glm-5.2",
            "content": [{"type": "text", "text": "끝났다"}],
            "usage": {
                "input": 30,
                "output": 5,
                "cacheRead": 0,
                "cacheWrite": 0,
                "totalTokens": 35,
                "cost": {
                    "input": 0.0009,
                    "output": 0.0001,
                    "cacheRead": 0.0,
                    "cacheWrite": 0.0,
                    "total": 0.001,
                },
            },
            "stopReason": "stop",
            "timestamp": PI_LAST,
        },
    },
    {"type": "agent_end", "messages": [], "willRetry": False},
]


def _dump(trial: Path, name: str, events: list, noise: str = "") -> None:
    """One event dump file. `noise` is mixed in as non-JSON lines."""
    (trial / spans.AGENT_DIR).mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(event, ensure_ascii=False) for event in events]
    if noise:
        lines.insert(1, noise)
        lines.append("")
    (trial / spans.AGENT_DIR / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    _adapt(trial)


def _adapt(trial: Path) -> None:
    """What the adapter does after a run: rewrites this trial's dump as ATIF."""
    agent_dir = trial / spans.AGENT_DIR
    if (agent_dir / DSH_FILE).exists():
        events = atif_dump.read_events(agent_dir / DSH_FILE)
        atif_dump.write(
            agent_dir,
            lambda: atif_dump.from_deepseek_harness(events, deepseek_harness_agent.AGENT_NAME),
        )
    if (agent_dir / PI_FILE).exists():
        events = atif_dump.read_events(agent_dir / PI_FILE)
        atif_dump.write(agent_dir, lambda: atif_dump.from_pi(events, Pi.name()))
    if (agent_dir / PRIME_DIR).is_dir():
        atif_dump.write(
            agent_dir,
            lambda: atif_dump.from_prime_agent(agent_dir / PRIME_DIR, prime_agent.RUNTIME_NAME),
        )


def _trial(root: Path, name: str) -> Path:
    """An empty trial directory with the start time recorded."""
    trial = root / name
    trial.mkdir()
    (trial / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
    return trial


def _harbor_facts() -> list[str]:
    """Checks that the harbor values this file copied by hand match reality.

    Literals inside methods are checked as source strings, since they cannot be read otherwise.
    """
    from harbor.agents.installed import mini_swe_agent, openhands, openhands_sdk, pi
    from harbor.agents.terminus_2 import terminus_2
    from harbor.models.trial.paths import EnvironmentPaths

    failures = []
    # Read as a class attribute, as production code does.
    if EnvironmentPaths.agent_dir.name != spans.AGENT_DIR:
        failures.append(f"trajectory 가 놓이는 자리가 {spans.AGENT_DIR!r} 이 아니다")
    # Only `OpenHandsSDK` exposes the file name as a constant, so all four are checked.
    if openhands_sdk.OpenHandsSDK._TRAJECTORY_FILENAME != spans.TRAJECTORY_FILE:
        failures.append(f"openhands-sdk 의 trajectory 이름이 {spans.TRAJECTORY_FILE!r} 이 아니다")
    for module in (mini_swe_agent, openhands, terminus_2):
        if f'"{spans.TRAJECTORY_FILE}"' not in inspect.getsource(module):
            name = module.__name__.rpartition(".")[2]
            failures.append(f"{name} 이 trajectory 를 {spans.TRAJECTORY_FILE!r} 로 쓰지 않는다")
    if "tee {shlex.quote(str(output_path))}" not in inspect.getsource(pi):
        failures.append("pi 가 출력을 output_path 로 tee 하지 않는다")
    if "output_path = self.environment_logs_dir / self._OUTPUT_FILENAME" not in inspect.getsource(
        pi
    ):
        failures.append("pi 의 출력 자리가 environment_logs_dir 아래의 _OUTPUT_FILENAME 이 아니다")
    # `atif_dump._pi_metrics` uses the same formula for a step's `prompt_tokens`.
    if "prompt_tokens=input_tokens + cache_read_tokens + cache_write_tokens" not in (
        inspect.getsource(pi)
    ):
        failures.append(
            "pi 스텝의 prompt_tokens 가 input, cacheRead, cacheWrite 의 합이 아니다. "
            "atif_dump._pi_metrics 를 보라"
        )
    # The turn span's name must equal the backend's runtime name.
    from studio.services.runs import RUNTIMES

    for name in (Pi.name(), deepseek_harness_agent.AGENT_NAME, prime_agent.RUNTIME_NAME):
        if name not in RUNTIMES:
            failures.append(f"어댑터가 적는 trajectory 이름 {name!r} 이 RUNTIMES 에 없다")
    stem = spans.CONTINUATION_GLOB.split("*")[0]
    terminus_source = inspect.getsource(terminus_2)
    if stem not in terminus_source:
        failures.append(f"terminus-2 가 이어붙인 조각을 {stem!r} 로 쓰지 않는다")
    # `from_atif` filters repeated context steps by this marker.
    if "mark_as_copied=True" not in terminus_source:
        failures.append("terminus-2 가 다시 실은 문맥 스텝에 is_copied_context 를 달지 않는다")
    # `spans._subagent` reads the referenced file name relative to the agent directory.
    if "trajectory_path=str(trajectory_path.name)" not in terminus_source:
        failures.append("terminus-2 가 요약 기록 참조에 파일 이름만 적지 않는다")
    if "subagent_trajectory_ref=self._pending_subagent_refs" not in terminus_source:
        failures.append("terminus-2 가 요약 system 스텝의 관찰 결과에 참조를 싣지 않는다")
    return failures


def _openhands_sdk_step_metrics() -> list[str]:
    """Pins that the upstream runner puts no token counts into step metrics.

    `harbor/README.md` and `agents/openhands_sdk_agent.py` document this; if it trips, fix them,
    not `spans.py`. Read as text, since the runner imports `openhands.sdk`.
    """
    import harbor

    runner = Path(harbor.__file__).parent / "agents" / "installed" / "openhands_sdk_runner.py"
    try:
        # `UnicodeDecodeError` is not an `OSError` and would escape the handler below.
        source = runner.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"{runner.name} 을 읽지 못했다: {type(exc).__name__}: {exc}"]
    marker = 'step["metrics"] = {'
    if marker not in source:
        return [f"{runner.name} 에 스텝 metrics 를 만드는 자리가 없다"]
    block = _braced(source.split(marker, 1)[1])
    if block is None:
        return [f"{runner.name} 의 스텝 metrics 리터럴이 닫히지 않는다"]
    counted = [axis for axis in spans._AXES if f'"{axis}"' in block]
    if counted:
        return [
            f"상류가 스텝 metrics 에 {counted} 를 넣기 시작했다. openhands-sdk 문서 둘을 고쳐라"
        ]
    return []


def _braced(rest: str) -> str | None:
    """Up to where an opening `{` closes, nested braces included. None if it does not close."""
    depth = 1
    for index, char in enumerate(rest):
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            return rest[:index]
    return None


def _openhands_step_share() -> list[str]:
    """Whether the installed harbor's openhands converter writes per-step shares, with the span sum
    equal to `final_metrics`.

    The converter is run, since its source cannot tell running totals from per-step shares.
    """
    # Running totals of (prompt, completion, cache_read, cost).
    piles = [(100, 10, 0, 0.01), (250, 30, 200, 0.03), (400, 60, 300, 0.06)]
    with TemporaryDirectory() as tmp:
        trial = _trial(Path(tmp), "openhands__aBcDeFg")
        logs = trial / spans.AGENT_DIR
        events = logs / "sessions" / "session-1" / "events"
        events.mkdir(parents=True)
        for index, (prompt, completion, cached, cost) in enumerate(piles):
            event = {
                "id": index,
                "source": "agent",
                "message": f"응답 {index}",
                "timestamp": f"2026-09-01T04:12:4{index}Z",
                "llm_metrics": {
                    "accumulated_token_usage": {
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "cache_read_tokens": cached,
                    },
                    "accumulated_cost": cost,
                },
            }
            (events / f"{index}.json").write_text(json.dumps(event))
        # Upstream changes become a FAIL line here instead of a traceback.
        try:
            from harbor.agents.installed.openhands import OpenHands
            from harbor.models.agent.context import AgentContext

            agent = OpenHands(logs_dir=logs, model_name="openai/x")
            agent.populate_context_post_run(AgentContext())
        except Exception as exc:
            return [f"harbor 의 openhands 변환기를 부르지 못했다: {type(exc).__name__}: {exc}"]
        try:
            final = json.loads((logs / spans.TRAJECTORY_FILE).read_text())["final_metrics"]
        except (OSError, ValueError, KeyError) as exc:
            return [f"harbor 의 openhands 변환기가 trajectory 를 쓰지 않았다: {exc!r}"]
        if not isinstance(final, dict):
            return [f"harbor 의 openhands 변환기가 final_metrics 를 쓰지 않았다: {final!r}"]
        built = spans.build(trial, TRACE)
        if built is None:
            return ["openhands trajectory 에서 span 이 나오지 않았다"]
        usages = [node.usage for node in parse_spans(_rows(built)) if node.usage]

    # Three spans are needed for differencing to show in the sum.
    if len(usages) != len(piles):
        return [f"openhands 이벤트 {len(piles)}개가 usage 가 있는 span {len(usages)}개가 됐다"]
    failures = []
    axes = {
        "total_prompt_tokens": "input_tokens",
        "total_completion_tokens": "output_tokens",
        "total_cached_tokens": "cached_tokens",
        "total_cost_usd": "cost_usd",
    }
    for total, axis in axes.items():
        values = [getattr(usage, axis) for usage in usages]
        if any(value is not None and value < 0 for value in values):
            failures.append(f"openhands span 의 {axis} 가 음수다: {values}")
        expected = final.get(total)
        if not isinstance(expected, int | float):
            failures.append(f"final_metrics 에 {total} 가 없다: {final}")
            continue
        summed = round(sum(value or 0 for value in values), 6)
        if summed != round(expected, 6):
            failures.append(f"openhands span 의 {axis} 합 {summed} 이 {total} 와 다르다: {final}")
    return failures


def _not_accumulated() -> list[str]:
    """Checks that `mini-swe-agent` and `terminus-2` record each step's share, not running totals.

    The `mini-swe-agent` check only looks for the absence of words totals would bring.
    """
    from harbor.agents.installed import mini_swe_agent
    from harbor.agents.terminus_2 import terminus_2

    failures = []
    if "tokens_before_input" not in inspect.getsource(terminus_2):
        failures.append("terminus-2 가 스텝 metrics 를 차분해서 넣지 않는다")
    if "accumulated" in inspect.getsource(mini_swe_agent):
        failures.append("mini-swe-agent 가 누계를 쓰기 시작했다. spans.from_atif 를 보라")
    return failures


PRICING = {"input": 0.0000014, "output": 0.0000044, "cache_read": 1.5e-7, "cache_write": 0.00000175}


def _priced() -> list[str]:
    """With gateway prices, rewrites `llm` span costs at those prices; spans without tokens get
    no cost."""
    failures = []
    with TemporaryDirectory() as tmp:
        trial = _trial(Path(tmp), "priced__1")
        _write(
            trial,
            _trajectory(
                "claude-code",
                [
                    _agent_step(
                        1,
                        message="고쳤다",
                        metrics=Metrics(
                            prompt_tokens=1000,
                            cached_tokens=800,
                            completion_tokens=100,
                            cost_usd=9.99,
                        ),
                    ),
                    _agent_step(2, message="끝"),
                ],
            ),
        )
        expected = 200 * PRICING["input"] + 800 * PRICING["cache_read"] + 100 * PRICING["output"]

        built = spans.build(trial, "a" * 32, pricing=PRICING)
        costs = [node.usage.cost_usd for node in parse_spans(_rows(built)) if node.usage]
        if len(costs) != 1 or abs(costs[0] - expected) > 1e-12:
            failures.append(f"게이트웨이 단가로 셈한 비용이 {costs} 다 ({expected} 여야 한다)")

        # The dsh dump carries cache writes separately from input.
        dumped = spans.priced(
            [
                {
                    "type": "llm",
                    "attrs": json.dumps(
                        {"usage": {"input": 100, "output": 10, "cache_read": 40, "cache_write": 20}}
                    ),
                }
            ],
            PRICING,
        )
        cost = json.loads(dumped[0]["attrs"])["usage"]["cost"]
        wanted = (
            60 * PRICING["input"]
            + 40 * PRICING["cache_read"]
            + 20 * PRICING["cache_write"]
            + 10 * PRICING["output"]
        )
        if abs(cost - wanted) > 1e-12:
            failures.append(f"캐시 쓰기 토큰을 셈하지 않는다: {cost} ({wanted} 여야 한다)")

        # Producers differ on whether input includes cache writes; input stays as reported.
        for key, prompt, in_input in (
            ("cache_creation_input_tokens", 120, True),
            ("cache_write_input_tokens", 120, True),
            ("cache_write_tokens", 100, None),
        ):
            usage = spans._usage(
                {
                    "prompt_tokens": prompt,
                    "completion_tokens": 10,
                    "cached_tokens": 40,
                    "extra": {key: 20},
                }
            )["usage"]
            got = (usage["input"], usage.get("cache_write"), usage.get(spans.CACHE_WRITE_IN_INPUT))
            if got != (prompt, 20, in_input):
                failures.append(f"`{key}` 를 캐시 쓰기로 옮기지 않는다: {usage}")
            cost = json.loads(
                spans.priced([{"type": "llm", "attrs": json.dumps({"usage": usage})}], PRICING)[0][
                    "attrs"
                ]
            )["usage"]["cost"]
            if abs(cost - wanted) > 1e-12:
                failures.append(f"`{key}` 의 캐시 쓰기를 두 번 세거나 빠뜨린다: {cost} ({wanted})")

        unpriced = spans.build(trial, "a" * 32)
        costs = [node.usage.cost_usd for node in parse_spans(_rows(unpriced)) if node.usage]
        if costs != [9.99]:
            failures.append(f"단가 없이 에이전트가 적은 비용을 옮기지 않는다: {costs}")
    return failures


def _served() -> list[str]:
    """Finds and records the model that served the call from the span name, and counts at that
    model's prices."""
    run_price = {"input": 1e-6, "output": 2e-6, "cache_read": 1e-7}
    p50_price = {"input": 3e-6, "output": 4e-6, "cache_read": 3e-7}
    served = {
        "router-length": {"model": "lab/router-length", "pricing": run_price},
        "slimwise-p50": {"model": "lab/slimwise-p50", "pricing": p50_price},
        "slimwise-p0": {"model": "lab/slimwise-p0", "pricing": None},
        "example/glm-5.3-flash": {"model": "example/glm-5.3-flash", "pricing": run_price},
        "z-ai/glm-5.3-flash": {"model": "z-ai/glm-5.3-flash", "pricing": p50_price},
    }

    def one(name, pricing=run_price):
        usage = {"input": 100, "output": 10, "cache_read": 40, "cost": 9.99}
        span = {"type": "llm", "name": name, "attrs": json.dumps({"usage": usage})}
        attrs = json.loads(spans.priced([span], pricing, served)[0]["attrs"])
        return attrs.get(spans.SERVED_MODEL), attrs["usage"].get("cost")

    def cost(price):
        return 60 * price["input"] + 40 * price["cache_read"] + 10 * price["output"]

    failures = []
    for name, pricing, wanted in (
        ("litellm_proxy/slimwise-p50", run_price, ("lab/slimwise-p50", cost(p50_price))),
        ("litellm_proxy/lab/router-length", run_price, ("lab/router-length", cost(run_price))),
        ("litellm_proxy/slimwise-p0", run_price, ("lab/slimwise-p0", None)),
        ("unknown", run_price, (None, cost(run_price))),
        ("unknown", None, (None, 9.99)),
        # The longer suffix matches, so `org/glm-5.3-flash` and `z-ai/glm-5.3-flash` stay apart.
        ("litellm_proxy/z-ai/glm-5.3-flash", run_price, ("z-ai/glm-5.3-flash", cost(p50_price))),
    ):
        got = one(name, pricing)
        if (
            got[0] != wanted[0]
            or (got[1] is None) != (wanted[1] is None)
            or (got[1] is not None and abs(got[1] - wanted[1]) > 1e-12)
        ):
            failures.append(f"{name} 의 처리 모델과 비용이 {got} 다 ({wanted} 여야 한다)")
    return failures


def _run() -> list[str]:
    failures: list[str] = []

    with TemporaryDirectory() as tmp:
        trial = Path(tmp) / "fix-git__aBcDeFg"
        trial.mkdir()
        (trial / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(
            trial,
            _trajectory(
                "mini-swe-agent",
                [
                    Step(step_id=1, source="user", message="이 저장소를 고쳐라"),
                    _agent_step(
                        2,
                        timestamp="2026-09-01T04:12:40Z",
                        message="살펴보겠다",
                        tool_calls=[
                            ToolCall(
                                tool_call_id="call_1",
                                function_name="bash",
                                arguments={"command": "git log"},
                            )
                        ],
                        observation=Observation(
                            results=[ObservationResult(source_call_id="call_1", content="c6d9997")]
                        ),
                        metrics=Metrics(
                            prompt_tokens=1200,
                            completion_tokens=80,
                            cached_tokens=64,
                            cost_usd=0.012,
                            extra={"completion_tokens_details": {"reasoning_tokens": 17}},
                        ),
                    ),
                    _agent_step(3, timestamp="2026-09-01T04:12:52Z", message="끝났다"),
                ],
            ),
        )
        built = spans.build(trial, TRACE)
        if built is None:
            return ["ATIF 가 있는 trial 에서 아무것도 나오지 않았다"]

        name, _body = built
        if not name.startswith(f"{TRACE}-") or not name.endswith(".jsonl"):
            failures.append(f"오브젝트 이름이 SDK 규칙과 다르다: {name}")

        rows = _rows(built)
        try:
            nodes = parse_spans(rows)
        except Exception as exc:
            return [*failures, f"읽는 쪽 파서가 거절했다: {type(exc).__name__}: {exc}"]

        kinds = sorted(node.kind for node in nodes)
        if kinds != ["llm", "llm", "step", "step", "tool", "turn", "user"]:
            failures.append(f"트리 구성이 다르다: {kinds}")

        turn = next(node for node in nodes if node.kind == "turn")
        if turn.parent_span_id is not None:
            failures.append("turn 에 부모가 붙었다")
        if turn.input != "이 저장소를 고쳐라":
            failures.append(f"turn 입력에 지시문이 없다: {turn.input!r}")
        if not _under_steps(nodes, turn.span_id):
            failures.append("llm 과 tool 이 turn 아래 step 밑에 붙지 않았다")

        tool = next(node for node in nodes if node.kind == "tool")
        if tool.tool_call_id != "call_1":
            failures.append(f"툴 호출 짝이 없다: {tool.tool_call_id!r}")
        if tool.output != "c6d9997":
            failures.append(f"툴 출력이 안 실렸다: {tool.output!r}")
        llm_steps = [node.step for node in nodes if node.kind == "llm"]
        if tool.step is None or tool.step not in llm_steps or None in llm_steps:
            failures.append(f"llm 과 tool 이 스텝 자리를 싣지 않았다: {tool.step}, {llm_steps}")
        if turn.step is not None:
            failures.append(f"turn 에 스텝 자리가 붙었다: {turn.step}")

        priced = next(node for node in nodes if node.kind == "llm" and node.usage)
        usage = priced.usage
        wrong = {
            "input_tokens": (usage.input_tokens, 1200),
            "output_tokens": (usage.output_tokens, 80),
            "cached_tokens": (usage.cached_tokens, 64),
            "cost_usd": (usage.cost_usd, 0.012),
            "reasoning_tokens": (usage.reasoning_tokens, 17),
        }
        for axis, (got, want) in wrong.items():
            if got != want:
                failures.append(f"usage 의 {axis} 가 {got!r} 이다. {want!r} 이어야 한다")

        if any(node.ok is not None for node in nodes):
            failures.append("ATIF 에 없는 성공 여부를 채웠다")

        # The last step has nothing after it, so zero width.
        timed = sorted((node for node in nodes if node.kind == "llm"), key=lambda n: n.start)
        if round(timed[0].end - timed[0].start) != 12:
            failures.append(f"스텝 간격이 창이 아니다: {timed[0].start} ~ {timed[0].end}")

        blind = Path(tmp) / "blind__aBcDeFg"
        blind.mkdir()
        (blind / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(blind, _trajectory("mini-swe-agent", [_agent_step(1, message="시각이 없다")]))
        nodes = parse_spans(_rows(spans.build(blind, TRACE)))
        floor = spans.epoch(STARTED)
        if any(node.start != floor or node.end != floor for node in nodes):
            failures.append(f"시각 없는 스텝이 trial 시작에 폭 0 으로 놓이지 않았다: {nodes}")

        # Tools of timeless steps sit between their call's end and the next call's start.
        def _called(step_id: int, opened: float, closed: float, calls: list[str]) -> dict:
            return {
                "step_id": step_id,
                "source": "agent",
                "message": "",
                "tool_calls": [
                    {"tool_call_id": call, "function_name": "search", "arguments": {}}
                    for call in calls
                ]
                or None,
                "extra": {
                    spans.EXTRA_NAMESPACE: {spans.EXTRA_START: opened, spans.EXTRA_END: closed}
                },
            }

        windowed = {
            "agent": {"name": "browsecomp-plus-parity-agent"},
            "steps": [
                _called(1, floor + 10, floor + 20, ["a", "b"]),
                _called(2, floor + 25, floor + 30, ["c"]),
                _called(3, floor + 31, floor + 40, []),
            ],
        }
        placed = spans.from_atif(windowed, TRACE, floor=floor)
        tools = {
            json.loads(span["attrs"])["tool_call_id"]: (span["start"], span["end"])
            for span in placed
            if span["type"] == "tool"
        }
        want = {
            "a": (floor + 20, floor + 25),
            "b": (floor + 20, floor + 25),
            "c": (floor + 30, floor + 31),
        }
        if tools != want:
            failures.append(f"시각 없는 스텝의 툴이 호출 사이에 놓이지 않았다: {tools}")
        order = [
            s["type"]
            for s in sorted(placed, key=lambda s: s["start"])
            if s["type"] not in ("turn", "step")
        ]
        if order != ["llm", "tool", "tool", "llm", "tool", "llm"]:
            failures.append(f"시작 순으로 놓은 span 이 호출과 툴의 차례가 아니다: {order}")
        windowed["steps"] = windowed["steps"][:1]
        last = [s for s in spans.from_atif(windowed, TRACE, floor=floor) if s["type"] == "tool"]
        if {(s["start"], s["end"]) for s in last} != {(floor + 20, floor + 20)}:
            failures.append(f"마지막 스텝의 툴이 폭을 지어냈다: {last}")

        # terminus-2 stamps a step after its commands, so the next call sits inside the step window.
        def _iso(value: float) -> str:
            return datetime.fromtimestamp(value, UTC).isoformat()

        def _stamped(step_id: int, at: float, opened: float, closed: float) -> dict:
            return {
                **_called(step_id, opened, closed, [f"t{step_id}"]),
                "timestamp": _iso(at),
            }

        terminus_like = {
            "agent": {"name": "terminus-2"},
            "steps": [
                _stamped(1, floor + 21, floor + 10, floor + 20),
                _stamped(2, floor + 40, floor + 23, floor + 39),
            ],
        }
        placed = spans.from_atif(terminus_like, TRACE, floor=floor)
        tools = {
            json.loads(span["attrs"])["tool_call_id"]: (span["start"], span["end"])
            for span in placed
            if span["type"] == "tool"
        }
        if tools != {"t1": (floor + 21, floor + 23), "t2": (floor + 40, floor + 40)}:
            failures.append(f"툴 창이 다음 스텝의 호출 구간과 겹친다: {tools}")
        calls = [(s["start"], s["end"]) for s in placed if s["type"] == "llm"]
        if calls != [(floor + 10, floor + 20), (floor + 23, floor + 39)]:
            failures.append(f"툴 창을 자르며 llm 구간이 바뀌었다: {calls}")
        # Steps split from one reply (openhands) repeat the call interval, which is not a next call.
        shared = {
            "agent": {"name": "openhands"},
            "steps": [
                _stamped(1, floor + 20, floor + 10, floor + 20),
                _stamped(2, floor + 22, floor + 10, floor + 20),
                _stamped(3, floor + 40, floor + 25, floor + 39),
            ],
        }
        tools = {
            json.loads(s["attrs"])["tool_call_id"]: (s["start"], s["end"])
            for s in spans.from_atif(shared, TRACE, floor=floor)
            if s["type"] == "tool"
        }
        want = {
            "t1": (floor + 20, floor + 22),
            "t2": (floor + 22, floor + 25),
            "t3": (floor + 40, floor + 40),
        }
        if tools != want:
            failures.append(f"한 응답에서 나뉜 스텝의 툴 창이 줄었다: {tools}")

        # In ATIF with step timestamps but no call intervals, tools keep the step window.
        bare = {
            "agent": {"name": "openhands"},
            "steps": [
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": "",
                    "timestamp": _iso(floor + 10),
                    "tool_calls": [{"tool_call_id": "b1", "function_name": "bash"}],
                },
                {"step_id": 2, "source": "agent", "message": "", "timestamp": _iso(floor + 30)},
            ],
        }
        tools = [
            (s["start"], s["end"])
            for s in spans.from_atif(bare, TRACE, floor=floor)
            if s["type"] == "tool"
        ]
        if tools != [(floor + 10, floor + 30)]:
            failures.append(f"호출 구간 없는 ATIF 의 툴이 스텝 창을 벗어났다: {tools}")

        # Metrics with only token ids (openhands-sdk) create no usage.
        idless = Path(tmp) / "idless__aBcDeFg"
        idless.mkdir()
        (idless / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(
            idless,
            _trajectory(
                "openhands-sdk",
                [
                    _agent_step(
                        1,
                        metrics=Metrics(prompt_token_ids=[1, 2, 3], completion_token_ids=[4]),
                    )
                ],
            ),
        )
        nodes = parse_spans(_rows(spans.build(idless, TRACE)))
        if any(node.usage for node in nodes):
            failures.append(f"토큰 수가 없는데 usage 를 만들었다: {[n.usage for n in nodes]}")

        split = Path(tmp) / "split__aBcDeFg"
        split.mkdir()
        (split / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(split, _trajectory("terminus-2", [_agent_step(1, message="요약 전")]))
        _write(
            split,
            _trajectory("terminus-2", [_agent_step(1, message="요약 후")]),
            name="trajectory.cont-0.json",
        )
        nodes = parse_spans(_rows(spans.build(split, TRACE)))
        replies = sorted(node.output for node in nodes if node.kind == "llm")
        if replies != ["요약 전", "요약 후"]:
            failures.append(f"이어붙인 조각이 빠졌다: {replies}")
        points = sorted((n.step.part, n.step.step_id) for n in nodes if n.kind == "llm" and n.step)
        if points != [(0, 1), (1, 1)]:
            failures.append(f"조각마다 스텝 자리가 갈리지 않는다: {points}")
        if len({node.span_id for node in nodes}) != len(nodes):
            failures.append("두 조각의 span 식별자가 겹친다")

        # Steps an earlier part repeats as context are not counted twice.
        summarized = Path(tmp) / "summarized__aBcDeFg"
        summarized.mkdir()
        (summarized / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(
            summarized,
            _trajectory(
                "terminus-2",
                [_agent_step(1, message="요약 전", metrics=Metrics(prompt_tokens=100))],
            ),
        )
        _write(
            summarized,
            _trajectory(
                "terminus-2",
                [
                    Step(
                        step_id=1,
                        source="agent",
                        message="요약 전",
                        metrics=Metrics(prompt_tokens=100),
                        is_copied_context=True,
                    ),
                    _agent_step(2, message="요약 후", metrics=Metrics(prompt_tokens=40)),
                ],
            ),
            name="trajectory.cont-1.json",
        )
        nodes = parse_spans(_rows(spans.build(summarized, TRACE)))
        counted = [node.usage.input_tokens for node in nodes if node.usage]
        if sorted(counted) != [40, 100]:
            failures.append(f"문맥으로 다시 실린 스텝을 두 번 셌다: {counted}")

        # Fork trials do not store inherited steps; the reader attaches them (`trace_inherited`).
        original = Path(tmp) / "original__aBcDeFg"
        original.mkdir()
        (original / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(
            original,
            _trajectory("terminus-2", [_agent_step(i, message=f"원래 {i}") for i in (1, 2, 3)]),
        )
        forked = Path(tmp) / "forked__aBcDeFg"
        forked.mkdir()
        (forked / spans.RESULT_FILE).write_text(json.dumps({"started_at": STARTED}))
        _write(
            forked,
            _trajectory(
                "terminus-2",
                [
                    *(
                        Step(step_id=i, source="agent", message=f"원래 {i}", is_copied_context=True)
                        for i in (1, 2)
                    ),
                    _agent_step(3, message="fork 3"),
                ],
            ),
        )
        kinds = {
            name: sorted(node.kind for node in parse_spans(_rows(spans.build(trial, TRACE))))
            for name, trial in (("원래", original), ("fork", forked))
        }
        want = {
            "원래": ["llm", "llm", "llm", "step", "step", "step", "turn"],
            "fork": ["llm", "step", "turn"],
        }
        if kinds != want:
            failures.append(f"원래와 fork 의 저장 span 수가 바뀌었다: {kinds}")

        empty = Path(tmp) / "empty__aBcDeFg"
        (empty / spans.AGENT_DIR).mkdir(parents=True)
        if spans.build(empty, TRACE) is not None:
            failures.append("ATIF 가 없는 trial 에서 무엇인가 나왔다")
        (empty / spans.AGENT_DIR / spans.TRAJECTORY_FILE).write_text("{ 깨진 것")
        if spans.build(empty, TRACE) is not None:
            failures.append("깨진 ATIF 에서 무엇인가 나왔다")

        # Same identifiers on reconversion, so retries do not count tokens twice.
        if spans.build(trial, TRACE) != built:
            failures.append("같은 산출물이 다른 span 을 냈다")

        failures += _dumps(Path(tmp))

    return failures


def _dumps(root: Path) -> list[str]:
    """Converts the dumps adapters turn into ATIF; the three parsers must give the same shape."""
    failures: list[str] = []

    # The dsh envelope's `time` is in milliseconds, so every window is observed.
    dsh = _trial(root, "dsh__aBcDeFg")
    _dump(dsh, DSH_FILE, DSH_EVENTS)
    built = spans.build(dsh, TRACE)
    if built is None:
        return ["dsh 덤프가 있는 trial 에서 아무것도 나오지 않았다"]
    try:
        nodes = parse_spans(_rows(built))
    except Exception as exc:
        return [f"dsh span 을 읽는 쪽 파서가 거절했다: {type(exc).__name__}: {exc}"]

    kinds = sorted(node.kind for node in nodes)
    if kinds != ["llm", "step", "tool", "turn", "user"]:
        failures.append(f"dsh 트리 구성이 다르다: {kinds}")
    turn = next(node for node in nodes if node.kind == "turn")
    if turn.parent_span_id is not None or turn.name != deepseek_harness_agent.AGENT_NAME:
        failures.append(f"dsh turn 이 뿌리가 아니다: {turn.parent_span_id!r} {turn.name!r}")
    # The prompt a person gave must come, not context added by a plugin.
    if turn.input != "이 저장소를 고쳐라":
        failures.append(f"dsh turn 입력에 지시문이 없다: {turn.input!r}")
    if not _under_steps(nodes, turn.span_id):
        failures.append("dsh 의 llm 과 tool 이 turn 아래 step 밑에 붙지 않았다")

    call = next(node for node in nodes if node.kind == "llm")
    if call.name != "deepseek-v4-flash":
        failures.append(f"dsh llm 이름이 모델이 아니다: {call.name!r}")
    if call.output != {"message": "살펴보겠다", "reasoning": "생각했다"}:
        failures.append(f"dsh 응답이 산문과 추론으로 실리지 않았다: {call.output!r}")
    wrong = {
        # `inputTokens` 1200 plus `cacheReadTokens` 64.
        "input_tokens": (call.usage.input_tokens, 1264),
        "output_tokens": (call.usage.output_tokens, 80),
        "cached_tokens": (call.usage.cached_tokens, 64),
        "cache_write_tokens": (call.usage.cache_write_tokens, 32),
        "reasoning_tokens": (call.usage.reasoning_tokens, 17),
        # dsh's `TokenUsage` has no currency amount.
        "cost_usd": (call.usage.cost_usd, None),
    }
    for axis, (got, want) in wrong.items():
        if got != want:
            failures.append(f"dsh usage 의 {axis} 가 {got!r} 이다. {want!r} 이어야 한다")
    if (call.start, call.end) != (DSH_START / 1000, DSH_REPLY / 1000):
        failures.append(f"dsh llm 창이 스텝 시작~응답이 아니다: {call.start} ~ {call.end}")

    tool = next(node for node in nodes if node.kind == "tool")
    if tool.input != {"command": "git log"}:
        failures.append(f"dsh 툴 인자가 안 실렸다: {tool.input!r}")
    if tool.output != "c6d9997" or tool.tool_call_id != "call_1":
        failures.append(f"dsh 툴 결과가 짝지어지지 않았다: {tool.output!r} {tool.tool_call_id!r}")
    if tool.ok is not True:
        failures.append(f"dsh 툴의 성공 여부를 안 채웠다: {tool.ok!r}")
    if (tool.start, tool.end) != (DSH_CALL / 1000, DSH_RESULT / 1000):
        failures.append(f"dsh 툴 창이 호출~결과가 아니다: {tool.start} ~ {tool.end}")
    if (turn.start, turn.end) != (DSH_START / 1000, DSH_RESULT / 1000):
        failures.append(f"dsh turn 이 자식 구간을 덮지 않는다: {turn.start} ~ {turn.end}")

    # Missing input leaves `prompt_tokens` empty; missing cache reads count as 0, being optional.
    only_cache = atif_dump._dsh_metrics({"outputTokens": 5, "cacheReadTokens": 64})
    no_cache = atif_dump._dsh_metrics({"inputTokens": 30, "outputTokens": 5})
    if "prompt_tokens" in only_cache:
        failures.append(f"입력이 없는데 캐시 읽기로 prompt_tokens 를 채웠다: {only_cache!r}")
    if no_cache.get("prompt_tokens") != 30:
        failures.append(f"캐시 읽기가 없을 때 prompt_tokens 가 입력 그대로가 아니다: {no_cache!r}")

    pi = _trial(root, "pi__aBcDeFg")
    _dump(pi, PI_FILE, PI_EVENTS, noise="npm WARN deprecated something@1.0.0")
    built = spans.build(pi, TRACE)
    if built is None:
        return [*failures, "pi 덤프가 있는 trial 에서 아무것도 나오지 않았다"]
    try:
        nodes = parse_spans(_rows(built))
    except Exception as exc:
        return [*failures, f"pi span 을 읽는 쪽 파서가 거절했다: {type(exc).__name__}: {exc}"]

    kinds = sorted(node.kind for node in nodes)
    if kinds != ["llm", "llm", "step", "step", "tool", "turn", "user"]:
        failures.append(f"pi 트리 구성이 다르다: {kinds}")
    turn = next(node for node in nodes if node.kind == "turn")
    if turn.parent_span_id is not None or turn.name != Pi.name():
        failures.append(f"pi turn 이 뿌리가 아니다: {turn.parent_span_id!r} {turn.name!r}")
    if turn.input != "이 저장소를 고쳐라":
        failures.append(f"pi turn 입력에 지시문이 없다: {turn.input!r}")

    calls = sorted((node for node in nodes if node.kind == "llm"), key=lambda node: node.start)
    if calls[0].output != {"message": "살펴보겠다", "reasoning": "생각했다"}:
        failures.append(f"pi 응답이 산문과 추론으로 실리지 않았다: {calls[0].output!r}")
    wrong = {
        # `input` 1200 plus `cacheRead` 64 and `cacheWrite` 32.
        "input_tokens": (calls[0].usage.input_tokens, 1296),
        "output_tokens": (calls[0].usage.output_tokens, 80),
        "cached_tokens": (calls[0].usage.cached_tokens, 64),
        "cache_write_tokens": (calls[0].usage.cache_write_tokens, 32),
        "reasoning_tokens": (calls[0].usage.reasoning_tokens, 17),
        "cost_usd": (calls[0].usage.cost_usd, 0.012),
    }
    for axis, (got, want) in wrong.items():
        if got != want:
            failures.append(f"pi usage 의 {axis} 가 {got!r} 이다. {want!r} 이어야 한다")
    # pi includes cache writes in input, so they must not be priced twice (`spans.priced`).
    priced_calls = sorted(
        (
            node
            for node in parse_spans(_rows(spans.build(pi, TRACE, pricing=PRICING)))
            if node.kind == "llm"
        ),
        key=lambda node: node.start,
    )
    expected = (
        (1296 - 64 - 32) * PRICING["input"]
        + 64 * PRICING["cache_read"]
        + 32 * PRICING["cache_write"]
        + 80 * PRICING["output"]
    )
    if abs((priced_calls[0].usage.cost_usd or 0) - expected) > 1e-12:
        failures.append(
            f"pi 캐시 쓰기를 두 번 세거나 빠뜨린다: {priced_calls[0].usage.cost_usd} ({expected})"
        )
    # `_trial_cost` in `services/runs.py` falls back to this sum for trials without a cost.
    if round(sum(node.usage.cost_usd for node in calls if node.usage), 4) != 0.013:
        failures.append(f"pi 응답 둘의 비용이 다 실리지 않았다: {[n.usage for n in calls]}")
    if (calls[0].start, calls[0].end) != (PI_REPLY / 1000, PI_LAST / 1000):
        failures.append(f"pi llm 창이 응답의 간격이 아니다: {calls[0].start} ~ {calls[0].end}")

    tool = next(node for node in nodes if node.kind == "tool")
    if tool.input != {"command": "git log"} or tool.output != "c6d9997":
        failures.append(f"pi 툴 입출력이 안 실렸다: {tool.input!r} {tool.output!r}")
    if tool.ok is not True or tool.tool_call_id != "call_1":
        failures.append(f"pi 툴의 성공 여부나 짝이 없다: {tool.ok!r} {tool.tool_call_id!r}")
    if (tool.start, tool.end) != (PI_REPLY / 1000, PI_RESULT / 1000):
        failures.append(f"pi 툴 창이 응답~결과가 아니다: {tool.start} ~ {tool.end}")

    # A broken line must not raise: the caller's handler would drop the trial's spans entirely.
    junk = _trial(root, "junk__aBcDeFg")
    (junk / spans.AGENT_DIR).mkdir(parents=True)
    for name in (DSH_FILE, PI_FILE):
        (junk / spans.AGENT_DIR / name).write_text("{ 깨진 것\n[]\n\n", encoding="utf-8")
    try:
        _adapt(junk)
        if spans.build(junk, TRACE) is not None:
            failures.append("깨진 덤프에서 무엇인가 나왔다")
    except Exception as exc:
        failures.append(f"깨진 덤프에서 파서가 예외를 냈다: {type(exc).__name__}: {exc}")

    quiet = _trial(root, "quiet__aBcDeFg")
    _dump(quiet, PI_FILE, [{"type": "agent_start"}, {"type": "turn_start"}])
    if spans.build(quiet, TRACE) is not None:
        failures.append("span 이 될 이벤트가 없는 덤프에서 무엇인가 나왔다")

    # Tool output in the same pipe can bring non-UTF-8 bytes.
    raw = _trial(root, "raw__aBcDeFg")
    (raw / spans.AGENT_DIR).mkdir(parents=True)
    lines = [json.dumps(event, ensure_ascii=False).encode("utf-8") for event in PI_EVENTS]
    lines.insert(1, b"\xff\xfe binary from a bash tool")
    (raw / spans.AGENT_DIR / PI_FILE).write_bytes(b"\n".join(lines) + b"\n")
    _adapt(raw)
    built = spans.build(raw, TRACE)
    if built is None:
        failures.append("못 읽는 바이트 하나에 덤프 전체를 버렸다")
    else:
        kinds = sorted(node.kind for node in parse_spans(_rows(built)))
        if kinds != ["llm", "llm", "step", "step", "tool", "turn", "user"]:
            failures.append(f"못 읽는 바이트가 섞인 덤프에서 span 이 빠졌다: {kinds}")

    # A repeated call id must not give the earlier call the later result.
    reused = _trial(root, "reused__aBcDeFg")
    _dump(
        reused,
        DSH_FILE,
        [
            _dsh_reply(500),
            _dsh_call("c1", 1000, "ls"),
            _dsh_settled("c1", 2000, "앞 결과", is_error=False),
            _dsh_call("c1", 3000, "cat"),
            _dsh_settled("c1", 4000, "뒤 결과", is_error=True),
        ],
    )
    # Both parsers use `_take`, so both are checked.
    pi_reused = _trial(root, "pi-reused__aBcDeFg")
    _dump(
        pi_reused,
        PI_FILE,
        [
            _pi_call("c1", 1000, "ls"),
            _pi_settled("c1", 2000, "앞 결과", is_error=False),
            _pi_call("c1", 3000, "cat"),
            _pi_settled("c1", 4000, "뒤 결과", is_error=True),
        ],
    )
    want = [("앞 결과", True, 2.0), ("뒤 결과", False, 4.0)]
    for label, trial in (("dsh", reused), ("pi", pi_reused)):
        tools = sorted(
            (node for node in parse_spans(_rows(spans.build(trial, TRACE))) if node.kind == "tool"),
            key=lambda node: node.start,
        )
        got = [(node.output, node.ok, node.end) for node in tools]
        if got != want:
            failures.append(f"{label}: 겹친 호출 id 의 결과가 순서대로 나뉘지 않았다: {got}")

    failures += _malformed(root)
    failures += _prime_sessions(root)
    failures += _prime_grandchild(root)
    return failures


def _epoch_of(stamp: str) -> float:
    """One time value for the test, made with the same function the converter uses."""
    mark = spans.epoch(stamp)
    assert mark is not None
    return mark


def _pi_call(call_id: str, time: int, name: str) -> dict:
    """One pi assistant `message_end` line calling one tool."""
    return {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "model": "m",
            "timestamp": time,
            "content": [{"type": "toolCall", "id": call_id, "name": name, "arguments": {}}],
        },
    }


def _pi_settled(call_id: str, time: int, text: str, *, is_error: bool) -> dict:
    """One pi toolResult `message_end` line."""
    return {
        "type": "message_end",
        "message": {
            "role": "toolResult",
            "toolCallId": call_id,
            "toolName": "bash",
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
            "timestamp": time,
        },
    }


def _dsh_reply(time: int | None) -> dict:
    """One dsh `assistant/message` line that made a tool call. With `time` None, no time is carried.

    Tool calls go on the preceding response's step, so a dump needs one.
    """
    event: dict = {"type": "assistant/message", "data": {"turn": 1, "step": 1, "message": {}}}
    if time is not None:
        event["time"] = time
    return event


def _dsh_call(call_id: str, time: int, name: str) -> dict:
    """One dsh `tool/call` line."""
    return {
        "type": "tool/call",
        "time": time,
        "data": {"turn": 1, "step": 1, "callId": call_id, "name": name, "arguments": "{}"},
    }


def _dsh_settled(call_id: str, time: int, text: str, *, is_error: bool) -> dict:
    """One dsh `tool/result` line."""
    return {
        "type": "tool/result",
        "time": time,
        "data": {
            "turn": 1,
            "step": 1,
            "message": {
                "content": [
                    {
                        "type": "tool-result",
                        "toolCallId": call_id,
                        "content": [{"type": "text", "text": text}],
                        "isError": is_error,
                    }
                ]
            },
        },
    }


def _prime_message(role: str, time: int, **fields) -> dict:
    """One `message` row of a prime-agent session file."""
    return {
        "type": "message",
        "id": f"m{time}",
        "message": {"role": role, "timestamp": time, **fields},
    }


def _prime_session(path: Path, rows: list[dict]) -> None:
    """One session file with a header."""
    path.parent.mkdir(parents=True, exist_ok=True)
    header = {"type": "session", "version": 3, "id": path.stem, "cwd": "/app"}
    path.write_text("".join(json.dumps(r) + "\n" for r in [header, *rows]), encoding="utf-8")


def _prime_usage(uncached: int, output: int, cache: int, cost: float) -> dict:
    return {"input": uncached, "output": output, "cacheRead": cache, "cost": {"total": cost}}


def _prime_sessions(root: Path) -> list[str]:
    """Converts prime-agent session files into parent and child turns, ignoring the ATIF harbor's
    ACP converter leaves without tokens or times."""
    from agents.prime_agent import SESSION_DIR

    failures = []
    if SESSION_DIR.parent.name != PRIME_DIR:
        failures.append(f"어댑터의 세션 자리가 {PRIME_DIR!r} 이 아니다: {SESSION_DIR}")

    trial = _trial(root, "prime__aBcDeFg")
    base = trial / spans.AGENT_DIR / PRIME_DIR
    _prime_session(
        base / "sessions" / "P.jsonl",
        [
            {"type": "custom", "id": "c", "customType": "harness-digest"},
            _prime_message("user", 1756699953000, content=[{"type": "text", "text": "고쳐라"}]),
            _prime_message(
                "assistant",
                1756699954000,
                model="z-ai/glm-5.2",
                usage=_prime_usage(700, 20, 300, 0.001),
                content=[{"type": "toolCall", "id": "call_1", "name": "ipython", "arguments": {}}],
            ),
            _prime_message(
                "toolResult",
                1756699956000,
                toolCallId="call_1",
                isError=False,
                content=[{"type": "text", "text": "spawned"}],
            ),
            _prime_message(
                "assistant",
                1756699960000,
                model="z-ai/glm-5.2",
                usage=_prime_usage(800, 30, 300, 0.002),
                content=[{"type": "text", "text": "끝"}],
            ),
        ],
    )
    _prime_session(
        base / "session-artifacts" / "P" / "sub-1" / "C.jsonl",
        [
            _prime_message("user", 1756699957000, content=[{"type": "text", "text": "say hi"}]),
            _prime_message(
                "assistant",
                1756699958000,
                model="z-ai/glm-5.2",
                usage=_prime_usage(500, 10, 100, 0.0005),
                content=[{"type": "text", "text": "hi"}],
            ),
        ],
    )
    # JSONL without a session header must be skipped.
    (base / "session-artifacts" / "P" / "semantic-edges.jsonl").write_text(
        json.dumps({"type": "message", "message": {"role": "assistant", "content": []}}) + "\n"
    )
    _write(trial, _trajectory("prime-agent", [_agent_step(1, message="atif")]))
    _adapt(trial)

    built = spans.build(trial, TRACE)
    rows = [json.loads(line) for line in built[1].splitlines()] if built else []
    kinds = sorted(row["type"] for row in rows)
    if kinds != [
        "llm",
        "llm",
        "llm",
        "step",
        "step",
        "step",
        "tool",
        "turn",
        "turn",
        "user",
        "user",
    ]:
        return failures + [f"세션 파일 두 개를 turn 둘로 옮기지 않았다: {kinds}"]
    turns = {row["name"]: row for row in rows if row["type"] == "turn"}
    if set(turns) != {prime_agent.RUNTIME_NAME, "sub-1"}:
        failures.append(f"turn 이름이 runtime 이름과 하위 에이전트 디렉터리가 아니다: {set(turns)}")
    elif turns["sub-1"]["parent_span_id"] != turns[prime_agent.RUNTIME_NAME]["span_id"]:
        failures.append("하위 에이전트 turn 이 부모 turn 아래에 붙지 않았다")
    if len({row["span_id"] for row in rows}) != len(rows):
        failures.append("세션 둘의 span 식별자가 겹쳤다")
    if "atif" in json.dumps(rows, ensure_ascii=False):
        failures.append("같은 trial 의 ATIF 를 함께 옮겼다")

    usages = [node.usage for node in parse_spans(_rows(built)) if node.usage]
    total = (sum(u.input_tokens for u in usages), sum(u.output_tokens for u in usages))
    if total != (700 + 300 + 800 + 300 + 500 + 100, 60):
        failures.append(f"세 호출의 토큰 합이 아니다(입력은 캐시 포함): {total}")
    child_steps = {
        r["span_id"]
        for r in rows
        if r["type"] == "step" and r["parent_span_id"] == turns.get("sub-1", {}).get("span_id")
    }
    child_llm = [r for r in rows if r["type"] == "llm" and r["parent_span_id"] in child_steps]
    if len(child_llm) != 1 or child_llm[0]["start"] != 1756699958.0:
        failures.append(f"하위 에이전트의 호출이 제 시각으로 놓이지 않았다: {child_llm}")
    tool = next(r for r in rows if r["type"] == "tool")
    if tool["ok"] is not True:
        failures.append(f"툴 결과의 성공 여부를 옮기지 않았다: {tool['ok']!r}")
    return failures


def _prime_grandchild(root: Path) -> list[str]:
    """A session a sub-agent launched attaches under its parent even when read before that parent.

    The grandchild path `C/sub-2/A` sorts before the child's `P/sub-1/C`.
    """
    trial = _trial(root, "prime-grandchild__aBcDeFg")
    base = trial / spans.AGENT_DIR / PRIME_DIR
    reply = [
        _prime_message("user", 1756699953000, content=[{"type": "text", "text": "x"}]),
        _prime_message(
            "assistant",
            1756699954000,
            model="z-ai/glm-5.2",
            usage=_prime_usage(10, 1, 0, 0.0001),
            content=[{"type": "text", "text": "y"}],
        ),
    ]
    _prime_session(base / "sessions" / "P.jsonl", reply)
    _prime_session(base / "session-artifacts" / "P" / "sub-1" / "C.jsonl", reply)
    _prime_session(base / "session-artifacts" / "C" / "sub-2" / "A.jsonl", reply)
    _adapt(trial)

    built = spans.build(trial, TRACE)
    rows = [json.loads(line) for line in built[1].splitlines()] if built else []
    turns = {row["name"]: row for row in rows if row["type"] == "turn"}
    if set(turns) != {prime_agent.RUNTIME_NAME, "sub-1", "sub-2"}:
        return [f"세 세션의 turn 이 아니다: {sorted(turns)}"]
    failures = []
    if turns["sub-1"]["parent_span_id"] != turns[prime_agent.RUNTIME_NAME]["span_id"]:
        failures.append("자식 turn 이 부모 turn 아래에 붙지 않았다")
    if turns["sub-2"]["parent_span_id"] != turns["sub-1"]["span_id"]:
        failures.append("먼저 읽힌 손자 turn 이 자식 turn 아래에 붙지 않았다")
    if spans.build(trial, TRACE) != built:
        failures.append("같은 산출물이 다른 span 을 냈다")
    return failures


def _sub(trajectory_id: str | None, name: str, *steps: Step) -> Trajectory:
    """One sub-trajectory; embedded ones need `trajectory_id` to pass the spec model."""
    return Trajectory(
        schema_version="ATIF-v1.7",
        trajectory_id=trajectory_id,
        agent=Agent(name=name, version="unknown", model_name="openrouter/x/y"),
        steps=list(steps),
    )


def _reply(step_id: int, prompt: int, **kwargs) -> Step:
    """An agent step with tokens. The input token count tells which call it is."""
    metrics = Metrics(prompt_tokens=prompt, completion_tokens=1)
    return _agent_step(step_id, message="응답", metrics=metrics, **kwargs)


def _summary_system(step_id: int, *paths: str, copied: bool = False) -> Step:
    """terminus-2's summary system step, referencing file names (harbor 0.25.0)."""
    return Step(
        step_id=step_id,
        source="system",
        message="Performed context summarization and handoff to continue task.",
        observation=Observation(
            results=[
                ObservationResult(
                    subagent_trajectory_ref=[
                        SubagentTrajectoryRef(session_id="s", trajectory_path=path)
                        for path in paths
                    ]
                )
            ]
        ),
        is_copied_context=copied or None,
    )


def _subagent_refs(root: Path) -> list[str]:
    """Follows sub-trajectory references (`subagent_trajectory_ref`) and attaches sub turns where
    they were launched.

    Covers both ATIF-v1.7 shapes: embedded by `trajectory_id` and separate files by
    `trajectory_path`. Bad or outside paths skip only that reference.
    """
    failures = []

    # Ids and order of unreferenced subagents. The turn, llm and tool ids must stay fixed, also
    # after user steps became spans (#1849): different ids on re-upload would add the same calls
    # again and lose the spans that stored analysis results point to.
    plain = Trajectory(
        schema_version="ATIF-v1.7",
        agent=Agent(name="parent", version="unknown", model_name="m/x"),
        steps=[
            Step(step_id=1, source="user", message="task"),
            _agent_step(
                2,
                tool_calls=[ToolCall(tool_call_id="c1", function_name="task", arguments={})],
                observation=Observation(results=[ObservationResult(source_call_id="c1")]),
            ),
        ],
        subagent_trajectories=[
            Trajectory(
                schema_version="ATIF-v1.7",
                trajectory_id=tid,
                agent=Agent(name=name, version="unknown", model_name="m/x"),
                steps=[
                    Step(step_id=1, source="user", message="go"),
                    _agent_step(2, message="done", metrics=Metrics(prompt_tokens=10)),
                ],
            )
            for tid, name in (("A", "sub-a"), ("B", "sub-b"))
        ],
    )
    made = [
        [span["type"], span["name"], span["span_id"], span["parent_span_id"]]
        for span in spans.from_atif(plain.to_json_dict(), TRACE, floor=0.0)
    ]
    expected = [
        ["turn", "parent", "1d0f05b5873969b3", None],
        ["user", "step 1", "380cb328b40f5239", "1d0f05b5873969b3"],
        ["step", "step 2", "b57f911ffb52fd54", "1d0f05b5873969b3"],
        ["llm", "m/x", "646ad86b08c7036b", "b57f911ffb52fd54"],
        ["tool", "task", "c3177c7ff6a1dd49", "b57f911ffb52fd54"],
        ["turn", "sub-a", "dfa97e45b4fe6f6c", "1d0f05b5873969b3"],
        ["user", "step 1", "18b61b4a9de5380c", "dfa97e45b4fe6f6c"],
        ["step", "step 2", "65de7c3c91c94c5b", "dfa97e45b4fe6f6c"],
        ["llm", "m/x", "de8b3ba38dd4fc4e", "65de7c3c91c94c5b"],
        ["turn", "sub-b", "b2d84bde19803271", "1d0f05b5873969b3"],
        ["user", "step 1", "3ef0a2c2d349be5f", "b2d84bde19803271"],
        ["step", "step 2", "6c5d97ebbadc133e", "b2d84bde19803271"],
        ["llm", "m/x", "5d2d6462a0c4f9a3", "6c5d97ebbadc133e"],
    ]
    if made != expected:
        failures.append(f"참조 없는 하위의 식별자나 순서가 바뀌었다: {made}")

    # The second result points to A once more, and nothing points to C.
    embedded = Trajectory(
        schema_version="ATIF-v1.7",
        agent=Agent(name="parent", version="unknown", model_name="openrouter/x/y"),
        steps=[
            Step(step_id=1, source="user", message="둘에게 맡겨라"),
            _reply(
                2,
                1000,
                tool_calls=[
                    ToolCall(tool_call_id="c1", function_name="task", arguments={}),
                    ToolCall(tool_call_id="c2", function_name="task", arguments={}),
                ],
                observation=Observation(
                    results=[
                        ObservationResult(
                            source_call_id="c1",
                            content="A 끝",
                            subagent_trajectory_ref=[SubagentTrajectoryRef(trajectory_id="A")],
                        ),
                        ObservationResult(
                            source_call_id="c2",
                            content="B 끝",
                            subagent_trajectory_ref=[
                                SubagentTrajectoryRef(trajectory_id="B"),
                                SubagentTrajectoryRef(trajectory_id="A"),
                            ],
                        ),
                    ]
                ),
            ),
        ],
        subagent_trajectories=[
            _sub("C", "sub-c", _reply(1, 30)),
            _sub("A", "sub-a", _reply(1, 10)),
            _sub("B", "sub-b", _reply(1, 20)),
        ],
    )
    rows = spans.from_atif(embedded.to_json_dict(), TRACE, floor=0.0)
    turns = {row["name"]: row["span_id"] for row in rows if row["type"] == "turn"}
    parents = {row["name"]: row["parent_span_id"] for row in rows if row["type"] == "turn"}
    tools = {
        json.loads(row["attrs"]).get("tool_call_id"): row["span_id"]
        for row in rows
        if row["type"] == "tool"
    }
    want = {"sub-a": tools.get("c1"), "sub-b": tools.get("c2"), "sub-c": turns.get("parent")}
    if {name: parents.get(name) for name in want} != want:
        failures.append(f"부모에 넣은 하위가 그것을 띄운 tool 아래에 붙지 않았다: {parents}")
    inputs = sorted(
        json.loads(row["attrs"])["usage"]["input"] for row in rows if row["type"] == "llm"
    )
    if inputs != [10, 20, 30, 1000]:
        failures.append(f"두 번 가리킨 하위를 두 번 실었거나 빠뜨렸다: {inputs}")

    # terminus-2: a summary step points to three files, and one sub file points back to itself.
    trial = _trial(root, "summarized-refs__aBcDeFg")
    _write(
        trial,
        _trajectory(
            "terminus-2",
            [
                Step(step_id=1, source="user", message="과제"),
                _reply(2, 100),
                _summary_system(
                    3,
                    "trajectory.summarization-1-summary.json",
                    "trajectory.summarization-1-questions.json",
                    "trajectory.summarization-1-answers.json",
                ),
                Step(step_id=4, source="user", message="넘김"),
                _reply(
                    5,
                    200,
                    tool_calls=[ToolCall(tool_call_id="c9", function_name="task", arguments={})],
                    observation=Observation(
                        results=[
                            ObservationResult(
                                source_call_id="c9",
                                subagent_trajectory_ref=[
                                    SubagentTrajectoryRef(trajectory_path="nested/child.json")
                                ],
                            )
                        ]
                    ),
                ),
                _summary_system(6, "copied-only.json", copied=True),
                # Paths that cannot be resolved or read: NUL, a symlink loop, a directory.
                _summary_system(
                    7, "../outside.json", "missing.json", "bad\x00.json", "loop-a.json", "nested"
                ),
            ],
        ),
    )
    # summary and answers repeat the main steps as copied steps (harbor 0.25.0).
    copied = [
        Step(step_id=1, source="user", message="과제", is_copied_context=True),
        Step(step_id=2, source="agent", message="응답", is_copied_context=True),
    ]
    records = (("summary", 50, copied), ("questions", 20, []), ("answers", 60, copied))
    for kind, prompt, head in records:
        steps = [*head, Step(step_id=len(head) + 1, source="user", message=f"{kind} 요청")]
        steps.append(_reply(len(steps) + 1, prompt))
        _write(
            trial,
            _sub(None, f"terminus-2-summarization-{kind}", *steps),
            name=f"trajectory.summarization-1-{kind}.json",
        )
    (trial / spans.AGENT_DIR / "nested").mkdir()
    _write(
        trial,
        _sub(
            None,
            "child",
            _reply(
                1,
                7,
                tool_calls=[ToolCall(tool_call_id="c1", function_name="task", arguments={})],
                observation=Observation(
                    results=[
                        ObservationResult(
                            source_call_id="c1",
                            subagent_trajectory_ref=[
                                SubagentTrajectoryRef(trajectory_path="nested/child.json")
                            ],
                        )
                    ]
                ),
            ),
        ),
        name="nested/child.json",
    )
    for name, prompt in (("copied-only.json", 3000), ("../outside.json", 4000)):
        _write(trial, _sub(None, name, _reply(1, prompt)), name=name)
    (trial / spans.AGENT_DIR / "loop-a.json").symlink_to("loop-b.json")
    (trial / spans.AGENT_DIR / "loop-b.json").symlink_to("loop-a.json")

    built = spans.build(trial, TRACE)
    rows = [json.loads(line) for line in built[1].splitlines()] if built else []
    turns = {row["name"]: row for row in rows if row["type"] == "turn"}
    kinds = ("summary", "questions", "answers")
    expected_turns = {"terminus-2", "child", *(f"terminus-2-summarization-{k}" for k in kinds)}
    if set(turns) != expected_turns:
        return failures + [f"따라간 하위 파일이 아니다: {sorted(turns)}"]
    main = turns["terminus-2"]["span_id"]
    # The summarization system step (3) has no paired tool, so its subagent goes under the step of
    # agent step 2 right before it. Under the turn, the Metrics table, which counts per step row,
    # would not count that summarization in any row.
    before = next(
        (
            row["span_id"]
            for row in rows
            if row["type"] == "step" and row["name"] == "step 2" and row["parent_span_id"] == main
        ),
        None,
    )
    for kind in kinds:
        if turns[f"terminus-2-summarization-{kind}"]["parent_span_id"] != before:
            failures.append(f"요약 {kind} turn 이 요약 직전 agent 스텝의 step 아래에 붙지 않았다")
    tool = next(row for row in rows if row["type"] == "tool" and row["name"] == "task")
    if turns["child"]["parent_span_id"] != tool["span_id"]:
        failures.append("파일로 둔 하위가 그것을 띄운 tool 아래에 붙지 않았다")
    nodes = parse_spans(_rows(built))
    inputs = sorted(node.usage.input_tokens for node in nodes if node.usage)
    if inputs != [7, 20, 50, 60, 100, 200]:
        failures.append(f"요약 호출의 토큰이 한 번씩 실리지 않았다(복사 스텝, 고리 포함): {inputs}")
    # Sub steps cannot be fork points, so only the main calls carry positions.
    points = sorted(node.step.step_id for node in nodes if node.kind == "llm" and node.step)
    if points != [2, 5]:
        failures.append(f"fork 지점을 실은 llm 이 본편 스텝 둘이 아니다: {points}")
    if len({row["span_id"] for row in rows}) != len(rows):
        failures.append("하위 파일의 span 식별자가 겹쳤다")
    if spans.build(trial, TRACE) != built:
        failures.append("같은 산출물이 다른 span 을 냈다")
    # Without the agent directory, file references are not followed.
    alone = json.loads((trial / spans.AGENT_DIR / spans.TRAJECTORY_FILE).read_text())
    names = {
        row["name"] for row in spans.from_atif(alone, TRACE, floor=0.0) if row["type"] == "turn"
    }
    if names != {"terminus-2"}:
        failures.append("agent 디렉터리 없이 파일 참조를 따랐다")
    return failures


def _steps() -> list[str]:
    """One step span per agent step, with that step's llm and tools under it.

    The shape is terminus-2's: nine agent steps with 7/5/2/3/4/4/4/2/1 tools, where one step's
    tool window overlaps the next step's llm window (the intervals adapters put in
    `extra.studio`). Using the children's span as the step window would make neighboring steps
    overlap and the steps' total time exceed the turn's. Steps carry no usage, and the llm and tool
    ids and the turn's window are the same as without steps. A subagent without a paired tool
    (summarization system step) goes under the step of the agent step right before it, or under
    the turn when no agent step came before.
    """
    failures = []
    base = 1_800_000_000.0
    counts = (7, 5, 2, 3, 4, 4, 4, 2, 1)
    steps: list[dict] = [{"step_id": 1, "source": "user", "message": "과제"}]
    opened = base
    for index, count in enumerate(counts):
        tool_start, tool_end = opened + 13.4, opened + 35.4
        window = {spans.EXTRA_START: tool_start, spans.EXTRA_END: tool_end}
        steps.append(
            {
                "step_id": index + 2,
                "source": "agent",
                "message": "",
                "metrics": {
                    "prompt_tokens": 100,
                    "completion_tokens": 5,
                    "cost_usd": 0.01,
                },
                "extra": {
                    spans.EXTRA_NAMESPACE: {
                        spans.EXTRA_START: opened,
                        spans.EXTRA_END: opened + 11.3,
                    }
                },
                "tool_calls": [
                    {
                        "tool_call_id": f"c{index}-{k}",
                        "function_name": "bash_command",
                        "arguments": {},
                        "extra": {spans.EXTRA_NAMESPACE: window},
                    }
                    for k in range(count)
                ],
            }
        )
        # The next call starts before this step's tools end.
        opened = tool_start + 0.1
    summary = {
        "step_id": 11,
        "source": "system",
        "message": "summarized",
        "observation": {"results": [{"subagent_trajectory_ref": [{"trajectory_id": "summary"}]}]},
    }
    steps.insert(-1, summary)
    sub = {
        "trajectory_id": "summary",
        "agent": {"name": "terminus-2-summarization-summary", "model_name": "m/x"},
        "steps": [{"step_id": 1, "source": "agent", "message": "요약"}],
    }
    trajectory = {
        "agent": {"name": "terminus-2", "model_name": "m/x"},
        "steps": steps,
        "subagent_trajectories": [sub],
    }
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    kinds = {row["span_id"]: row["type"] for row in rows}
    pairs = {}
    for row in rows:
        pair = (row["type"], kinds.get(row["parent_span_id"]))
        pairs[pair] = pairs.get(pair, 0) + 1
    # Nine steps and llm spans in the main trajectory, plus one of each in the summary subagent.
    want = {
        ("turn", None): 1,
        ("user", "turn"): 1,
        ("system", "turn"): 1,
        ("step", "turn"): 10,
        ("llm", "step"): 10,
        ("tool", "step"): 32,
        ("turn", "step"): 1,
    }
    if pairs != want:
        return [f"(종류, 부모 종류)의 수가 다르다: {pairs}"]
    turn = next(row for row in rows if row["type"] == "turn" and row["parent_span_id"] is None)
    own = [
        row for row in rows if row["type"] == "step" and row["parent_span_id"] == turn["span_id"]
    ]
    windows = sorted((row["start"], row["end"]) for row in own)
    if any(left[1] > right[0] for left, right in zip(windows, windows[1:], strict=False)):
        failures.append(f"이웃 step 의 창이 겹친다: {windows}")
    if sum(end - start for start, end in windows) > turn["end"] - turn["start"]:
        failures.append("step 시간의 합이 turn 시간을 넘는다")
    if any("usage" in json.loads(row["attrs"]) for row in rows if row["type"] == "step"):
        failures.append("step 이 usage 를 실었다")
    children = [row for row in rows if row["type"] in ("llm", "tool")]
    mine = {row["span_id"] for row in own}
    main = [row for row in children if row["parent_span_id"] in mine]
    if (turn["start"], turn["end"]) != (
        min(row["start"] for row in main),
        max(row["end"] for row in main),
    ):
        failures.append("turn 의 창이 llm 과 tool 의 창과 다르다")
    # llm and tool ids follow the same rule as before steps were added (`llm::`, `tool::` keys).
    llm_ids = {spans._span_id(TRACE, f"llm::0::{n}") for n in range(2, 11)}
    tool_ids = {
        spans._span_id(TRACE, f"tool::0::{n + 2}::{k}")
        for n, count in enumerate(counts)
        for k in range(count)
    }
    if not llm_ids | tool_ids <= {row["span_id"] for row in children}:
        failures.append("llm 이나 tool 의 식별자가 바뀌었다")
    # The agent step right before the summarization system step (11) is 9.
    nested = next(row for row in rows if row["type"] == "turn" and row["parent_span_id"])
    holder = next((row for row in rows if row["span_id"] == nested["parent_span_id"]), {})
    if holder.get("name") != "step 9" or holder.get("parent_span_id") != turn["span_id"]:
        failures.append(f"요약 하위 turn 이 직전 agent 스텝의 step 아래가 아니다: {holder}")

    # A summarization with no agent step before it goes under the turn.
    first = {**trajectory, "steps": [steps[0], summary, *steps[1:-2], steps[-1]]}
    rows = spans.from_atif(first, TRACE, floor=0.0)
    turn = next(row for row in rows if row["type"] == "turn" and row["parent_span_id"] is None)
    nested = next(row for row in rows if row["type"] == "turn" and row["parent_span_id"])
    if nested["parent_span_id"] != turn["span_id"]:
        failures.append("앞 agent 스텝이 없는 요약 하위 turn 이 turn 아래가 아니다")

    # A step without timestamps sits at floor with zero width. Steps are cut in time order, not
    # step order, so the step before it does not shrink to zero width and lose its call's time.
    timed = [step for step in steps if step["source"] == "agent"][:3]
    blank = {"step_id": 99, "source": "agent", "message": "", "tool_calls": []}
    rows = spans.from_atif(
        {"agent": trajectory["agent"], "steps": [timed[0], timed[1], blank, timed[2]]},
        TRACE,
        floor=base - 100,
    )
    kinds = {row["span_id"]: row["type"] for row in rows}
    by_step = {}
    for row in rows:
        if row["type"] in ("llm", "tool"):
            by_step.setdefault(row["parent_span_id"], []).append(row)
    for row in rows:
        if row["type"] != "step":
            continue
        kids = by_step.get(row["span_id"], [])
        low, high = min(k["start"] for k in kids), max(k["end"] for k in kids)
        if not low <= row["start"] <= row["end"] <= high:
            failures.append(f"{row['name']} 의 창이 자식 구간 밖이다: {row}")
        if high > low and row["end"] <= row["start"]:
            failures.append(f"시각 없는 스텝 때문에 {row['name']} 이 폭 0 으로 줄었다")
    if sum(kind == "step" for kind in kinds.values()) != 4:
        failures.append("시각 없는 스텝의 step 이 없다")
    return failures


def _malformed(root: Path) -> list[str]:
    """Dumps missing fields the spec requires, with reversed times, or with colliding pairing keys.

    None of these fail a run; they only show as a wrong trace view. Checked: unique identifiers,
    no negative widths, no overwritten pairs, no borrowed times, no orphan results on keyless calls.
    """
    failures: list[str] = []
    cases = {
        # Two dsh responses without `turn` and `step`.
        "dsh 응답에 turn·step 이 없다": (
            DSH_FILE,
            [
                {"type": "assistant/message", "time": 1000, "data": {"message": {}}},
                {"type": "assistant/message", "time": 2000, "data": {"message": {}}},
            ],
        ),
        # A dsh tool whose result comes earlier than the call.
        "dsh 툴의 결과가 호출보다 이르다": (
            DSH_FILE,
            [
                _dsh_reply(4000),
                {
                    "type": "tool/call",
                    "time": 5000,
                    "data": {"turn": 1, "step": 1, "callId": "c1", "name": "bash"},
                },
                {
                    "type": "tool/result",
                    "time": 3000,
                    "data": {
                        "turn": 1,
                        "step": 1,
                        "message": {
                            "content": [{"type": "tool-result", "toolCallId": "c1", "content": []}]
                        },
                    },
                },
            ],
        ),
        # Two pi tool calls without `id`.
        "pi 툴 호출에 id 가 없다": (
            PI_FILE,
            [
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "model": "m",
                        "timestamp": 1000,
                        "content": [
                            {"type": "toolCall", "name": "bash"},
                            {"type": "toolCall", "name": "read"},
                        ],
                    },
                }
            ],
        ),
    }
    # Directory names come from the order, since labels could collide.
    for index, (label, (name, events)) in enumerate(cases.items()):
        trial = _trial(root, f"broken-{index}__aBcDeFg")
        _dump(trial, name, events)
        built = spans.build(trial, TRACE)
        if built is None:
            failures.append(f"{label}: span 이 하나도 나오지 않았다")
            continue
        rows = [json.loads(line) for line in built[1].splitlines()]
        ids = [row["span_id"] for row in rows]
        if len(set(ids)) != len(ids):
            failures.append(f"{label}: span 식별자가 겹친다 ({ids})")
        inverted = [
            (row["type"], row["start"], row["end"]) for row in rows if row["end"] < row["start"]
        ]
        if inverted:
            failures.append(f"{label}: 폭이 음수인 span 이 있다 ({inverted})")

    # A response whose step start does not pair must sit at its own time with zero width.
    stolen = {
        # A `step/start` missing fields must not pair with every response missing them too.
        "칸이 빠진 스텝 시작": [
            {"type": "step/start", "time": 1000, "data": {}},
            {"type": "assistant/message", "time": 5000, "data": {"message": {}}},
            {"type": "assistant/message", "time": 9000, "data": {"message": {}}},
        ],
        # The same `(turn, step)` twice.
        "두 번 온 같은 스텝": [
            {"type": "step/start", "time": 5000, "data": {"turn": 1, "step": 1}},
            {"type": "step/start", "time": 9000, "data": {"turn": 1, "step": 1}},
            {"type": "assistant/message", "time": 5500, "data": {"turn": 1, "step": 1}},
            {"type": "assistant/message", "time": 9500, "data": {"turn": 1, "step": 1}},
        ],
    }
    want = {
        "칸이 빠진 스텝 시작": [(5.0, 5.0), (9.0, 9.0)],
        "두 번 온 같은 스텝": [(5.0, 5.5), (9.0, 9.5)],
    }
    for index, (label, events) in enumerate(stolen.items()):
        trial = _trial(root, f"stolen-{index}__aBcDeFg")
        _dump(trial, DSH_FILE, events)
        windows = sorted(
            (node.start, node.end)
            for node in parse_spans(_rows(spans.build(trial, TRACE)))
            if node.kind == "llm"
        )
        if windows != want[label]:
            failures.append(f"{label}: 응답이 남의 시작 시각을 집어 갔다: {windows}")

    # Tools of a response without a time sit at the result time with zero width. The result time
    # is after the trial start so `_bounds`'s negative guard does not hide a regression.
    settled_at = _epoch_of(STARTED) + 7
    for label, name, events in (
        (
            "pi",
            PI_FILE,
            [
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "model": "m",
                        "content": [
                            {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {}}
                        ],
                    },
                },
                _pi_settled("c1", int(settled_at * 1000), "결과", is_error=False),
            ],
        ),
        (
            "dsh",
            DSH_FILE,
            [
                _dsh_reply(None),
                {"type": "tool/call", "data": {"turn": 1, "step": 1, "callId": "c1", "name": "b"}},
                _dsh_settled("c1", int(settled_at * 1000), "결과", is_error=False),
            ],
        ),
    ):
        timeless = _trial(root, f"timeless-{label}__aBcDeFg")
        _dump(timeless, name, events)
        tool = next(
            node for node in parse_spans(_rows(spans.build(timeless, TRACE))) if node.kind == "tool"
        )
        if (tool.start, tool.end) != (settled_at, settled_at):
            failures.append(
                f"{label}: 시각 없는 응답의 툴이 폭을 지어냈다: {tool.start} ~ {tool.end}"
            )

    # Results without a pair do not attach to keyless calls, in both parsers.
    orphans = {
        "dsh": (
            DSH_FILE,
            [
                _dsh_reply(4000),
                {"type": "tool/call", "time": 5000, "data": {"turn": 1, "step": 1, "name": "bash"}},
                {
                    "type": "tool/result",
                    "time": 8000,
                    "data": {
                        "turn": 1,
                        "step": 1,
                        "message": {
                            "content": [
                                {
                                    "type": "tool-result",
                                    "content": [{"type": "text", "text": "남의 결과"}],
                                    "isError": True,
                                }
                            ]
                        },
                    },
                },
            ],
        ),
        "pi": (
            PI_FILE,
            [
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "model": "m",
                        "timestamp": 5000,
                        "content": [{"type": "toolCall", "name": "bash", "arguments": {}}],
                    },
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "toolResult",
                        "content": [{"type": "text", "text": "남의 결과"}],
                        "isError": True,
                        "timestamp": 8000,
                    },
                },
            ],
        ),
    }
    for label, (name, events) in orphans.items():
        orphan = _trial(root, f"orphan-{label}__aBcDeFg")
        _dump(orphan, name, events)
        tool = next(
            node for node in parse_spans(_rows(spans.build(orphan, TRACE))) if node.kind == "tool"
        )
        if tool.output is not None or tool.ok is not None:
            failures.append(
                f"{label}: 짝 없는 결과가 엉뚱한 호출에 붙었다: {tool.output!r} {tool.ok!r}"
            )

    failures += _unhashable(root)
    return failures


def _adapter_atif() -> list[str]:
    """Checks that the ATIF the adapters write from normal dumps passes harbor's ATIF model."""
    failures = []
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        reply = [
            _prime_message("user", 1756699953000, content=[{"type": "text", "text": "x"}]),
            _prime_message(
                "assistant",
                1756699954000,
                model="m",
                usage=_prime_usage(10, 1, 0, 0.0001),
                content=[{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {}}],
            ),
            _prime_message(
                "toolResult",
                1756699955000,
                toolCallId="c1",
                isError=False,
                content=[{"type": "text", "text": "y"}],
            ),
        ]
        _prime_session(base / "sessions" / "P.jsonl", reply)
        _prime_session(base / "session-artifacts" / "P" / "sub-1" / "C.jsonl", reply)
        made = {
            "dsh": atif_dump.from_deepseek_harness(DSH_EVENTS, deepseek_harness_agent.AGENT_NAME),
            "pi": atif_dump.from_pi(PI_EVENTS, Pi.name()),
            "prime-agent": atif_dump.from_prime_agent(base, prime_agent.RUNTIME_NAME),
        }
    for label, trajectory in made.items():
        try:
            Trajectory.model_validate(trajectory)
        except Exception as exc:
            failures.append(f"{label}: 어댑터가 쓴 ATIF 를 규격 모델이 거절했다: {exc}")
    subagents = (made["prime-agent"] or {}).get("subagent_trajectories") or []
    if [sub.get("agent", {}).get("name") for sub in subagents] != ["sub-1"]:
        failures.append(f"prime-agent 하위 세션이 subagent_trajectories 에 없다: {subagents!r}")

    # A tool-only response's empty `message` must read as absent (`spans._reply`).
    tool_only = atif_dump.from_pi([_pi_call("c1", 1000, "ls")], Pi.name())
    replies = [
        span["output"]
        for span in spans.from_atif(tool_only or {}, TRACE, floor=0.0)
        if span["type"] == "llm"
    ]
    if replies != [None]:
        failures.append(f"툴만 부른 응답의 출력이 비지 않았다: {replies!r}")

    # An escaping exception would fail a fully graded trial in `populate_context_post_run`.
    def broken() -> dict:
        raise ValueError("깨진 덤프")

    with TemporaryDirectory() as tmp:
        try:
            atif_dump.write(Path(tmp), broken)
        except Exception as exc:
            failures.append(f"변환의 예외가 write 밖으로 나갔다: {type(exc).__name__}: {exc}")
        if (Path(tmp) / spans.TRAJECTORY_FILE).exists():
            failures.append("변환이 실패했는데 ATIF 파일을 썼다")

    # Our keys live only under `extra.studio`, not directly under `extra`.
    foreign = _trajectory(
        "other-agent",
        [
            _agent_step(1, timestamp="2026-09-01T04:12:40Z", extra={"end": "done", "ok": False}),
            _agent_step(2, timestamp="2026-09-01T04:12:50Z"),
        ],
    )
    first = next(
        span
        for span in spans.from_atif(foreign.to_json_dict(), TRACE, floor=0.0)
        if span["type"] == "llm"
    )
    if (first["start"], first["end"]) != (
        _epoch_of("2026-09-01T04:12:40Z"),
        _epoch_of("2026-09-01T04:12:50Z"),
    ):
        failures.append(f"남의 extra.end 가 창을 바꿨다: {first['start']} ~ {first['end']}")
    return failures


def _response_ids() -> list[str]:
    """Whether llm span `attrs` carry that call's response id."""
    failures = []

    def studio(**values) -> dict:
        return {spans.EXTRA_NAMESPACE: values}

    def attrs(trajectory: dict) -> list:
        return [
            json.loads(span["attrs"]).get(spans.EXTRA_RESPONSE_ID, "<없음>")
            for span in spans.from_atif(trajectory, TRACE, floor=0.0)
            if span["type"] == "llm"
        ]

    steps = [
        _agent_step(1, extra=studio(response_id="chatcmpl-1")),
        _agent_step(2),
        # Empty strings and non-string values are not carried.
        _agent_step(3, extra=studio(response_id="")),
        _agent_step(4, extra=studio(response_id=7)),
    ]
    with TemporaryDirectory() as tmp:
        trial = Path(tmp)
        _write(trial, _trajectory("some-agent", steps))
        built = spans.build(trial, TRACE)
    if built is None:
        return ["응답 id 를 실은 ATIF 가 span 을 내지 않았다"]
    try:
        parse_spans(_rows(built))
    except Exception as exc:
        failures.append(f"응답 id 를 실은 줄을 읽는 쪽이 거절했다: {exc}")
    got = attrs(_trajectory("some-agent", steps).to_json_dict())
    if got != ["chatcmpl-1", "<없음>", "<없음>", "<없음>"]:
        failures.append(f"llm span 의 응답 id 가 다르다: {got!r}")

    replies = [
        {
            "type": "message_end",
            "message": {"role": "assistant", "timestamp": ts, "content": [], **more},
        }
        for ts, more in ((1000, {"responseId": "chatcmpl-a"}), (2000, {}))
    ]
    made = atif_dump.from_pi(replies, Pi.name())
    try:
        Trajectory.model_validate(made)
    except Exception as exc:
        failures.append(f"응답 id 를 실은 pi ATIF 를 규격 모델이 거절했다: {exc}")
    if attrs(made or {}) != ["chatcmpl-a", "<없음>"]:
        failures.append(f"pi 의 llm span 응답 id 가 다르다: {attrs(made or {})!r}")

    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        _prime_session(
            base / "sessions" / "P.jsonl",
            [
                _prime_message("user", 1000, content=[{"type": "text", "text": "고쳐라"}]),
                _prime_message("assistant", 2000, content=[], responseId="chatcmpl-p"),
                _prime_message("assistant", 3000, content=[]),
            ],
        )
        prime = atif_dump.from_prime_agent(base, prime_agent.RUNTIME_NAME) or {}
    if attrs(prime) != ["chatcmpl-p", "<없음>"]:
        failures.append(f"prime-agent 의 llm span 응답 id 가 다르다: {attrs(prime)!r}")
    return failures


def _response_ids_in_order() -> list[str]:
    """`atif_dump.with_ordered_calls` carries values only when step and call counts match."""
    failures = []
    trajectory: dict = {"agent": {}}
    steps = [{"source": "agent"}, {"source": "agent"}]
    calls = [{"response_id": "a"}, None]
    if not atif_dump.with_ordered_calls(trajectory, steps, calls):
        failures.append("수가 맞는 스텝에 응답 id 를 싣지 않았다")
    got = [((s.get("extra") or {}).get("studio") or {}).get("response_id") for s in steps]
    if got != ["a", None]:
        failures.append(f"순서대로 실린 응답 id 가 다르다: {got!r}")
    shifted = [{"source": "agent"}, {"source": "agent"}]
    calls = [{"response_id": value} for value in "abc"]
    if atif_dump.with_ordered_calls(trajectory, shifted, calls) or any(
        "extra" in s for s in shifted
    ):
        failures.append(f"호출 수가 다른데 응답 id 를 실었다: {shifted!r}")
    return failures


def _call_windows_filtered() -> list[str]:
    """Carries `end` when it is a number, and `start` only when it is a number no later."""
    steps = [{"source": "agent"} for _ in range(4)]
    calls = [
        {"window": (100.0, 103.5)},
        {"window": (None, 103.5)},
        {"window": (110.0, 103.5)},
        {"window": (100.0, None)},
    ]
    atif_dump.with_ordered_calls({"agent": {}}, steps, calls)
    got = [
        {
            k: v
            for k, v in ((s.get("extra") or {}).get("studio") or {}).items()
            if k in ("start", "end")
        }
        for s in steps
    ]
    wanted = [{"start": 100.0, "end": 103.5}, {"end": 103.5}, {"end": 103.5}, {}]
    if got != wanted:
        return [f"호출 구간이 거르는 조건대로 실리지 않았다: {got!r}"]
    return []


def _requested_tools() -> list[str]:
    """Whether llm span `attrs` carry the format and names of the tools sent."""
    failures = []

    def studio(**values) -> dict:
        return {spans.EXTRA_NAMESPACE: values}

    native = "native"
    steps = [
        _agent_step(1, extra=studio(request_tool_format=native, request_tools=["bash", "read"])),
        _agent_step(2, extra=studio(request_tool_format=native, request_tools=[])),
        _agent_step(3, extra=studio(request_tool_format="text")),
        _agent_step(4),
        _agent_step(5, extra=studio(request_tool_format=native, request_tools=[1])),
        _agent_step(6, extra=studio(request_tool_format=native)),
        _agent_step(7, extra=studio(request_tools=["bash"])),
        _agent_step(8, extra=studio(request_tool_format="json")),
    ]
    trajectory = _trajectory("some-agent", steps).to_json_dict()
    with TemporaryDirectory() as tmp:
        trial = Path(tmp)
        _write(trial, _trajectory("some-agent", steps))
        built = spans.build(trial, TRACE)
    if built is None:
        return ["보낸 tools 를 실은 ATIF 가 span 을 내지 않았다"]
    try:
        parse_spans(_rows(built))
    except Exception as exc:
        failures.append(f"보낸 tools 를 실은 줄을 읽는 쪽이 거절했다: {exc}")
    keys = (spans.EXTRA_REQUEST_TOOL_FORMAT, spans.EXTRA_REQUEST_TOOLS)
    got = [
        {key: value for key, value in json.loads(span["attrs"]).items() if key in keys}
        for span in spans.from_atif(trajectory, TRACE, floor=0.0)
        if span["type"] == "llm"
    ]
    expected = [
        {"request_tool_format": native, "request_tools": ["bash", "read"]},
        {"request_tool_format": native, "request_tools": []},
        {"request_tool_format": "text"},
        {},
        {},
        {},
        {},
        {},
    ]
    if got != expected:
        failures.append(f"llm span 의 형식과 이름이 다르다: {got!r}")

    # terminus-2 steps have no format; `agent.extra.parser` gives the prompt format.
    terminus = Trajectory(
        schema_version="ATIF-v1.5",
        agent=Agent(name="terminus-2", version="2.0.0", extra={"parser": "json"}),
        steps=[_agent_step(1)],
    ).to_json_dict()
    marked = [
        json.loads(span["attrs"]).get(spans.EXTRA_REQUEST_TOOL_FORMAT)
        for span in spans.from_atif(terminus, TRACE, floor=0.0)
        if span["type"] == "llm"
    ]
    if marked != ["text"]:
        failures.append(f"terminus-2 의 호출이 프롬프트 형식으로 실리지 않았다: {marked!r}")
    terminus["agent"]["extra"]["parser"] = "custom"
    marked = [
        json.loads(span["attrs"]).get(spans.EXTRA_REQUEST_TOOL_FORMAT)
        for span in spans.from_atif(terminus, TRACE, floor=0.0)
        if span["type"] == "llm"
    ]
    if marked != [None]:
        failures.append(f"terminus-2 가 아닌 parser 값이 프롬프트 형식으로 실렸다: {marked!r}")

    bash = {"type": "function", "function": {"name": "bash"}}
    replies = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": ts, "content": []}}
        for ts in (1000, 2000)
    ]
    requests = [
        {"timestamp": 1000, "tools": [], "definitions": []},
        {"timestamp": 2000, "tools": ["bash"], "definitions": [bash]},
    ]
    made = atif_dump.from_pi(replies, Pi.name(), requests=requests)
    try:
        Trajectory.model_validate(made)
    except Exception as exc:
        failures.append(f"정의를 실은 pi ATIF 를 규격 모델이 거절했다: {exc}")
    # A session started without tools has `[]`, not unknown.
    if (made or {}).get("agent", {}).get("tool_definitions") != []:
        failures.append(f"tools 없이 시작한 세션의 정의가 []가 아니다: {made['agent']!r}")
    changed = [
        ((s.get("extra") or {}).get("studio") or {}).get("tool_definitions") for s in made["steps"]
    ]
    if changed != [None, [bash]]:
        failures.append(f"바뀐 정의가 바뀐 첫 스텝에만 있지 않다: {changed!r}")

    # Unpaired lines at 500 and 1500 still set the session and changed definitions (step 2000).
    grep = {"type": "function", "function": {"name": "grep"}}
    lost = [
        {"timestamp": 500, "tools": ["bash"], "definitions": [bash]},
        {"timestamp": 1000, "tools": ["bash"]},
        {"timestamp": 1500, "tools": ["bash", "grep"], "definitions": [bash, grep]},
        {"timestamp": 2000, "tools": ["bash", "grep"]},
    ]
    kept = atif_dump.from_pi(replies, Pi.name(), requests=lost) or {}
    changed = [
        ((s.get("extra") or {}).get("studio") or {}).get("tool_definitions") for s in kept["steps"]
    ]
    if kept["agent"].get("tool_definitions") != [bash] or changed != [None, [bash, grep]]:
        failures.append(f"짝을 잃은 줄의 정의가 사라졌다: {kept['agent']!r}, {changed!r}")

    # Session definitions take the OpenAI chat function calling shape whatever the provider's.
    schema = {"type": "object"}
    chat = [
        {"type": "function", "function": {"name": "bash", "description": "d", "parameters": schema}}
    ]
    shapes = {
        "openai-responses": (
            [{"type": "function", "name": "bash", "description": "d", "parameters": schema}],
            chat,
        ),
        "anthropic": ([{"name": "bash", "description": "d", "input_schema": schema}], chat),
        "google": ([{"functionDeclarations": [{"name": "bash"}]}], None),
    }
    for label, (sent, expected) in shapes.items():
        line = [{"timestamp": 1000, "tools": ["bash"], "definitions": sent}]
        made = atif_dump.from_pi(replies[:1], Pi.name(), requests=line) or {}
        if made.get("agent", {}).get("tool_definitions") != expected:
            failures.append(f"{label} 모양의 정의가 {made.get('agent')!r} 로 실렸다")
        try:
            Trajectory.model_validate(made)
        except Exception as exc:
            failures.append(f"{label} 모양의 정의를 실은 ATIF 를 규격 모델이 거절했다: {exc}")
    return failures


def _model_errors() -> list[str]:
    """Checks that failed model calls are carried over into llm span `ok` and `error`, as agents
    writing their own spans do."""
    failures = []

    # pi and prime-agent: `stopReason` `error` or `aborted` fails, with `errorMessage`.
    def pi_reply(time: int, **fields) -> dict:
        return {
            "type": "message_end",
            "message": {"role": "assistant", "model": "m", "timestamp": time, **fields},
        }

    pi = atif_dump.from_pi(
        [
            pi_reply(1000, stopReason="error", errorMessage="429 Too Many Requests", content=[]),
            pi_reply(2000, stopReason="aborted", errorMessage="Request was aborted", content=[]),
            pi_reply(
                3000,
                stopReason="toolUse",
                content=[{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {}}],
            ),
            _pi_settled("c1", 3500, "boom", is_error=True),
            pi_reply(4000, content=[{"type": "text", "text": "끝"}]),
        ],
        Pi.name(),
    )
    made = spans.from_atif(pi or {}, TRACE, floor=0.0)
    got = [(span["ok"], span["error"]) for span in made if span["type"] == "llm"]
    want = [
        (False, json.dumps("429 Too Many Requests")),
        (False, json.dumps("Request was aborted")),
        (True, None),
        (None, None),
    ]
    if got != want:
        failures.append(f"pi 모델 호출의 ok·error 가 다르다: {got!r}")
    tools = [(span["ok"], span["error"]) for span in made if span["type"] == "tool"]
    if tools != [(False, None)]:
        failures.append(f"pi 툴 span 의 error 를 비우지 않았다: {tools!r}")

    # dsh: failures come from `llm/retry` and `turn/end`, not `assistant/message`.
    limited = {"message": "429 Too Many Requests", "code": "RATE_LIMITED", "status": 429}
    dropped = {"message": "connection reset", "code": "NETWORK"}
    dsh_events = [
        {"type": "step/start", "time": 1000, "data": {"turn": 1, "step": 1}},
        {
            "type": "llm/retry",
            "time": 2000,
            "data": {"turn": 1, "step": 1, "retry": 1, "failure": limited},
        },
        {"type": "llm/retry-started", "time": 3000, "data": {"turn": 1, "step": 1, "retry": 1}},
        {
            "type": "assistant/message",
            "time": 4000,
            "data": {"turn": 1, "step": 1, "message": {"source": {"model": "m"}}},
        },
        {"type": "step/end", "time": 4100, "data": {"turn": 1, "step": 1}},
        {"type": "step/start", "time": 5000, "data": {"turn": 1, "step": 2}},
        {"type": "step/end", "time": 6000, "data": {"turn": 1, "step": 2}},
        {
            "type": "turn/end",
            "time": 6100,
            "data": {"turn": 1, "reason": {"kind": "error", "error": dropped}},
        },
        # Errors of turns without an open step are outside model calls.
        {
            "type": "turn/end",
            "time": 7000,
            "data": {"turn": 2, "reason": {"kind": "error", "error": dropped}},
        },
        # Retries exhausted; the last attempt starts at `llm/retry-started`.
        {"type": "step/start", "time": 8000, "data": {"turn": 3, "step": 1}},
        {
            "type": "llm/retry",
            "time": 9000,
            "data": {"turn": 3, "step": 1, "retry": 1, "failure": limited},
        },
        {"type": "llm/retry-started", "time": 10000, "data": {"turn": 3, "step": 1, "retry": 1}},
        {
            "type": "llm/retry",
            "time": 10500,
            "data": {"turn": 3, "step": 1, "retry": 2, "failure": limited},
        },
        {"type": "llm/retry-started", "time": 10700, "data": {"turn": 3, "step": 1, "retry": 2}},
        {
            "type": "turn/end",
            "time": 11000,
            "data": {"turn": 3, "reason": {"kind": "error", "error": dropped}},
        },
        # Closed while waiting for a retry: `turn/end` repeats the attempt `llm/retry` carried.
        {"type": "step/start", "time": 12000, "data": {"turn": 4, "step": 1}},
        {
            "type": "llm/retry",
            "time": 13000,
            "data": {"turn": 4, "step": 1, "retry": 1, "failure": limited},
        },
        {
            "type": "turn/end",
            "time": 14000,
            "data": {"turn": 4, "reason": {"kind": "error", "error": limited}},
        },
    ]
    dsh = atif_dump.from_deepseek_harness(dsh_events, deepseek_harness_agent.AGENT_NAME)
    try:
        Trajectory.model_validate(dsh)
    except Exception as exc:
        failures.append(f"dsh 실패 스텝이 든 ATIF 를 규격 모델이 거절했다: {exc}")
    got = [
        (span["start"], span["end"], span["ok"], span["error"])
        for span in spans.from_atif(dsh or {}, TRACE, floor=0.0)
        if span["type"] == "llm"
    ]
    want = [
        (1.0, 2.0, False, json.dumps(limited)),
        (3.0, 4.0, None, None),
        (5.0, 6.0, False, json.dumps(dropped)),
        (8.0, 9.0, False, json.dumps(limited)),
        (10.0, 10.5, False, json.dumps(limited)),
        (10.7, 11.0, False, json.dumps(dropped)),
        (12.0, 13.0, False, json.dumps(limited)),
    ]
    if got != want:
        failures.append(f"dsh 모델 호출의 창·ok·error 가 다르다: {got!r}")
    return failures


def _unhashable(root: Path) -> list[str]:
    """Lines whose pairing keys hold a list or object must not raise `TypeError` in any parser."""
    failures: list[str] = []
    survives = {
        "atif": (
            spans.TRAJECTORY_FILE,
            None,
            _trajectory(
                "mini-swe-agent",
                [
                    _agent_step(
                        1,
                        message="살았다",
                        tool_calls=[
                            ToolCall(tool_call_id="c1", function_name="bash", arguments={})
                        ],
                        observation=Observation(
                            results=[ObservationResult(source_call_id="c1", content="c")]
                        ),
                    )
                ],
            ),
        ),
        "dsh": (
            DSH_FILE,
            [
                {"type": "step/start", "time": 1000, "data": {"turn": [1], "step": 1}},
                {"type": "tool/call", "time": 2000, "data": {"callId": {"a": 1}, "name": "bash"}},
                {
                    "type": "assistant/message",
                    "time": 4000,
                    "data": {
                        "turn": [1],
                        "step": 1,
                        "message": {"content": [{"type": "text", "text": "살았다"}]},
                    },
                },
            ],
            None,
        ),
        "pi": (
            PI_FILE,
            [
                {
                    "type": "message_end",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": {"a": 1},
                        "content": [],
                        "isError": False,
                        "timestamp": 1000,
                    },
                },
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "model": "m",
                        "timestamp": 2000,
                        "content": [
                            {"type": "text", "text": "살았다"},
                            {"type": "toolCall", "id": ["x"], "name": "bash", "arguments": {}},
                        ],
                    },
                },
            ],
            None,
        ),
    }
    for label, entry in survives.items():
        trial = _trial(root, f"unhashable-{label}__aBcDeFg")
        name, events, trajectory = entry
        if trajectory is not None:
            # `ToolCall.tool_call_id` is declared `str`, so the bad key is swapped in by hand.
            payload = trajectory.to_json_dict()
            payload["steps"][0]["tool_calls"][0]["tool_call_id"] = ["c1"]
            payload["steps"][0]["observation"]["results"][0]["source_call_id"] = ["c1"]
            (trial / spans.AGENT_DIR).mkdir(parents=True, exist_ok=True)
            (trial / spans.AGENT_DIR / name).write_text(json.dumps(payload), encoding="utf-8")
        else:
            _dump(trial, name, events)
        try:
            built = spans.build(trial, TRACE)
        except Exception as exc:
            failures.append(f"{label}: 해시 불가 키에서 파서가 터졌다: {type(exc).__name__}: {exc}")
            continue
        if built is None:
            failures.append(f"{label}: 해시 불가 키 하나에 그 trial 의 span 을 통째로 잃었다")
            continue
        # An unpairable `attrs.tool_call_id` would only fail when the screen reads it.
        try:
            nodes = parse_spans(_rows(built))
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            failures.append(f"{label}: 해시 불가 키가 실린 행을 읽는 쪽이 거절했다: {reason}")
            continue
        replies = [node.output for node in nodes if node.kind == "llm"]
        if replies != ["살았다"]:
            failures.append(f"{label}: 해시 불가 키가 다른 span 까지 지웠다: {replies}")
    return failures


SAMPLES = Path(__file__).parent / "samples"


def _sample_nodes(agent: str, *, keep_messages: bool = True) -> list:
    """Nodes of the `samples/<agent>` trial, as upload rows read back by the reader's parser.

    With `keep_messages` false the trajectory drops its user and system steps, to compare with the
    totals before those steps became spans.
    """
    with TemporaryDirectory() as tmp:
        trial = Path(tmp) / agent
        (trial / spans.AGENT_DIR).mkdir(parents=True)
        trajectory = json.loads(
            (SAMPLES / agent / spans.AGENT_DIR / spans.TRAJECTORY_FILE).read_text(encoding="utf-8")
        )
        if not keep_messages:
            trajectory["steps"] = [s for s in trajectory["steps"] if s["source"] == "agent"]
        (trial / spans.AGENT_DIR / spans.TRAJECTORY_FILE).write_text(
            json.dumps(trajectory), encoding="utf-8"
        )
        (trial / spans.RESULT_FILE).write_text(
            (SAMPLES / agent / spans.RESULT_FILE).read_text(encoding="utf-8"), encoding="utf-8"
        )
        built = spans.build(trial, TRACE)
    return parse_spans(_rows(built)) if built else []


def _usage_total(nodes) -> tuple:
    """Usage summed over all nodes, the axes the trace totals add up."""
    axes = ("input_tokens", "output_tokens", "cached_tokens", "cost_usd")
    return tuple(
        round(sum(getattr(node.usage, axis) or 0 for node in nodes if node.usage), 9)
        for axis in axes
    )


def _user_system_steps() -> list[str]:
    """User and system steps become turn children numbered as the trajectory `step_id` (#1849).

    The samples start with user(1) for terminus-2 and claude-code, and system(1), user(2) for
    mini-swe-agent. The first step (the user task or the system prompt) is "step 1", and the spans
    right under the turn run from step 1 with no gaps, one per trajectory step. User and system
    spans carry no usage, so the trace totals equal those before the steps became spans, and the
    turn's window stays the llm and tool window. A user step in the middle (a fork instruction,
    without a timestamp) sits between the steps of the agent steps around it.
    """
    failures = []
    for agent, firsts in (
        ("terminus-2", [("user", "step 1")]),
        ("claude-code", [("user", "step 1")]),
        ("mini-swe-agent", [("system", "step 1"), ("user", "step 2")]),
    ):
        nodes = _sample_nodes(agent)
        turn = next((n for n in nodes if n.kind == "turn" and n.parent_span_id is None), None)
        if turn is None:
            failures.append(f"{agent}: turn 이 없다")
            continue
        trajectory = json.loads(
            (SAMPLES / agent / spans.AGENT_DIR / spans.TRAJECTORY_FILE).read_text(encoding="utf-8")
        )
        by_name = {f"step {s['step_id']}": s for s in trajectory["steps"]}
        messages = [n for n in nodes if n.kind in ("user", "system")]
        found = [(n.kind, n.name) for n in messages]
        if found != firsts:
            failures.append(f"{agent}: user, system span 이 {firsts} 가 아니다: {found}")
        for node in messages:
            step = by_name.get(node.name, {})
            if node.parent_span_id != turn.span_id or node.input != step.get("message"):
                failures.append(f"{agent}: {node.name} span 이 turn 아래 그 스텝의 메시지가 아니다")
            if node.usage is not None or "usage" in (node.attrs or {}):
                failures.append(f"{agent}: {node.kind} span 이 usage 를 실었다")
        # Tree numbers are the trajectory step_id, with no gaps.
        shown = sorted(n.name for n in nodes if n.parent_span_id == turn.span_id)
        if shown != sorted(by_name):
            failures.append(f"{agent}: turn 아래 번호가 trajectory 스텝과 다르다: {shown}")
        kinds = {n.name: n.kind for n in nodes if n.parent_span_id == turn.span_id}
        sources = {"agent": "step", "user": "user", "system": "system"}
        if kinds != {name: sources[s["source"]] for name, s in by_name.items()}:
            failures.append(f"{agent}: 번호마다의 span 종류가 스텝의 source 와 다르다")
        if _usage_total(nodes) != _usage_total(_sample_nodes(agent, keep_messages=False)):
            failures.append(f"{agent}: user, system span 때문에 Trace 합계가 바뀌었다")
        calls = [n for n in nodes if n.kind in ("llm", "tool") and n.parent_span_id is not None]
        if (turn.start, turn.end) != (
            min(n.start for n in calls),
            max(n.end for n in calls),
        ):
            failures.append(f"{agent}: turn 의 창이 llm, tool 의 창과 다르다")

    # A fork instruction is a user step after the point, without a timestamp
    # (`studio.fork.plan`).
    def timed(step_id: int, opened: float) -> dict:
        return {
            "step_id": step_id,
            "source": "agent",
            "message": "",
            "extra": {"studio": {"start": opened, "end": opened + 5.0}},
        }

    trajectory = {
        "agent": {"name": "terminus-2", "model_name": "m/x"},
        "steps": [
            {"step_id": 1, "source": "user", "message": "과제"},
            timed(2, 100.0),
            {"step_id": 3, "source": "user", "message": "테스트부터 돌려라"},
            timed(4, 120.0),
            # A source outside ATIF is skipped as before; only user and system become message spans.
            {"step_id": 5, "source": "tool", "message": "?"},
        ],
    }
    rows = spans.from_atif(trajectory, TRACE, floor=0.0)
    nodes = parse_spans(_rows(("t.jsonl", "".join(json.dumps(row) + "\n" for row in rows))))
    turn = next(n for n in nodes if n.kind == "turn")
    children = [(n.kind, n.name) for n in nodes if n.parent_span_id == turn.span_id]
    want = [("user", "step 1"), ("step", "step 2"), ("user", "step 3"), ("step", "step 4")]
    if children != want:
        failures.append(f"중간 user 스텝이 앞뒤 step 사이에 있지 않다: {children}")
    middle = next((n for n in nodes if n.input == "테스트부터 돌려라"), None)
    before, after = (n for n in nodes if n.kind == "step")
    if middle is None or not before.end <= middle.start == middle.end == after.start:
        failures.append(f"중간 user span 의 시각이 앞뒤 step 사이가 아니다: {middle}")
    if middle is not None and middle.step != SpanStep(part=0, step_id=3):
        failures.append(f"중간 user span 이 스텝 자리를 싣지 않았다: {middle.step}")

    # A user step with no agent step after it sits at the end of the last step.
    trailing = {
        **trajectory,
        "steps": [*trajectory["steps"][:4], {**trajectory["steps"][0], "step_id": 5}],
    }
    rows = spans.from_atif(trailing, TRACE, floor=0.0)
    last = next(row for row in rows if row["type"] == "user" and row["name"] == "step 5")
    if last["start"] != last["end"] or last["start"] != max(
        r["end"] for r in rows if r["type"] == "step"
    ):
        failures.append(f"끝에 남은 user span 이 마지막 step 의 끝에 있지 않다: {last}")

    # With no turn to hang them on, a trajectory without agent steps builds no spans.
    only_messages = {**trajectory, "steps": [trajectory["steps"][0], trajectory["steps"][2]]}
    if spans.from_atif(only_messages, TRACE, floor=0.0):
        failures.append("agent 스텝이 없는 trajectory 가 span 을 지었다")
    return failures


if __name__ == "__main__":
    problems = _harbor_facts() + _openhands_step_share() + _not_accumulated()
    problems += _openhands_sdk_step_metrics()
    problems += _run() + _priced() + _served() + _adapter_atif() + _model_errors()
    problems += _requested_tools()
    problems += _response_ids()
    problems += _response_ids_in_order()
    problems += _call_windows_filtered()
    problems += _steps()
    problems += _user_system_steps()
    with TemporaryDirectory() as tmp:
        problems += _subagent_refs(Path(tmp))
    for line in problems:
        print(f"FAIL: {line}")
    if problems:
        sys.exit(1)
    print(
        "OK: harbor 값 고정과 상류 metrics 모양, 파서 통과, turn·step·llm·tool 트리, "
        "llm 과 tool 의 스텝 자리, "
        "usage 키와 추론 토큰, 세 변환기의 스텝 몫과 openhands-sdk 의 토큰 부재, "
        "openhands 의 final_metrics 합, "
        "캐시 읽기를 포함한 입력 토큰, "
        "token id 만인 metrics, 이어붙인 조각과 문맥 중복, fork 의 저장 span 수, "
        "시각 없는 스텝, 호출 사이의 툴, 빈 산출물, "
        "재시도 안정성, dsh·pi 이벤트 덤프의 트리와 usage 와 창, 섞인 비 JSON 줄, 깨진 덤프, "
        "못 읽는 바이트, 칸이 빠지거나 시각이 뒤집힌 덤프의 식별자와 폭, "
        "어댑터가 쓴 ATIF 의 규격 통과, 겹치거나 칸이 빠진 짝짓기 키(툴 호출 id, 스텝), "
        "시각 없는 응답의 툴 폭, 해시할 수 없는 짝짓기 키, 게이트웨이 단가로 적는 비용, "
        "prime-agent 세션의 부모·자식 turn 과 ATIF 배제, 읽는 순서와 무관한 손자 turn, "
        "하위 trajectory 참조(부모에 넣은 것과 파일, terminus-2 요약)의 자리와 중복 없음, "
        "실패한 모델 호출의 ok·error, 보낸 tools 의 형식과 이름, 응답 id 와 순서 짝짓기, "
        "agent 스텝마다의 step 과 겹치지 않는 창, 요약 하위 turn 의 step 자리, "
        "user·system 스텝의 span 과 trajectory 와 같은 트리 번호"
    )
