import json

import pytest

from studio.providers.harbor.results import (
    HarborResultError,
    find_events_file,
    find_session_id,
    find_trial_name,
    parse_job_result,
    parse_job_usage,
    parse_mini_swe_agent_cost,
    parse_pod_exit,
    parse_trial_cost,
    parse_trial_counters,
    parse_trial_result,
    parse_trial_seconds,
    parse_trial_tests,
    task_filter_name,
    trial_names,
    ungraded_errored_trials,
)

# Shape of gs://example-agent-studio-runs-dev/runs/<run_id>/jobs/<run_id>/result.json, checked
# against real runs, one passed and one with an exception.
EVAL_KEY = "agent-prototype__google/gemini-2.5-flash-lite__terminal-bench/terminal-bench-2-1"


def _job_result(reward_stats: dict, exception_stats: dict, usage: dict | None = None) -> str:
    stats = {
        "n_completed_trials": 1,
        "n_errored_trials": len(exception_stats),
        "evals": {
            EVAL_KEY: {
                "n_trials": 1,
                "n_errors": len(exception_stats),
                "metrics": [{"mean": 0.0}],
                "pass_at_k": {},
                "reward_stats": reward_stats,
                "exception_stats": exception_stats,
            }
        },
        # For runs the adapter did not report, harbor leaves these four as null.
        "n_input_tokens": None,
        "n_output_tokens": None,
        "n_cache_tokens": None,
        "cost_usd": None,
    }
    stats.update(usage or {})
    return json.dumps(
        {"id": "1f476884-b167-4d3f-9479-b7ddc2bcf4d7", "n_total_trials": 1, "stats": stats}
    )


def test_reward_stats_become_one_result_per_trial():
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"], "0.0": ["regex-log__xdSVQ"]}}, {}
    )

    results = parse_job_result(content, benchmark="terminal-bench")

    # The org before the task name is recovered from the eval key.
    assert [(result.task, result.reward, result.resolved) for result in results] == [
        ("terminal-bench/fix-git", 1.0, True),
        ("terminal-bench/regex-log", 0.0, False),
    ]
    assert not any(result.exception for result in results)
    assert all(result.exception_type is None for result in results)
    # The cost field exists but has no value yet.
    assert all(result.cost is None for result in results)


def test_exception_stats_become_failed_results():
    content = _job_result({}, {"RuntimeError": ["fix-git__8i9dHSu"]})

    results = parse_job_result(content, benchmark="terminal-bench")

    assert len(results) == 1
    assert results[0].task == "terminal-bench/fix-git"
    # A trial that never reached grading. It is not in reward_stats, so reading only that block
    # would give an empty list.
    assert results[0].exception is True
    # The aggregate's exception block is keyed by type name, so it is listed without opening trial
    # artifacts.
    assert results[0].exception_type == "RuntimeError"
    assert results[0].resolved is False


def test_a_trial_in_both_stats_blocks_stays_one_result():
    # Grading and exceptions are recorded independently (`JobStats.increment` in harbor 0.25.0
    # `models/job/result.py`). If the verifier runs after the agent dies of timeout, the trial is in
    # both. Reading the blocks as disjoint would give a passed trial an extra failure line.
    content = _job_result(
        {"reward": {"1.0": ["git-multibranch__RdCRPEs"]}},
        {"AgentTimeoutError": ["git-multibranch__RdCRPEs"]},
    )

    results = parse_job_result(content, benchmark="terminal-bench")

    assert len(results) == 1
    # The score comes from grading; the exception block has no score.
    assert results[0].reward == 1.0
    assert results[0].resolved is True
    assert results[0].exception is True
    assert results[0].exception_type == "AgentTimeoutError"


