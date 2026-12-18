from uuid import uuid4

import pytest

from studio.database.tables import Run, RunStatus
from studio.models.run import ProblemResult
from studio.services.compare import RunOutcome, own_stats, summarize

TASKS = ["t1", "t2"]


def make_run(**fields) -> Run:
    base = {
        "id": uuid4(),
        "run_id": f"run-{uuid4().hex[:8]}",
        "agent": "agent",
        "agent_ref": "main",
        "agent_git_sha": "a" * 40,
        "provider": "openrouter",
        "model": "openrouter/m",
        "benchmark": "bench",
        "subset": "core",
        "status": RunStatus.COMPLETED,
        "cost_usd": 0,
        "task_names": TASKS,
    }
    return Run(**{**base, **fields})


def trial(task: str, *, resolved: bool, cost: float | None = None) -> ProblemResult:
    return ProblemResult(
        task=task,
        trial_name=f"{task}__{uuid4().hex[:7]}",
        reward=1.0 if resolved else 0.0,
        resolved=resolved,
        exception=False,
        cost=cost,
    )


def solved(*tasks: str, cost: float | None = None) -> list[ProblemResult]:
    """Results of running every task in TASKS and solving only `tasks`."""
    return [trial(task, resolved=task in tasks, cost=cost) for task in TASKS]


def metric_of(group, metric):
    return next(item for item in group.trial_metrics if item.metric == metric)


def cost(group):
    return metric_of(group, "cost_usd")


def contrast(result, index, baseline=0):
    return result.groups[index].contrasts[baseline]


def success_delta(result, index, baseline=0):
    return contrast(result, index, baseline).success_delta


MATCHED = {
    "model": "match",
    "agent": "match",
    "harness": "match",
    "agent_options": "match",
    "config": "match",
}


def outcomes_of(groups, results):
    return {
        run.id: RunOutcome(run, results.get(run.id))
        for group in groups
        for run in group
        if run.status == RunStatus.COMPLETED
    }


def run_compare(groups, results):
    return summarize(
        groups,
        outcomes_of(groups, results),
        names=[f"G{index}" for index in range(len(groups))],
    )


def run_own_stats(groups, results):
    return own_stats(
        groups,
        outcomes_of(groups, results),
        names=[f"G{index}" for index in range(len(groups))],
    )


def test_success_rate_weights_every_task_equally():
    a, b = make_run(), make_run()
    # A solved t1 twice; a task with more attempts must not pull the mean.
    results = {
        a.id: [trial("t1", resolved=True), trial("t1", resolved=True), trial("t2", resolved=False)],
        b.id: solved("t1", "t2"),
    }

    result = run_compare([[a], [b]], results)

    assert result.groups[0].success_rate.value == pytest.approx(0.5)
    assert result.groups[1].success_rate.value == pytest.approx(1.0)
    assert success_delta(result, 1).value == pytest.approx(0.5)


def test_a_planned_task_that_never_ran_stays_in_the_denominator():
    a, b = make_run(), make_run()
    results = {a.id: [trial("t1", resolved=True)], b.id: solved("t1")}

    result = run_compare([[a], [b]], results)

    assert result.groups[0].success_rate.value == pytest.approx(0.5)
    assert (result.groups[0].success_rate.observed, result.groups[0].success_rate.planned) == (
        1,
        2,
    )
    t2 = next(row for row in result.tasks if row.task == "t2")
    assert t2.cells[0].not_run == 1


def ungraded(task: str) -> ProblemResult:
    """A trial that raised outside grading; `parse_job_result` fills in its reward 0.0."""
    return ProblemResult(
        task=task,
        trial_name=f"{task}__{uuid4().hex[:7]}",
        reward=0.0,
        raw_reward=None,
        resolved=False,
        exception=True,
        exception_type="AgentTimeoutError",
        cost=None,
    )


