"""Compare Run groups. The screen and saved reports use the same totals."""

import asyncio
import json
import logging
import random
import statistics
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import combinations
from typing import get_args
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.errors import BadGateway, NotFound, ValidationFailed
from studio.database.tables import Run
from studio.models.auth import SignedInUser
from studio.models.compare import (
    MIN_RUNS_FOR_INTERVAL,
    CompareGroupInput,
    CompareRequest,
    CompareResult,
    ConditionAxis,
    ConditionField,
    ConditionsRequest,
    ConditionsResult,
    ConditionStatus,
    Contrast,
    GroupStats,
    GroupSummary,
    MetricDelta,
    MetricValue,
    RunScore,
    StatsRequest,
    TaskCell,
    TaskMetric,
    TaskRow,
    TaskToolCalls,
    TaskTrial,
    TrialMetric,
    TrialMetricValue,
    WithheldReason,
)
from studio.models.run import ProblemResult
from studio.models.scoring import score_config
from studio.providers.gcp.gcs import GCSClient
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.services import run_access
from studio.services.runs import TERMINAL, problem_results
from studio.services.scoring import score_metric

logger = logging.getLogger(__name__)

RESAMPLES = 10_000
SEED = 294
CONFIDENCE = 0.95
# Runs whose results are read at once. Each Run reads results, status and span usage, so GCS
# requests are several times the Run count.
RESULT_READS = 8

# Run fields that move together per axis. When a field outside the axis differs, the difference is
# not read as that axis's effect.
AXIS_FIELDS: dict[ConditionAxis, tuple[str, ...]] = {
    "model": ("provider", "model"),
    "agent": ("agent", "agent_ref", "agent_git_sha"),
    # `config_specs` is harness configuration too: mini-swe-agent's `-c` list changes prompts and
    # step limits, browsecomp-plus-parity-agent's arguments the output budget and iteration cap.
    "harness": ("harness_selection", "config_specs"),
    # Run options get their own axis, so Runs differing only in options are not shown as a harness
    # difference.
    "agent_options": ("agent_options",),
    "config": ("config", "config_sha"),
}
# Controlled only when a group recorded them. Runs started from studio leave no config.
RECORDED_ONLY_FIELDS = ("config", "config_sha")
# Shown but not judged. Concurrency matters only for time metrics, and `harbor_version` is set by
# the deployment, though it can explain the same option behaving differently.
SHOWN_FIELDS = ("n_concurrent_trials", "agent_log_level", "timeout_multiplier", "harbor_version")
# Fields where null means "not chosen", not unrecorded; such a Run ran with the Agent's defaults.
DEFAULTED_FIELDS = ("harness_selection", "config_specs", "agent_options", "agent_log_level")
DEFAULT_VALUE = "default"

# Verdicts that flip when base and target swap. The rest stay.
SWAPPED_VERDICT = {"better": "worse", "worse": "better"}

NO_SUCH_RUN = "The run could not be found. It may have been deleted; open it again from the list."
MIXED_BATCH = (
    "A group can only contain runs that were submitted together and share the same conditions. "
    "Choose the group's runs again."
)


# Runs are told apart by identity; comparing fields would scan the whole trial list.
@dataclass(eq=False)
class RunOutcome:
    """One Run in a finalized comparison and its results. `results` is None when unreadable."""

    run: Run
    results: list[ProblemResult] | None
    # Planned Task to its trials. Unplanned and ungraded trials (`_ungraded`) are dropped.
    trials: dict[str, list[ProblemResult]] = field(default_factory=dict)
    # Planned Task to the number of trials that ended in an exception without grading.
    ungraded: dict[str, int] = field(default_factory=dict)
    # `_index` fills the three below once, so per-Task totals do not rescan trials. `points` is the
    # per-Task point sum (`_trial_points`); for pass-rate Runs, the passed trial count.
    points: dict[str, float] = field(default_factory=dict)
    values: dict[str, dict[TrialMetric, list[float]]] = field(default_factory=dict)
    tool_names: dict[str, list[dict[str, int]]] = field(default_factory=dict)
    plan_set: frozenset[str] = frozenset()

    @property
    def plan(self) -> list[str] | None:
        return self.run.task_names


