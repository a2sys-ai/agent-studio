"""Rules that put a label on one failure.

When no rule can tell, the result is `None`.
"""

from collections.abc import Callable
from dataclasses import dataclass

from studio.models.analysis import AnalysisCause, KeyProblem, TraceSummary, Verdict
from studio.models.run import ProblemDetail

#: Exception names that alone settle a provider-side failure.
PROVIDER_EXCEPTIONS = frozenset({"ApiRateLimitError", "ServiceUnavailableError"})
#: Markers copied from provider responses. Names like `RateLimitError` mix causes, so the message
#: is checked. Auth failures require the `litellm.` prefix to tell them from a package registry's
#: `401 Unauthorized`.
PROVIDER_MARKERS = (
    "AP_FATAL_PROVIDER",
    "No deployments available",
    "key not allowed to access model",
    "litellm.AuthenticationError",
)
#: Key problem markers and their kinds; all three are messages the LiteLLM gateway leaves when it
#: refuses.
KEY_PROBLEM_MARKERS = (
    ("Budget has been exceeded!", KeyProblem.KEY_BUDGET),
    ("ExceededBudget", KeyProblem.USER_BUDGET),
    ("Expired Key", KeyProblem.KEY_EXPIRED),
)
#: Exception names that alone settle a broken execution environment.
ENVIRONMENT_EXCEPTIONS = frozenset(
    {
        "GKEExecStreamClosedError",
        "GKEPodNotFoundError",
        "ExecLostError",
        "AgentSetupTimeoutError",
        "EnvironmentStartTimeoutError",
    }
)
#: A command ended by SIGKILL. The kernel's OOM kill and a kubelet eviction leave the same marker;
#: only the pod's termination state (`ProblemDetail.pod_exit`) tells them apart.
KILLED_MARKER = "exit 137"
#: `status.reason` of an evicted pod.
EVICTED = "Evicted"
#: Start of `status.message` when a pod is evicted for exceeding its own disk limit; the limit
#: follows. Node-pressure evictions start with `The node was low on resource` and do not match.
DISK_LIMIT_MESSAGE = "Pod ephemeral local storage usage exceeds the total limit of containers"
#: Termination reason of a main container killed whole by OOM.
OOM_KILLED = "OOMKilled"
#: Exception for an agent command ending with a non-zero code. When the node kills a single process,
#: the agent can die of OOM while the connector (`acp_runner`) exits 1, leaving only this name.
AGENT_EXIT_EXCEPTION = "NonZeroAgentExitCodeError"
#: Image builds, forced termination, pod creation and readiness, mixed into `RuntimeError`, so the
#: message is checked; exit 100 is a failed apt install. Confirmed exit 137 goes to earlier rules.
#: Image builds fail as `Image build failed` on `gke` and with the start of `_BUILD_FAILED` in
#: `harbor/agents/kubernetes_environment.py` on `kubernetes`, whose builds use BuildKit.
ENVIRONMENT_MARKERS = (
    "Image build failed",
    "Could not prepare the environment of task",
    KILLED_MARKER,
    "Command failed (exit 100)",
    "Failed to create pod",
    "Pod not ready after",
)
#: The agent used up the time harbor gave it.
TIMEOUT_EXCEPTION = "AgentTimeoutError"

#: Where to look first, per label.
AGENT_STDOUT = "agent/acp.txt"
TRIAL_LOG = "trial.log"
TEST_STDOUT = "verifier/test-stdout.txt"


@dataclass(frozen=True)
class Rule:
    """One label and the evidence that picks it. To add a label, add one entry to `RULES`."""

    cause: AnalysisCause
    #: Whether this rule picks the failure. The first match wins.
    matches: Callable[[ProblemDetail], bool]
    #: Where to look first.
    look_at: str
    #: The one question left open; the label itself is not reconsidered.
    question: str
    #: Facts settled along with the label.
    facts: Callable[[ProblemDetail], list[str]]


def key_problem(problem: ProblemDetail) -> KeyProblem | None:
    """Which of key budget exceeded, user budget exceeded or key expired. None if none of them."""
    if not problem.exception:
        return None
    message = problem.exception_message or ""
    return next((kind for marker, kind in KEY_PROBLEM_MARKERS if marker in message), None)


def _provider_failed(problem: ProblemDetail) -> bool:
    message = problem.exception_message or ""
    return problem.exception and (
        problem.exception_type in PROVIDER_EXCEPTIONS
        or any(marker in message for marker in PROVIDER_MARKERS)
        or key_problem(problem) is not None
    )


def reads_pod_exit(problem: ProblemDetail) -> bool:
    """Failures worth reading the pod termination record for: a failed agent command or exit 137.

    The reader (`runs._with_pod_exit`) and the rule (`_ran_out_of_memory`) use the same condition.
    If they drifted apart the rule would find no record and miss OOM.
    """
    message = problem.exception_message or ""
    return bool(problem.exception) and (
        problem.exception_type == AGENT_EXIT_EXCEPTION or KILLED_MARKER in message
    )


def _ran_out_of_memory(problem: ProblemDetail) -> bool:
    """A pod record shows the agent command's failure was an OOM kill.

    Either the main container's termination reason is `OOMKilled`, or, for a Running pod where the
    node killed one process, the container cgroup's `oom_kill` is 1 or more; a `kill -9` looks the
    same otherwise. The exit code is not checked, since the connector can exit 1.
    """
    pod = problem.pod_exit
    if not reads_pod_exit(problem):
        return False
    if pod is None or pod.error or pod.reason == EVICTED:
        return False
    if pod.container_reason == OOM_KILLED:
        return True
    return pod.phase == "Running" and pod.reason is None and (pod.oom_kills or 0) > 0


