from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Conflict, Forbidden, NotFound
from studio.database.tables import (
    CompareReport,
    Experiment,
    ExperimentAgent,
    ExperimentEditor,
    Run,
    RunKind,
    RunStatus,
    RunVariant,
    Visibility,
)
from studio.models.access import Action, EditorRead
from studio.models.auth import SignedInUser
from studio.models.experiment import ExperimentCreate, ExperimentRead, ExperimentUpdate
from studio.services import access, run_access
from studio.services.runs import TERMINAL, drop_unused_agents

# Repeats ending only in these states leave no results, so Compare has nothing to compare.
_NOTHING_TO_COMPARE = (RunStatus.FAILED, RunStatus.STOPPED)

EXPERIMENT_NOT_FOUND = (
    "The Experiment could not be found. It may have been deleted, or this account may not have "
    "access; open it again from the list."
)
DUPLICATE_NAME = "An Experiment with the same name already exists. Use a different name."
VIEWER_CANNOT_CREATE = "A Viewer cannot create an Experiment. Ask an Admin to change the role."
UNFINISHED_RUNS = "This Experiment has runs that have not finished. Stop the runs first."


def _read(row: Experiment, editors: list[EditorRead], viewer: SignedInUser) -> ExperimentRead:
    return ExperimentRead(
        id=row.id,
        name=row.name,
        description=row.description,
        owner=row.owner,
        owner_email=row.owner,
        visibility=row.visibility,
        editors=editors,
        can=access.can(viewer, access.experiment(row), [editor.email for editor in editors]),
        notify=row.notify,
        slack_channel=row.slack_channel,
        created_at=row.created_at,
    )


async def read_of(session: AsyncSession, row: Experiment, viewer: SignedInUser) -> ExperimentRead:
    editors = await access.editors_of(session, ExperimentEditor, [row.id])
    return _read(row, editors.get(row.id, []), viewer)


async def create_experiment(
    session: AsyncSession, viewer: SignedInUser, payload: ExperimentCreate
) -> ExperimentRead:
    if not access.can_write(viewer.role):
        raise Forbidden(VIEWER_CANNOT_CREATE, code="viewer_cannot_create_experiment")
    await _check_name_free(session, payload.name)
    experiment = Experiment(owner=viewer.email, **payload.model_dump())
    session.add(experiment)
    await _flush(session)
    return await read_of(session, experiment, viewer)


async def list_experiments(session: AsyncSession, viewer: SignedInUser) -> list[ExperimentRead]:
    """Newest first. Private experiments are listed only for the owner, Editors and admins."""
    query = select(Experiment).order_by(Experiment.created_at.desc())
    if not access.is_admin(viewer):
        designated = select(ExperimentEditor.experiment_id).where(
            ExperimentEditor.email == viewer.email
        )
        query = query.where(
            (Experiment.visibility == Visibility.PUBLIC)
            | (Experiment.owner == viewer.email)
            | Experiment.id.in_(designated)
        )
    rows = list(await session.scalars(query))
    editors = await access.editors_of(session, ExperimentEditor, [row.id for row in rows])
    return [_read(row, editors.get(row.id, []), viewer) for row in rows]


async def get_experiment(session: AsyncSession, experiment_id: UUID) -> Experiment:
    """Lookup without a permission check. User requests use `visible_experiment`."""
    experiment = await session.get(Experiment, experiment_id)
    if experiment is None:
        raise NotFound(EXPERIMENT_NOT_FOUND, code="experiment_not_found")
    return experiment


async def visible_experiment(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID
) -> Experiment:
    """A Private experiment the user cannot see is a 404, as if it did not exist."""
    experiment = await get_experiment(session, experiment_id)
    await access.require(
        session,
        viewer,
        access.experiment(experiment),
        Action.VIEW,
        NotFound(EXPERIMENT_NOT_FOUND, code="experiment_not_found"),
    )
    return experiment


async def allowed_experiment(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID, action: Action
) -> Experiment:
    """The Experiment, if visible and `action` is allowed. Judged after locking the row."""
    experiment = await visible_experiment(session, viewer, experiment_id)
    await session.refresh(experiment, with_for_update=True)
    await access.require(session, viewer, access.experiment(experiment), action)
    return experiment


