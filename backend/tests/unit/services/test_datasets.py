from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, select

from run_variants import fresh_variant
from studio.database.base import build_session_factory
from studio.database.tables import (
    DatasetPublication,
    Run,
    RunKind,
    RunStatus,
)
from studio.services import datasets
from studio.services.datasets import best_runs, dataset_stats, task_runs

START = datetime(2026, 11, 1, 9, 0)


def _run(name: str, **overrides) -> Run:
    fields = {
        "run_id": f"run-{name}",
        "run_name": name,
        "agent": "my-agent",
        "agent_ref": "main",
        "model": "litellm/example/glm-5.3-flash",
        "benchmark": "terminal-bench",
        "subset": "2.0",
        "status": RunStatus.COMPLETED,
        "resolved": 0,
        "done": 0,
        "cost_usd": 0,
    }
    return Run(variant=fresh_variant(), **(fields | overrides))


async def _stats(engine, *rows):
    async with build_session_factory(engine)() as session:
        session.add_all(rows)
        await session.flush()
        stats = await dataset_stats(session, "terminal-bench", "2.0")
        await session.rollback()
    return stats


async def test_solve_time_and_cost_count_only_the_resolved_trials(sqlite_schema):
    """Failed trials run until the timeout and inflate the average, so skip them and point at the
    fastest and cheapest trial."""
    first = _run(
        "first",
        trial_rewards={"fix-git__a": 1.0, "regex-log__b": 0.0},
        trial_metrics={
            "fix-git__a": {"duration_seconds": 100},
            "regex-log__b": {"duration_seconds": 900},
        },
        trial_costs={"fix-git__a": 0.2, "regex-log__b": 0.5},
    )
    second = _run(
        "second",
        trial_rewards={"fix-git__c": 1.0},
        trial_metrics={"fix-git__c": {"duration_seconds": 50}},
        trial_costs={"fix-git__c": 0.4},
    )

    stats = await _stats(sqlite_schema, first, second)

    fix_git, regex_log = stats.tasks
    assert (fix_git.task, fix_git.attempts, fix_git.solved) == ("fix-git", 2, 2)
    assert fix_git.solve_time.model_dump() == {"avg": 75.0, "min": 50.0, "max": 100.0, "count": 2}
    assert fix_git.solve_cost.avg == pytest.approx(0.3)
    assert (fix_git.solve_cost.min, fix_git.solve_cost.max) == (0.2, 0.4)
    assert (fix_git.fastest.id, fix_git.fastest.trial_name) == (second.id, "fix-git__c")
    assert fix_git.fastest.experiment_id == second.variant.experiment_id
    assert (fix_git.cheapest.run_name, fix_git.cheapest.trial_name) == ("first", "fix-git__a")
    # A task with no solve record leaves the Solve column empty and keeps the attempt count.
    assert (regex_log.attempts, regex_log.solved) == (1, 0)
    assert (regex_log.solve_time, regex_log.solve_cost, regex_log.fastest) == (None, None, None)


async def test_a_resolved_trial_without_a_reported_cost_keeps_its_time(sqlite_schema):
    run = _run(
        "silent",
        trial_rewards={"fix-git__a": 1.0},
        trial_metrics={"fix-git__a": {"duration_seconds": 60}},
        trial_costs={},
    )

    [task] = (await _stats(sqlite_schema, run)).tasks

    assert task.solve_time.avg == 60.0
    assert (task.solve_cost, task.cheapest) == (None, None)


async def test_a_zero_cost_counts_as_not_reported(sqlite_schema):
    """Models with unknown prices record cost 0, so leave them out to keep 0 from pulling down the
    average and minimum."""
    run = _run(
        "unpriced",
        model="litellm/a",
        done=2,
        trial_rewards={"fix-git__a": 1.0, "fix-git__b": 1.0},
        trial_costs={"fix-git__a": 0.0, "fix-git__b": 0.3},
    )
    free = _run(
        "free",
        model="litellm/b",
        done=1,
        trial_rewards={"fix-git__c": 1.0},
        trial_costs={"fix-git__c": 0.0},
    )

    stats = await _stats(sqlite_schema, run, free)
    [task] = stats.tasks

    assert (task.solve_cost.avg, task.solve_cost.min, task.solve_cost.count) == (0.3, 0.3, 1)
    assert task.cheapest.trial_name == "fix-git__b"
    assert (stats.avg_cost_per_task, stats.cost_trials, stats.cost_models) == (0.3, 1, 1)


