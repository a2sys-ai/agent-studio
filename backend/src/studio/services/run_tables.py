"""The two tables of a Run's All tab, built for export the way the screen builds them.

The screen builds the Repeats table and the Problems × repeats table in the browser
(`frontend/src/routes/runs/RunAllView.tsx`). The export builds the same rows here so that a call
with a personal API token gets the same file as the button. Every rule below names the function
of the screen it follows; change both together, or the screen and the file disagree.
"""

import asyncio
import math
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.errors import NotFound
from studio.database.tables import Run, RunStatus
from studio.models.run import ProblemResult, RunSummary, TrialProgress
from studio.models.scoring import ScoreConfig
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.storage import ObjectStore
from studio.services.runs import problem_results, run_progress
from studio.services.xlsx import (
    DECIMAL_1,
    DECIMAL_2,
    INTEGER,
    MINUTES,
    PERCENT,
    PERCENT_1,
    STAMP,
    USD,
    Cell,
    Formatted,
    Table,
    prefixed,
    suffixed,
)

# The Task filter of the Problems × repeats table (`Mode` in RunAllView.tsx).
TaskFilter = Literal["all", "flaky", "failed", "solved"]
Kind = Literal["flaky", "failed", "none", "solved"]

# `STATE_LABEL` in routes/runs/problem/state.ts.
STATE_LABEL = {
    "resolved": "resolved",
    "failed": "failed",
    "scored": "scored",
    "stopped": "stopped",
    "running": "running",
    "queued": "queued",
    "notrun": "not run",
}
# `FINISHED` and `ORDER` in RunAllView.tsx.
_FINISHED = frozenset({"resolved", "failed", "scored", "stopped"})
_KIND_ORDER: dict[Kind, int] = {"flaky": 0, "failed": 1, "none": 2, "solved": 3}
# The screen's label for a failed cell without a cause.
UNCLASSIFIED = "unclassified"
_TERMINAL = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.STOPPED)


def _js_round(value: float) -> int:
    """`Math.round`: halves go up. Python's `round` sends them to the even neighbour."""
    return math.floor(value + 0.5)


def _task_name(task: str) -> str:
    """`taskName` in routes/runs/format.ts: the last piece of `<suite>/<task>`."""
    return task.split("/")[-1]


def _task_total(run: RunSummary) -> int:
    """`taskTotalOf` in routes/runs/format.ts."""
    return max(run.task_count or 0, run.done)


def _score_ratio(run: RunSummary) -> float:
    """`scoreRatioOf` in routes/runs/format.ts."""
    total = _task_total(run)
    points = run.reward_sum if run.reward_sum is not None else run.resolved
    return 0 if total == 0 else points / total


