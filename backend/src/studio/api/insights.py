"""Queries across many runs. Rankings are built by the screen from the bench history."""

from fastapi import APIRouter, Request, Response

from studio.api.deps import CurrentUser, Session
from studio.api.runs import GCS, TraceUsageReader
from studio.api.xlsx import XlsxResponse, xlsx_response
from studio.core.errors import NotFound
from studio.database.tables import Run
from studio.models.compare import (
    CompareExportRequest,
    CompareRequest,
    CompareResult,
    ConditionsRequest,
    ConditionsResult,
    GroupStats,
    StatsRequest,
)
from studio.models.scoring import score_config
from studio.services import compare as compare_service
from studio.services.compare_tables import summary_table, task_tables

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.post("/compare")
async def compare(
    payload: CompareRequest,
    request: Request,
    user: CurrentUser,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> CompareResult:
    """Compare Run groups. POST because the group list does not fit in a query string."""
    return await compare_service.compare(
        request.app.state.session_factory, gcs, usage_reader, payload, user
    )


@router.post("/compare/summary.xlsx", response_class=XlsxResponse)
async def compare_summary_export(
    payload: CompareExportRequest,
    request: Request,
    user: CurrentUser,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> Response:
    """The Compare tab's Summary table and one By task sheet per metric as an .xlsx file, with
    differences against `baseline`. A saved report exports with its `groups` and `base_group`."""
    # A compare covers one taskset, so its first Run gives the scoring. Read before the compare,
    # which checks that the viewer sees every Run, so a Run deleted meanwhile is still at hand.
    async with request.app.state.session_factory() as session:
        run = await session.get(Run, payload.groups[0].run_ids[0])
    if run is None:
        raise NotFound(compare_service.NO_SUCH_RUN, code="run_not_found")
    result = await compare_service.compare(
        request.app.state.session_factory, gcs, usage_reader, payload, user
    )
    scoring = score_config(run.benchmark)
    continuous = None if scoring.metric == "accuracy" else scoring
    tables = [summary_table(result, payload.baseline, continuous)]
    tables += task_tables(result, payload.baseline, continuous)
    return await xlsx_response(tables, "compare summary.xlsx")


@router.post("/compare/stats")
async def compare_stats(
    payload: StatsRequest,
    request: Request,
    user: CurrentUser,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> list[GroupStats]:
    """Each group's own values, unchecked Runs included. The compare totals stay as they are."""
    return await compare_service.stats(
        request.app.state.session_factory, gcs, usage_reader, payload, user
    )


@router.post("/compare/conditions")
async def compare_conditions(
    payload: ConditionsRequest, session: Session, user: CurrentUser
) -> ConditionsResult:
    """Run conditions and axis states per Run group. Results are not read, so unchecked Runs are
    included."""
    return await compare_service.conditions(session, payload, user)