def test_exception_only_trials_keep_the_order_the_aggregate_listed():
    # The order is the aggregate's (the `trial_names` contract). Putting exception-only trials in a
    # set would vary with per-process string hashing and reorder the tail of the problem list.
    content = _job_result(
        {},
        {"RuntimeError": ["mailman__aaaaaaa", "fix-git__bbbbbbb", "regex-log__ccccccc"]},
    )

    assert [
        result.trial_name for result in parse_job_result(content, benchmark="terminal-bench")
    ] == [
        "mailman__aaaaaaa",
        "fix-git__bbbbbbb",
        "regex-log__ccccccc",
    ]


def test_task_name_keeps_its_own_double_underscore():
    content = _job_result({"reward": {"1.0": ["django__django-15098__aBcDeFg"]}}, {})

    # swebench task names contain __, so only the trial suffix must be stripped.
    assert (
        parse_job_result(content, benchmark="terminal-bench")[0].task
        == "terminal-bench/django__django-15098"
    )


def test_find_trial_name_recovers_the_directory_of_a_scored_task():
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"], "0.0": ["regex-log__xdSVQ"]}}, {}
    )

    # Artifact paths need the name with the random suffix. The aggregate holds it, so it is
    # recovered without a GCS list call.
    assert find_trial_name(content, "terminal-bench/regex-log") == "regex-log__xdSVQ"


def test_find_trial_name_covers_trials_that_ended_in_an_exception():
    content = _job_result({}, {"RuntimeError": ["fix-git__8i9dHSu"]})

    assert find_trial_name(content, "terminal-bench/fix-git") == "fix-git__8i9dHSu"


def test_find_trial_name_is_none_for_a_task_this_job_did_not_run():
    content = _job_result({"reward": {"1.0": ["fix-git__Kufiaay"]}}, {})

    assert find_trial_name(content, "terminal-bench/mailman") is None


def test_find_session_id_reads_the_acp_session():
    # The shape of the real artifact hello-world__ExPboNg; this value is the span's trace_id.
    content = json.dumps({"workspace": "/app", "session": {"sessionId": "626bcdd4"}})

    assert find_session_id(content) == "626bcdd4"


def test_find_session_id_is_none_when_the_session_never_opened():
    content = json.dumps({"workspace": "/app", "error": {"type": "ConnectionError"}})

    # A state, not an error; the screen draws an empty trace from it.
    assert find_session_id(content) is None


def test_find_session_id_is_none_when_the_session_carries_no_id():
    content = json.dumps({"session": {"protocolVersion": 1}})

    assert find_session_id(content) is None


@pytest.mark.parametrize(
    "content",
    ["[]", '"acp"', "not json at all", json.dumps({"session": {"sessionId": 626}})],
    ids=["top-level-list", "top-level-string", "not-json", "id-not-a-string"],
)
def test_find_session_id_rejects_a_payload_of_another_shape(content):
    # A malformed shape is an upstream problem; the caller folds this exception into 502.
    with pytest.raises(HarborResultError):
        find_session_id(content)


def test_find_events_file_reads_the_name_the_summary_recorded():
    # This name points at the raw trajectory under the trial directory.
    content = json.dumps({"workspace": "/app", "events_file": "acp-events.jsonl"})

    assert find_events_file(content) == "acp-events.jsonl"


def test_find_events_file_is_none_when_the_summary_names_no_file():
    content = json.dumps({"workspace": "/app", "session": {"sessionId": "626bcdd4"}})

    assert find_events_file(content) is None


@pytest.mark.parametrize(
    "content",
    ["[]", "not json at all", json.dumps({"events_file": 7})],
    ids=["top-level-list", "not-json", "name-not-a-string"],
)
def test_find_events_file_rejects_a_payload_of_another_shape(content):
    with pytest.raises(HarborResultError):
        find_events_file(content)


def test_trial_names_lists_the_directory_of_every_trial_the_job_ran():
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"]}}, {"RuntimeError": ["regex-log__xdSVQ"]}
    )

    # Trials ending in an exception also leave a directory; counting only passed ones would miss
    # half the run.
    assert trial_names(content) == ["fix-git__Kufiaay", "regex-log__xdSVQ"]