def test_an_ungraded_trial_stays_out_of_the_task_cell_and_the_rate():
    """A repeat failed by one ungraded trial still counts its graded trials, but the ungraded
    trial's 0.0 is not a failure."""
    runs = [make_run() for _ in range(5)]
    partial = make_run(status=RunStatus.FAILED, ungraded_trials=1)
    runs[3] = partial
    results = {run.id: solved("t1", "t2") for run in runs}
    results[partial.id] = [trial("t1", resolved=True), ungraded("t2")]
    groups = [runs]

    result = summarize(
        groups,
        {run.id: RunOutcome(run, results[run.id]) for run in runs},
        names=["G0"],
    )

    t1 = next(row for row in result.tasks if row.task == "t1").cells[0]
    t2 = next(row for row in result.tasks if row.task == "t2").cells[0]
    assert (t1.planned, t1.resolved, t1.ungraded) == (5, 5, 0)
    assert (t2.planned, t2.resolved, t2.ungraded) == (4, 4, 1)
    assert (t2.exceptions, t2.not_run, t2.success_rate) == (0, 0, 1.0)
    assert all(item.run_id != partial.id for item in t2.trials)
    assert result.groups[0].success_rate.value == pytest.approx(1.0)
    assert (result.groups[0].success_rate.observed, result.groups[0].success_rate.planned) == (
        9,
        9,
    )


def test_a_task_with_only_ungraded_trials_has_no_attempts():
    """Counting it as one planned attempt would turn the filled-in 0.0 into a failure."""
    a = make_run(status=RunStatus.FAILED, ungraded_trials=1)
    results = {a.id: [trial("t1", resolved=True), ungraded("t2")]}

    result = summarize([[a]], {a.id: RunOutcome(a, results[a.id])}, names=["G0"])

    t2 = next(row for row in result.tasks if row.task == "t2").cells[0]
    assert (t2.planned, t2.ungraded, t2.not_run) == (0, 1, 0)
    assert result.groups[0].success_rate.value == pytest.approx(1.0)


def test_the_success_delta_skips_a_task_one_group_never_graded():
    """Dropping the task from one group's mean only would compare different task sets."""
    a = make_run(status=RunStatus.FAILED, ungraded_trials=1)
    b = make_run()
    results = {a.id: [trial("t1", resolved=True), ungraded("t2")], b.id: solved("t1")}

    result = summarize(
        [[b], [a]],
        {run.id: RunOutcome(run, results[run.id]) for run in (a, b)},
        names=["base", "partial"],
    )

    # Group values use their own tasks; the delta uses only t1, which both attempted.
    assert result.groups[0].success_rate.value == pytest.approx(0.5)
    assert result.groups[1].success_rate.value == pytest.approx(1.0)
    delta = success_delta(result, 1)
    assert (delta.value, delta.tasks) == (pytest.approx(0.0), 1)
    assert (delta.scope_success, delta.scope_base_success) == (1.0, 1.0)
    assert success_delta(result, 0, baseline=1).value == pytest.approx(0.0)


def test_the_interval_resamples_the_same_tasks_as_the_delta():
    """Resampling over each group's own tasks would give an interval that misses the delta."""
    base = [make_run() for _ in range(5)]
    partial = [make_run(status=RunStatus.FAILED, ungraded_trials=1) for _ in range(5)]
    results = {
        run.id: [trial("t1", resolved=ok), trial("t2", resolved=True)]
        for run, ok in zip(base, [True, True, False, True, False], strict=True)
    } | {
        run.id: [trial("t1", resolved=ok), ungraded("t2")]
        for run, ok in zip(partial, [True, False, False, False, True], strict=True)
    }

    result = summarize(
        [base, partial],
        {run.id: RunOutcome(run, results[run.id]) for run in base + partial},
        names=["base", "partial"],
    )

    delta = success_delta(result, 1)
    assert (delta.value, delta.tasks) == (pytest.approx(-0.2), 1)
    assert (delta.scope_success, delta.scope_base_success) == (
        pytest.approx(0.4),
        pytest.approx(0.6),
    )
    assert delta.low is not None and delta.high is not None
    assert abs((delta.low + delta.high) / 2 - delta.value) < 0.1
    reverse = success_delta(result, 0, baseline=1)
    assert (reverse.scope_success, reverse.scope_base_success) == (
        pytest.approx(0.6),
        pytest.approx(0.4),
    )