async def compare(
    session_factory: async_sessionmaker[AsyncSession],
    gcs: GCSClient,
    usage_reader: SpanUsageReader | None,
    request: CompareRequest,
    viewer: SignedInUser | None = None,
) -> CompareResult:
    """Read the requested groups' Runs and compare them. Runs `viewer` cannot see count as
    missing."""
    groups, outcomes = await _read(session_factory, gcs, usage_reader, request.groups, viewer)
    # Aggregation is CPU work per Task, so it runs off the event loop.
    return await asyncio.to_thread(
        summarize,
        groups,
        outcomes,
        names=[group.name for group in request.groups],
    )


async def stats(
    session_factory: async_sessionmaker[AsyncSession],
    gcs: GCSClient,
    usage_reader: SpanUsageReader | None,
    request: StatsRequest,
    viewer: SignedInUser | None = None,
) -> list[GroupStats]:
    groups, outcomes = await _read(session_factory, gcs, usage_reader, request.groups, viewer)
    return await asyncio.to_thread(
        own_stats, groups, outcomes, names=[group.name for group in request.groups]
    )


def own_stats(
    groups: Sequence[Sequence[Run]],
    outcomes: dict[UUID, RunOutcome],
    *,
    names: Sequence[str],
) -> list[GroupStats]:
    """Each group's values as if `summarize` got that group alone. The Task scope is the
    intersection of that group's planned lists, not narrowed by other groups."""
    members, counted, withheld, eligible = _prepare(groups, outcomes)
    result = []
    for index, (name, group) in enumerate(zip(names, groups, strict=True)):
        plans = [set(o.plan) for o in members[index] if o.plan is not None]
        tasks = sorted(set.intersection(*plans)) if plans else []
        result.append(
            _group_stats(
                name,
                group,
                members[index],
                counted[index],
                eligible[index],
                withheld[index],
                tasks,
            )
        )
    return result


async def _read(
    session_factory: async_sessionmaker[AsyncSession],
    gcs: GCSClient,
    usage_reader: SpanUsageReader | None,
    inputs: Sequence[CompareGroupInput],
    viewer: SignedInUser | None = None,
) -> tuple[list[list[Run]], dict[UUID, RunOutcome]]:
    """Read the groups' Runs and the finished Runs' results. Running Runs' results are not read."""
    ids = [run_id for group in inputs for run_id in group.run_ids]
    query = select(Run).where(Run.id.in_(ids), run_access.seen_by(viewer))
    # Read only Runs and close, so no connection is held while waiting on GCS.
    async with session_factory() as session:
        runs = {run.id: run for run in await session.scalars(query)}
    if len(runs) != len(ids):
        raise NotFound(NO_SUCH_RUN, code="run_not_found")
    check_group_runs([[runs[run_id] for run_id in group.run_ids] for group in inputs])

    gate = asyncio.Semaphore(RESULT_READS)

    async def outcome(run: Run) -> RunOutcome:
        # One unreadable Run does not break the comparison; only its group is withheld.
        try:
            async with gate:
                return RunOutcome(run, await problem_results(gcs, run, usage_reader))
        except (NotFound, BadGateway) as exc:
            logger.warning("compare could not read results: run_id=%s: %s", run.run_id, exc)
        except Exception:
            logger.exception("compare failed to read results: run_id=%s", run.run_id)
        return RunOutcome(run, None)

    finished = [runs[run_id] for run_id in ids if runs[run_id].status in TERMINAL]
    outcomes = {o.run.id: o for o in await asyncio.gather(*(outcome(run) for run in finished))}
    return [[runs[run_id] for run_id in group.run_ids] for group in inputs], outcomes