def test_trial_names_lists_a_trial_once_when_it_lands_in_both_stats():
    """When the agent exits non-zero, the trial is in both blocks; counting lines would add the
    same artifact twice."""
    content = _job_result(
        {"reward": {"0.0": ["hello-world__cNABUpb"]}},
        {"NonZeroAgentExitCodeError": ["hello-world__cNABUpb"]},
    )

    assert trial_names(content) == ["hello-world__cNABUpb"]


def test_an_errored_trial_that_never_reached_scoring_is_ungraded():
    """This decides whether a run succeeded. The 0.0 of exception trials missing from the grading
    block is filled in by `_trials_of` and must stay out of the aggregate."""
    assert ungraded_errored_trials(_job_result({}, {"RuntimeError": ["regex-log__xdSVQ"]}))


def test_an_errored_trial_that_reached_scoring_is_graded():
    """When the verifier runs even though the agent hit its time limit, the trial is in both
    blocks. The reward is real and is in harbor's mean too."""
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"]}},
        {"AgentTimeoutError": ["fix-git__Kufiaay"]},
    )

    assert not ungraded_errored_trials(content)


def test_a_graded_errored_trial_does_not_cover_an_ungraded_one():
    """One run mixes both; looking only at graded trials would let the filled-in 0.0 into the
    aggregate."""
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"]}},
        {
            "AgentTimeoutError": ["fix-git__Kufiaay"],
            "EnvironmentStartTimeoutError": ["regex-log__xdSVQ"],
        },
    )

    assert ungraded_errored_trials(content)


def test_a_run_without_exceptions_has_no_ungraded_trial():
    content = _job_result({"reward": {"1.0": ["fix-git__Kufiaay"]}}, {})

    assert not ungraded_errored_trials(content)


def test_an_errored_trial_scored_only_under_another_metric_stays_ungraded():
    """The grading block has one entry per metric name, and when a task writes `reward.json` its
    keys become the entry names (`Verifier._parse_reward_json` in harbor `verifier/verifier.py`).
    A task without a `reward` entry leaves this module nothing to read, even if the verifier ran.

    Marking the run completed would put the 0.0 pinned below into the aggregate, so an unreadable
    score is treated as no score."""
    content = _job_result(
        {"accuracy": {"1.0": ["fix-git__Kufiaay"]}},
        {"AgentTimeoutError": ["fix-git__Kufiaay"]},
    )

    assert ungraded_errored_trials(content)


def test_a_trial_outside_the_reward_metric_has_no_measured_score():
    """Why the test above leaves that run failed: scores are read only from the `reward` entry, so
    the 0.0 of trials missing there is filled in, not measured."""
    content = _job_result(
        {"accuracy": {"1.0": ["fix-git__Kufiaay"]}},
        {"AgentTimeoutError": ["fix-git__Kufiaay"]},
    )

    assert [
        (result.reward, result.resolved)
        for result in parse_job_result(content, benchmark="terminal-bench")
    ] == [(0.0, False)]


def test_ungraded_errored_trials_rejects_a_payload_without_the_stats():
    with pytest.raises(HarborResultError):
        ungraded_errored_trials(json.dumps({"stats": {}}))


def test_stats_usage_becomes_run_totals():
    content = _job_result(
        {"reward": {"1.0": ["fix-git__Kufiaay"]}},
        {},
        # harbor sums the trials' agent_result into stats. The names differ from our columns, so
        # they are mapped once here.
        usage={
            "n_input_tokens": 2413,
            "n_output_tokens": 10,
            "n_cache_tokens": 2400,
            "cost_usd": 0.0012,
        },
    )

    usage = parse_job_usage(content)

    assert usage.tokens_input == 2413
    assert usage.tokens_output == 10
    assert usage.tokens_cached == 2400
    assert usage.cost_usd == 0.0012