def test_a_task_cell_lists_its_trials_with_the_run_that_ran_them():
    a1, a2, b = make_run(run_name="first"), make_run(run_name="second"), make_run()
    first = trial("t1", resolved=True, cost=0.4)
    second = trial("t1", resolved=False)
    results = {a1.id: [first], a2.id: [second], b.id: solved("t1")}

    result = run_compare([[a1, a2], [b]], results)

    t1 = next(row for row in result.tasks if row.task == "t1")
    assert [(item.run_id, item.run_name, item.trial_name) for item in t1.cells[0].trials] == [
        (a1.id, "first", first.trial_name),
        (a2.id, "second", second.trial_name),
    ]
    picked = t1.cells[0].trials[0]
    assert (picked.resolved, picked.reward) == (True, 1.0)
    assert picked.cost == 0.4
    t2 = next(row for row in result.tasks if row.task == "t2")
    assert t2.cells[0].trials == []


def test_a_result_task_with_an_org_prefix_matches_the_plan():
    a, b = make_run(), make_run()
    results = {
        a.id: [trial(f"terminal-bench/{task}", resolved=True) for task in TASKS],
        b.id: solved(),
    }

    result = run_compare([[a], [b]], results)

    assert result.groups[0].success_rate.value == pytest.approx(1.0)


def test_only_the_common_tasks_are_aggregated():
    a = make_run(task_names=["t1", "t2"])
    b = make_run(task_names=["t1"])
    results = {a.id: solved("t2"), b.id: [trial("t1", resolved=False)]}

    result = run_compare([[a], [b]], results)

    assert result.tasks_in_scope == 1
    assert result.excluded_tasks == ["t2"]
    # A solved t2, but it is outside the shared scope.
    assert result.groups[0].success_rate.value == pytest.approx(0.0)
    assert [row.in_scope for row in result.tasks] == [True, False]


def test_own_stats_keep_each_group_on_its_own_plan():
    """A's t2 falls outside the shared scope of a compare but counts in A's own values."""
    a = make_run(task_names=["t1", "t2"])
    b = make_run(task_names=["t1"])
    results = {a.id: solved("t2"), b.id: [trial("t1", resolved=False)]}

    stats = run_own_stats([[a], [b]], results)

    assert [group.success_rate.value for group in stats] == [pytest.approx(0.5), 0.0]
    assert [group.success_rate.planned for group in stats] == [2, 1]


def test_own_stats_match_a_comparison_of_that_group_alone():
    a, b = make_run(), make_run()
    results = {
        a.id: [trial("t1", resolved=True, cost=0.2), trial("t2", resolved=False, cost=0.4)],
        b.id: [trial("t1", resolved=True, cost=0.1), trial("t2", resolved=True)],
    }

    stats = run_own_stats([[a, b]], results)[0]
    alone = run_compare([[a, b]], results).groups[0]

    assert stats.model_dump() == alone.model_dump(exclude={"contrasts"})


def test_own_stats_withhold_a_group_whose_results_could_not_be_read():
    a, b = make_run(), make_run()

    stats = run_own_stats([[a], [b]], {b.id: solved("t1")})

    assert stats[0].withheld == ["fetch_failed"]
    assert stats[0].success_rate.value is None
    assert stats[1].success_rate.value == pytest.approx(0.5)


def test_runs_of_different_datasets_are_not_comparable():
    a, b = make_run(), make_run(subset="other")

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert (result.comparable, result.reason) == (False, "different_dataset")
    assert result.groups[0].success_rate.value is None