async def conditions(
    session: AsyncSession, request: ConditionsRequest, viewer: SignedInUser | None = None
) -> ConditionsResult:
    """Condition values are written per Run and show as is across batches, so `check_group_runs`
    is skipped."""
    ids = {run_id for group in request.groups for run_id in group}
    query = select(Run).where(Run.id.in_(ids), run_access.seen_by(viewer))
    runs = {run.id: run for run in await session.scalars(query)}
    if len(runs) != len(ids):
        raise NotFound(NO_SUCH_RUN, code="run_not_found")
    groups = [[runs[run_id] for run_id in group] for group in request.groups]
    fields = _conditions(groups)
    baseline = request.baseline
    return ConditionsResult(
        conditions=fields,
        axes=[
            None
            if baseline is None or index == baseline
            else _axis_statuses(fields, index, baseline)
            for index in range(len(groups))
        ],
    )


def check_group_runs(groups: Sequence[Sequence[Run]]) -> None:
    """Check that each group holds only Runs of one batch with the same conditions. Compare reports
    run the same check on save."""
    for members in groups:
        # A batch holds Runs that change one axis, such as the model; a group is those with equal
        # conditions.
        if (
            len({run.batch_id for run in members}) > 1
            or (len(members) > 1 and members[0].batch_id is None)
            or len({condition_of(run) for run in members}) > 1
        ):
            raise ValidationFailed(MIXED_BATCH, code="mixed_batch")


def summarize(
    groups: Sequence[Sequence[Run]],
    outcomes: dict[UUID, RunOutcome],
    *,
    names: Sequence[str],
) -> CompareResult:
    """Build the compare response from the results read, with values per base group so the screen
    can switch base without asking again. No I/O, so unit tests call it directly."""
    members, counted, withheld, eligible = _prepare(groups, outcomes)

    datasets = {(run.benchmark, run.subset) for group in groups for run in group}
    # Planned lists of unreadable Runs narrow the scope too, so a failed read cannot widen it.
    plans = [set(o.plan) for group in members for o in group if o.plan is not None]
    scope = sorted(set.intersection(*plans)) if plans else []
    union = sorted(set().union(*plans)) if plans else []
    # Without any planned list common Tasks cannot be counted; those groups get `plan_unknown`.
    no_common = bool(plans) and not scope
    reason = "different_dataset" if len(datasets) > 1 else "no_common_task" if no_common else None
    in_scope = scope if reason is None else []
    scope_set = set(in_scope)

    conditions = _conditions(groups)
    level = 1 - (1 - CONFIDENCE) / max(len(groups) - 1, 1)
    contrasts = _contrasts(groups, eligible, in_scope, conditions, level)
    summaries = [
        GroupSummary(
            **dict(
                _group_stats(
                    name,
                    group,
                    members[index],
                    counted[index],
                    eligible[index],
                    withheld[index],
                    in_scope,
                )
            ),
            contrasts=contrasts[index],
        )
        for index, (name, group) in enumerate(zip(names, groups, strict=True))
    ]
    return CompareResult(
        comparable=reason is None,
        reason=reason,
        tasks_in_scope=len(in_scope),
        excluded_tasks=[task for task in union if task not in scope_set],
        groups=summaries,
        tasks=[_task_row(task, task in scope_set, eligible) for task in union],
        conditions=conditions,
        resamples=RESAMPLES,
        seed=SEED,
    )


def _prepare(
    groups: Sequence[Sequence[Run]], outcomes: dict[UUID, RunOutcome]
) -> tuple[
    list[list[RunOutcome]],
    list[list[RunOutcome]],
    list[list[WithheldReason]],
    list[list[RunOutcome]],
]:
    """Split each group into finished Runs, countable Runs, withheld reasons and Runs giving
    values."""
    members = [[outcomes[run.id] for run in group if run.id in outcomes] for group in groups]
    for outcome in outcomes.values():
        _index(outcome)
    counted = [[o for o in group if _countable(o)] for group in members]
    withheld = [_withheld(group) for group in members]
    # Withheld groups give no values, differences or Task cells; values from some of their Runs
    # would read as the group's.
    eligible = [[] if withheld[index] else counted[index] for index in range(len(groups))]
    return members, counted, withheld, eligible


def _withheld(members: Sequence[RunOutcome]) -> list[WithheldReason]:
    """Why a group's totals are withheld. Empty means the group gives values."""
    reasons: list[WithheldReason] = []
    if any(o.results is None for o in members):
        reasons.append("fetch_failed")
    if any(o.results is not None and o.plan is None for o in members):
        reasons.append("plan_unknown")
    if not members:
        reasons.append("no_runs")
    return reasons


