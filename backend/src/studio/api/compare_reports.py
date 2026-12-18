"""Compare reports: saved compare-screen setups, recalculated each time they are opened."""

from uuid import UUID

from fastapi import APIRouter

from studio.api.deps import CurrentUser, Session
from studio.models.compare_report import (
    CompareReportCreate,
    CompareReportRead,
    CompareReportUpdate,
)
from studio.services import compare_reports as service

router = APIRouter(prefix="/api/insights/compare-reports", tags=["insights"])


@router.get("")
async def index(
    experiment_id: UUID, session: Session, user: CurrentUser
) -> list[CompareReportRead]:
    """The Experiment's saved reports, most recently saved or edited first."""
    reports = await service.list_reports(session, user, experiment_id)
    return [CompareReportRead.model_validate(report) for report in reports]


@router.get("/{id}")
async def show(id: UUID, session: Session, user: CurrentUser) -> CompareReportRead:
    return CompareReportRead.model_validate(await service.get_report(session, user, id))


@router.post("", status_code=201)
async def create(
    payload: CompareReportCreate, session: Session, user: CurrentUser
) -> CompareReportRead:
    """The owner, Editors and admins save, edit and delete reports."""
    report = await service.create(session, user, payload)
    return CompareReportRead.model_validate(report)


@router.patch("/{id}")
async def update(
    id: UUID, payload: CompareReportUpdate, session: Session, user: CurrentUser
) -> CompareReportRead:
    return CompareReportRead.model_validate(await service.update(session, user, id, payload))


@router.delete("/{id}", status_code=204)
async def destroy(id: UUID, session: Session, user: CurrentUser) -> None:
    await service.delete(session, user, id)
