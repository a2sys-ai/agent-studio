#!/usr/bin/env python3
"""Offline test that each runtime fills the Run screen values from one real trial.

Computes llm tokens, tool_calls, compactions and cost from `samples/<runtime>/` with the backend's
own functions. An empty value not in `EXPECTED_EMPTY` fails, as does a filled value listed there or
a `RUNTIMES` row without a sample (made with `make_runtime_sample.py`).

SKIP (exit 0) when harbor is not installed. Run: python3 harbor/test_runtime_samples.py
"""

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "backend" / "src"))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from make_runtime_sample import SAMPLES, SDK_SPANS, scrubbed  # noqa: E402

from studio.providers.gcp.span import SpanNode, parse_spans  # noqa: E402
from studio.providers.gcp.span_usage import _counted_kind  # noqa: E402
from studio.providers.harbor.results import parse_mini_swe_agent_cost  # noqa: E402
from studio.services.runs import RUNTIMES, _trial_cost, _trial_counts  # noqa: E402

TRACE = "0" * 32
# Row kinds production totals count (`span_usage._counted_kind`).
COUNTED = ("llm", "tool")

# Only whether cost can be computed matters, not the amounts.
PRICING = {"input": 0.0000014, "output": 0.0000044, "cache_read": 1.5e-7, "cache_write": 0.00000175}

MINI_SWE_AGENT_TRAJECTORY = "agent/mini-swe-agent.trajectory.json"

TOKENS = "llm 토큰"
TOOL_CALLS = "tool_calls"
COMPACTIONS = "compactions"
COST = "cost"

# Only terminus-2, pi and prime-agent report `agent_result.metadata.summarization_count`.
_NO_COMPACTIONS = "컴팩션 수를 보고하지 않는다(`results.parse_trial_counters`)"

# runtime → values that are normally empty, with the reason.
EXPECTED_EMPTY: dict[str, dict[str, str]] = {
    "claude-code": {COMPACTIONS: _NO_COMPACTIONS},
    "codex": {COMPACTIONS: _NO_COMPACTIONS},
    "deepseek-harness": {COMPACTIONS: _NO_COMPACTIONS},
    "hermes": {COMPACTIONS: _NO_COMPACTIONS},
    "mini-swe-agent": {COMPACTIONS: _NO_COMPACTIONS},
    "openclaw": {COMPACTIONS: _NO_COMPACTIONS},
    "openhands": {COMPACTIONS: _NO_COMPACTIONS},
    "openhands-sdk": {
        TOKENS: (
            "상류 러너가 스텝 metrics 에 토큰 수를 넣지 않는다. 합계는 `final_metrics` 에만 "
            "있다(`spans.py` 의 모듈 문서)"
        ),
        COMPACTIONS: _NO_COMPACTIONS,
    },
    "pi": {},
    "prime-agent": {},
    "acp": {COMPACTIONS: _NO_COMPACTIONS},
    "terminus-2": {},
    # The official harness only caps steps at 50 and does not shrink the context.
    "automationbench-parity-agent": {COMPACTIONS: _NO_COMPACTIONS},
    # The official BrowseComp-Plus loop does not summarize the conversation (`glm_zai_client.py`).
    "browsecomp-plus-parity-agent": {COMPACTIONS: _NO_COMPACTIONS},
}


def _cell(value: Any) -> str | None:
    """One cell as BigQuery REST response text, same rule as `_cell` in `test_spans.py`."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _nodes(sample: Path, name: str) -> list[SpanNode]:
    """This trial's spans, built the same way as in production."""
    if RUNTIMES[name].spans_from_dump is None:
        path = sample / SDK_SPANS
        return _sdk_nodes(path.read_bytes() if path.exists() else b"")
    built = spans.build(sample, TRACE, pricing=PRICING)
    rows = [json.loads(line) for line in built[1].splitlines()] if built else []
    return _trial_nodes(rows, TRACE)