async def test_a_run_without_trial_rewards_is_left_out_of_the_task_counts(sqlite_schema):
    """A run that finished before this field existed and has not been filled in yet."""
    old = _run("old", resolved=1, done=1, trial_costs={"fix-git__a": 0.1})

    stats = await _stats(sqlite_schema, old)

    assert stats.tasks == []
    assert stats.cost_trials == 1


async def test_tasks_are_keyed_by_the_last_part_of_their_full_name(sqlite_schema):
    """Restore truncated trial names to the name recorded at finalization, and match `org/name` by
    its last segment."""
    long_task = "a-task-name-that-runs-past-thirty-two-characters"
    run = _run(
        "long",
        trial_rewards={"a-task-name-that-runs-past-thirt__a": 1.0, "fix-git__b": 0.0},
        trial_tasks={"a-task-name-that-runs-past-thirt__a": f"terminal-bench/{long_task}"},
    )

    stats = await _stats(sqlite_schema, run)

    assert [task.task for task in stats.tasks] == [long_task, "fix-git"]


async def test_tasks_take_the_submitted_name_like_the_tasks_listing(sqlite_schema):
    """Hub tasks are submitted as `org/name` and trial names keep only the last segment. They must
    map back to the name tasks lookup uses for the screen to match the task."""
    run = _run(
        "hub",
        task_names=["terminal-bench/fix-git", "terminal-bench/regex-log"],
        trial_rewards={"fix-git__a": 1.0},
    )

    stats = await _stats(sqlite_schema, run)

    assert [task.task for task in stats.tasks] == ["terminal-bench/fix-git"]


async def test_an_old_run_without_task_names_joins_the_same_hub_task(sqlite_schema):
    """Old runs without task_names still join the new runs' `org/name` row by the last segment."""
    old = _run("old", started_at=START, trial_rewards={"fix-git__a": 0.0})
    new = _run(
        "new",
        started_at=START + timedelta(hours=1),
        task_names=["terminal-bench/fix-git"],
        trial_rewards={"fix-git__b": 1.0},
    )

    stats = await _stats(sqlite_schema, old, new)

    [task] = stats.tasks
    assert (task.task, task.attempts, task.solved) == ("terminal-bench/fix-git", 2, 1)
    runs = await _task_runs(sqlite_schema, "terminal-bench/fix-git", old, new)
    assert [(row.run_name, row.result) for row in runs] == [("new", "resolved"), ("old", "failed")]


async def _task_runs(engine, task, *rows, result="all"):
    async with build_session_factory(engine)() as session:
        session.add_all(rows)
        await session.flush()
        found = await task_runs(session, "terminal-bench", "2.0", task, result)
        await session.rollback()
    return found


async def test_task_runs_come_newest_first_with_the_result_of_that_task(sqlite_schema):
    """Results are the per-trial values recorded on the run; runs without this task are skipped."""
    plan = ["fix-git", "regex-log"]
    passed = _run(
        "passed",
        started_at=START,
        task_names=plan,
        trial_rewards={"fix-git__a": 1.0},
    )
    failed = _run(
        "failed",
        started_at=START + timedelta(hours=1),
        task_names=plan,
        trial_rewards={"fix-git__b": 0.0},
    )
    ungraded = _run(
        "ungraded",
        started_at=START + timedelta(hours=2),
        task_names=plan,
        trial_rewards={},
        trial_metrics={"fix-git__c": {"duration_seconds": 30}},
    )
    stopped = _run(
        "stopped",
        started_at=START + timedelta(hours=3),
        status=RunStatus.STOPPED,
        task_names=plan,
        trial_rewards={},
    )
    running = _run(
        "running", started_at=START + timedelta(hours=4), status=RunStatus.RUNNING, task_names=plan
    )
    other = _run("other", started_at=START + timedelta(hours=5), task_names=["regex-log"])

    found = await _task_runs(
        sqlite_schema, "fix-git", passed, failed, ungraded, stopped, running, other
    )

    assert [(row.run_name, row.result, row.trial_name) for row in found] == [
        ("running", "running", None),
        ("stopped", "stopped", None),
        ("ungraded", "not_graded", "fix-git__c"),
        ("failed", "failed", "fix-git__b"),
        ("passed", "resolved", "fix-git__a"),
    ]
    assert found[-1].variant_id == passed.variant_id


