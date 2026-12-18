from uuid import UUID

from sqlalchemy import select
from sqlalchemy import update as update_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Conflict, NotFound
from studio.database.tables import Experiment, Run, RunVariant, TaskSet
from studio.models.auth import SignedInUser
from studio.models.task_set import TaskSetCreate, TaskSetExperiment, TaskSetUpdate
from studio.services import run_access

TASK_SET_NOT_FOUND = (
    "The taskset could not be found. It may have been deleted; open it again from the list."
)
DUPLICATE_NAME = "A taskset with the same name already exists. Use a different name."
LOCKED = (
    "The name or tasks of a taskset used in a run cannot be changed. Duplicate it and edit the "
    "copy."
)
DELETE_REFUSED = "This taskset cannot be deleted because there is a run using it."
ARCHIVED_CANNOT_PUBLISH = "An archived taskset cannot be published. Unarchive it, then publish."


async def list_task_sets(session: AsyncSession, *, hidden: bool) -> list[TaskSet]:
    """Ordered by (dataset, name), as the left tree groups sets by dataset.

    With `hidden` false, unpublished sets are left out.
    """
    query = select(TaskSet).order_by(TaskSet.dataset, TaskSet.name)
    if not hidden:
        query = query.where(TaskSet.published)
    return list(await session.scalars(query))


async def get_task_set(session: AsyncSession, id: UUID, *, hidden: bool = True) -> TaskSet:
    """With `hidden` false, an unpublished set is treated as missing."""
    task_set = await session.get(TaskSet, id)
    if task_set is None or not (hidden or task_set.published):
        raise NotFound(TASK_SET_NOT_FOUND, code="task_set_not_found")
    return task_set


async def experiments_of(
    session: AsyncSession, ids: list[UUID], viewer: SignedInUser
) -> dict[UUID, list[TaskSetExperiment]]:
    """Set id to the Experiments visible to the user among those whose runs used the set.
    Sets without runs have no key."""
    rows = await session.execute(
        select(Run.task_set_id, Experiment.id, Experiment.name)
        .join(RunVariant, Run.variant_id == RunVariant.id)
        .join(Experiment, RunVariant.experiment_id == Experiment.id)
        .where(Run.task_set_id.in_(ids), run_access.seen_by(viewer))
        .distinct()
        .order_by(Experiment.name)
    )
    found: dict[UUID, list[TaskSetExperiment]] = {}
    for task_set_id, id, name in rows:
        found.setdefault(task_set_id, []).append(TaskSetExperiment(id=id, name=name))
    return found


async def create(session: AsyncSession, payload: TaskSetCreate, *, creator: str) -> TaskSet:
    task_set = TaskSet(
        name=payload.name,
        description=payload.description,
        dataset=payload.dataset,
        dataset_version=payload.dataset_version,
        task_names=payload.task_names,
        published=payload.published,
        creator=creator,
    )
    session.add(task_set)
    await _flush(session, task_set)
    return task_set


class TaskSetLocked(Conflict):
    code = "task_set_locked"


async def update(session: AsyncSession, id: UUID, payload: TaskSetUpdate) -> TaskSet:
    """Edit or lock a set. A locked set only accepts description, archived and published.

    Locking blocks values that would change what a run ran. The name is one of them, since run
    records refer to the set by name (`Run.task_set_name`).
    """
    task_set = await get_task_set(session, id)
    if task_set.locked and _touches_frozen_fields(payload):
        raise TaskSetLocked(LOCKED)

    if payload.name is not None:
        task_set.name = payload.name
    if payload.description is not None:
        task_set.description = payload.description
    if payload.task_names is not None:
        task_set.task_names = payload.task_names
    if payload.locked:
        task_set.locked = True
    # Archiving or unarchiving hides the set. The same request's `published` is applied after.
    if payload.archived is not None and payload.archived != task_set.archived:
        task_set.archived = payload.archived
        task_set.published = False
    if payload.published and task_set.archived:
        raise Conflict(ARCHIVED_CANNOT_PUBLISH, code="task_set_archived")
    if payload.published is not None:
        task_set.published = payload.published

    await _flush(session, task_set)
    return task_set


def _touches_frozen_fields(payload: TaskSetUpdate) -> bool:
    """Unlocking is blocked here too once locked; there is no way back."""
    return payload.name is not None or payload.task_names is not None or payload.locked is not None


async def delete(session: AsyncSession, id: UUID) -> None:
    """Delete even when runs refer to it. Those runs lose only the reference and keep their task
    list and set name (`Run.task_set_name`)."""
    task_set = await get_task_set(session, id)
    await session.execute(update_rows(Run).where(Run.task_set_id == id).values(task_set_id=None))
    await session.delete(task_set)
    # A new run could point at this set between clearing references and this flush; the FK would
    # stop it. Translate that here so it does not surface as a 500.
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(DELETE_REFUSED, code="task_set_in_use") from exc


async def _flush(session: AsyncSession, task_set: TaskSet) -> None:
    """Flush, then reload run_count. Duplicate names surface here, since the unique constraint is
    the final judge; the reload keeps the response from doing IO outside async."""
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(DUPLICATE_NAME, code="task_set_name_taken") from exc
    await session.refresh(task_set, attribute_names=["run_count"])
