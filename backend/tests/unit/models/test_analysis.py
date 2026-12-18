"""Input and output rules of the analysis contract.

The sample is trimmed from one real failed trial, which ended with reward 0 and no exception
after both of its tests failed.
"""

import pytest
from pydantic import ValidationError

from studio.models.analysis import (
    AnalysisCause,
    AnalysisReport,
    AnalysisRequest,
)

PROBLEM = {
    "task": "log-summary-date-ranges",
    "trial_name": "log-summary-date-ranges__pLMDhST",
    "reward": 0.0,
    "resolved": False,
    "exception": False,
    "exception_type": None,
    "exception_message": None,
    "pod_exit": None,
    "source": "result.json",
    "model": "openrouter/upstage/solar-pro4",
    "provider": "openrouter",
    "cost_usd": 3.759e-05,
    "tokens_input": 917,
    "tokens_output": 84,
    "tokens_cached": 0,
    "started_at": "2026-08-31T00:57:29.716265",
    "finished_at": "2026-08-31T00:58:51.560450",
    "tests": [
        {"name": "test_summary_exists", "status": "failed", "duration_ms": 12.0},
        {"name": "test_summary_rows", "status": "failed", "duration_ms": 8.0},
    ],
}

REQUEST = {
    "harbor_run_id": "run-20260831-005602-c167a2",
    "task": "log-summary-date-ranges",
    "problem": PROBLEM,
    "agent": "terminus-2",
    "agent_git_sha": None,
    "dataset": "terminal-bench:head",
    "instruction": "/app/logs 를 읽어 /app/summary.csv 를 만든다.",
    "fail_to_pass": None,
    "pass_to_pass": None,
    "trace": {
        "trace_id": "db80ffb500c363e8efa84aab5b76cfb7",
        "turns": 2,
        "tool_calls": 1,
        "last_span": {
            "span_id": "s2",
            "kind": "llm",
            "name": "completion",
            "ok": False,
            "error": "Provider returned error",
        },
        "failed_spans": [],
        "input_tokens_by_turn": [917],
        "tool_call_sequence": ["execute({})"],
    },
    "artifacts": [
        {"path": "agent/trajectory.json", "size": 8421, "text": True},
        {"path": "verifier/ctrf.json", "size": 512, "text": True},
    ],
    "verdict": {
        "cause": "wrong_fix",
        "facts": ["exception 없이 끝났다.", "reward = 0.0"],
        "look_at": ["verifier/test-stdout.txt"],
        "question": "왜 그 테스트가 안 붙었나",
    },
    "preread": [
        {"source": "verifier/test-stdout.txt", "content": "…", "truncated": True},
    ],
}

REPORT = {
    "cause": "wrong_fix",
    "confidence": "high",
    "summary": "첫 tool 호출의 인자가 깨져 세션이 그대로 끝났다.",
    "next_step": "trajectory.json 의 첫 tool_call 인자를 확인한다.",
    "evidence": [{"source": "agent/trajectory.json", "quote": "Invalid function arguments"}],
}


def test_real_trial_bundle_validates():
    request = AnalysisRequest.model_validate(REQUEST)

    # ProblemDetail is kept as is rather than unpacking the scoring result again.
    assert request.problem.tokens_output == 84
    assert request.verdict is not None
    assert request.verdict.cause is AnalysisCause.WRONG_FIX


def test_verdict_may_be_absent():
    # Rules could not decide the cause.
    request = AnalysisRequest.model_validate({**REQUEST, "verdict": None, "preread": []})

    assert request.verdict is None


def test_unknown_cause_is_a_label():
    report = AnalysisReport.model_validate({**REPORT, "cause": "unknown", "evidence": []})

    assert report.cause is AnalysisCause.UNKNOWN


def test_cause_outside_the_label_set_is_rejected():
    with pytest.raises(ValidationError):
        AnalysisReport.model_validate({**REPORT, "cause": "flaky_test"})