def _exceeded_disk_limit(problem: ProblemDetail) -> bool:
    """A pod record shows the agent command's failure was an eviction for the pod's own disk limit.
    Only `status.message` tells it from node pressure, which stays `environment_error`."""
    pod = problem.pod_exit
    if not reads_pod_exit(problem) or pod is None or pod.error:
        return False
    return pod.reason == EVICTED and (pod.message or "").startswith(DISK_LIMIT_MESSAGE)


def _environment_failed(problem: ProblemDetail) -> bool:
    message = problem.exception_message or ""
    return problem.exception and (
        problem.exception_type in ENVIRONMENT_EXCEPTIONS
        or any(marker in message for marker in ENVIRONMENT_MARKERS)
    )


def _timed_out(problem: ProblemDetail) -> bool:
    return problem.exception and problem.exception_type == TIMEOUT_EXCEPTION


def _exception_facts(problem: ProblemDetail) -> list[str]:
    return [
        f"Ended with {problem.exception_type}.",
        f"First line of exception_message: {problem.exception_message or ''}",
    ]


def _memory_facts(problem: ProblemDetail) -> list[str]:
    pod = problem.pod_exit
    return [
        *_exception_facts(problem),
        f"The pod ended as {pod.phase}, "
        f"and the main container's exit reason is {pod.container_reason}.",
        # Only read from a Running pod. A pod whose container ended has none, so no line is added.
        *(
            [f"oom_kill of the main container cgroup = {pod.oom_kills}"]
            if pod.oom_kills is not None
            else []
        ),
    ]


def _disk_facts(problem: ProblemDetail) -> list[str]:
    # The message includes the limit value, so users see the limit in the failure details.
    return [
        *_exception_facts(problem),
        f"The pod was evicted for exceeding its disk limit: {problem.pod_exit.message.strip()}",
    ]


def _wrong_fix_facts(problem: ProblemDetail) -> list[str]:
    return [
        "Ended without an exception.",
        f"reward = {problem.reward}",
        f"Tests: {failed_tests(problem)} failed, {passed_tests(problem)} passed",
    ]


#: Order is priority: the first match from the top sets the label.
#:
#: `context_exhausted`, `tool_failure`, `loop_stall` and `task_defect` have no rule, since no signal
#: separated them from successful trials.
RULES = (
    Rule(
        cause=AnalysisCause.PROVIDER_ERROR,
        matches=_provider_failed,
        look_at=AGENT_STDOUT,
        question="Which call got what response before it broke off",
        facts=_exception_facts,
    ),
    # Died from memory the agent used. Placed before the environment rule that sees the same marker
    # (exit 137).
    Rule(
        cause=AnalysisCause.MEMORY_EXHAUSTED,
        matches=_ran_out_of_memory,
        look_at=AGENT_STDOUT,
        question="Which command died after using how much memory",
        facts=_memory_facts,
    ),
    # Evicted for disk the agent used. Placed before the environment rule that sees the same marker
    # (exit 137).
    Rule(
        cause=AnalysisCause.DISK_EXHAUSTED,
        matches=_exceeded_disk_limit,
        look_at=AGENT_STDOUT,
        question="Which command was evicted after writing how much disk where",
        facts=_disk_facts,
    ),
    # Broke outside the agent. Placed before timeout, since a collapsed environment dies before the
    # time runs out.
    Rule(
        cause=AnalysisCause.ENVIRONMENT_ERROR,
        matches=_environment_failed,
        look_at=TRIAL_LOG,
        question="At which step the environment broke, and how far the agent got before that",
        facts=_exception_facts,
    ),
    Rule(
        cause=AnalysisCause.BUDGET_EXHAUSTED,
        matches=_timed_out,
        look_at=AGENT_STDOUT,
        question="Where the time went, and how far the agent got",
        facts=_exception_facts,
    ),
    # Every exception the two rules above miss.
    Rule(
        cause=AnalysisCause.HARNESS_ERROR,
        matches=lambda problem: problem.exception,
        look_at=TRIAL_LOG,
        question="Which step of the run broke",
        facts=_exception_facts,
    ),
    Rule(
        cause=AnalysisCause.WRONG_FIX,
        matches=lambda problem: not problem.exception and failed_tests(problem) > 0,
        look_at=TEST_STDOUT,
        question="Where the agent's fix and what the tests required diverged",
        facts=_wrong_fix_facts,
    ),
)


def classify(problem: ProblemDetail, trace: TraceSummary | None) -> Verdict | None:
    """The label and briefing for one failure. None when no rule matches, making the label
    `unknown`."""
    if problem.resolved:
        return None
    rule = next((rule for rule in RULES if rule.matches(problem)), None)
    if rule is None:
        return None
    return Verdict(
        cause=rule.cause,
        facts=[*rule.facts(problem), *trace_facts(trace)],
        look_at=[rule.look_at],
        question=rule.question,
    )


def pinned(verdict: Verdict | None) -> bool:
    """Whether a rule settled the cause. `harness_error` does not count: it is the last rule, taking
    every remaining exception."""
    return verdict is not None and verdict.cause is not AnalysisCause.HARNESS_ERROR


def failed_tests(problem: ProblemDetail) -> int:
    return sum(1 for test in problem.tests or [] if test.status != "passed")


def passed_tests(problem: ProblemDetail) -> int:
    return sum(1 for test in problem.tests or [] if test.status == "passed")


def trace_facts(trace: TraceSummary | None) -> list[str]:
    """Facts from the trace. Many runs have none, so they are added only when present."""
    if trace is None:
        return []
    facts = [f"Called tools {trace.tool_calls} times."]
    if trace.last_span is not None and trace.last_span.error:
        facts.append(f"error of the last span ({trace.last_span.name}): {trace.last_span.error}")
    return facts
