from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from studio.database.tables import RunKind, RunStatus
from studio.models.run import ProblemResult, RunSummary, TrialProgress
from studio.services.run_tables import (
    UNCLASSIFIED,
    RepeatProblems,
    problems_table,
    repeat_problems,
    repeats_table,
)
from studio.services.xlsx import Formatted

VARIANT = uuid4()
EXPERIMENT = uuid4()
NOW = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)


def summary(number: int, **fields) -> RunSummary:
    base = {
        "id": uuid4(),
        "run_id": f"rep-{number}",
        "run_name": None,
        "kind": RunKind.BENCHMARK,
        "rollout_id": None,
        "tags": [],
        "batch_id": None,
        "group_name": None,
        "variant_id": VARIANT,
        "experiment_id": EXPERIMENT,
        "agent_id": None,
        "agent_name": None,
        "agent_runtime": None,
        "agent": "agent",
        "agent_ref": "main",
        "agent_git_sha": None,
        "config": None,
        "config_sha": None,
        "provider": None,
        "model": "openrouter/m",
        "benchmark": "terminal-bench",
        "subset": "2.0",
        "task_set_id": None,
        "task_set_name": None,
        "n_concurrent_trials": None,
        "reward_sum": None,
        "task_count": 3,
        "task_digest": None,
        "status": RunStatus.COMPLETED,
        "resolved": 2,
        "done": 3,
        "cost_usd": 1.5,
        "tokens_input": None,
        "tokens_output": None,
        "tokens_reasoning": None,
        "tokens_cached": None,
        "tool_calls": None,
        "compactions": None,
        "run_by": None,
        "cluster": "in-cluster",
        "started_at": datetime(2026, 11, number, 1, 0),
        "finished_at": datetime(2026, 11, number, 1, 30),
        "source_uri": None,
        "created_at": datetime(2026, 11, number, 0, 0),
    }
    return RunSummary.model_validate(base | fields)


def graded(task: str, reward: float | None, resolved: bool = False) -> ProblemResult:
    return ProblemResult(
        task=f"terminal-bench/{task}",
        trial_name=f"{task}__x",
        reward=reward,
        resolved=resolved,
        exception=False,
        cost=None,
    )


def values(row):
    return [cell.value if isinstance(cell, Formatted) else cell for cell in row]


def formats(row):
    return [cell.number_format if isinstance(cell, Formatted) else None for cell in row]


def test_the_repeats_table_has_the_screen_columns_and_one_row_per_repeat_in_order():
    repeats = [
        summary(1),
        summary(2, resolved=1, cost_usd=0.25),
        summary(3, status=RunStatus.QUEUED, resolved=0, done=0, started_at=None, finished_at=None),
    ]

    table = repeats_table(repeats, now=NOW, zone=ZoneInfo("Asia/Seoul"))

    assert table.columns == ["#", "Status", "Score", "Success", "Cost", "Duration", "Started"]
    assert [values(row) for row in table.rows] == [
        [1, "completed", 2, 2 / 3, 1.5, 30, datetime(2026, 11, 1, 10, 0)],
        [2, "completed", 1, 1 / 3, 0.25, 30, datetime(2026, 11, 2, 10, 0)],
        # A queued repeat has no score yet and has not started; Started falls back to creation.
        [3, "queued", None, None, 1.5, 0, datetime(2026, 11, 3, 9, 0)],
    ]
    assert formats(table.rows[0]) == [
        '"#"0',
        None,
        '0"/3"',
        "0%",
        '"$"0.00',
        '0"m"',
        "mm/dd hh:mm",
    ]


def test_a_repeat_duration_rounds_half_a_minute_up_like_the_screen():
    run = summary(
        1,
        started_at=datetime(2026, 11, 1, 1, 0, 0),
        finished_at=datetime(2026, 11, 1, 1, 0, 30),
    )

    table = repeats_table([run], now=NOW, zone=UTC)

    assert values(table.rows[0])[5] == 1


def test_a_running_repeat_counts_its_duration_up_to_now():
    run = summary(8, status=RunStatus.RUNNING, finished_at=None)

    table = repeats_table([run], now=NOW, zone=UTC)

    assert values(table.rows[0])[5] == 23 * 60


def test_the_repeats_table_of_a_continuous_score_run_writes_the_score_in_its_unit():
    # reviewbench writes points, 100 times the reward, and the screen draws no Success column.
    run = summary(1, benchmark="reviewbench", reward_sum=1.5)

    table = repeats_table([run], now=NOW, zone=UTC)

    assert table.columns == ["#", "Status", "Score", "Cost", "Duration", "Started"]
    score = table.rows[0][2]
    assert (score.value, score.number_format) == (pytest.approx(50.0), "0.0")


def three_repeats():
    """The screen's own fixture: #3 is still running."""
    repeats = [
        summary(1),
        summary(2),
        summary(3, status=RunStatus.RUNNING, finished_at=None),
    ]
    problems = [
        repeat_problems(
            repeats[0],
            results=[
                graded("fix-git", 1.0, True),
                graded("mailman", 0.0),
                graded("chem-rf", 1.0, True),
                graded("regex-log", 1.0, True),
            ],
            trials=[],
            causes={"terminal-bench/mailman": "wrong_fix"},
        ),
        repeat_problems(
            repeats[1],
            results=[
                graded("fix-git", 0.0),
                graded("mailman", 0.0),
                graded("chem-rf", 1.0, True),
                graded("regex-log", 0.0),
            ],
            trials=[],
            causes={},
        ),
        repeat_problems(
            repeats[2],
            results=[],
            trials=[
                TrialProgress(task="terminal-bench/fix-git", trial="a", phase="done", reward=1.0),
                TrialProgress(task="terminal-bench/mailman", trial="b", phase="agent"),
            ],
            causes={},
        ),
    ]
    return repeats, problems