def test_unreported_usage_stays_empty():
    # harbor leaves null when the adapter does not report; 0 would mean "ran for free".
    usage = parse_job_usage(_job_result({"reward": {"1.0": ["fix-git__Kufiaay"]}}, {}))

    assert usage.tokens_input is None
    assert usage.tokens_output is None
    assert usage.tokens_cached is None
    assert usage.cost_usd is None


def test_a_usage_payload_without_stats_is_rejected():
    with pytest.raises(HarborResultError):
        parse_job_usage(json.dumps({"id": "x"}))


def test_a_payload_without_stats_is_rejected():
    with pytest.raises(HarborResultError):
        parse_job_result(json.dumps({"id": "x"}), benchmark="terminal-bench")


def test_a_payload_that_is_not_json_is_rejected():
    with pytest.raises(HarborResultError):
        parse_job_result("<html>404</html>", benchmark="terminal-bench")


# Shape of jobs/<run_id>/<trial>/result.json, checked against a real trial.
TRIAL_RESULT = json.dumps(
    {
        "id": "9b86b253-6952-4778-a7e3-453880ea9c5a",
        "task_name": "terminal-bench/fix-git",
        "trial_name": "fix-git__vNVhYRq",
        "source": "terminal-bench/terminal-bench-2-1",
        "agent_info": {
            "name": "agent-prototype",
            "model_info": {"name": "nvidia/nemotron-3-ultra-550b", "provider": "openrouter"},
        },
        "agent_result": {
            "n_input_tokens": 35309,
            "n_cache_tokens": None,
            "n_output_tokens": 2243,
            "cost_usd": 0.0,
        },
        "verifier_result": {"rewards": {"reward": 1.0}},
        "exception_info": None,
        "started_at": "2026-07-13T09:30:53.021163Z",
        "finished_at": "2026-07-13T09:32:00.290436Z",
    }
)


def test_trial_result_carries_the_per_problem_numbers_the_job_summary_lacks():
    detail = parse_trial_result(TRIAL_RESULT, benchmark="terminal-bench")

    assert detail.task == "terminal-bench/fix-git"
    assert detail.trial_name == "fix-git__vNVhYRq"
    assert detail.reward == 1.0
    assert detail.resolved is True
    assert detail.exception is False
    # Per-problem cost is not in the job aggregate, only here.
    assert detail.cost_usd == 0.0
    assert detail.tokens_input == 35309
    assert detail.tokens_output == 2243
    assert detail.model == "nvidia/nemotron-3-ultra-550b"
    assert detail.provider == "openrouter"
    assert detail.source == "terminal-bench/terminal-bench-2-1"
    assert detail.started_at.hour == 9
    assert detail.finished_at.minute == 32
    # Tests come from another file; empty here.
    assert detail.tests is None


def test_a_trial_that_ended_in_an_exception_scores_zero():
    payload = json.loads(TRIAL_RESULT)
    payload["verifier_result"] = None
    payload["exception_info"] = {"exception_type": "RuntimeError", "exception_message": "boom"}
    payload["agent_result"] = None

    detail = parse_trial_result(json.dumps(payload), benchmark="terminal-bench")

    assert detail.exception is True
    assert detail.resolved is False
    assert detail.reward == 0.0
    assert detail.cost_usd is None
    assert detail.tokens_input is None


def test_an_exception_carries_its_type_and_first_line():
    """The screen picks which file to show first by kind; true or false alone cannot say which.

    Some runs append the whole instruction after the message, as with `NonZeroAgentExitCodeError`,
    so only the first line is kept.
    """
    payload = json.loads(TRIAL_RESULT)
    payload["exception_info"] = {
        "exception_type": "NonZeroAgentExitCodeError",
        "exception_message": (
            "Command failed (exit 137): acp_runner.py\n--instruction='…긴 지시문…'"
        ),
    }

    detail = parse_trial_result(json.dumps(payload), benchmark="terminal-bench")

    assert detail.exception_type == "NonZeroAgentExitCodeError"
    assert detail.exception_message == "Command failed (exit 137): acp_runner.py"