def _countable(outcome: RunOutcome) -> bool:
    """A Run with results read and a planned list; without either there is no denominator."""
    return outcome.results is not None and outcome.plan is not None


def _index(outcome: RunOutcome) -> None:
    """Compute per planned Task the trials, successes, metric values and per-tool counts once."""
    outcome.plan_set = frozenset(outcome.plan or ())
    outcome.trials, outcome.ungraded = _planned_trials(outcome)
    recorded = outcome.run.trial_metrics or {}
    named = outcome.run.trial_tool_calls or {}
    for task, trials in outcome.trials.items():
        outcome.points[task] = sum(_trial_points(outcome.run, trial) for trial in trials)
        outcome.values[task] = {
            metric: [
                value
                for trial in trials
                if (value := _trial_value(trial, recorded.get(trial.trial_name, {}), metric))
                is not None
            ]
            for metric in get_args(TrialMetric)
        }
        outcome.tool_names[task] = [
            calls for trial in trials if (calls := named.get(trial.trial_name)) is not None
        ]


def _planned_trials(
    outcome: RunOutcome,
) -> tuple[dict[str, list[ProblemResult]], dict[str, int]]:
    """Match results to planned Task names; result names may be `<org>/<task>`.

    Ungraded trials are only counted per Task. Their 0.0 is filled in and must not enter successes
    or the denominator."""
    plan = set(outcome.plan or ())
    trials: dict[str, list[ProblemResult]] = {}
    ungraded: dict[str, int] = {}
    for result in outcome.results or ():
        task = result.task if result.task in plan else result.task.partition("/")[2]
        if task not in plan:
            continue
        if _ungraded(result):
            ungraded[task] = ungraded.get(task, 0) + 1
        else:
            trials.setdefault(task, []).append(result)
    return trials, ungraded


def _ungraded(trial: ProblemResult) -> bool:
    """Whether this is an exception trial missing from the grading block; only those lack a raw
    reward (`parse_job_result`). Verdict overrides apply only to full-score trials."""
    return bool(trial.exception) and trial.raw_reward is None


def _attempts(outcome: RunOutcome, task: str) -> int:
    """Attempts the Run planned for the Task; a Task that did not run was still planned once.

    0 when it ran but every trial is ungraded, since counting 1 would turn the filled-in 0.0 into
    a failure."""
    if task in outcome.ungraded and task not in outcome.trials:
        return 0
    return max(1, len(outcome.trials.get(task, ())))


def _points(outcome: RunOutcome, task: str) -> float:
    return outcome.points.get(task, 0.0)


def _trial_points(run: Run, trial: ProblemResult) -> float:
    """What one trial adds to the success rate, set by the dataset's metric: 1 for a pass under
    accuracy, the reward under mean."""
    return score_metric(run.benchmark).trial_points(trial)


def _success_rate(group: Sequence[RunOutcome], tasks: Sequence[str]) -> float | None:
    """Success over planned attempts per Task, averaged with equal weight per Task.

    Tasks with 0 attempts (every trial ungraded) are left out."""
    if not group or not tasks:
        return None
    rates = [
        sum(_points(o, t) for o in group) / attempts
        for t in tasks
        if (attempts := sum(_attempts(o, t) for o in group))
    ]
    return statistics.fmean(rates) if rates else None


def _trial_value(trial: ProblemResult, known: dict[str, int], metric: TrialMetric) -> float | None:
    """One trial's metric value, or None without a record; 0 would read as unused."""
    if metric == "cost_usd":
        return trial.cost
    if metric == "cache_hit_rate":
        cached, prompt = known.get("tokens_cached"), known.get("tokens_input")
        return cached / prompt if cached is not None and prompt else None
    if metric == "input_per_call":
        prompt, calls = known.get("tokens_input"), known.get("llm_calls")
        return prompt / calls if prompt is not None and calls else None
    value = known.get(metric)
    return None if value is None else float(value)


def _task_values(group: Sequence[RunOutcome], task: str, metric: TrialMetric) -> list[float]:
    return [value for o in group for value in o.values.get(task, {}).get(metric, ())]


