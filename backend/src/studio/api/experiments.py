from uuid import UUID

from fastapi import APIRouter

from studio.api.deps import CurrentUser, Session
from studio.models.access import EditorsUpdate, OwnerUpdate
from studio.models.experiment import ExperimentCreate, ExperimentRead, ExperimentUpdate
from studio.models.run import RunSummary
from studio.services import experiments as service

router = APIRouter(prefix="/api/experiments", tags=["experiments"])


@router.get("")
async def list_experiments(session: Session, user: CurrentUser) -> list[ExperimentRead]:
    """Newest first. Private experiments are listed only for the owner, Editors and admins."""
    return await service.list_experiments(session, user)


@router.post("", status_code=201)
async def create_experiment(
    payload: ExperimentCreate, session: Session, user: CurrentUser
) -> ExperimentRead:
    return await service.create_experiment(session, user, payload)


@router.get("/{experiment_id}")
async def get_experiment(
    experiment_id: UUID, session: Session, user: CurrentUser
) -> ExperimentRead:
    experiment = await service.visible_experiment(session, user, experiment_id)
    return await service.read_of(session, experiment, user)


@router.get("/{experiment_id}/compare-candidates")
async def compare_candidates(
    experiment_id: UUID,
    session: Session,
    user: CurrentUser,
    task_set_id: UUID | None = None,
    benchmark: str | None = None,
    subset: str | None = None,
    task_digest: str | None = None,
) -> list[RunSummary]:
    """Repeats from other Experiments that ran the same taskset, offered by Compare's Add group.

    A taskset is matched by `task_set_id`. Runs submitted without a taskset are matched by
    `benchmark`, `subset` and `task_digest`; leaving out `task_digest` means runs with no stored
    task list.
    """
    runs = await service.compare_candidates(
        session,
        user,
        experiment_id,
        task_set_id=task_set_id,
        benchmark=benchmark,
        subset=subset,
        task_digest=task_digest,
    )
    return [RunSummary.model_validate(run) for run in runs]


@router.patch("/{experiment_id}")
async def update_experiment(
    experiment_id: UUID, payload: ExperimentUpdate, session: Session, user: CurrentUser
) -> ExperimentRead:
    return await service.update_experiment(session, user, experiment_id, payload)


@router.put("/{experiment_id}/editors")
async def set_editors(
    experiment_id: UUID, payload: EditorsUpdate, session: Session, user: CurrentUser
) -> ExperimentRead:
    return await service.set_editors(session, user, experiment_id, payload.emails)


@router.put("/{experiment_id}/owner")
async def transfer_owner(
    experiment_id: UUID, payload: OwnerUpdate, session: Session, user: CurrentUser
) -> ExperimentRead:
    return await service.transfer_owner(session, user, experiment_id, payload.email)


@router.delete("/{experiment_id}", status_code=204)
async def delete_experiment(experiment_id: UUID, session: Session, user: CurrentUser) -> None:
    """Delete the experiment with its Runs, agents and reports. 409 while a run is unfinished."""
    await service.delete_experiment(session, user, experiment_id)