def test_a_run_whose_results_could_not_be_read_withholds_the_group():
    a, b = make_run(), make_run()

    result = run_compare([[a], [b]], {b.id: solved("t1")})

    assert result.groups[0].withheld == ["fetch_failed"]
    assert result.groups[0].fetch_failed == [a.id]
    assert result.groups[0].success_rate.value is None
    assert success_delta(result, 1).value is None


def test_a_running_run_stays_out_of_the_comparison():
    a, b = make_run(), make_run()
    running = make_run(status=RunStatus.RUNNING)

    result = run_compare([[a], [b, running]], {a.id: solved(), b.id: solved("t1")})

    assert result.groups[1].in_progress == [running.id]
    assert result.groups[1].success_rate.value == pytest.approx(0.5)


def test_a_run_without_a_recorded_plan_withholds_the_group():
    a, b = make_run(), make_run(task_names=None)

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved("t1")})

    assert result.groups[1].withheld == ["plan_unknown"]
    assert result.groups[1].success_rate.value is None


def test_missing_costs_are_not_zero_and_the_delta_uses_shared_tasks():
    a, b = make_run(), make_run()
    results = {
        a.id: [trial("t1", resolved=True, cost=0.2), trial("t2", resolved=True, cost=0.4)],
        b.id: [trial("t1", resolved=True, cost=0.1), trial("t2", resolved=True)],
    }

    result = run_compare([[a], [b]], results)

    assert cost(result.groups[0]).value.value == pytest.approx(0.3)
    # B reported only t1's cost; filling the unknown t2 with 0 would make the mean 0.05.
    assert cost(result.groups[1]).value.value == pytest.approx(0.1)
    assert cost(result.groups[1]).value.observed == 1
    assert contrast(result, 1).trial_metrics["cost_usd"].tasks == 1
    assert contrast(result, 1).trial_metrics["cost_usd"].value == pytest.approx(-0.1)
    # The success rate over t1, the scope of the cost delta, comes with it.
    assert contrast(result, 1).trial_metrics["cost_usd"].scope_success == pytest.approx(1.0)
    assert contrast(result, 1).trial_metrics["cost_usd"].scope_base_success == pytest.approx(1.0)


def test_fewer_than_five_runs_limit_the_interval():
    a, b = make_run(), make_run()

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved("t1")})

    delta = success_delta(result, 1)
    assert delta.verdict == "limited"
    assert (delta.low, delta.high) == (None, None)


def test_a_clear_gap_over_five_repeats_is_better_with_a_bonferroni_level():
    base = [make_run() for _ in range(5)]
    better = [make_run() for _ in range(5)]
    other = [make_run() for _ in range(5)]
    results = {
        **{run.id: solved() for run in base[:4]},
        base[4].id: solved("t1"),
        **{run.id: solved("t1", "t2") for run in better[:4]},
        better[4].id: solved("t1"),
        **{run.id: solved("t1") for run in other},
    }

    result = run_compare([base, better, other], results)

    delta = success_delta(result, 1)
    assert delta.verdict == "better"
    # Two pairs against the baseline, so each interval is 97.5%.
    assert delta.level == pytest.approx(0.975)
    assert 0 < delta.low <= delta.value <= delta.high
    # The seed is fixed, so recomputing gives the same interval.
    again = success_delta(run_compare([base, better, other], results), 1)
    assert (again.low, again.high) == (delta.low, delta.high)


def test_the_order_of_other_groups_does_not_move_an_interval():
    # Enough tasks for fine-grained delta quantiles, so the random draw order would show.
    tasks = [f"t{index}" for index in range(40)]

    def repeats(*counts):
        runs = [make_run(task_names=tasks) for _ in counts]
        return runs, {
            run.id: [trial(task, resolved=index < count) for index, task in enumerate(tasks)]
            for run, count in zip(runs, counts, strict=True)
        }

    base, a = repeats(5, 11, 17, 19, 26)
    better, b = repeats(15, 22, 25, 31, 38)
    other, c = repeats(3, 13, 21, 30, 37)
    results = {**a, **b, **c}

    first = success_delta(run_compare([base, better, other], results), 1)
    last = success_delta(run_compare([base, other, better], results), 2)

    assert (last.low, last.high) == (first.low, first.high)


