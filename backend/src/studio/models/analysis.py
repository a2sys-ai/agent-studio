"""Failure cause labels and the values rules use to set them."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from studio.models.run import ProblemDetail, TrialFile


class AnalysisCause(StrEnum):
    """Failure cause label. Rules set it where they can (see `cause_source`)."""

    HARNESS_ERROR = "harness_error"
    PROVIDER_ERROR = "provider_error"
    ENVIRONMENT_ERROR = "environment_error"
    # A pod record shows the agent's process was OOM killed, whatever the exit code, so a rerun
    # ends the same way. An exit 137 without a record is `ENVIRONMENT_ERROR`.
    MEMORY_EXHAUSTED = "memory_exhausted"
    # A pod record shows the pod was evicted for exceeding its own disk limit (`storage_mb`), so a
    # rerun ends the same way. Node-pressure evictions are `ENVIRONMENT_ERROR`.
    DISK_EXHAUSTED = "disk_exhausted"
    CONTEXT_EXHAUSTED = "context_exhausted"
    BUDGET_EXHAUSTED = "budget_exhausted"
    TOOL_FAILURE = "tool_failure"
    LOOP_STALL = "loop_stall"
    WRONG_FIX = "wrong_fix"
    TASK_DEFECT = "task_defect"
    # The evidence cannot tell. Falling back here beats giving wrong labels from broad rules.
    UNKNOWN = "unknown"


class KeyProblem(StrEnum):
    """Provider errors that keep blocking reruns until the budget is raised or the key replaced."""

    KEY_BUDGET = "key_budget"
    USER_BUDGET = "user_budget"
    KEY_EXPIRED = "key_expired"


class SpanBrief(BaseModel):
    """The minimum needed to point at one span. Raw input and output are read separately."""

    span_id: str
    kind: str
    name: str
    ok: bool | None
    error: str | None


class TraceSummary(BaseModel):
    """A trace folded down to a size rules can inspect.

    `trace_id` None means the run stopped before a session opened; that is a state, not an error.
    """

    trace_id: str | None
    turns: int
    tool_calls: int
    last_span: SpanBrief | None
    failed_spans: list[SpanBrief]
    input_tokens_by_turn: list[int]
    # "name(argument summary)" in call order.
    tool_call_sequence: list[str]


class Verdict(BaseModel):
    """What a rule decided: the label, settled `facts`, and the one remaining `question`."""

    cause: AnalysisCause
    facts: list[str]
    # Places worth reading for this label.
    look_at: list[str]
    question: str


class Preread(BaseModel):
    source: str
    content: str
    truncated: bool


class AnalysisRequest(BaseModel):
    harbor_run_id: str
    task: str
    problem: ProblemDetail
    agent: str
    agent_git_sha: str | None
    dataset: str
    instruction: str
    fail_to_pass: list[str] | None
    pass_to_pass: list[str] | None
    trace: TraceSummary | None
    artifacts: list[TrialFile]
    verdict: Verdict | None
    preread: list[Preread]


class Evidence(BaseModel):
    source: str
    quote: str


class AnalysisReport(BaseModel):
    cause: AnalysisCause
    confidence: Literal["high", "medium", "low"]
    summary: str
    next_step: str
    evidence: list[Evidence]
