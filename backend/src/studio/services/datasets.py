"""Dataset descriptions and publication on the Datasets screen. The registry supplies the list
(`api/catalog.py`)."""

from collections import defaultdict
from collections.abc import Iterable
from statistics import fmean
from typing import Literal

from sqlalchemy import Row, and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, noload

from studio.database.base import naive_utcnow
from studio.database.tables import (
    DatasetProfile,
    DatasetPublication,
    InstallMark,
    Run,
    RunKind,
    RunStatus,
    RunVariant,
)
from studio.models.auth import SignedInUser
from studio.models.catalog import (
    BestRun,
    DatasetBest,
    DatasetProfileUpdate,
    DatasetPublicationRead,
    DatasetStats,
    SolveStat,
    TaskRun,
    TaskRunResult,
    TaskStats,
    TrialRef,
)
from studio.models.scoring import score_config
from studio.providers.harbor.results import TRIAL_SUFFIX_SEPARATOR
from studio.services import run_access
from studio.services.scoring import score_metric

DEFAULT_PUBLICATIONS_MARK = "default_dataset_publications"


async def list_profiles(session: AsyncSession) -> dict[str, DatasetProfile]:
    """Dataset name to its saved description. Datasets never described have no key."""
    return {row.name: row for row in await session.scalars(select(DatasetProfile))}


async def list_publications(session: AsyncSession) -> dict[tuple[str, str], DatasetPublication]:
    """(name, version) to its publication record. Unpublished versions have no key."""
    rows = await session.scalars(select(DatasetPublication))
    return {(row.name, row.version): row for row in rows}


async def defaults_published(session: AsyncSession) -> bool:
    return await session.get(InstallMark, DEFAULT_PUBLICATIONS_MARK) is not None


async def publish_defaults_once(session: AsyncSession, versions: Iterable[tuple[str, str]]) -> None:
    """Publish `versions` once per database, only if nothing is published yet.
    A mark keeps versions an admin unpublishes later from coming back."""
    if await defaults_published(session):
        return
    nothing_published = await session.scalar(select(DatasetPublication.name).limit(1)) is None
    # The mark goes in first: of concurrent first lists, only one gets past its primary key.
    session.add(InstallMark(name=DEFAULT_PUBLICATIONS_MARK))
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        return
    if nothing_published:
        session.add_all(
            DatasetPublication(name=name, version=version)
            for name, version in sorted(set(versions))
        )
    # An admin publishing the same version meanwhile wins; the next list then only sets the mark.
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()


async def update_profile(
    session: AsyncSession, name: str, payload: DatasetProfileUpdate
) -> DatasetProfile:
    """Creates the row on the first edit."""
    profile = await _profile(session, name)
    for field in ("title", "description", "recommended_use", "note"):
        value = getattr(payload, field)
        if value is not None:
            setattr(profile, field, value)
    await session.flush()
    return profile


async def set_published(
    session: AsyncSession, name: str, version: str, published: bool, *, by: str
) -> DatasetPublicationRead:
    """Publishing records `by` and the time. An already published version keeps its first record."""
    row = await session.get(DatasetPublication, (name, version))
    if published and row is None:
        row = DatasetPublication(
            name=name, version=version, published_by=by, published_at=naive_utcnow()
        )
        session.add(row)
    if not published and row is not None:
        await session.delete(row)
        row = None
    await session.flush()
    return DatasetPublicationRead(
        name=name,
        version=version,
        published=row is not None,
        published_by=row.published_by if row else None,
        published_at=row.published_at if row else None,
    )


async def pin_version(
    session: AsyncSession, name: str, version: str, *, shown: str, by: str
) -> DatasetProfile:
    """Change the version shown in the list. If the shown version (`shown`) is published, the
    publication moves to the new version. Tasksets and runs pointing at the old version stay."""
    profile = await _profile(session, name)
    profile.pinned_version = version
    if version != shown and await session.get(DatasetPublication, (name, shown)) is not None:
        await set_published(session, name, shown, False, by=by)
        await set_published(session, name, version, True, by=by)
    await session.flush()
    return profile


async def _profile(session: AsyncSession, name: str) -> DatasetProfile:
    profile = await session.get(DatasetProfile, name)
    if profile is None:
        profile = DatasetProfile(
            name=name, title="", description="", recommended_use="", note="", pinned_version=None
        )
        session.add(profile)
    return profile


async def dataset_stats(
    session: AsyncSession, name: str, version: str, viewer: SignedInUser | None = None
) -> DatasetStats:
    """Per-task tallies and a summary of benchmark runs on this version.

    Per-task tallies count only runs that recorded per-trial rewards (`Run.trial_rewards`).
    """
    runs = list(
        await session.scalars(
            select(Run)
            .where(
                Run.benchmark == name,
                Run.subset == version,
                Run.kind == RunKind.BENCHMARK,
                run_access.seen_by(viewer),
            )
            .order_by(func.coalesce(Run.started_at, Run.created_at))
        )
    )
    return DatasetStats(
        tasks=_task_stats(runs),
        best=_best_run(runs),
        **_cost_summary(runs),
        **_duration_summary(runs),
    )


