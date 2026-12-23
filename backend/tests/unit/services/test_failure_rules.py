"""Rules that label one failure.

The samples are shapes found in real failed trials.
"""

import pytest

from studio.models.analysis import AnalysisCause, KeyProblem
from studio.models.run import ProblemDetail, SpanNode, TrialTest
from studio.services import failure_rules


def problem(**overrides) -> ProblemDetail:
    """One failed trial, changing only what is passed."""
    base = {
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
        "cost_usd": None,
        "tokens_input": None,
        "tokens_output": None,
        "tokens_cached": None,
        "started_at": None,
        "finished_at": None,
        "tests": None,
    }
    return ProblemDetail.model_validate({**base, **overrides})


def span(span_id: str, kind: str, **overrides) -> SpanNode:
    base = {
        "span_id": span_id,
        "parent_span_id": None,
        "kind": kind,
        "name": kind,
        "start": 1.0,
        "end": 2.0,
        "ok": True,
        "error": None,
        "input": None,
        "output": None,
        "usage": None,
        "tool_call_id": None,
    }
    return SpanNode.model_validate({**base, **overrides})


def test_a_passing_trial_has_nothing_to_explain():
    assert failure_rules.classify(problem(reward=1.0, resolved=True), None) is None


def test_rate_limit_is_the_provider():
    verdict = failure_rules.classify(
        problem(exception=True, exception_type="ApiRateLimitError", exception_message="429"), None
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.PROVIDER_ERROR


def test_the_adapters_provider_marker_beats_the_exception_name():
    # Provider 404s surface as RuntimeError, so judging by the exception name alone would fold them
    # into the harness.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="RuntimeError",
            exception_message="agent-prototype(CLI) 실행 실패(rc=3): AP_FATAL_PROVIDER: 404",
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.PROVIDER_ERROR


def test_a_timed_out_agent_spent_its_budget():
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="AgentTimeoutError",
            exception_message="Agent execution timed out after 900.0 seconds",
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.BUDGET_EXHAUSTED


@pytest.mark.parametrize(
    ("exception_type", "exception_message"),
    [
        ("GKEExecStreamClosedError", "Kubernetes exec stream closed without a readable status"),
        (
            "GKEPodNotFoundError",
            "Pod task--env no longer exists in namespace bench (404 Not Found).",
        ),
        ("ExecLostError", "could not reach pod task--env for 60s (exit 1): Pod not found (404)."),
        ("RuntimeError", "Image build failed: ERROR: (gcloud.builds.submit) forbidden"),
        (
            "RuntimeError",
            "Could not prepare the environment of task 'lawbench-1-1-0-one-shot'. Try the Run "
            "again; if it fails again, choose another dataset.\n\nerror: failed to solve",
        ),
        ("NonZeroAgentExitCodeError", "Command failed (exit 137): /installed-agent/acp_runner.py"),
        ("NonZeroAgentExitCodeError", "Command failed (exit 100): apt-get update"),
        ("NetworkConnectionError", "Command failed (exit 100): apt-get update"),
    ],
)
def test_a_broken_environment_is_not_the_agents_doing(exception_type, exception_message):
    verdict = failure_rules.classify(
        problem(exception=True, exception_type=exception_type, exception_message=exception_message),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.ENVIRONMENT_ERROR
    assert verdict.look_at == [failure_rules.TRIAL_LOG]


KILLED = "Command failed (exit 137): /installed-agent/acp_runner.py"
NODE_LOW = "The node was low on resource: memory. Threshold quantity: 100Mi, available: 50Mi. "


def pod_exit(
    phase=None, reason=None, container_reason=None, message=None, oom_kills=None, error=None
) -> dict:
    return {
        "phase": phase,
        "reason": reason,
        "container_reason": container_reason,
        "message": message,
        "oom_kills": oom_kills,
        "error": error,
    }


@pytest.mark.parametrize(
    "recorded",
    [
        # The whole container died of OOM.
        pod_exit("Failed", container_reason="OOMKilled"),
        # The node killed only the agent process and the pod survived.
        pod_exit("Running", oom_kills=1),
    ],
)
def test_an_oom_kill_is_the_agents_memory(recorded):
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message=KILLED,
            pod_exit=recorded,
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.MEMORY_EXHAUSTED
    assert verdict.look_at == [failure_rules.AGENT_STDOUT]
    # `oom_kill` is read only from Running pods; writing None for an unread value would look like
    # a failed read.
    has_line = any("oom_kill" in fact for fact in verdict.facts)
    assert has_line is (recorded["oom_kills"] is not None)


@pytest.mark.parametrize(
    "recorded",
    [
        # Evicted for lack of node resources.
        pod_exit("Failed", reason="Evicted", container_reason="OOMKilled", message=NODE_LOW),
        # Evicted, but with no reason message, as in older records.
        pod_exit("Failed", reason="Evicted", container_reason="Error"),
        # A trial from before the pod record, or one that failed to write it.
        None,
        # The pod could not be read, so only the reason remains.
        pod_exit(error="ApiException: (404)"),
        # Neither OOM nor eviction: the node went down and the pod failed.
        pod_exit("Failed", reason="Terminated", container_reason="Error"),
        # The agent killed itself with `kill -9`; the pod is Running but there was no OOM.
        pod_exit("Running", oom_kills=0),
        # Running, but `oom_kill` was unreadable or the record predates that field.
        pod_exit("Running"),
    ],
)
def test_a_kill_without_oom_evidence_stays_the_environment(recorded):
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message=KILLED,
            pod_exit=recorded,
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.ENVIRONMENT_ERROR


AGENT_FAILED = "Command failed (exit 1): /installed-agent/acp_runner.py"

# Eviction reason messages: one for exceeding the pod's disk limit, one for low node resources.
DISK_LIMIT = "Pod ephemeral local storage usage exceeds the total limit of containers 50Mi. "


def test_a_pod_over_its_own_disk_limit_is_the_agents_disk():
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message=KILLED,
            pod_exit=pod_exit(
                "Failed", reason="Evicted", container_reason="Error", message=DISK_LIMIT
            ),
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.DISK_EXHAUSTED
    assert verdict.look_at == [failure_rules.AGENT_STDOUT]
    assert failure_rules.pinned(verdict)
    # The limit value is kept in the facts.
    assert any("50Mi" in fact for fact in verdict.facts)


def test_a_disk_limit_message_without_eviction_is_not_disk():
    # The message means this only on eviction, and does not match records where the pod was
    # unreadable.
    for recorded in (
        pod_exit("Failed", container_reason="Error", message=DISK_LIMIT),
        pod_exit(reason="Evicted", message=DISK_LIMIT, error="ApiException: (500)"),
    ):
        verdict = failure_rules.classify(
            problem(
                exception=True,
                exception_type="NonZeroAgentExitCodeError",
                exception_message=KILLED,
                pod_exit=recorded,
            ),
            None,
        )
        assert verdict is not None
        assert verdict.cause is AnalysisCause.ENVIRONMENT_ERROR


def test_an_agent_killed_by_oom_on_a_single_process_node_is_memory():
    # When the node kills only one process, the connector exits 1 even though the agent itself
    # died.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message=AGENT_FAILED,
            pod_exit=pod_exit("Running", oom_kills=1),
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.MEMORY_EXHAUSTED


def test_a_later_failure_after_a_recovered_tool_oom_is_still_memory():
    # `oom_kill` accumulates over the container's life, so a trial whose tool command died of OOM
    # and then failed for another reason is still `memory_exhausted`, since memory ran out in it.
    # Change this test along with that behavior.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message="Command failed (exit 2): /installed-agent/acp_runner.py",
            pod_exit=pod_exit("Running", oom_kills=1),
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.MEMORY_EXHAUSTED
    assert failure_rules.pinned(verdict)


@pytest.mark.parametrize("recorded", [pod_exit("Running", oom_kills=0), pod_exit("Running"), None])
def test_an_agent_failure_without_oom_stays_the_harness(recorded):
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message=AGENT_FAILED,
            pod_exit=recorded,
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.HARNESS_ERROR


def test_an_oom_record_outside_the_agent_run_is_not_memory():
    # Pod records only split agent run failures; setup failures follow that exception's rule.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="AgentSetupError",
            exception_message="Command failed (exit 100): apt-get update",
            pod_exit=pod_exit("Failed", container_reason="OOMKilled"),
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.ENVIRONMENT_ERROR


def test_an_agent_that_died_on_its_own_is_still_the_harness():
    # The same exception name without the marker is not an environment error, as with an rc=1
    # config error.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message="실행 실패(rc=1): OPENROUTER_API_KEY 가 설정되어 있지 않습니다",
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.HARNESS_ERROR


@pytest.mark.parametrize(
    "exception_type",
    ["NonZeroAgentExitCodeError", "RuntimeError", "FileNotFoundError"],
)
def test_the_remaining_exceptions_are_the_harness(exception_type):
    verdict = failure_rules.classify(
        problem(exception=True, exception_type=exception_type, exception_message="깨졌다"), None
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.HARNESS_ERROR


def test_a_clean_run_with_failing_tests_is_a_wrong_fix():
    verdict = failure_rules.classify(
        problem(
            tests=[
                TrialTest(name="test_summary_exists", status="failed", duration_ms=12.0),
                TrialTest(name="test_summary_rows", status="passed", duration_ms=8.0),
            ]
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.WRONG_FIX
    assert "Tests: 1 failed, 1 passed" in verdict.facts
    assert verdict.look_at == [failure_rules.TEST_STDOUT]


def test_a_clean_run_without_tests_is_left_unlabelled():
    # The grader left no ctrf for this trial, so with no evidence it is unknown.
    assert failure_rules.classify(problem(tests=[]), None) is None


# First lines of messages seen in real runs, with emails and keys masked.
KEY_BUDGET = (
    "litellm.RateLimitError: RateLimitError: Litellm_proxyException - Budget has been exceeded! "
    "Key=<key> Current cost: 50.003, Max budget: 50.0"
)
USER_BUDGET = (
    "litellm.RateLimitError: RateLimitError: Litellm_proxyException - ExceededBudget: "
    "User=user@example.com over budget. Spend=100.10, Budget=100.0"
)
KEY_EXPIRED = (
    "litellm.AuthenticationError: AuthenticationError: Litellm_proxyException - "
    "Authentication Error - Expired Key. Key Expiry time 2026-10-14 16:52:42+00:00"
)
LISTED = [
    ("RateLimitError", KEY_BUDGET, AnalysisCause.PROVIDER_ERROR),
    ("RateLimitError", USER_BUDGET, AnalysisCause.PROVIDER_ERROR),
    ("AuthenticationError", KEY_EXPIRED, AnalysisCause.PROVIDER_ERROR),
    (
        "RateLimitError",
        "litellm.RateLimitError: RateLimitError: Litellm_proxyException - "
        "No deployments available for selected model, Try again in 5 seconds.",
        AnalysisCause.PROVIDER_ERROR,
    ),
    (
        "APIError",
        "litellm.APIError: APIError: Litellm_proxyException - key not allowed to access model.",
        AnalysisCause.PROVIDER_ERROR,
    ),
    (
        "AuthenticationError",
        "litellm.AuthenticationError: AuthenticationError: Litellm_proxyException - "
        "Error code: 401 - {'error': 'Unauthorized'}",
        AnalysisCause.PROVIDER_ERROR,
    ),
    (
        "ServiceUnavailableError",
        "litellm.ServiceUnavailableError: Error code: 503",
        AnalysisCause.PROVIDER_ERROR,
    ),
    (
        "AgentSetupTimeoutError",
        "Agent setup timed out after 360.0 seconds",
        AnalysisCause.ENVIRONMENT_ERROR,
    ),
    (
        "EnvironmentStartTimeoutError",
        "Environment start timed out after 600.0 seconds",
        AnalysisCause.ENVIRONMENT_ERROR,
    ),
    ("RuntimeError", "Failed to create pod: (500)", AnalysisCause.ENVIRONMENT_ERROR),
    ("RuntimeError", "Pod not ready after 300 seconds", AnalysisCause.ENVIRONMENT_ERROR),
]


@pytest.mark.parametrize(("exception_type", "exception_message", "cause"), LISTED)
def test_the_listed_failures_get_their_label(exception_type, exception_message, cause):
    verdict = failure_rules.classify(
        problem(exception=True, exception_type=exception_type, exception_message=exception_message),
        None,
    )

    assert verdict is not None
    assert verdict.cause is cause


@pytest.mark.parametrize(
    ("exception_type", "exception_message", "kind"),
    [
        ("RateLimitError", KEY_BUDGET, KeyProblem.KEY_BUDGET),
        ("RateLimitError", USER_BUDGET, KeyProblem.USER_BUDGET),
        ("AuthenticationError", KEY_EXPIRED, KeyProblem.KEY_EXPIRED),
    ],
)
def test_a_key_problem_says_which_one(exception_type, exception_message, kind):
    failed = problem(
        exception=True, exception_type=exception_type, exception_message=exception_message
    )

    assert failure_rules.key_problem(failed) is kind


@pytest.mark.parametrize(("exception_type", "exception_message", "cause"), LISTED[3:])
def test_the_other_listed_failures_are_not_key_problems(exception_type, exception_message, cause):
    failed = problem(
        exception=True, exception_type=exception_type, exception_message=exception_message
    )

    assert failure_rules.key_problem(failed) is None


def test_a_package_index_401_is_not_the_llm_provider():
    # Unauthorized from anything other than litellm is not a provider error.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message="HTTP status client error (401 Unauthorized) for url",
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is not AnalysisCause.PROVIDER_ERROR


def test_an_apt_mirror_404_stays_the_harness():
    # The task image reads a stale mirror, so this is not raised to an environment error.
    verdict = failure_rules.classify(
        problem(
            exception=True,
            exception_type="NonZeroAgentExitCodeError",
            exception_message="E: Unable to fetch some archives, maybe run apt-get update",
        ),
        None,
    )

    assert verdict is not None
    assert verdict.cause is AnalysisCause.HARNESS_ERROR