def _utc(value: datetime) -> datetime:
    """`asUtcDate`: a stored time without a zone is UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _minutes_at(run: RunSummary, now: datetime) -> int:
    """`durationMinutesAt` in routes/runs/format.ts."""
    if run.started_at is None:
        return 0
    end = _utc(run.finished_at) if run.finished_at else now
    return max(0, _js_round((end - _utc(run.started_at)).total_seconds() / 60))


def _stamp(value: datetime, zone: tzinfo) -> datetime:
    """The time the screen's `MM/DD HH:MM` stamp shows, in the viewer's zone, without seconds."""
    local = _utc(value).astimezone(zone)
    return local.replace(tzinfo=None, second=0, microsecond=0)


def _continuous(repeats: Sequence[RunSummary]) -> ScoreConfig | None:
    """The scoring the tables use: None for a pass-rate Run (`accuracy` in RunAllView.tsx)."""
    scoring = repeats[0].scoring if repeats else None
    return scoring if scoring is not None and scoring.metric != "accuracy" else None


def formatted_score(scoring: ScoreConfig, value: float) -> Formatted:
    """`formatScore` in routes/runs/scoring.ts."""
    if scoring.unit == "pct":
        return Formatted(value, PERCENT_1)
    if scoring.unit == "pt":
        return Formatted(value * 100, DECIMAL_1)
    if scoring.unit == "x":
        return Formatted(value, DECIMAL_2 + '"×"')
    return Formatted(value, DECIMAL_2)


def _score_cell(scoring: ScoreConfig, value: float) -> Formatted:
    """`formatScoreCell` in routes/runs/scoring.ts. `.00` drops the leading zero like `.91`."""
    if scoring.unit in ("pct", "pt"):
        return Formatted(value * 100, INTEGER)
    if scoring.unit == "x":
        return Formatted(value, DECIMAL_1)
    return Formatted(value, ".00")


def _score_spread(scoring: ScoreConfig, value: float) -> Formatted:
    """`formatScoreSpread` in routes/runs/scoring.ts."""
    if scoring.unit in ("pct", "pt"):
        return Formatted(value * 100, DECIMAL_1)
    return Formatted(value, DECIMAL_2)


def repeats_table(repeats: Sequence[RunSummary], *, now: datetime, zone: tzinfo) -> Table:
    """`RepeatsTable` in RunAllView.tsx. One row per repeat, in creation order.

    A Run with continuous scores has a fifth column without a name that only draws a bar. It has
    no value to write and is left out.
    """
    scoring = _continuous(repeats)
    columns = ["#", "Status", "Score"] + ([] if scoring else ["Success"])
    columns += ["Cost", "Duration", "Started"]
    rows: list[list[Cell]] = []
    for number, run in enumerate(repeats, start=1):
        queued = run.status == RunStatus.QUEUED
        rate = _score_ratio(run)
        if queued:
            score: Cell = None
        elif scoring:
            score = formatted_score(scoring, rate)
        else:
            score = Formatted(run.resolved, suffixed(f"/{_task_total(run)}"))
        success: list[Cell] = [] if scoring else [None if queued else Formatted(rate, PERCENT)]
        started = run.started_at or run.created_at
        rows.append(
            [Formatted(number, prefixed("#")), run.status.value, score]
            + success
            + [
                Formatted(run.cost_usd, USD),
                Formatted(_minutes_at(run, now), MINUTES),
                Formatted(_stamp(started, zone), STAMP),
            ]
        )
    return Table(title="Repeats", columns=columns, rows=rows)


@dataclass
class RepeatProblems:
    """`RepeatProblems` in routes/runs/repeatProblems.ts, keyed by the task's last piece."""

    states: dict[str, str] = field(default_factory=dict)
    rewards: dict[str, float] = field(default_factory=dict)
    causes: dict[str, str] = field(default_factory=dict)

    def put(self, task: str, state: str, reward: float | None) -> None:
        name = _task_name(task)
        self.states[name] = state
        if state == "scored" and reward is not None:
            self.rewards[name] = reward


def graded_state(reward: float | None, resolved: bool, scoring: ScoreConfig) -> str:
    """`gradedStatus` in routes/runs/problem/state.ts."""
    if reward is None:
        return "stopped"
    if scoring.metric == "accuracy":
        return "resolved" if resolved else "failed"
    return "scored"


def live_state(trial: TrialProgress, scoring: ScoreConfig) -> str:
    """`liveStatus` in routes/runs/problem/state.ts."""
    if trial.phase == "done":
        return graded_state(trial.reward, scoring.passes(trial.reward), scoring)
    if trial.phase == "cancelled":
        return "stopped"
    return "running"


def repeat_problems(
    run: RunSummary,
    *,
    results: Sequence[ProblemResult],
    trials: Sequence[TrialProgress],
    causes: dict[str, str],
) -> RepeatProblems:
    """One column of the table. A finished repeat reads its results, a running one its trials."""
    problems = RepeatProblems()
    if run.status in _TERMINAL:
        for problem in results:
            problems.put(
                problem.task,
                graded_state(problem.reward, problem.resolved, run.scoring),
                problem.reward,
            )
    else:
        for trial in trials:
            problems.put(trial.task, live_state(trial, run.scoring), trial.reward)
    problems.causes = {_task_name(task): cause for task, cause in causes.items()}
    return problems


def _kind(solved: int, finished: int) -> Kind:
    """`kindOf` in RunAllView.tsx."""
    if finished == 0:
        return "none"
    if solved == finished:
        return "solved"
    if solved == 0:
        return "failed"
    return "flaky"


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _sd(values: list[float]) -> float:
    """`sd` in routes/experiments/stats.ts: the sample standard deviation."""
    center = _mean(values)
    return math.sqrt(sum((value - center) ** 2 for value in values) / (len(values) - 1))


@dataclass
class _Row:
    task: str
    index: int
    cells: list[tuple[str, float | None]]
    solved: int
    finished: int
    kind: Kind
    causes: dict[str, int]
    unclassified: int
    average: float | None
    spread: float | None