def _metric_per_task(
    group: Sequence[RunOutcome], tasks: Sequence[str], metric: TrialMetric
) -> float | None:
    """Mean per Task with observed values, averaged with equal weight per Task. Missing is not 0."""
    means = [statistics.fmean(values) for t in tasks if (values := _task_values(group, t, metric))]
    return statistics.fmean(means) if means else None


def _group_stats(
    name: str,
    group: Sequence[Run],
    members: Sequence[RunOutcome],
    counted: Sequence[RunOutcome],
    shown: Sequence[RunOutcome],
    withheld: list[WithheldReason],
    tasks: Sequence[str],
) -> GroupStats:
    planned = sum(_attempts(o, t) for o in counted for t in tasks)
    observed = sum(len(o.trials.get(t, ())) for o in counted for t in tasks)
    run_rates = [rate for o in shown if (rate := _success_rate([o], tasks)) is not None]
    return GroupStats(
        name=name,
        run_ids=[run.id for run in group],
        in_progress=[run.id for run in group if all(o.run.id != run.id for o in members)],
        fetch_failed=[o.run.id for o in members if o.results is None],
        withheld=withheld,
        success_rate=MetricValue(
            value=_success_rate(shown, tasks), observed=observed, planned=planned
        ),
        trial_metrics=[
            TrialMetricValue(
                metric=metric,
                value=MetricValue(
                    value=_metric_per_task(shown, tasks, metric),
                    observed=sum(len(_task_values(counted, t, metric)) for t in tasks),
                    planned=planned,
                ),
            )
            for metric in get_args(TrialMetric)
        ],
        success_std=statistics.stdev(run_rates) if len(run_rates) > 1 else None,
        runs=[
            RunScore(
                id=o.run.id,
                run_id=o.run.run_id,
                run_name=o.run.run_name,
                success_rate=_success_rate([o], tasks) if o in shown else None,
            )
            for o in counted
        ],
    )


def _contrasts(
    groups: Sequence[Sequence[Run]],
    eligible: Sequence[Sequence[RunOutcome]],
    tasks: Sequence[str],
    conditions: Sequence[ConditionField],
    level: float,
) -> list[list[Contrast | None]]:
    """Each group's values against each base group. A pair is resampled once, in Run id order, and
    the reverse is flipped, so both directions mirror and group order does not change intervals."""
    contrasts: list[list[Contrast | None]] = [[None] * len(groups) for _ in groups]
    keys = [_runs_key(group) for group in groups]
    for first, second in combinations(range(len(groups)), 2):
        baseline, index = (first, second) if keys[first] < keys[second] else (second, first)
        forward = _contrast(
            eligible[baseline],
            eligible[index],
            tasks,
            axes=_axis_statuses(conditions, index, baseline),
            rng=random.Random(f"{SEED}|{keys[baseline]}|{keys[index]}"),
            level=level,
        )
        contrasts[index][baseline] = forward
        contrasts[baseline][index] = Contrast(
            axes=_axis_statuses(conditions, baseline, index),
            success_delta=_reversed(forward.success_delta),
            trial_metrics={
                metric: _reversed(delta) for metric, delta in forward.trial_metrics.items()
            },
        )
    return contrasts


def _runs_key(group: Sequence[Run]) -> str:
    return ":".join(sorted(str(run.id) for run in group))


def _reversed(delta: MetricDelta) -> MetricDelta:
    """The difference with base and target swapped: the resampled sign flips, so interval ends
    swap."""

    def flip(value: float | None) -> float | None:
        return None if value is None else -value

    return delta.model_copy(
        update={
            "value": flip(delta.value),
            "low": flip(delta.high),
            "high": flip(delta.low),
            "verdict": SWAPPED_VERDICT.get(delta.verdict, delta.verdict),
            "scope_success": delta.scope_base_success,
            "scope_base_success": delta.scope_success,
        }
    )