async def test_task_runs_filter_by_result_and_keep_five(sqlite_schema):
    rows = [
        _run(
            f"r{i}",
            started_at=START + timedelta(hours=i),
            task_names=["terminal-bench/fix-git"],
            trial_rewards={"fix-git__a": float(i % 2)},
        )
        for i in range(12)
    ]

    resolved = await _task_runs(sqlite_schema, "terminal-bench/fix-git", *rows, result="resolved")

    assert [row.run_name for row in resolved] == ["r11", "r9", "r7", "r5", "r3"]
    assert {row.result for row in resolved} == {"resolved"}


async def test_task_runs_stop_reading_once_five_rows_are_found(sqlite_schema, monkeypatch):
    """Read newest first, page by page, stop once five are found, and ask verdicts only for runs
    read."""
    monkeypatch.setattr(datasets, "TASK_RUN_PAGE", 3)
    asked: list = []
    judge = datasets._task_result

    def spy(run, task):
        asked.append(run.id)
        return judge(run, task)

    monkeypatch.setattr(datasets, "_task_result", spy)
    # The newest run lacks this task and is skipped, so filling five needs the second page.
    rows = [
        _run(
            f"r{i}",
            started_at=START + timedelta(hours=i),
            task_names=["fix-git"] if i != 11 else ["regex-log"],
            trial_rewards={"fix-git__a": 1.0} if i != 11 else {"regex-log__a": 1.0},
        )
        for i in range(12)
    ]

    found = await _task_runs(sqlite_schema, "fix-git", *rows)

    assert [row.run_name for row in found] == ["r10", "r9", "r8", "r7", "r6"]
    assert len(asked) == 6
    assert {rows[i].id for i in (11, 10, 9, 8, 7, 6)} == set(asked)


async def test_other_versions_and_fork_runs_are_left_out(sqlite_schema):
    rewards = {"fix-git__a": 1.0}
    stats = await _stats(
        sqlite_schema,
        _run("other", subset="1.0", trial_rewards=rewards),
        _run("fork", kind=RunKind.FORK, trial_rewards=rewards),
    )

    assert (stats.tasks, stats.best) == ([], None)


async def test_the_best_run_divides_by_the_tasks_it_meant_to_run(sqlite_schema):
    """A run that scored fewer tasks than it planned scores lower by that much; unfinished runs are
    skipped."""
    partial = _run("partial", resolved=2, done=2, task_names=["a", "b", "c", "d"], started_at=START)
    whole = _run("whole", resolved=1, done=1, started_at=START + timedelta(days=1))
    failed = _run("failed", status=RunStatus.FAILED, resolved=3, done=3)

    best = (await _stats(sqlite_schema, partial, whole, failed)).best

    assert (best.run_name, best.score, best.task_count, best.done) == ("whole", 1.0, None, 1)
    assert best.started_at == START + timedelta(days=1)