def test_identical_repeats_are_a_degenerate_distribution():
    base = [make_run() for _ in range(5)]
    group = [make_run() for _ in range(5)]
    results = {run.id: solved("t1") for run in base + group}

    delta = success_delta(run_compare([base, group], results), 1)

    assert delta.verdict == "limited"


def test_a_different_model_differs_on_the_model_axis_only():
    a, b = make_run(), make_run(model="openrouter/other")

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == {**MATCHED, "model": "differs"}


def test_an_unrecorded_commit_leaves_the_condition_unknown():
    a, b = make_run(), make_run(agent_git_sha=None)

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == {**MATCHED, "agent": "unknown"}


def test_an_unselected_harness_is_the_default_not_unknown():
    a, b = make_run(), make_run()

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == MATCHED
    harness = next(f for f in result.conditions if f.name == "harness_selection")
    assert harness.values == [["default"], ["default"]]


def test_different_agent_options_differ_on_their_own_axis():
    """Agent options are a judged condition."""
    a = make_run(agent_options={"reasoning_effort": "low"})
    b = make_run(agent_options={"reasoning_effort": "high"})

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == {**MATCHED, "agent_options": "differs"}


def test_the_harbor_version_is_shown_but_not_judged():
    a, b = make_run(harbor_version="0.24.0"), make_run(harbor_version="0.25.0")

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == MATCHED
    harbor = next(f for f in result.conditions if f.name == "harbor_version")
    assert harbor.axis is None
    assert harbor.values == [["0.24.0"], ["0.25.0"]]


def test_a_different_config_specs_differs_on_the_harness_axis():
    """A different mini-swe-agent `-c` list changes the prompt and step limit, which would
    otherwise read as model variance."""
    a, b = make_run(), make_run(config_specs=["swebench"])

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == {**MATCHED, "harness": "differs"}
    config = next(f for f in result.conditions if f.name == "config_specs")
    assert config.values == [["default"], ['["swebench"]']]


def test_a_group_with_two_commits_differs():
    a = make_run()
    b1, b2 = make_run(agent_git_sha="b" * 40), make_run(agent_git_sha="c" * 40)

    result = run_compare([[a], [b1, b2]], {a.id: solved(), b1.id: solved(), b2.id: solved()})

    assert contrast(result, 1).axes["agent"] == "differs"


def test_runs_without_any_recorded_plan_are_withheld_not_incomparable():
    a, b = make_run(task_names=None), make_run(task_names=None)

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert (result.comparable, result.reason) == (True, None)
    assert [group.withheld for group in result.groups] == [["plan_unknown"]] * 2


def test_disjoint_plans_have_no_common_task():
    a, b = make_run(task_names=["t1"]), make_run(task_names=["t2"])

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert (result.comparable, result.reason) == (False, "no_common_task")


def test_the_task_digest_ignores_the_order_of_the_plan():
    assert make_run(task_names=["t2", "t1"]).task_digest == make_run().task_digest
    assert make_run(task_names=["t1"]).task_digest != make_run().task_digest
    assert make_run(task_names=None).task_digest is None


def test_a_withheld_baseline_gives_no_deltas_or_task_cells():
    a1, a2, b = make_run(), make_run(), make_run()

    result = run_compare([[a1, a2], [b]], {a1.id: solved("t1"), b.id: solved("t1")})

    assert result.groups[0].withheld == ["fetch_failed"]
    assert success_delta(result, 1).value is None
    assert all(row.cells[0] is None for row in result.tasks)