def test_a_pod_exit_record_is_read_for_the_agent_environment_only():
    record = {
        "fix-git__abc__env": {
            "phase": "Failed",
            "reason": "Evicted",
            "container_reason": None,
            "error": None,
        },
        "fix-git__abc__verifier__t": {
            "phase": "Running",
            "reason": None,
            "container_reason": None,
            "error": None,
        },
    }

    found = parse_pod_exit(json.dumps(record), trial="fix-git__abc")

    assert found is not None
    assert found.reason == "Evicted"


def test_a_pod_exit_record_from_before_oom_kills_reads_it_as_unknown():
    """Older pod records have no `oom_kills` or `message`.

    The problem detail of such trials must not become 502.
    """
    entry = {"phase": "Running", "reason": None, "container_reason": None, "error": None}

    found = parse_pod_exit(json.dumps({"fix-git__abc__env": entry}), trial="fix-git__abc")

    assert found is not None
    assert found.oom_kills is None
    assert found.message is None


def test_a_pod_exit_record_without_the_agent_environment_is_none():
    assert parse_pod_exit(json.dumps({"other__env": {}}), trial="fix-git__abc") is None


def test_a_malformed_pod_exit_record_is_a_harbor_result_error():
    with pytest.raises(HarborResultError):
        parse_pod_exit("[]", trial="fix-git__abc")


def test_a_trial_without_an_exception_leaves_both_exception_fields_empty():
    detail = parse_trial_result(TRIAL_RESULT, benchmark="terminal-bench")

    assert detail.exception_type is None
    assert detail.exception_message is None


def test_cached_tokens_come_through_for_the_cache_hit_rate():
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"]["n_cache_tokens"] = 4352

    detail = parse_trial_result(json.dumps(payload), benchmark="terminal-bench")

    assert detail.tokens_cached == 4352
    # A field the adapter left empty is not 0; the screen draws the hit rate as — rather than 0%.
    assert parse_trial_result(TRIAL_RESULT, benchmark="terminal-bench").tokens_cached is None


def test_a_trial_result_that_is_not_json_is_rejected():
    with pytest.raises(HarborResultError):
        parse_trial_result("<html>404</html>", benchmark="terminal-bench")


@pytest.mark.parametrize(
    ("task_id", "name"),
    [
        ({"org": "terminal-bench", "name": "fix-git", "ref": "sha256:a"}, "terminal-bench/fix-git"),
        ({"git_url": "https://g/a", "path": "datasets/reviewbench/AA-1-a19"}, "AA-1-a19"),
        ({"path": "/tmp/tasks/fix-git"}, "fix-git"),
    ],
    ids=["package", "git", "local"],
)
def test_the_task_filter_name_is_the_name_harbor_filters_by(task_id, name):
    """Repository tasks whose task.toml gives `[task] name`, like reviewbench, have a different
    `task_name`."""
    content = json.dumps({"task_name": "review-bench/AA-1-a19", "task_id": task_id})

    assert task_filter_name(content) == name


@pytest.mark.parametrize("content", ["<html>404</html>", "{}", '{"task_id": null}'])
def test_a_trial_result_without_a_task_id_has_no_filter_name(content):
    with pytest.raises(HarborResultError):
        task_filter_name(content)


def _trial_with_meta(meta: dict) -> str:
    """A trial left by the ACP adapter, where harbor copies the last `usage_update` whole."""
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"]["metadata"] = {
        "acp": {"latest_usage_update": {"used": 150, "size": 200000, "_meta": meta}}
    }
    return json.dumps(payload)