def _contrast(
    base: Sequence[RunOutcome],
    group: Sequence[RunOutcome],
    tasks: Sequence[str],
    *,
    axes: dict[ConditionAxis, ConditionStatus],
    rng: random.Random,
    level: float,
) -> Contrast:
    """Difference and per-axis condition status against one base group."""
    return Contrast(
        axes=axes,
        success_delta=_success_delta(base, group, tasks, rng, level),
        trial_metrics={
            metric: _metric_delta(base, group, tasks, metric) for metric in get_args(TrialMetric)
        },
    )


def _success_delta(
    base: Sequence[RunOutcome],
    group: Sequence[RunOutcome],
    tasks: Sequence[str],
    rng: random.Random,
    level: float,
) -> MetricDelta:
    """Success rate difference with a Run-level bootstrap interval, resampling each group alone.

    Uses only Tasks with attempts in both groups (`_attempted`): a Task whose trials are all
    ungraded leaves only that group's mean, so the two means would cover different Tasks. When
    that narrows `tasks`, both terms are returned as `scope_*`."""
    shared = [t for t in tasks if _attempted(base, t) and _attempted(group, t)]
    narrowed = len(shared) < len(tasks)
    tasks = shared
    base_rate, rate = _success_rate(base, tasks), _success_rate(group, tasks)
    if base_rate is None or rate is None:
        return MetricDelta(value=None, tasks=len(tasks))
    delta = MetricDelta(
        value=rate - base_rate,
        tasks=len(tasks),
        scope_success=rate if narrowed else None,
        scope_base_success=base_rate if narrowed else None,
    )
    base_runs, runs = _run_rates(base, tasks), _run_rates(group, tasks)
    if base_runs is None or runs is None:
        return delta.model_copy(update={"verdict": "limited"})
    if len(set(base_runs)) == 1 or len(set(runs)) == 1:
        # Every repeat having one value is a degenerate distribution; the interval says nothing.
        return delta.model_copy(update={"verdict": "limited"})
    diffs = sorted(_resample(runs, rng) - _resample(base_runs, rng) for _ in range(RESAMPLES))
    tail = (1 - level) / 2
    low = diffs[int(tail * RESAMPLES)]
    high = diffs[min(int((1 - tail) * RESAMPLES), RESAMPLES - 1)]
    if low == high:
        # A single resampled difference is a degenerate distribution; the interval says nothing.
        return delta.model_copy(update={"verdict": "limited"})
    verdict = "better" if low > 0 else "worse" if high < 0 else "uncertain"
    return delta.model_copy(update={"low": low, "high": high, "level": level, "verdict": verdict})


def _attempted(group: Sequence[RunOutcome], task: str) -> bool:
    """Whether the group left any attempt on the Task; not when every trial is ungraded."""
    return sum(_attempts(o, task) for o in group) > 0


def _run_rates(group: Sequence[RunOutcome], tasks: Sequence[str]) -> list[float] | None:
    """Per-Run success rates to resample, or None when repeats are too few or planned lists or
    attempts differ. With equal attempts the group rate is the mean of Run rates."""
    if len(group) < MIN_RUNS_FOR_INTERVAL:
        return None
    if len({frozenset(o.plan or ()) for o in group}) > 1:
        return None
    if any(len({_attempts(o, t) for o in group}) > 1 for t in tasks):
        return None
    return [_success_rate([o], tasks) or 0.0 for o in group]


def _resample(values: Sequence[float], rng: random.Random) -> float:
    return statistics.fmean(rng.choices(values, k=len(values)))


def _metric_delta(
    base: Sequence[RunOutcome],
    group: Sequence[RunOutcome],
    tasks: Sequence[str],
    metric: TrialMetric,
) -> MetricDelta:
    """Trial metric difference over Tasks both groups observed. Trial metrics get no verdict."""
    shared = [t for t in tasks if _task_values(base, t, metric) and _task_values(group, t, metric)]
    base_value = _metric_per_task(base, shared, metric)
    value = _metric_per_task(group, shared, metric)
    if base_value is None or value is None:
        return MetricDelta(value=None, tasks=len(shared))
    return MetricDelta(
        value=value - base_value,
        tasks=len(shared),
        scope_success=_success_rate(group, shared),
        scope_base_success=_success_rate(base, shared),
    )


