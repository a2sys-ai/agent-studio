#!/usr/bin/env python3
"""Offline regression tests for ClaudeCodeAgent's tool success correction.

The sample (`samples/claude-code/agent/trajectory.json`) is ATIF upstream already wrote; without
a session directory only the adapter's correction runs on it.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_claude_code_agent.py
"""

import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402

from agents.claude_code_agent import ClaudeCodeAgent  # noqa: E402

SAMPLE = HERE.parent / "samples" / "claude-code" / "agent" / spans.TRAJECTORY_FILE
TRACE = "0" * 32


# An unpaired tool result: upstream puts its error flag in the step's `extra` (harbor 0.25.0).
ORPHAN = {
    "schema_version": "ATIF-v1.7",
    "session_id": "s",
    "agent": {"name": "claude-code", "version": "x"},
    "steps": [
        {
            "step_id": 1,
            "source": "agent",
            "message": "",
            "tool_calls": [{"tool_call_id": "t1", "function_name": "Bash", "arguments": {}}],
            "observation": {"results": [{"source_call_id": "t1", "content": "boom"}]},
            "extra": {"tool_result_is_error": True},
        }
    ],
}


def _orphan_variant(calls: list[str], results: list[str]) -> dict:
    """ATIF from `ORPHAN` with only call and result ids changed; step `extra` must not be read."""
    step = dict(ORPHAN["steps"][0])
    step["tool_calls"] = [
        {"tool_call_id": call_id, "function_name": "Bash", "arguments": {}} for call_id in calls
    ]
    step["observation"] = {
        "results": [{"source_call_id": call_id, "content": "boom"} for call_id in results]
    }
    return {**ORPHAN, "steps": [step]}


def _patched(trajectory: dict) -> dict:
    """ATIF passed through the adapter's post-run processing."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / spans.TRAJECTORY_FILE).write_text(json.dumps(trajectory), encoding="utf-8")
        agent = ClaudeCodeAgent(logs_dir=Path(tmp), model_name="anthropic/claude-sonnet-4-5")
        agent.populate_context_post_run(AgentContext())
        return json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))


def _oks(trajectory: dict) -> Counter:
    """Distribution of `ok` on tool spans built from ATIF after the adapter's post-run step."""
    rows = spans.from_atif(_patched(trajectory), TRACE, floor=0.0)
    return Counter(row["ok"] for row in rows if row["type"] == "tool")


def _result_oks(trajectory: dict) -> list:
    """The `ok` the adapter put on each ATIF result, including results not paired into a span."""
    return [
        ((result.get("extra") or {}).get(spans.EXTRA_NAMESPACE) or {}).get(spans.EXTRA_OK)
        for step in _patched(trajectory)["steps"]
        for result in (step.get("observation") or {}).get("results") or []
    ]


def main() -> int:
    failures = []

    oks = _oks(json.loads(SAMPLE.read_text(encoding="utf-8")))
    # `tool_result_is_error` false 9, true 1 and missing 3.
    expected = Counter({True: 9, False: 1, None: 3})
    if oks != expected:
        failures.append(f"tool span 의 ok 분포가 {dict(oks)!r} 다 ({dict(expected)!r} 여야 한다)")

    oks = _oks(ORPHAN)
    if oks != Counter({False: 1}):
        failures.append(f"짝 없는 결과의 ok 분포가 {dict(oks)!r} 다 ({{False: 1}} 여야 한다)")

    # Step `extra` belongs to the result only with one call and one result that points to it.
    for label, calls, results in (
        ("호출과 결과가 둘인", ["t1", "t2"], ["t1", "t2"]),
        ("결과가 다른 호출을 가리키는", ["t1"], ["t9"]),
    ):
        oks = _result_oks(_orphan_variant(calls, results))
        if oks != [None] * len(results):
            failures.append(f"{label} 스텝의 결과 ok 가 {oks!r} 다 (비어야 한다)")

    for line in failures:
        print(f"FAIL: {line}")
    if not failures:
        print("OK: test_claude_code_agent")
    return 1 if failures else 0


if __name__ == "__main__":
    os.chdir(HERE.parent)
    sys.exit(main())