def test_trial_counters_ignore_the_usage_update_meta():
    """The `_meta` keys are not read. Tool calls come from the trace `tool` spans instead."""
    content = _trial_with_meta(
        {
            "example.com/toolCalls": 9,
            "example.com/toolCallsTurn": 2,
            "example.com/compactions": 1,
            "example.com/compactionsTurn": 0,
        }
    )

    counters = parse_trial_counters(content)

    assert (counters.tool_calls, counters.compactions) == (None, None)


def test_trial_counters_are_empty_when_the_agent_reported_no_meta():
    """Agents that send no `_meta` still run; filling 0 would make a run that never used a tool."""
    counters = parse_trial_counters(TRIAL_RESULT)

    assert (counters.tool_calls, counters.compactions) == (None, None)


def test_trial_counters_are_empty_for_a_trial_that_ended_in_an_exception():
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"] = None

    counters = parse_trial_counters(json.dumps(payload))

    assert (counters.tool_calls, counters.compactions) == (None, None)


def test_trial_compactions_fall_back_to_the_terminus_summarization_count():
    """terminus-2 sends no ACP notifications and writes the summary count to
    `agent_result.metadata`."""
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"]["metadata"] = {"n_episodes": 4, "summarization_count": 2}

    counters = parse_trial_counters(json.dumps(payload))

    # Tool calls have no fallback in this file; the caller fills them from the trace.
    assert (counters.tool_calls, counters.compactions) == (None, 2)


def test_trial_compactions_take_the_summarization_count_even_with_a_meta():
    """Compactions follow `summarization_count` even when the `_meta` carries other keys."""
    payload = json.loads(
        _trial_with_meta({"example.com/toolCalls": 9, "example.com/compactions": 1})
    )
    payload["agent_result"]["metadata"]["summarization_count"] = 5

    counters = parse_trial_counters(json.dumps(payload))

    assert (counters.tool_calls, counters.compactions) == (None, 5)


def test_a_trial_counter_payload_that_is_not_json_is_rejected():
    with pytest.raises(HarborResultError):
        parse_trial_counters("<html>404</html>")


def test_trial_cost_takes_a_reported_zero_as_a_value():
    # 0.0 is a report; folding it to None would make the caller fall back to the span sum.
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"] = {"cost_usd": 0.0}

    assert parse_trial_cost(json.dumps(payload)) == 0.0


def test_trial_cost_is_empty_for_a_trial_that_ended_in_an_exception():
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"] = None

    assert parse_trial_cost(json.dumps(payload)) is None


def test_trial_seconds_round_the_span_between_the_two_stamps():
    assert parse_trial_seconds(TRIAL_RESULT) == 67


def test_trial_seconds_ignore_fields_other_than_the_stamps():
    payload = json.loads(TRIAL_RESULT)
    del payload["task_name"]

    assert parse_trial_seconds(json.dumps(payload)) == 67


def test_trial_seconds_are_empty_without_a_finish_stamp():
    payload = json.loads(TRIAL_RESULT)
    payload["finished_at"] = None

    assert parse_trial_seconds(json.dumps(payload)) is None


def test_a_trial_cost_that_is_not_a_number_is_rejected():
    payload = json.loads(TRIAL_RESULT)
    payload["agent_result"] = {"cost_usd": "free"}

    with pytest.raises(HarborResultError):
        parse_trial_cost(json.dumps(payload))


def _mini_swe_trajectory(*costs: float | None) -> str:
    """A record file with the gateway amount on each assistant response; None is a response
    without one."""
    usage = [{} if cost is None else {"cost": cost} for cost in costs]
    return json.dumps(
        {
            "info": {"model_stats": {"instance_cost": 0.0}},
            "messages": [{"role": "system", "content": "You are a helpful assistant."}]
            + [{"role": "assistant", "extra": {"response": {"usage": one}}} for one in usage],
        }
    )