def _task_row(task: str, in_scope: bool, groups: Sequence[Sequence[RunOutcome]]) -> TaskRow:
    return TaskRow(
        task=task, in_scope=in_scope, cells=[_task_cell(task, group) for group in groups]
    )


def _task_cell(task: str, group: Sequence[RunOutcome]) -> TaskCell | None:
    planned = [o for o in group if task in o.plan_set]
    if not planned:
        return None
    trials = [trial for o in planned for trial in o.trials.get(task, ())]
    attempts = sum(_attempts(o, task) for o in planned)
    ungraded = sum(o.ungraded.get(task, 0) for o in planned)
    named = [calls for o in planned for calls in o.tool_names.get(task, ())]
    return TaskCell(
        planned=attempts,
        resolved=sum(1 for trial in trials if trial.resolved),
        exceptions=sum(1 for trial in trials if trial.exception),
        ungraded=ungraded,
        not_run=sum(1 for o in planned if task not in o.trials and task not in o.ungraded),
        # No attempts give no value; the screen ignores values and differences where `planned` is 0.
        success_rate=sum(_points(o, task) for o in planned) / attempts if attempts else 0.0,
        metrics={
            metric: TaskMetric(
                value=statistics.fmean(values) if values else None, observed=len(values)
            )
            for metric in get_args(TrialMetric)
            for values in [_task_values(planned, task, metric)]
        },
        # The totals above mix Runs, but a trace opens per Run, so each trial keeps its Run.
        trials=[
            TaskTrial(
                run_id=o.run.id,
                run_name=o.run.run_name,
                trial_name=trial.trial_name,
                resolved=trial.resolved,
                reward=trial.reward,
                cost=trial.cost,
                mean_scored=score_config(o.run.benchmark).metric == "mean",
            )
            for o in planned
            for trial in o.trials.get(task, ())
        ],
        tool_names=_tool_names(named),
        tool_names_observed=len(named),
    )


def _tool_names(named: Sequence[dict[str, int]]) -> list[TaskToolCalls]:
    """Average calls per trial per tool name, most-called first, ties by name."""
    totals: Counter[str] = Counter()
    for calls in named:
        totals.update(calls)
    return [
        TaskToolCalls(name=name, value=count / len(named))
        for name, count in sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    ]


def _conditions(groups: Sequence[Sequence[Run]]) -> list[ConditionField]:
    axis_of = {name: axis for axis, names in AXIS_FIELDS.items() for name in names}
    return [
        ConditionField(
            name=name,
            axis=axis_of.get(name),
            values=[
                sorted({_condition_value(run, name) for run in group}, key=str) for group in groups
            ],
        )
        for name in (*axis_of, *SHOWN_FIELDS)
    ]


def condition_of(run: Run) -> tuple[str | None, ...]:
    """Every condition field value used in verdicts. Equal values mean repeats of one condition."""
    return tuple(_condition_value(run, name) for names in AXIS_FIELDS.values() for name in names)


def _condition_value(run: Run, name: str) -> str | None:
    value = getattr(run, name)
    if value is None:
        return DEFAULT_VALUE if name in DEFAULTED_FIELDS else None
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True)
    return str(value)


def _axis_statuses(
    conditions: Sequence[ConditionField], index: int, baseline: int
) -> dict[ConditionAxis, ConditionStatus]:
    """Condition status per axis against the base group. The screen picks the axes allowed to
    differ."""
    return {
        axis: _status([f for f in conditions if f.axis == axis], index, baseline)
        for axis in AXIS_FIELDS
    }


def _status(fields: Sequence[ConditionField], index: int, baseline: int) -> ConditionStatus:
    """Status of the fields against the base group: a match only when recorded and equal."""
    pairs = [
        (f.values[index], f.values[baseline])
        for f in fields
        if f.name not in RECORDED_ONLY_FIELDS
        or any(value is not None for value in (*f.values[index], *f.values[baseline]))
    ]
    if any(None in mine or None in theirs for mine, theirs in pairs):
        return "unknown"
    if any(len(mine) > 1 or mine != theirs for mine, theirs in pairs):
        return "differs"
    return "match"