def _task_stats(runs: list[Run]) -> list[TaskStats]:
    """Passing follows the same rule as the task list (`ScoreConfig.passes`).
    Time and cost are gathered from resolved trials only; failed trials run to the time limit and
    would inflate the average."""
    attempts: dict[str, int] = defaultdict(int)
    seconds: dict[str, list[tuple[float, TrialRef]]] = defaultdict(list)
    costs: dict[str, list[tuple[float, TrialRef]]] = defaultdict(list)
    solved: dict[str, int] = defaultdict(int)
    # Last segment to the name used by the tasks lookup. Older runs without task_names land on the
    # same row.
    names: dict[str, str] = {}
    for run in runs:
        config = score_config(run.benchmark)
        planned = _planned(run)
        for trial, reward in (run.trial_rewards or {}).items():
            task = _trial_task(run, trial)
            if task in planned:
                names.setdefault(task, planned[task])
            attempts[task] += 1
            if not config.passes(reward):
                continue
            solved[task] += 1
            ref = TrialRef(
                id=run.id,
                experiment_id=run.experiment_id,
                variant_id=run.variant_id,
                run_name=run.run_name,
                trial_name=trial,
            )
            duration = ((run.trial_metrics or {}).get(trial) or {}).get("duration_seconds")
            if duration is not None:
                seconds[task].append((duration, ref))
            cost = (run.trial_costs or {}).get(trial)
            if _reported(cost):
                costs[task].append((cost, ref))
    return [
        TaskStats(
            task=names.get(task, task),
            attempts=attempts[task],
            solved=solved[task],
            solve_time=_solve_stat(seconds[task]),
            solve_cost=_solve_stat(costs[task]),
            fastest=min(seconds[task], key=lambda pair: pair[0])[1] if seconds[task] else None,
            cheapest=min(costs[task], key=lambda pair: pair[0])[1] if costs[task] else None,
        )
        for task in sorted(attempts, key=lambda task: names.get(task, task))
    ]


def _last(task: str) -> str:
    return task.rsplit("/", 1)[-1]


def _planned(run: Run | Row) -> dict[str, str]:
    """Last segment of each submitted task name to that name, as the tasks lookup names them."""
    return {_last(task): task for task in run.task_names or ()}


def _trial_task(run: Run | Row, trial: str) -> str:
    """Last segment of the task name a trial ran. Truncated trial names are mapped back to the name
    recorded at finalization."""
    return _last((run.trial_tasks or {}).get(trial) or trial.rsplit(TRIAL_SUFFIX_SEPARATOR, 1)[0])


# Columns read by the task detail's Recent runs. Large JSON columns (trial_model_usage etc.) are
# skipped.
_TASK_RUN_COLUMNS = (
    Run.id,
    Run.variant_id,
    RunVariant.experiment_id,
    Run.run_id,
    Run.run_name,
    Run.started_at,
    Run.created_at,
    Run.status,
    Run.benchmark,
    Run.task_names,
    Run.trial_rewards,
    Run.trial_metrics,
    Run.trial_tasks,
)
# Runs read per batch. Once five are found, the next batch is not read.
TASK_RUN_PAGE = 50


async def task_runs(
    session: AsyncSession,
    name: str,
    version: str,
    task: str,
    result: Literal["all", "resolved", "failed"],
    limit: int = 5,
    viewer: SignedInUser | None = None,
) -> list[TaskRun]:
    """Runs of this version that include this task, newest first. Results come from the per-trial
    values in the DB; runs finished before per-trial rewards were recorded are left out
    (`Run.trial_rewards`)."""
    started = func.coalesce(Run.started_at, Run.created_at)
    query = (
        select(*_TASK_RUN_COLUMNS)
        .join(RunVariant, Run.variant_id == RunVariant.id)
        .where(
            Run.benchmark == name,
            Run.subset == version,
            Run.kind == RunKind.BENCHMARK,
            run_access.seen_by(viewer),
        )
        .order_by(started.desc(), Run.id)
        .limit(TASK_RUN_PAGE)
    )
    found: list[TaskRun] = []
    offset = 0
    while len(found) < limit:
        page = list(await session.execute(query.offset(offset)))
        for row in page:
            outcome = _task_result(row, task)
            if outcome is None or result not in ("all", outcome[0]):
                continue
            found.append(
                TaskRun(
                    id=row.id,
                    experiment_id=row.experiment_id,
                    variant_id=row.variant_id,
                    run_id=row.run_id,
                    run_name=row.run_name,
                    started_at=row.started_at or row.created_at,
                    trial_name=outcome[1],
                    result=outcome[0],
                )
            )
            if len(found) == limit:
                break
        if len(page) < TASK_RUN_PAGE:
            break
        offset += TASK_RUN_PAGE
    return found