def _sdk_nodes(data: bytes) -> list[SpanNode]:
    """Nodes left after passing SDK span rows to the production SDK upload
    (`spans.sdk_chunk_objects`), which drops rows with a missing or different trace id."""
    trace = _sdk_trace([json.loads(line) for line in data.splitlines() if line.strip()])
    if trace is None:
        return []
    objects = spans.sdk_chunk_objects(data, trace)
    rows = [json.loads(line) for _, body in objects for line in body.split("\n") if line]
    return _trial_nodes(rows, trace)


def _sdk_trace(rows: list[dict[str, Any]]) -> str | None:
    """The SDK sample's trial trace id, taken from the root `turn` span. None with more than one
    root."""
    roots = [
        row.get("trace_id")
        for row in rows
        if row.get("type") == "turn" and not row.get("parent_span_id")
    ]
    return roots[0] if len(roots) == 1 else None


def _trial_nodes(rows: list[dict[str, Any]], trace: str) -> list[SpanNode]:
    """Builds nodes only for llm and tool rows the production token and tool call totals
    (`span_usage._counted_kind`) count; that function skips rows with another trace id."""
    own = [row for row in rows if row.get("type") not in COUNTED or _counted_kind(row, trace)]
    return parse_spans([{key: _cell(value) for key, value in row.items()} for row in own])


def _filled(sample: Path, name: str) -> dict[str, bool]:
    """Whether the four values are filled, computed with the backend's own functions."""
    result = (sample / "result.json").read_text(encoding="utf-8")
    nodes = _nodes(sample, name)
    calls = [node for node in nodes if node.kind == "llm"]
    tokens = [
        node
        for node in calls
        if node.usage
        and ((node.usage.input_tokens or 0) > 0 or (node.usage.output_tokens or 0) > 0)
    ]
    # A trace with no span rows gets no key, as the backend expects (`_trial_counts`).
    tools = {name: {"tool_calls": sum(1 for node in nodes if node.kind == "tool")}} if nodes else {}
    tool_calls, compactions = _trial_counts([name], [result], tools)
    costs = [
        node.usage.cost_usd for node in calls if node.usage and node.usage.cost_usd is not None
    ]
    mini = sample / MINI_SWE_AGENT_TRAJECTORY
    gateway = parse_mini_swe_agent_cost(mini.read_text(encoding="utf-8")) if mini.exists() else None
    cost = _trial_cost(
        result,
        gateway,
        sum(costs) if costs else None,
        priced=RUNTIMES[name].span_cost_first,
    )
    return {
        TOKENS: bool(tokens),
        TOOL_CALLS: (tool_calls or 0) > 0,
        COMPACTIONS: compactions is not None,
        COST: (cost or 0) > 0,
    }


def _scrub_keeps_pairs() -> list[str]:
    """Body scrubbing does not change how tool calls pair with results.

    claude-code and codex tool call ids are 46 characters, over `MAX_TEXT`, so they get scrubbed.
    """
    alpha, beta = "call_" + "a" * 41, "call_" + "b" * 41
    step = {
        "step_id": 1,
        "source": "agent",
        "message": "",
        "tool_calls": [
            {"tool_call_id": alpha, "function_name": "bash", "arguments": {}},
            {"tool_call_id": beta, "function_name": "bash", "arguments": {}},
        ],
        "observation": {
            "results": [
                {
                    "source_call_id": beta,
                    "content": "beta",
                    "extra": {spans.EXTRA_NAMESPACE: {spans.EXTRA_OK: False}},
                },
                {
                    "source_call_id": alpha,
                    "content": "alpha",
                    "extra": {spans.EXTRA_NAMESPACE: {spans.EXTRA_OK: True}},
                },
            ]
        },
    }
    trajectory = scrubbed({"agent": {"name": "x"}, "steps": [step]})
    tools = [
        span for span in spans.from_atif(trajectory, TRACE, floor=0.0) if span["type"] == "tool"
    ]
    got = [(json.loads(span["output"]), span["ok"]) for span in tools]
    if got != [("alpha", True), ("beta", False)]:
        return [f"본문 지우기가 툴 호출과 결과의 짝을 바꿨다: {got}"]
    return []