async def test_the_summary_averages_cost_per_trial_and_time_per_task(sqlite_schema):
    first = _run(
        "first",
        model="litellm/a",
        done=2,
        trial_costs={"x__1": 0.2, "y__2": 0.5},
        started_at=START,
        finished_at=START + timedelta(seconds=1000),
        n_concurrent_trials=4,
    )
    second = _run(
        "second",
        model="litellm/b",
        done=1,
        trial_costs={"x__3": 0.4},
        started_at=START,
        finished_at=START + timedelta(seconds=300),
        n_concurrent_trials=2,
    )
    # An unfinished run has no known duration.
    running = _run("running", status=RunStatus.RUNNING, done=1, started_at=START)

    stats = await _stats(sqlite_schema, first, second, running)

    assert stats.avg_cost_per_task == pytest.approx(1.1 / 3)
    assert (stats.cost_trials, stats.cost_models) == (3, 2)
    assert stats.avg_seconds_per_task == 400.0
    assert (stats.duration_runs, stats.concurrency) == (2, [2, 4])


async def test_a_dataset_without_runs_has_no_records(sqlite_schema):
    stats = await _stats(sqlite_schema)

    assert stats.model_dump() == {
        "tasks": [],
        "best": None,
        "avg_cost_per_task": None,
        "cost_trials": 0,
        "cost_models": 0,
        "avg_seconds_per_task": None,
        "duration_runs": 0,
        "concurrency": [],
    }


async def test_bests_match_the_stats_best_in_one_query_and_hide_unpublished(sqlite_schema):
    """The list card's Best equals the detail's best, in a single query across versions."""
    rows = [
        _run("low", resolved=1, done=2, task_names=["a", "b"], started_at=START),
        _run("high", resolved=2, done=2, task_names=["a", "b"], started_at=START),
        _run("subset", resolved=1, done=1, task_names=["a"], started_at=START + timedelta(hours=1)),
        _run("running", status=RunStatus.RUNNING, resolved=2, done=2),
        _run("other", subset="1.0", resolved=1, done=1, task_names=["a"]),
    ]
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args):
        statements.append(statement)

    async with build_session_factory(sqlite_schema)() as session:
        session.add_all([*rows, DatasetPublication(name="terminal-bench", version="2.0")])
        await session.flush()
        stats = await dataset_stats(session, "terminal-bench", "2.0")
        session.expunge_all()
        event.listen(sqlite_schema.sync_engine, "before_cursor_execute", count)
        try:
            everything = await best_runs(session, published_only=False)
            asked = len(statements)
            published = await best_runs(session, published_only=True)
        finally:
            event.remove(sqlite_schema.sync_engine, "before_cursor_execute", count)
        await session.rollback()

    assert asked == 1
    assert len(statements) == 2
    assert [(b.name, b.version) for b in everything] == [
        ("terminal-bench", "1.0"),
        ("terminal-bench", "2.0"),
    ]
    assert everything[1].best == stats.best
    assert everything[1].best.run_name == "high"
    assert [(b.name, b.version) for b in published] == [("terminal-bench", "2.0")]


async def _publish_defaults(engine, versions) -> set[tuple[str, str, str | None]]:
    async with build_session_factory(engine)() as session:
        await datasets.publish_defaults_once(session, versions)
        await session.commit()
        rows = await session.scalars(select(DatasetPublication))
        return {(row.name, row.version, row.published_by) for row in rows}


async def test_default_publications_fill_an_empty_database_without_a_publisher(sqlite_schema):
    published = await _publish_defaults(sqlite_schema, [("bixbench", "1.5"), ("bixbench", "1.5")])

    assert published == {("bixbench", "1.5", None)}


async def test_default_publications_an_admin_removed_do_not_come_back(sqlite_schema):
    await _publish_defaults(sqlite_schema, [("bixbench", "1.5")])
    async with build_session_factory(sqlite_schema)() as session:
        await datasets.set_published(session, "bixbench", "1.5", False, by="user@example.com")
        await session.commit()

    published = await _publish_defaults(sqlite_schema, [("bixbench", "1.5"), ("swebench", "1.0")])

    assert published == set()


async def test_default_publications_leave_a_database_that_already_publishes(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await datasets.set_published(session, "terminal-bench", "2.0", True, by="user@example.com")
        await session.commit()

    published = await _publish_defaults(sqlite_schema, [("bixbench", "1.5")])

    assert published == {("terminal-bench", "2.0", "user@example.com")}