def test_mini_swe_agent_cost_sums_the_gateway_cost_of_each_response():
    # `instance_cost` 0.0 is not read; gateway models are missing from litellm's price list, so it
    # is always 0.0.
    assert parse_mini_swe_agent_cost(_mini_swe_trajectory(0.05, None, 0.06)) == pytest.approx(0.11)


def test_mini_swe_agent_cost_is_empty_when_no_response_carries_a_cost():
    # Folding to 0 would make a trial that ran for free; None lets the caller try the next source.
    assert parse_mini_swe_agent_cost(_mini_swe_trajectory(None, None)) is None


@pytest.mark.parametrize("content", ["<html>404</html>", _mini_swe_trajectory("free")])
def test_a_mini_swe_agent_trajectory_of_the_wrong_shape_is_rejected(content):
    with pytest.raises(HarborResultError):
        parse_mini_swe_agent_cost(content)


# Shape of jobs/<run_id>/<trial>/verifier/ctrf.json, checked in the same trial.
CTRF = json.dumps(
    {
        "results": {
            "tool": {"name": "pytest", "version": "8.4.1"},
            "summary": {"tests": 2, "passed": 2, "failed": 0},
            "tests": [
                {
                    "name": "test_outputs.py::test_about_file",
                    "status": "passed",
                    "duration": 0.0006553499999881751,
                },
                {
                    "name": "test_outputs.py::test_layout_file",
                    "status": "failed",
                    "duration": 0.0005135000000109358,
                },
            ],
        }
    }
)


def test_ctrf_becomes_one_row_per_test():
    tests = parse_trial_tests(CTRF)

    # status is kept as is. ctrf also uses skipped and pending, so folding to pass or fail would
    # show skipped tests as failures.
    assert [(test.name, test.status) for test in tests] == [
        ("test_outputs.py::test_about_file", "passed"),
        ("test_outputs.py::test_layout_file", "failed"),
    ]
    # Seconds come as floats; the screen reads ms.
    assert round(tests[0].duration_ms, 3) == 0.655


def test_ctrf_tests_without_duration_keep_the_duration_empty():
    # Entry shape of the DeepSWE v1.1 grader: only name, status and message, no duration.
    tests = parse_trial_tests(
        json.dumps(
            {
                "results": {
                    "tests": [
                        {"name": "[f2p] t", "status": "passed", "message": ""},
                        {"name": "[p2p] u", "status": "failed", "message": "boom"},
                    ]
                }
            }
        )
    )

    assert [(test.name, test.status) for test in tests] == [
        ("[f2p] t", "passed"),
        ("[p2p] u", "failed"),
    ]
    # Filling 0 would draw 0ms and look like a measured value.
    assert [test.duration_ms for test in tests] == [None, None]


def test_ctrf_without_a_tests_array_is_rejected():
    with pytest.raises(HarborResultError):
        parse_trial_tests(json.dumps({"results": {"tool": {"name": "pytest"}}}))


@pytest.mark.parametrize(
    ("benchmark", "reward", "resolved"),
    [
        # No pass threshold; the 1.0 that wrong or slow solutions get is not a pass either.
        ("algotune", 1.0, False),
        ("sldbench", 1.0, True),
        ("sldbench", 0.95, False),
        ("terminal-bench", 1.0, True),
    ],
)
def test_resolved_follows_the_pass_threshold_of_the_dataset(benchmark, reward, resolved):
    """Both parsers decide passing by the same rule (`ScoreConfig.passes`)."""
    job = _job_result({"reward": {str(reward): ["task-1__abc"]}}, {})
    trial = json.loads(TRIAL_RESULT)
    trial["verifier_result"] = {"rewards": {"reward": reward}}

    [problem] = parse_job_result(job, benchmark=benchmark)
    detail = parse_trial_result(json.dumps(trial), benchmark=benchmark)

    assert (problem.reward, problem.resolved) == (reward, resolved)
    assert (detail.reward, detail.resolved) == (reward, resolved)
