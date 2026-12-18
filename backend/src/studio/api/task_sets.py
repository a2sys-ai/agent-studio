"""Task set authoring: named sets of tasks picked from harbor datasets, stored in our DB."""

from uuid import UUID

from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import CurrentUser, DatasetAdmin, Session, is_dataset_admin
from studio.database.tables import TaskSet
from studio.models.auth import SignedInUser
from studio.models.task_set import TaskSetCreate, TaskSetRead, TaskSetSummary, TaskSetUpdate
from studio.services import task_sets as service

router = APIRouter(prefix="/api/task-sets", tags=["task-sets"])


@router.get("")
async def index(session: Session, user: CurrentUser) -> list[TaskSetSummary]:
    """Every visible set. Task names come with the detail. Only admins see hidden sets."""
    rows = await service.list_task_sets(session, hidden=is_dataset_admin(user))
    experiments = await service.experiments_of(session, [row.id for row in rows], user)
    return [
        TaskSetSummary.model_validate(row).model_copy(
            update={"experiments": experiments.get(row.id, [])}
        )
        for row in rows
    ]


@router.get("/{id}")
async def show(id: UUID, session: Session, user: CurrentUser) -> TaskSetRead:
    """A hidden set does not exist for non-admins."""
    task_set = await service.get_task_set(session, id, hidden=is_dataset_admin(user))
    return await _read(session, task_set, user)


@router.post("", status_code=201)
async def create(payload: TaskSetCreate, session: Session, user: DatasetAdmin) -> TaskSetRead:
    return await _read(session, await service.create(session, payload, creator=user.name), user)


@router.patch("/{id}")
async def update(
    id: UUID, payload: TaskSetUpdate, session: Session, user: DatasetAdmin
) -> TaskSetRead:
    """Edit or lock a set that is not locked. Duplicating is not this route: the screen reads
    the detail and creates a new set."""
    return await _read(session, await service.update(session, id, payload), user)


@router.delete("/{id}", status_code=204)
async def destroy(id: UUID, session: Session, _user: DatasetAdmin) -> None:
    await service.delete(session, id)


async def _read(session: AsyncSession, task_set: TaskSet, viewer: SignedInUser) -> TaskSetRead:
    experiments = await service.experiments_of(session, [task_set.id], viewer)
    return TaskSetRead.model_validate(task_set).model_copy(
        update={"experiments": experiments.get(task_set.id, [])}
    )