def _task_result(run: Run | Row, task: str) -> tuple[TaskRunResult, str | None] | None:
    """This task's result and trial in this run. None when the task was not included or the result
    is unknown."""
    planned = _planned(run)
    in_plan = _last(task) in planned
    if run.status in (RunStatus.QUEUED, RunStatus.RUNNING):
        return ("running", None) if in_plan else None
    if run.trial_rewards is None:
        return ("stopped", None) if in_plan and run.status is RunStatus.STOPPED else None
    config = score_config(run.benchmark)
    for trial, reward in run.trial_rewards.items():
        if _trial_task(run, trial) == _last(task):
            solved = config.passes(reward)
            return ("resolved" if solved else "failed"), trial
    for trial in run.trial_metrics or {}:
        if _trial_task(run, trial) == _last(task):
            return "not_graded", trial
    if not in_plan:
        return None
    return ("stopped" if run.status is RunStatus.STOPPED else "not_graded"), None


def _solve_stat(values: list[tuple[float, TrialRef]]) -> SolveStat | None:
    if not values:
        return None
    numbers = [value for value, _ref in values]
    return SolveStat(avg=fmean(numbers), min=min(numbers), max=max(numbers), count=len(numbers))


async def best_runs(
    session: AsyncSession, *, published_only: bool, viewer: SignedInUser | None = None
) -> list[DatasetBest]:
    """Best per version in one query. Same rule as `dataset_stats`' best, reading only the columns
    the score and row need. With `published_only`, only published versions are returned."""
    query = (
        select(Run)
        .options(
            load_only(
                Run.id,
                Run.variant_id,
                Run.run_name,
                Run.model,
                Run.benchmark,
                Run.subset,
                Run.status,
                Run.done,
                Run.resolved,
                Run.reward_sum,
                Run.task_names,
                Run.task_set_id,
                Run.task_set_name,
                Run.started_at,
                Run.created_at,
            ),
            noload(Run.registered),
        )
        .where(
            Run.kind == RunKind.BENCHMARK,
            Run.status == RunStatus.COMPLETED,
            run_access.seen_by(viewer),
        )
        .order_by(func.coalesce(Run.started_at, Run.created_at))
    )
    if published_only:
        published = and_(
            DatasetPublication.name == Run.benchmark, DatasetPublication.version == Run.subset
        )
        query = query.join(DatasetPublication, published)
    groups: dict[tuple[str, str], list[Run]] = defaultdict(list)
    for run in await session.scalars(query):
        groups[(run.benchmark, run.subset)].append(run)
    found = [
        DatasetBest(name=name, version=version, best=best)
        for (name, version), runs in groups.items()
        if (best := _best_run(runs)) is not None
    ]
    return sorted(found, key=lambda item: (item.name, item.version))


def _best_run(runs: list[Run]) -> BestRun | None:
    """The finished run with the highest score, the earliest started on a tie (`runs` is in start
    order). The score is `ScoreMetric.run_score` x done divided by the larger of the planned task
    count and done."""
    best: tuple[float, Run] | None = None
    for run in runs:
        score = score_metric(run.benchmark).run_score(run)
        if run.status is not RunStatus.COMPLETED or score is None:
            continue
        score = score * run.done / max(run.task_count or 0, run.done)
        if best is None or score > best[0]:
            best = (score, run)
    if best is None:
        return None
    score, run = best
    return BestRun(
        id=run.id,
        experiment_id=run.experiment_id,
        variant_id=run.variant_id,
        run_name=run.run_name,
        model=run.model,
        started_at=run.started_at,
        score=score,
        task_count=run.task_count,
        done=run.done,
        task_set_id=run.task_set_id,
        task_set_name=run.task_set_name,
    )


def _reported(cost: float | None) -> bool:
    """Whether the trial reported a cost.
    0 is written for models with unknown prices, so it counts as not reported."""
    return cost is not None and cost > 0


def _cost_summary(runs: list[Run]) -> dict:
    priced = [run for run in runs if any(map(_reported, (run.trial_costs or {}).values()))]
    costs = [cost for run in priced for cost in run.trial_costs.values() if _reported(cost)]
    return {
        "avg_cost_per_task": fmean(costs) if costs else None,
        "cost_trials": len(costs),
        "cost_models": len({run.model for run in priced}),
    }


def _duration_summary(runs: list[Run]) -> dict:
    timed = [run for run in runs if run.started_at and run.finished_at and run.done]
    per_task = [(run.finished_at - run.started_at).total_seconds() / run.done for run in timed]
    return {
        "avg_seconds_per_task": fmean(per_task) if per_task else None,
        "duration_runs": len(timed),
        "concurrency": sorted({run.n_concurrent_trials or 0 for run in timed} - {0}),
    }