def test_a_run_that_could_not_be_read_still_narrows_the_scope():
    a1, a2 = make_run(), make_run(task_names=["t1"])
    b = make_run()

    result = run_compare([[a1, a2], [b]], {a1.id: solved(), b.id: solved()})

    assert result.tasks_in_scope == 1
    assert result.excluded_tasks == ["t2"]


def test_constant_but_different_repeats_are_still_degenerate():
    base = [make_run() for _ in range(5)]
    group = [make_run() for _ in range(5)]
    results = {run.id: solved() for run in base}
    results.update({run.id: solved("t1", "t2") for run in group})

    delta = success_delta(run_compare([base, group], results), 1)

    assert delta.verdict == "limited"
    assert delta.value == pytest.approx(1.0)


def test_a_different_config_differs_on_the_config_axis_only():
    a, b = make_run(config="text-tools", config_sha="1"), make_run(config="mini", config_sha="2")

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == {**MATCHED, "config": "differs"}


def test_config_is_not_controlled_when_no_group_recorded_it():
    a, b = make_run(), make_run()

    result = run_compare([[a], [b]], {a.id: solved(), b.id: solved()})

    assert contrast(result, 1).axes == MATCHED


def test_trial_metrics_come_from_the_recorded_counts():
    a = make_run()
    b = make_run()
    a_trials, b_trials = solved("t1", "t2"), solved("t1", "t2")
    a.trial_metrics = {
        trial.trial_name: {"tokens_input": 100, "tokens_cached": 50, "llm_calls": 4}
        for trial in a_trials
    }
    # b recorded only t1; filling t2 with 0 would halve the mean.
    b.trial_metrics = {b_trials[0].trial_name: {"tokens_input": 300, "llm_calls": 3}}

    result = run_compare([[a], [b]], {a.id: a_trials, b.id: b_trials})

    assert metric_of(result.groups[0], "tokens_input").value.value == pytest.approx(100)
    assert metric_of(result.groups[0], "cache_hit_rate").value.value == pytest.approx(0.5)
    assert metric_of(result.groups[0], "input_per_call").value.value == pytest.approx(25)
    assert metric_of(result.groups[1], "tokens_input").value.value == pytest.approx(300)
    assert metric_of(result.groups[1], "tokens_input").value.observed == 1
    assert metric_of(result.groups[1], "cache_hit_rate").value.value is None
    delta = contrast(result, 1).trial_metrics["tokens_input"]
    assert (delta.value, delta.tasks) == (pytest.approx(200), 1)
    t1 = next(row for row in result.tasks if row.task == "t1")
    assert t1.cells[1].metrics["llm_calls"].value == pytest.approx(3)


def test_repeats_with_different_plans_are_not_resampled():
    base = [make_run() for _ in range(5)]
    group = [make_run() for _ in range(4)] + [make_run(task_names=["t1", "t2", "t3"])]
    results = {run.id: solved("t1") for run in base}
    results.update({run.id: solved("t1", "t2") for run in group})

    delta = success_delta(run_compare([base, group], results), 1)

    assert delta.verdict == "limited"


def test_a_group_with_only_running_runs_has_no_finished_runs():
    a = make_run()
    running = make_run(status=RunStatus.RUNNING)

    result = run_compare([[a], [running]], {a.id: solved()})

    assert result.groups[1].withheld == ["no_runs"]


def test_a_constant_baseline_is_degenerate_even_if_the_other_group_varies():
    base = [make_run() for _ in range(5)]
    group = [make_run() for _ in range(5)]
    results = {run.id: solved() for run in base}
    results.update({run.id: solved("t1", "t2") for run in group[:4]})
    results[group[4].id] = solved("t1")

    delta = success_delta(run_compare([base, group], results), 1)

    assert delta.verdict == "limited"


