from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from studio.core.errors import NotFound, ValidationFailed
from studio.database.base import naive_utcnow
from studio.database.tables import CompareReport, Run
from studio.models.access import Action
from studio.models.auth import SignedInUser
from studio.models.compare import CompareGroupInput
from studio.models.compare_report import (
    BASE_GROUP_OUT_OF_RANGE,
    CompareReportCreate,
    CompareReportUpdate,
)
from studio.services import run_access
from studio.services.compare import NO_SUCH_RUN, check_group_runs

REPORT_NOT_FOUND = (
    "The Compare report could not be found. It may have been deleted; open it again from the list."
)


async def list_reports(
    session: AsyncSession, viewer: SignedInUser, experiment_id: UUID
) -> list[CompareReport]:
    """Reports saved in one Experiment, most recently saved or edited first."""
    await run_access.require_experiment(session, viewer, experiment_id, Action.VIEW)
    query = (
        select(CompareReport)
        .where(CompareReport.experiment_id == experiment_id)
        .order_by(CompareReport.updated_at.desc())
    )
    return list(await session.scalars(query))


async def get_report(
    session: AsyncSession,
    viewer: SignedInUser,
    id: UUID,
    action: Action = Action.VIEW,
    *,
    lock: bool = False,
) -> CompareReport:
    """A report is judged by its Experiment. One the viewer cannot see is a 404, as if missing."""
    report = await session.get(CompareReport, id, with_for_update=lock)
    if report is None:
        raise NotFound(REPORT_NOT_FOUND, code="compare_report_not_found")
    await run_access.require_experiment(
        session, viewer, report.experiment_id, action, REPORT_NOT_FOUND, "compare_report_not_found"
    )
    return report


async def create(
    session: AsyncSession, viewer: SignedInUser, payload: CompareReportCreate
) -> CompareReport:
    await run_access.require_experiment(session, viewer, payload.experiment_id, Action.EDIT)
    await _check_groups(session, viewer, payload.groups)
    now = naive_utcnow()
    report = CompareReport(
        experiment_id=payload.experiment_id,
        title=payload.title,
        question=payload.question,
        primary_metric=payload.primary_metric,
        groups=_dump(payload.groups),
        base_group=payload.base_group,
        description=payload.description,
        task_filter=payload.task_filter,
        creator=viewer.name,
        created_at=now,
        updated_at=now,
    )
    session.add(report)
    await session.flush()
    return report


async def update(
    session: AsyncSession, viewer: SignedInUser, id: UUID, payload: CompareReportUpdate
) -> CompareReport:
    """Change only the fields sent; the Experiment does not move.

    The row is locked so edits to one report run one at a time; otherwise shrinking groups and
    moving the base group could each pass on stale values. sqlite ignores FOR UPDATE, so groups and
    base group are always written together as the pair this edit checked. Overlapping edits then
    let the later one win, but the stored pair is always one that some edit checked.
    """
    report = await get_report(session, viewer, id, Action.EDIT, lock=True)
    group_count = len(payload.groups) if payload.groups is not None else len(report.groups)
    base_group = (
        payload.base_group if "base_group" in payload.model_fields_set else report.base_group
    )
    if base_group is not None and base_group >= group_count:
        raise ValidationFailed(BASE_GROUP_OUT_OF_RANGE, code="base_group_out_of_range")
    if payload.groups is not None:
        await _check_groups(session, viewer, payload.groups)
        report.groups = _dump(payload.groups)

    if payload.title is not None:
        report.title = payload.title
    if payload.question is not None:
        report.question = payload.question
    if payload.primary_metric is not None:
        report.primary_metric = payload.primary_metric
    if payload.description is not None:
        report.description = payload.description
    if payload.task_filter is not None:
        report.task_filter = payload.task_filter
    report.base_group = base_group
    # SQLAlchemy drops unchanged columns from the UPDATE, so both are marked changed.
    flag_modified(report, "groups")
    flag_modified(report, "base_group")
    report.updated_at = naive_utcnow()
    await session.flush()
    return report


async def delete(session: AsyncSession, viewer: SignedInUser, id: UUID) -> None:
    await session.delete(await get_report(session, viewer, id, Action.EDIT))
    await session.flush()


async def _check_groups(
    session: AsyncSession, viewer: SignedInUser, groups: Sequence[CompareGroupInput]
) -> None:
    """Refuse a setup the compare API would refuse on reopening, by the same rules: the Runs exist
    and each group is one batch with equal conditions. Runs the viewer cannot see count as missing.
    """
    ids = {run_id for group in groups for run_id in group.run_ids}
    seen = select(Run).where(Run.id.in_(ids), run_access.seen_by(viewer))
    runs = {run.id: run for run in await session.scalars(seen)}
    if len(runs) != len(ids):
        raise NotFound(NO_SUCH_RUN, code="run_not_found")
    check_group_runs([[runs[run_id] for run_id in group.run_ids] for group in groups])


def _dump(groups: Sequence[CompareGroupInput]) -> list[dict]:
    return [group.model_dump(mode="json") for group in groups]