def _scrub_decodes_only_raw() -> list[str]:
    """Long text that parses as JSON keeps its inside only with `decode`; otherwise it is erased."""
    content = json.dumps({"output": "x" * 50, "exit_code": 0})
    plain, decoded = scrubbed(content), scrubbed(content, decode=True)
    failures = []
    if not plain.startswith(f"<{len(content)}자 "):
        failures.append(f"기본 지우기가 JSON 글자의 안쪽을 남겼다: {plain}")
    if json.loads(decoded) != {"output": scrubbed("x" * 50), "exit_code": 0}:
        failures.append(f"decode 지우기가 JSON 글자의 안쪽 값을 잃었다: {decoded}")
    return failures


def _counts_only_own_trace() -> list[str]:
    """Tool spans carrying another trace id are not counted as this trial's tool calls.

    Also checks that no trace is picked when there are two root turn spans.
    """
    own, other = "a" * 32, "b" * 32

    def row(trace: str, span: str, kind: str, parent: str | None) -> dict[str, Any]:
        return {
            "trace_id": trace,
            "span_id": span,
            "parent_span_id": parent,
            "type": kind,
            "name": kind,
            "start": 0.0,
            "end": 1.0,
            "ok": True,
        }

    rows = [
        row(own, "1" * 16, "turn", None),
        row(own, "2" * 16, "tool", "1" * 16),
        row(other, "3" * 16, "tool", "1" * 16),
    ]
    failures = []
    data = "".join(json.dumps(row) + "\n" for row in rows).encode()
    # Check the SDK sample path and the ATIF sample path (only `_trial_nodes` filters) separately.
    for nodes in (_sdk_nodes(data), _trial_nodes(rows, own)):
        tools = [node for node in nodes if node.kind == "tool"]
        if len(tools) != 1:
            failures.append(f"다른 trace 의 tool span 까지 셌다: tool {len(tools)}개")
    for root in (row(other, "4" * 16, "turn", None), row(own, "4" * 16, "turn", None)):
        if _sdk_trace([root, *rows]) is not None:
            failures.append("뿌리 turn span 이 둘인 SDK 샘플에서 trace 를 하나 골랐다")
    return failures


def main() -> int:
    failures: list[str] = (
        _scrub_keeps_pairs() + _scrub_decodes_only_raw() + _counts_only_own_trace()
    )
    present = (
        {path.name for path in SAMPLES.iterdir() if path.is_dir()} if SAMPLES.exists() else set()
    )
    for name in sorted(set(RUNTIMES) - present):
        failures.append(f"{name}: 샘플이 없다. make_runtime_sample.py 로 samples/{name} 을 만든다")
    for name in sorted(present - set(RUNTIMES)):
        failures.append(f"{name}: RUNTIMES 에 없는 샘플이다")
    for name in sorted(set(RUNTIMES) - set(EXPECTED_EMPTY)):
        failures.append(f"{name}: EXPECTED_EMPTY 에 줄이 없다. 비는 값이 없으면 빈 dict 로 둔다")
    for name in sorted(set(EXPECTED_EMPTY) - set(RUNTIMES)):
        failures.append(f"{name}: RUNTIMES 에 없는 runtime 이 EXPECTED_EMPTY 에 남았다")

    for name in sorted(set(RUNTIMES) & present):
        exempt = EXPECTED_EMPTY.get(name, {})
        for value, filled in _filled(SAMPLES / name, name).items():
            if not filled and value not in exempt:
                failures.append(f"{name}: {value} 가 비었거나 0 이다")
            if filled and value in exempt:
                failures.append(
                    f"{name}: {value} 가 채워졌다. EXPECTED_EMPTY 의 이유가 사실과 어긋난다"
                )

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(f"OK: runtime {len(present)}종 샘플의 llm 토큰, tool_calls, compactions, cost")
    return 0


if __name__ == "__main__":
    sys.exit(main())