async def compare_candidates(
    session: AsyncSession,
    viewer: SignedInUser,
    experiment_id: UUID,
    *,
    task_set_id: UUID | None,
    benchmark: str | None,
    subset: str | None,
    task_digest: str | None,
) -> list[Run]:
    """Compare's Add group candidates: repeats in other Experiments that ran the same taskset.

    Matched by `task_set_id`, or else by dataset, subset and task list fingerprint. Groups with
    nothing to compare, forks, and Experiments the user cannot see are left out.
    """
    await visible_experiment(session, viewer, experiment_id)
    query = (
        select(Run)
        .join(RunVariant, Run.variant_id == RunVariant.id)
        .where(
            RunVariant.experiment_id != experiment_id,
            Run.kind == RunKind.BENCHMARK,
            run_access.seen_by(viewer),
        )
        .order_by(func.coalesce(Run.started_at, Run.created_at).desc())
    )
    if task_set_id is not None:
        query = query.where(Run.task_set_id == task_set_id)
    else:
        query = query.where(
            Run.task_set_id.is_(None), Run.benchmark == benchmark, Run.subset == subset
        )
    runs = list(await session.scalars(query))
    if task_set_id is None:
        # The fingerprint is computed from the task list, so it is not filtered in SQL
        # (`Run.task_digest`).
        runs = [run for run in runs if run.task_digest == task_digest]
    shown = {run.variant_id for run in runs if _comparable(run)}
    return [run for run in runs if run.variant_id in shown]


def _comparable(run: Run) -> bool:
    """Whether the repeat left values Compare can use. A repeat failed by unscored trials counts
    its scored trials. Same rule as the screen's `isComparable`."""
    return run.status not in _NOTHING_TO_COMPARE or (run.ungraded_trials or 0) > 0


async def update_experiment(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID, payload: ExperimentUpdate
) -> ExperimentRead:
    experiment = await allowed_experiment(session, viewer, experiment_id, Action.EDIT)
    visibility = None if payload.visibility is None else Visibility(payload.visibility)
    if visibility is not None and visibility is not experiment.visibility:
        await access.require(session, viewer, access.experiment(experiment), Action.MANAGE_ACCESS)
    if payload.name is not None:
        await _check_name_free(session, payload.name, keep=experiment_id)
    for field in payload.model_fields_set - {"visibility"}:
        value = getattr(payload, field)
        if value is not None or field == "slack_channel":
            setattr(experiment, field, value)
    if visibility is not None:
        experiment.visibility = visibility
    await _flush(session)
    return await read_of(session, experiment, viewer)


async def set_editors(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID, emails: list[str]
) -> ExperimentRead:
    experiment = await allowed_experiment(session, viewer, experiment_id, Action.MANAGE_ACCESS)
    await access.set_editors(session, viewer, access.experiment(experiment), emails)
    return await read_of(session, experiment, viewer)


async def transfer_owner(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID, email: str
) -> ExperimentRead:
    experiment = await allowed_experiment(session, viewer, experiment_id, Action.TRANSFER)
    subject = access.experiment(experiment)
    new_owner = await access.checked_new_owner(session, subject, email)
    await access.swap_owner_into_editors(session, viewer, subject, new_owner)
    experiment.owner = new_owner
    await session.flush()
    return await read_of(session, experiment, viewer)


async def delete_experiment(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID
) -> None:
    """Delete the experiment with its Runs (repeats and forks), agent links and reports. GCS
    artifacts remain.

    Unlinked agents that belong to no other experiment and have no runs are deleted. Agents used
    by another experiment remain.

    Refuses and deletes nothing while a run is unfinished: deleting would leave its Job running and
    burning credits, and stopping the run is the way to end it.
    """
    experiment = await allowed_experiment(session, viewer, experiment_id, Action.DELETE)
    variants = select(RunVariant.id).where(RunVariant.experiment_id == experiment_id)
    statuses = set(await session.scalars(select(Run.status).where(Run.variant_id.in_(variants))))
    if statuses - set(TERMINAL):
        raise Conflict(UNFINISHED_RUNS, code="experiment_has_unfinished_runs")
    # Analyses, judgments and alert records pointing at the runs go with them via ON DELETE CASCADE.
    await session.execute(delete(Run).where(Run.variant_id.in_(variants)))
    await session.execute(delete(RunVariant).where(RunVariant.experiment_id == experiment_id))
    linked = set(
        await session.scalars(
            select(ExperimentAgent.agent_id).where(ExperimentAgent.experiment_id == experiment_id)
        )
    )
    await session.execute(
        delete(ExperimentAgent).where(ExperimentAgent.experiment_id == experiment_id)
    )
    await session.execute(delete(CompareReport).where(CompareReport.experiment_id == experiment_id))
    await session.delete(experiment)
    await drop_unused_agents(session, linked)


async def _flush(session: AsyncSession) -> None:
    """Name collisions surface here too.

    A prior SELECT cannot see concurrent requests; the unique constraint is the final judge.
    """
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(DUPLICATE_NAME, code="experiment_name_taken") from exc


async def _check_name_free(session: AsyncSession, name: str, *, keep: UUID | None = None) -> None:
    """Refuse a name taken case-insensitively, except by the experiment being edited."""
    query = select(Experiment.id).where(func.lower(Experiment.name) == name.lower())
    if keep is not None:
        query = query.where(Experiment.id != keep)
    if await session.scalar(query.limit(1)) is not None:
        raise Conflict(DUPLICATE_NAME, code="experiment_name_taken")