def test_every_group_carries_a_contrast_against_each_other_group():
    a, b = make_run(), make_run(model="openrouter/other")

    result = run_compare([[a], [b]], {a.id: solved("t1"), b.id: solved("t1", "t2")})

    assert [group.contrasts[index] for index, group in enumerate(result.groups)] == [None, None]
    assert success_delta(result, 1, baseline=0).value == pytest.approx(0.5)
    assert success_delta(result, 0, baseline=1).value == pytest.approx(-0.5)
    assert contrast(result, 0, baseline=1).axes["model"] == "differs"


def test_the_reverse_contrast_mirrors_the_forward_one():
    base = [make_run() for _ in range(5)]
    group = [make_run() for _ in range(5)]
    results = {
        **{run.id: solved(cost=0.2) for run in base[:4]},
        base[4].id: solved("t1", cost=0.2),
        **{run.id: solved("t1", "t2", cost=0.1) for run in group[:4]},
        group[4].id: solved("t1", cost=0.1),
    }

    result = run_compare([base, group], results)

    forward, reverse = success_delta(result, 1, baseline=0), success_delta(result, 0, baseline=1)
    assert (forward.verdict, reverse.verdict) == ("better", "worse")
    assert reverse.value == -forward.value
    assert (reverse.low, reverse.high) == (-forward.high, -forward.low)
    forward_cost = contrast(result, 1, baseline=0).trial_metrics["cost_usd"]
    reverse_cost = contrast(result, 0, baseline=1).trial_metrics["cost_usd"]
    assert forward_cost.scope_success != forward_cost.scope_base_success
    assert (reverse_cost.scope_success, reverse_cost.scope_base_success) == (
        forward_cost.scope_base_success,
        forward_cost.scope_success,
    )
    assert reverse_cost.value == -forward_cost.value
    swapped = run_compare([group, base], results)
    assert success_delta(swapped, 0, baseline=1) == forward


def task_cell(result, task, group):
    return next(row for row in result.tasks if row.task == task).cells[group]


def test_task_cells_average_tool_calls_by_name_over_recorded_trials():
    """A name a recorded trial did not call counts as 0."""
    busy, idle = make_run(), make_run()
    busy_trials, idle_trials = solved("t1"), solved("t1")
    busy.trial_tool_calls = {busy_trials[0].trial_name: {"bash": 4, "edit": 2}}
    # A trial that called no tool still counts in the denominator.
    idle.trial_tool_calls = {idle_trials[0].trial_name: {}}

    result = run_compare([[busy, idle]], {busy.id: busy_trials, idle.id: idle_trials})

    cell = task_cell(result, "t1", 0)
    assert [(item.name, item.value) for item in cell.tool_names] == [("bash", 2.0), ("edit", 1.0)]
    assert cell.tool_names_observed == 2


def test_calls_of_one_tool_name_add_up_across_trials_before_averaging():
    first, second = make_run(), make_run()
    first_trials, second_trials = solved("t1"), solved("t1")
    first.trial_tool_calls = {first_trials[0].trial_name: {"bash": 4}}
    second.trial_tool_calls = {second_trials[0].trial_name: {"bash": 6}}

    result = run_compare([[first, second]], {first.id: first_trials, second.id: second_trials})

    cell = task_cell(result, "t1", 0)
    assert [(item.name, item.value) for item in cell.tool_names] == [("bash", 5.0)]
    assert cell.tool_names_observed == 2


def test_a_run_settled_before_tool_names_were_recorded_stays_out_of_the_average():
    """Counting its trials as 0 would read as fewer tool calls."""
    recorded, older = make_run(), make_run()
    recorded_trials, older_trials = solved("t1"), solved("t1")
    recorded.trial_tool_calls = {recorded_trials[0].trial_name: {"bash": 6}}

    result = run_compare(
        [[recorded, older]], {recorded.id: recorded_trials, older.id: older_trials}
    )

    cell = task_cell(result, "t1", 0)
    assert [(item.name, item.value) for item in cell.tool_names] == [("bash", 6.0)]
    assert cell.tool_names_observed == 1
    assert task_cell(result, "t2", 0).tool_names == []