def problems_table(
    repeats: Sequence[RunSummary],
    task_names: Sequence[str] | None,
    problems: Sequence[RepeatProblems],
    task_filter: TaskFilter = "all",
) -> Table:
    """`Matrix` in RunAllView.tsx.

    `problems` holds one entry per repeat that is not queued, in repeat order. `task_names` are
    the first repeat's tasks, the order the screen starts its rows from. A Run with continuous
    scores has no Task filter and puts the tasks whose reward varies most first.
    """
    scoring = _continuous(repeats)
    numbered = [(run, number) for number, run in enumerate(repeats, start=1)]
    cols = [(run, number) for run, number in numbered if run.status != RunStatus.QUEUED]
    if len(cols) != len(problems):
        raise ValueError(f"{len(problems)} problem columns for {len(cols)} repeats")
    columns = ["Task", *(f"#{number}" for _, number in cols)]
    columns += ["Score", "Spread (SD)"] if scoring else ["Solved", "Failure causes"]
    if not cols:
        return Table(title="Problems × repeats", columns=columns, rows=[])

    names = [_task_name(task) for task in task_names or []]
    seen = set(names)
    for column in problems:
        for name in column.states:
            if name not in seen:
                seen.add(name)
                names.append(name)

    rows = [_row(task, index, cols, problems) for index, task in enumerate(names)]
    if scoring:
        shown = sorted(
            rows,
            key=lambda row: (
                -(row.spread if row.spread is not None else -1),
                row.average if row.average is not None else 0,
                row.index,
            ),
        )
    else:
        shown = sorted(
            (row for row in rows if task_filter == "all" or row.kind == task_filter),
            key=lambda row: (_KIND_ORDER[row.kind], row.index),
        )
    return Table(
        title="Problems × repeats",
        columns=columns,
        rows=[_cells(row, scoring) for row in shown],
    )


def _row(
    task: str,
    index: int,
    cols: list[tuple[RunSummary, int]],
    problems: Sequence[RepeatProblems],
) -> _Row:
    cells: list[tuple[str, float | None, str | None]] = []
    for (run, _), column in zip(cols, problems, strict=True):
        known = column.states.get(task)
        state = known or ("queued" if run.status == RunStatus.RUNNING else "notrun")
        cells.append((state, column.rewards.get(task), column.causes.get(task)))
    finished = [cell for cell in cells if cell[0] in _FINISHED]
    solved = sum(1 for state, _, _ in finished if state == "resolved")
    rewards = [reward for _, reward, _ in finished if reward is not None]
    causes: dict[str, int] = {}
    for state, _, cause in finished:
        if state == "failed" and cause:
            causes[cause] = causes.get(cause, 0) + 1
    return _Row(
        task=task,
        index=index,
        cells=[(state, reward) for state, reward, _ in cells],
        solved=solved,
        finished=len(finished),
        kind=_kind(solved, len(finished)),
        causes=causes,
        unclassified=sum(1 for state, _, cause in finished if state == "failed" and not cause),
        average=_mean(rewards) if rewards else None,
        spread=_sd(rewards) if len(rewards) > 1 else None,
    )


def _cells(row: _Row, scoring: ScoreConfig | None) -> list[Cell]:
    out: list[Cell] = [row.task]
    for state, reward in row.cells:
        if scoring and reward is not None:
            out.append(_score_cell(scoring, reward))
        else:
            out.append(STATE_LABEL[state])
    if scoring:
        out.append(None if row.average is None else formatted_score(scoring, row.average))
        out.append(None if row.spread is None else _score_spread(scoring, row.spread))
        return out
    out.append(Formatted(row.solved, suffixed(f"/{row.finished}")))
    labels = [
        cause.replace("_", " ") + (f" ×{count}" if count > 1 else "")
        for cause, count in row.causes.items()
    ]
    if row.unclassified:
        count = row.unclassified
        labels.append(UNCLASSIFIED + (f" ×{count}" if count > 1 else ""))
    out.append(", ".join(labels) or None)
    return out


async def load_repeat_problems(
    run: Run,
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> RepeatProblems:
    """One column, read from the same sources as the screen's `/results`, `/progress` and
    `/causes` requests. A repeat whose results or progress are not there yet has an empty column,
    as on the screen."""
    summary = RunSummary.model_validate(run)
    results: list[ProblemResult] = []
    trials: list[TrialProgress] = []
    if run.status in _TERMINAL:
        with suppress(NotFound):
            results = await problem_results(gcs, run, usage_reader, session_factory)
    elif run.status == RunStatus.RUNNING:
        with suppress(NotFound):
            trials = (await run_progress(gcs, run)).trials
    causes = {
        entry["task"]: entry["cause"]
        for entry in (run.trial_causes or {}).values()
        if entry.get("cause")
    }
    return repeat_problems(summary, results=results, trials=trials, causes=causes)


async def load_problems(
    repeats: Sequence[Run],
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> list[RepeatProblems]:
    """The columns of every repeat that is not queued, read side by side like the screen."""
    return list(
        await asyncio.gather(
            *(
                load_repeat_problems(
                    run, gcs=gcs, usage_reader=usage_reader, session_factory=session_factory
                )
                for run in repeats
                if run.status != RunStatus.QUEUED
            )
        )
    )