def test_the_problems_table_puts_flaky_tasks_first_and_keeps_the_task_order_within_a_kind():
    repeats, problems = three_repeats()

    table = problems_table(repeats, ["chem-rf", "fix-git", "mailman", "regex-log"], problems)

    assert table.columns == ["Task", "#1", "#2", "#3", "Solved", "Failure causes"]
    assert [values(row) for row in table.rows] == [
        ["fix-git", "resolved", "failed", "resolved", 2, UNCLASSIFIED],
        ["regex-log", "resolved", "failed", "queued", 1, UNCLASSIFIED],
        ["mailman", "failed", "failed", "running", 0, f"wrong fix, {UNCLASSIFIED}"],
        ["chem-rf", "resolved", "resolved", "queued", 2, None],
    ]
    assert [row[4].number_format for row in table.rows] == ['0"/3"', '0"/2"', '0"/2"', '0"/2"']


def test_the_flaky_filter_keeps_only_the_flaky_rows_in_screen_order():
    repeats, problems = three_repeats()

    table = problems_table(
        repeats, ["chem-rf", "fix-git", "mailman", "regex-log"], problems, "flaky"
    )

    assert [row[0] for row in table.rows] == ["fix-git", "regex-log"]


def test_a_task_outside_the_first_repeat_list_comes_after_it_and_a_queued_repeat_has_no_column():
    repeats = [summary(1), summary(2, status=RunStatus.QUEUED)]
    problems = [
        repeat_problems(
            repeats[0],
            results=[graded("extra", 1.0, True), graded("fix-git", None)],
            trials=[],
            causes={},
        )
    ]

    table = problems_table(repeats, ["fix-git"], problems)

    assert table.columns == ["Task", "#1", "Solved", "Failure causes"]
    # A trial without a reward was stopped before grading: finished, but not solved.
    assert [values(row) for row in table.rows] == [
        ["fix-git", "stopped", 0, None],
        ["extra", "resolved", 1, None],
    ]


def test_a_failed_task_seen_twice_without_a_cause_counts_the_repeats():
    repeats = [summary(1), summary(2)]
    problems = [
        repeat_problems(run, results=[graded("t", 0.0)], trials=[], causes={}) for run in repeats
    ]

    table = problems_table(repeats, ["t"], problems)

    assert table.rows[0][-1] == f"{UNCLASSIFIED} ×2"


def test_a_continuous_score_run_has_score_and_spread_and_puts_the_widest_spread_first():
    repeats = [summary(1, benchmark="reviewbench"), summary(2, benchmark="reviewbench")]
    rewards = [
        {"wide": 0.5, "flat-high": 0.2, "flat-low": 0.1, "once": 0.3},
        {"wide": 0.9, "flat-high": 0.2, "flat-low": 0.1, "once": None},
    ]
    problems = [
        repeat_problems(
            run,
            results=[graded(task, reward) for task, reward in by_task.items()],
            trials=[],
            causes={},
        )
        for run, by_task in zip(repeats, rewards, strict=True)
    ]

    # The filter has no meaning without pass and fail; the file keeps every task like the screen.
    table = problems_table(repeats, ["once", "flat-high", "flat-low", "wide"], problems, "flaky")

    assert table.columns == ["Task", "#1", "#2", "Score", "Spread (SD)"]
    assert [row[0] for row in table.rows] == ["wide", "flat-low", "flat-high", "once"]
    wide = table.rows[0]
    assert [cell.value for cell in wide[1:3]] == [pytest.approx(50), pytest.approx(90)]
    assert wide[1].number_format == "0"
    assert (wide[3].value, wide[3].number_format) == (pytest.approx(70), "0.0")
    assert (wide[4].value, wide[4].number_format) == (pytest.approx(28.2843, rel=1e-4), "0.0")
    once = table.rows[3]
    assert once[2] == "stopped"
    assert once[4] is None


def test_a_raw_score_cell_drops_the_leading_zero_like_the_screen():
    run = summary(1, benchmark="sldbench")
    problems = [repeat_problems(run, results=[graded("t", -0.4)], trials=[], causes={})]

    table = problems_table([run], ["t"], problems)

    assert (table.rows[0][1].value, table.rows[0][1].number_format) == (-0.4, ".00")


def test_a_run_without_a_finished_or_running_repeat_has_only_the_header():
    repeats = [summary(1, status=RunStatus.QUEUED)]

    table = problems_table(repeats, ["t"], [])

    assert table.columns == ["Task", "Solved", "Failure causes"]
    assert table.rows == []


def test_a_running_trial_that_is_done_passes_by_the_dataset_threshold():
    run = summary(1, status=RunStatus.RUNNING, finished_at=None)

    problems = repeat_problems(
        run,
        results=[],
        trials=[
            TrialProgress(task="s/pass", trial="a", phase="done", reward=1.0),
            TrialProgress(task="s/fail", trial="b", phase="done", reward=0.5),
            TrialProgress(task="s/gone", trial="c", phase="cancelled"),
        ],
        causes={},
    )

    assert problems == RepeatProblems(
        states={"pass": "resolved", "fail": "failed", "gone": "stopped"}
    )
