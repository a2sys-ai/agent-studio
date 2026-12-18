from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Request, Response

from studio.api.api_keys import Llm
from studio.api.catalog import Registry
from studio.api.deps import CurrentUser, path_uuid
from studio.api.runs import (
    GCS,
    FinalizationSession,
    GitHub,
    OpenRouter,
    Session,
    TraceGCS,
    TraceSource,
    TraceUsageReader,
    ZipResponse,
    trial_bundles,
    write_zip,
    zip_response,
)
from studio.api.xlsx import XlsxResponse, xlsx_response
from studio.core.errors import NotFound, ValidationFailed
from studio.database.tables import Run
from studio.models.access import Action
from studio.models.run import RunDetail, RunSummary, RunUpdate
from studio.services import run_access
from studio.services.run_bundle import build_variant_bundle
from studio.services.run_tables import (
    TaskFilter,
    load_problems,
    problems_table,
    repeats_table,
)
from studio.services.runs import (
    VARIANT_NOT_FOUND,
    add_repeat,
    delete_variant,
    stop_variant,
    update_variant_tags,
    variant_name,
    variant_repeats,
    variant_trials,
)

# Actions on one Run as the screen shows it (a Run group on the server, `RunVariant` in
# `tables/experiment.py`). Plugin skills call the per-repeat `/api/runs/{id}` routes, so those stay.
_ACTIONS = {"GET": Action.VIEW, "PATCH": Action.EDIT, "DELETE": Action.DELETE_RUN}


async def guard_variant(request: Request, user: CurrentUser) -> None:
    """Authorizes against the Run group's Experiment."""
    variant_id = path_uuid(request, "id")
    if variant_id is None:
        return
    action = _ACTIONS.get(request.method, Action.RUN)
    async with request.app.state.session_factory() as session:
        await run_access.require_variant(session, user, variant_id, action)


router = APIRouter(prefix="/api/run-variants", tags=["runs"], dependencies=[Depends(guard_variant)])


@router.post("/{id}/stop")
async def stop(
    id: UUID,
    _user: CurrentUser,
    session: FinalizationSession,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> list[RunSummary]:
    """Stop every running repeat; each is recorded as stopped. 409 when none is running."""
    repeats = await stop_variant(session, id, gcs=gcs, usage_reader=usage_reader)
    return [RunSummary.model_validate(run) for run in repeats]


@router.patch("/{id}")
async def update(
    id: UUID, payload: RunUpdate, _user: CurrentUser, session: Session
) -> list[RunSummary]:
    """Replace the tags of every repeat with the same list."""
    repeats = await update_variant_tags(session, id, payload)
    return [RunSummary.model_validate(run) for run in repeats]


@router.delete("/{id}", status_code=204)
async def destroy(id: UUID, _user: CurrentUser, session: Session) -> None:
    """Delete every repeat and fork, removing running Jobs and run-only Secrets first.

    GCS artifacts are kept: they back the scores and must stay in the bucket after the records go.
    """
    await delete_variant(session, id)


@router.post("/{id}/repeats", status_code=201)
async def repeat(
    id: UUID,
    user: CurrentUser,
    session: Session,
    openrouter: OpenRouter,
    llm: Llm,
    github: GitHub,
    registry: Registry,
) -> RunDetail:
    """Start one more repeat with the same conditions as the last. 422 when there are already 10."""
    return RunDetail.model_validate(
        await add_repeat(
            session,
            id,
            viewer=user,
            openrouter=openrouter,
            llm=llm,
            github=github,
            registry=registry,
        )
    )


@router.get("/{id}/bundle", response_class=ZipResponse)
async def bundle(
    id: UUID,
    request: Request,
    _user: CurrentUser,
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
) -> Response:
    """All repeats as one ZIP. Each `repeat-<n>/` matches that repeat's own bundle."""
    # Read with a short session like `load_run`, so no connection is held while reading GCS.
    async with request.app.state.session_factory() as session:
        repeats = await variant_repeats(session, id)
    if not repeats:
        raise NotFound(VARIANT_NOT_FOUND, code="variant_not_found")
    per_repeat = await variant_trials(gcs, repeats)
    path = await write_zip(
        lambda output: build_variant_bundle(
            [
                (
                    run,
                    None
                    if pairs is None
                    else trial_bundles(gcs, trace_gcs, trace_source, run, pairs),
                )
                for run, pairs in zip(repeats, per_repeat, strict=True)
            ],
            output,
        )
    )
    # Using one repeat's name would put the first repeat's number suffix on the whole Run's file.
    first = repeats[0]
    return zip_response(path, f"{variant_name(first.run_name) or first.run_id}.zip")


# An IANA time zone such as `Asia/Seoul`. The screen sends the browser's, so the Repeats sheet's
# Started column shows the times the viewer sees. Without it the times are UTC.
TimeZone = Annotated[str, Query(min_length=1, max_length=64)]


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationFailed(
            f"Unknown time zone: {name}. Use an IANA name such as UTC.",
            code="unknown_time_zone",
            params={"name": name},
        ) from exc


async def _repeats(request: Request, id: UUID) -> list[Run]:
    # Read with a short session like `bundle`, so the connection is not held while GCS is read.
    async with request.app.state.session_factory() as session:
        repeats = await variant_repeats(session, id)
    if not repeats:
        raise NotFound(VARIANT_NOT_FOUND, code="variant_not_found")
    return repeats


def _table_file(repeats: list[Run], table: str) -> str:
    first = repeats[0]
    return f"{variant_name(first.run_name) or first.run_id} {table}.xlsx"


@router.get("/{id}/problems.xlsx", response_class=XlsxResponse)
async def problems_export(
    id: UUID,
    request: Request,
    _user: CurrentUser,
    gcs: GCS,
    usage_reader: TraceUsageReader,
    task_filter: TaskFilter = "all",
    tz: TimeZone = "UTC",
) -> Response:
    """The Run's All tab as an .xlsx file: the Problems × repeats table, then the Repeats table.

    `task_filter` is the screen's Task filter and keeps the rows the screen shows. A Run with
    continuous scores has no Task filter on the screen, so the file has every task.
    """
    zone = _zone(tz)
    repeats = await _repeats(request, id)
    problems = await load_problems(
        repeats,
        gcs=gcs,
        usage_reader=usage_reader,
        session_factory=request.app.state.session_factory,
    )
    summaries = [RunSummary.model_validate(run) for run in repeats]
    tables = [
        problems_table(summaries, repeats[0].task_names, problems, task_filter),
        repeats_table(summaries, now=datetime.now(UTC), zone=zone),
    ]
    name = "problems" if task_filter == "all" else f"problems ({task_filter})"
    return await xlsx_response(tables, _table_file(repeats, name))
