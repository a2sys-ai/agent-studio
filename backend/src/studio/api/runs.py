import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, BinaryIO
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Receive, Scope, Send

from studio.api.agents import PackageIndex, get_github_client
from studio.api.api_keys import Llm
from studio.api.catalog import Registry, get_openrouter_client
from studio.api.deps import CurrentUser, get_session, path_uuid
from studio.core.config import get_settings
from studio.core.errors import NotFound
from studio.database.tables import (
    Run,
    RunKind,
    RunStatus,
)
from studio.models.access import Action
from studio.models.analysis import (
    AnalysisCause,
)
from studio.models.rollout import EditToolCall, EditToolResult, RolloutOut
from studio.models.run import (
    ForkEdit,
    ProblemDetail,
    ProblemResult,
    ProgressUsage,
    RunBatchResult,
    RunBatchStart,
    RunCapacity,
    RunDetail,
    RunLog,
    RunProgress,
    RunStart,
    RunSummary,
    RunUpdate,
    SpanNode,
    SpanOrigin,
    SpanTrace,
    TrialFile,
    TrialRunlog,
    add_reported,
)
from studio.providers.gcp.gcs import GCSError
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.github import GitHubClient
from studio.providers.llm.openrouter import OpenRouterClient
from studio.providers.storage import ObjectStore
from studio.services import (
    execution_clusters,
    run_access,
)
from studio.services.rollouts import (
    Inherited,
    fork_point_edits,
    inherited_parts,
    registered_rollout,
    rollout_of_trial,
)
from studio.services.run_bundle import TrialBundle, build_bundle, bundle_name
from studio.services.runs import (
    TERMINAL,
    delete_run,
    find_trace_span,
    fork_point_spans,
    get_run,
    keep_runner_failure,
    list_runs,
    problem_detail,
    problem_results,
    read_runlog,
    read_trace_spans,
    run_capacity,
    run_log,
    run_progress,
    run_trials,
    start_run,
    start_run_batch,
    stop_run,
    stream_trace_spans,
    sync_status,
    trial_contents,
    trial_file,
    trial_files,
    trial_name,
    trial_trace_id,
    unfinished_runs,
    update_run,
    writes_runlog,
)

# Action each non-read request requires; writes not listed here require `RUN`.
_WRITES: dict[tuple[str, str], Action | None] = {
    ("PATCH", "/api/runs/{id}"): Action.EDIT,
    ("DELETE", "/api/runs/{id}"): Action.DELETE_RUN,
}


async def guard_run(request: Request, user: CurrentUser) -> None:
    """Authorize `/{id}` routes against the run's Experiment: 404 when the user cannot see it, 403
    when the user cannot act on it."""
    run_id = path_uuid(request, "id")
    if run_id is None:
        return
    key = (request.method, request.scope["route"].path)
    action = Action.VIEW if request.method == "GET" else _WRITES.get(key, Action.RUN)
    # Read with a short session, as in `load_run`.
    async with request.app.state.session_factory() as session:
        await run_access.require_run(session, user, run_id, action or Action.VIEW)
    if action is None:
        run_access.member_only(user)


router = APIRouter(prefix="/api/runs", tags=["runs"], dependencies=[Depends(guard_run)])

logger = logging.getLogger(__name__)

TRACE_BODY_LIMIT = 65_536
TRACE_DETAIL_LIMIT = 4_000_000
# The trial log reads spans only to learn which spans belong to the trace, so it keeps almost none
# of the body.
RUNLOG_SPAN_BODY_LIMIT = 64
# Reads the edits stored in the rollout spec (`edits` items of `ForkSpec.to_dict`) as the response
# shape.
FORK_EDITS = TypeAdapter(list[ForkEdit])


# Phases with nothing left to count; harbor has already added their trials to the totals.
_SETTLED = frozenset({"done", "cancelled"})


class ZipResponse(FileResponse):
    """Bundle response. The schema's media type comes from this class; without it the generated
    client would record application/json here."""

    media_type = "application/zip"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Each request builds a fresh temporary ZIP. Allowing Range resumes could mix the start of
        # an earlier file with the end of a new one, so only whole files are sent.
        scope = {
            **scope,
            "headers": [
                (name, value) for name, value in scope["headers"] if name.lower() != b"range"
            ],
        }
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Clean up on send failure or cancel too, not in a background task that runs only on
            # success.
            Path(self.path).unlink(missing_ok=True)


def get_gcs_client(request: Request) -> ObjectStore:
    """Every request shares the one client created at lifespan."""
    return request.app.state.gcs


GCS = Annotated[ObjectStore, Depends(get_gcs_client)]


def get_trace_gcs_client(request: Request) -> ObjectStore | None:
    """Client for the raw span bucket, kept apart from the results bucket."""
    return request.app.state.trace_gcs


TraceGCS = Annotated[ObjectStore | None, Depends(get_trace_gcs_client)]


def get_trace_source_uri(request: Request) -> str:
    return request.app.state.trace_source_uri


TraceSource = Annotated[str, Depends(get_trace_source_uri)]


def get_trace_usage_reader(request: Request) -> SpanUsageReader | None:
    """Reader that adds in-progress usage; the one created at lifespan is shared.

    Not built per request: it remembers the object names it has read, so a new one would make each
    poll reread the trace's files from the start.
    """
    return request.app.state.trace_usage


TraceUsageReader = Annotated[SpanUsageReader | None, Depends(get_trace_usage_reader)]


# Reads the context window of the models a submission picked; the same client as the catalog screen.
OpenRouter = Annotated[OpenRouterClient, Depends(get_openrouter_client)]
# Checks that the submitted commit is on the registered branch; the same client as the commit list.
GitHub = Annotated[GitHubClient, Depends(get_github_client)]
Session = Annotated[AsyncSession, Depends(get_session)]
FinalizationSession = Annotated[AsyncSession, Depends(get_session, scope="function")]


async def load_run(id: UUID, request: Request, _user: CurrentUser) -> Run:
    """Read the run with a short session and release the connection, for requests that do not write
    the DB after reading. Taking a `Session` would hold the connection while waiting on GCS."""
    # Takes `CurrentUser` so the read happens only after sign-in. Leaving it to the endpoint's
    # argument order would let an unknown id leak a 404 before the 401.
    async with request.app.state.session_factory() as session:
        return await get_run(session, id)


# The relationship is joined, so it stays readable after the session closes.
LoadedRun = Annotated[Run, Depends(load_run)]
# Task name in the artifacts. It contains a slash, as in `<org>/<task>`.
Task = Annotated[str, Query(min_length=1, max_length=300)]
# Trial directory name. Held to one path segment so a looser encoding in `GCSClient.read_text`
# cannot turn it into a path; a character allowlist would reject harbor task names that use `$`.
Trial = Annotated[str, Query(min_length=1, max_length=300, pattern=r"^[^/]+$")]
# Path relative to the trial directory. Checked against the listing, so only the length is capped
# here.
TrialPath = Annotated[str, Query(min_length=1, max_length=300)]


@router.get("")
async def index(
    user: CurrentUser,
    session: Session,
    dataset: str | None = None,
    dataset_version: str | None = None,
) -> list[RunSummary]:
    """Bench history, newest started_at first, filtered by dataset and version (`dataset`,
    `dataset_version`). Runs in Experiments the user cannot see are left out."""
    runs = await list_runs(session, benchmark=dataset, subset=dataset_version, viewer=user)
    return [RunSummary.model_validate(run) for run in runs]


# Registered before `/{id}`, or `capacity` would be read as an id and fail with 422.
@router.get("/capacity")
async def capacity(user: CurrentUser, session: Session) -> RunCapacity:
    """Run slots of the requesting account's cluster, counted on the cluster its submissions go
    to."""
    cluster = await execution_clusters.for_account(session, user.email, get_settings())
    return await run_capacity(session, cluster)


# Registered before `/{id}`, like `capacity`.
@router.get("/unfinished")
async def unfinished(user: CurrentUser, session: Session, experiment_id: UUID) -> list[RunSummary]:
    """Unfinished runs of one Experiment, so a screen can poll status without rereading the whole
    history. Runs in Experiments the user cannot see are left out."""
    runs = await unfinished_runs(session, experiment_id=experiment_id, viewer=user)
    return [RunSummary.model_validate(run) for run in runs]


@router.post("", status_code=201)
async def start(
    user: CurrentUser,
    payload: RunStart,
    session: Session,
    openrouter: OpenRouter,
    llm: Llm,
    github: GitHub,
    registry: Registry,
    packages: PackageIndex,
) -> RunDetail:
    """Submit a run. A harbor Job starts and a queued row appears in the bench history.

    Not for recording finished runs; no HTTP route accepts those.
    """
    await run_access.require_experiment(session, user, payload.experiment_id, Action.RUN)
    return RunDetail.model_validate(
        await start_run(
            session,
            payload,
            run_by=user.email,
            openrouter=openrouter,
            llm=llm,
            github=github,
            registry=registry,
            packages=packages,
        )
    )


@router.post("/batch", status_code=201)
async def start_batch(
    user: CurrentUser,
    payload: RunBatchStart,
    session: Session,
    openrouter: OpenRouter,
    llm: Llm,
    github: GitHub,
    registry: Registry,
    packages: PackageIndex,
) -> RunBatchResult:
    """Submit several Runs with the same settings: one Run per Agent and model combination
    (`agents` or `agent_id`, `models` or `model`), started `repeats` times.

    If one fails, the rest are not started. When some had already started, the response returns
    them and where it stopped; when the first fails, the error is returned as for a single
    submission.
    """
    await run_access.require_experiment(session, user, payload.experiment_id, Action.RUN)
    return await start_run_batch(
        session,
        payload,
        run_by=user.email,
        openrouter=openrouter,
        llm=llm,
        github=github,
        registry=registry,
        packages=packages,
    )


@router.get("/{id}")
async def show(
    id: UUID,
    _user: CurrentUser,
    session: FinalizationSession,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> RunDetail:
    """Summary for the run detail screen: the list schema plus the tasks the run ran.

    For an unfinished row this recovers its status. The list does not do this because each row
    would need a round trip to the cluster and GCS, slowing one history read by the number of
    unfinished rows. A run this read fails keeps what its runner pod says about why
    (`keep_runner_failure`).
    """
    run = await get_run(session, id)
    unfinished = run.status not in TERMINAL
    await sync_status(run, gcs=gcs, usage_reader=usage_reader)
    if unfinished and run.status is RunStatus.FAILED:
        await keep_runner_failure(gcs, run)
    return RunDetail.model_validate(run)


@router.patch("/{id}")
async def update(id: UUID, payload: RunUpdate, _user: CurrentUser, session: Session) -> RunDetail:
    """Change the run's tags. The owner, Editors and admins can change them."""
    return RunDetail.model_validate(await update_run(session, id, payload))


@router.post("/{id}/stop")
async def stop(
    id: UUID,
    _user: CurrentUser,
    session: FinalizationSession,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> RunDetail:
    """Stop a running run. The Job goes away and the history keeps it as stopped.

    Not a PATCH, since it is a state transition with no body. A run already finished gets 409,
    judged from the status recovered from the cluster and artifacts rather than the row's value.
    """
    return RunDetail.model_validate(await stop_run(session, id, gcs=gcs, usage_reader=usage_reader))


@router.delete("/{id}", status_code=204)
async def destroy(id: UUID, _user: CurrentUser, session: Session) -> None:
    """Delete the run from history, together with its Job and run-only Secret.

    GCS artifacts are kept: they back the grading, so they stay in the bucket after the record is
    gone.
    """
    await delete_run(session, id)


@router.get("/{id}/results")
async def results(
    _user: CurrentUser,
    run: LoadedRun,
    request: Request,
    gcs: GCS,
    usage_reader: TraceUsageReader,
) -> list[ProblemResult]:
    """Grading results per task. For a finished run, merges the job totals with the progress.

    Cost is the value written to the row at finalization. Raw spans are read only when that map is
    empty, the spans read at finalization did not already come back without cost, and the run ended
    less than a day ago. Once five minutes have passed since the end, what they give is also written
    to the row; before that, or if the write fails, it is only in the response.
    """
    return await problem_results(gcs, run, usage_reader, request.app.state.session_factory)


@router.get("/{id}/progress")
async def progress(
    _user: CurrentUser, run: LoadedRun, gcs: GCS, usage_reader: TraceUsageReader
) -> RunProgress:
    """Trial progress of a running run, read from objects the progress plugin uploads while it runs.

    Its `trials` look like the rows of `results` but come from a different source: those are the job
    totals after the run ends, these are a display updated while it runs. Runs that have not
    published yet and runs older than this feature get 404, which is not an error but a signal for
    the screen to fall back.

    Usage of running trials is added here; it lives in spans, not artifacts, so the publisher cannot
    know it.
    """
    published = await run_progress(gcs, run)
    return await _with_running_usage(usage_reader, published)


@router.get("/{id}/log")
async def log(_user: CurrentUser, run: LoadedRun, gcs: GCS) -> RunLog:
    """The run's raw log, unprocessed so infrastructure failures and reruns can be audited."""
    return await run_log(gcs, run)


@router.get("/{id}/problems")
async def problem(_user: CurrentUser, run: LoadedRun, task: Task, gcs: GCS) -> ProblemDetail:
    """Result of one task.

    The task comes as a query, not a path: values like `terminal-bench/fix-git` contain a slash, and
    putting them in a path segment would depend on encoding rules.
    """
    return await problem_detail(gcs, run, task)


@router.get("/{id}/causes")
async def failure_causes(
    id: UUID, _user: CurrentUser, session: Session
) -> dict[str, AnalysisCause]:
    """Failure cause label per task. Tasks without a label have no key."""
    run = await get_run(session, id)
    # Rule labels only.
    judged = (run.trial_causes or {}).values()
    return {entry["task"]: entry["cause"] for entry in judged if entry.get("cause")}


@router.get("/{id}/problems/files")
async def problem_files(
    _user: CurrentUser, run: LoadedRun, task: Task, gcs: GCS
) -> list[TrialFile]:
    """Artifacts left by this task's trial."""
    return await trial_files(gcs, run, await trial_name(gcs, run, task))


@router.get("/{id}/problems/raw")
async def problem_raw(
    _user: CurrentUser, run: LoadedRun, task: Task, path: TrialPath, gcs: GCS
) -> RunLog:
    """Raw content of a trial artifact, called when the screen opens one file."""
    trial = await trial_name(gcs, run, task)
    return RunLog(content=await trial_file(gcs, run, trial, path))


@router.get("/{id}/trace")
async def trace(
    _user: CurrentUser,
    request: Request,
    run: LoadedRun,
    trial: Trial,
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
) -> SpanTrace:
    """Trace of one trial: the session id from the GCS artifacts, then the raw spans.

    The trial name comes as a query because callers already hold `ProblemDetail.trial_name`.

    For a fork trial, spans that replay the fork point step with the values the fork actually used
    are put first (`fork_point_spans`), only when the fork changed something. A fork's ATIF exists
    only once the trial ends, so a running fork does not have them yet.
    """
    trace_id = await trial_trace_id(gcs, run, trial)
    # Some runs never opened a session; that is an empty state for the screen, not an error.
    if trace_id is None:
        return SpanTrace(trace_id=None, nodes=[])
    nodes = await read_trace_spans(trace_gcs, trace_source, trace_id, TRACE_BODY_LIMIT)
    if run.kind is RunKind.FORK:
        # Read only the edits and close, so the connection is not held while waiting on GCS.
        async with request.app.state.session_factory() as session:
            edits = await fork_point_edits(session, run, trial)
        nodes = [*await fork_point_spans(gcs, run, trial, edits, nodes), *nodes]
    return SpanTrace(trace_id=trace_id, nodes=nodes)


@router.get("/{id}/trace/runlog")
async def trace_runlog(
    _user: CurrentUser,
    run: LoadedRun,
    trial: Trial,
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
) -> TrialRunlog:
    """Run log of one trial. A record goes under a span only when its `span_id` is a span of this
    trace.

    Kept apart from `/trace` because the screen refetches a running trace every 10 seconds, while
    the run log arrives only after the trial ends and is large, so the screen calls this once on
    open. Spans are read to know which belong to the trace, but their bodies are cut short since
    they are not used.
    """
    if not writes_runlog(run):
        return TrialRunlog(records=None)
    trace_id = await trial_trace_id(gcs, run, trial)
    if trace_id is None:
        # The trial broke before opening a session. Even without spans, the startup records (records
        # outside the session) are clues, so read them.
        return await read_runlog(gcs, run, trial, None, frozenset())
    # Bodies are unused, so inner JSON matching (`inner`) is off too; with it on, every string over
    # 64 characters would be parsed and dropped, costing more than one `/trace` call.
    nodes = await read_trace_spans(
        trace_gcs, trace_source, trace_id, RUNLOG_SPAN_BODY_LIMIT, inner=False
    )
    return await read_runlog(gcs, run, trial, trace_id, {node.span_id for node in nodes})


@router.get("/{id}/trace/inherited")
async def trace_inherited(
    _user: CurrentUser,
    request: Request,
    run: LoadedRun,
    trial: Trial,
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
) -> list[SpanNode]:
    """Spans of the original run a fork trial inherits along its lineage, from the original trial up
    to the branch point.

    A fork's span conversion does not carry over inherited steps (`from_atif` in
    `harbor/spans.py`), so its trace holds only the calls after the branch; the screen puts these
    spans before them. Built on read rather than stored, so they are not in the totals counted by
    the fork's trace id (`sum_usage`).

    Kept apart from `/trace` because the screen refetches a running fork's trace each cycle. The
    ancestors are finished trials (`StudioForkExecutor.start` starts a fork only from a rollout
    with a recorded trial), so this never changes and the screen calls it once. Trials that are not
    forks get an empty list.
    """
    # Read only the lineage and close, so the connection is not held while waiting on GCS.
    async with request.app.state.session_factory() as session:
        parts = await inherited_parts(session, run, trial)
    # Each ancestor reads its whole trace file, so waiting in turn would add up with depth. Read
    # together and chain from the original trial; one failure cancels the rest (as
    # `read_trace_spans`).
    tasks = [
        asyncio.create_task(_inherited_spans(gcs, trace_gcs, trace_source, part)) for part in parts
    ]
    try:
        read = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return [node for nodes in read for node in nodes]


async def _inherited_spans(
    gcs: ObjectStore,
    trace_gcs: ObjectStore | None,
    trace_source: str,
    part: Inherited,
) -> list[SpanNode]:
    """Spans of the original trial up to the branch point, marked as inherited.

    Spans that carry a point (`llm`, `tool`) are cut there. Spans without one (turns, subagents) are
    kept only if they start before the last end among the kept spans, and their end is cut there; a
    turn spans its whole segment, so uncut it would cover the original run after the branch. A trace
    with no points at all gives no place to cut, so nothing is attached.
    """
    # Without the original trial's artifacts there is nothing to attach; the fork's trace still
    # draws.
    try:
        trace_id = await trial_trace_id(gcs, part.run, part.trial)
    except NotFound:
        return []
    if trace_id is None:
        return []
    nodes = await read_trace_spans(trace_gcs, trace_source, trace_id, TRACE_BODY_LIMIT)
    kept = {
        node.span_id
        for node in nodes
        if node.step is not None and (node.step.part, node.step.step_id) <= part.until
    }
    if not kept:
        return []
    # If an ancestor is itself a fork, replay its point step with the values that fork used, the
    # same rows `/trace` adds on that fork's own screen. Segments with no span to attach skip
    # reading ATIF.
    points = await fork_point_spans(gcs, part.run, part.trial, part.point_edits, nodes)
    edge = max(node.end for node in nodes if node.span_id in kept)
    origin = SpanOrigin(run_id=part.run.id, trial=part.trial)
    edits = FORK_EDITS.validate_python(part.edits)
    # An output edit goes on the tool span that produced the output. A step with no tool span (an
    # observation with no call) has nowhere for it, so it goes on the llm span.
    point_tools = [
        node
        for node in nodes
        if node.kind == "tool"
        and node.step is not None
        and (node.step.part, node.step.step_id) == part.edited_at
    ]
    # A step-level output (`tool_call_id` is None) is one view over several commands and belongs to
    # no single tool span of the step; it goes on the first only, so the block is not repeated.
    step_tool = min(point_tools, key=lambda node: (node.start, node.span_id), default=None)

    def edits_of(node: SpanNode) -> list[ForkEdit]:
        if node.kind == "tool":
            return [
                edit
                for edit in edits
                if isinstance(edit, EditToolResult)
                and (
                    edit.tool_call_id == node.tool_call_id
                    if edit.tool_call_id is not None
                    else node is step_tool
                )
            ]
        if node.kind != "llm":
            return []
        return [edit for edit in edits if isinstance(edit, EditToolCall) or not point_tools]

    def marked(node: SpanNode) -> SpanNode:
        if node.span_id not in kept:
            return node.model_copy(update={"inherited_from": origin, "end": min(node.end, edge)})
        assert node.step is not None
        if (node.step.part, node.step.step_id) != part.edited_at:
            return node.model_copy(update={"inherited_from": origin})
        return node.model_copy(
            update={"inherited_from": origin, "fork_edits": edits_of(node) or None}
        )

    return [node.model_copy(update={"inherited_from": origin}) for node in points] + [
        marked(node)
        for node in nodes
        if node.span_id in kept or (node.step is None and node.start <= edge)
    ]


@router.get("/{id}/rollout")
async def find_trial_rollout(
    id: UUID, trial: Trial, _user: CurrentUser, session: Session
) -> RolloutOut:
    """Rollout pointing at this trial; 404 until one is registered for it (`POST` registers it)."""
    return RolloutOut.of(await registered_rollout(session, await get_run(session, id), trial))


@router.post("/{id}/rollout")
async def trial_rollout(
    id: UUID, trial: Trial, user: CurrentUser, session: Session, gcs: GCS
) -> RolloutOut:
    """Rollout pointing at this trial, registered from the trial record on the first call.

    Forking happens on rollouts (`/api/rollouts/{id}/forks`); this route is the way from a benchmark
    trial to its rollout.
    """
    run = await get_run(session, id)
    return RolloutOut.of(
        await rollout_of_trial(session, run, trial, created_by=user.email, gcs=gcs)
    )


@router.get("/{id}/trace/span")
async def trace_span(
    _user: CurrentUser,
    run: LoadedRun,
    trial: Trial,
    span_id: Annotated[str, Query(min_length=1, max_length=64)],
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
) -> SpanNode:
    """Find one span in the raw trace and return it with a larger body."""
    trace_id = await trial_trace_id(gcs, run, trial)
    if trace_id is None:
        raise NotFound("This trial has no Trace.", code="trial_has_no_trace")
    node = await find_trace_span(
        trace_gcs,
        trace_source,
        trace_id,
        span_id,
        TRACE_DETAIL_LIMIT,
        search_limit=TRACE_BODY_LIMIT,
    )
    if node is None:
        raise NotFound(
            "This span could not be found in the Trace. Reload the page and open it again.",
            code="span_not_found",
        )
    return node


@router.get("/{id}/bundle", response_class=ZipResponse)
async def bundle(
    _user: CurrentUser,
    run: LoadedRun,
    gcs: GCS,
    trace_gcs: TraceGCS,
    trace_source: TraceSource,
    task: Task | None = None,
) -> Response:
    """ZIP for offline analysis. Trials are written to disk one at a time, then sent."""
    pairs = (
        [(task, await trial_name(gcs, run, task))]
        if task is not None
        else await run_trials(gcs, run)
    )
    path = await write_zip(
        lambda output: build_bundle(
            run, trial_bundles(gcs, trace_gcs, trace_source, run, pairs), output
        )
    )
    return zip_response(path, bundle_name(run, task))


async def write_zip(write: Callable[[BinaryIO], Awaitable[None]]) -> str:
    with NamedTemporaryFile(prefix="run-bundle-", suffix=".zip", delete=False) as output:
        try:
            await write(output)
        except BaseException:
            Path(output.name).unlink(missing_ok=True)
            raise
    return output.name


def zip_response(path: str, name: str) -> ZipResponse:
    return ZipResponse(
        path=path,
        media_type="application/zip",
        # Names may hold non-ASCII text and spaces that latin-1 cannot carry, so use RFC 8187. safe
        # is empty because that spec's attr-char has no `/`, while quote's default keeps slashes.
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
    )


async def trial_bundles(
    gcs: ObjectStore,
    trace_gcs: ObjectStore | None,
    trace_source: str,
    run: Run,
    pairs: list[tuple[str, str]],
) -> AsyncIterator[TrialBundle]:
    """Read trials one at a time; the next is read only after the previous one is fully in the
    ZIP."""
    for one_task, trial in pairs:
        yield await _trial_bundle(gcs, trace_gcs, trace_source, run, one_task, trial)


async def _trial_bundle(
    gcs: ObjectStore,
    trace_gcs: ObjectStore | None,
    trace_source: str,
    run: Run,
    task: str,
    trial: str,
) -> TrialBundle:
    """What to include from one trial; services gathers the artifacts and spans are added here."""
    files, omitted = await trial_contents(gcs, run, trial)
    # Trials without a key are included too. `trial_trace_id` raises 404 on absence for the viewer,
    # but in a bundle it only means there are no spans.
    trace_id = None
    with suppress(NotFound):
        trace_id = await trial_trace_id(gcs, run, trial)
    return TrialBundle(
        task=task,
        trial=trial,
        trace_id=trace_id,
        files=files,
        omitted=omitted,
        spans=_bundle_spans(trace_gcs, trace_source, trace_id),
    )


async def _bundle_spans(
    trace_gcs: ObjectStore | None, trace_source: str, trace_id: str | None
) -> AsyncIterator[SpanNode]:
    """The bundle converts even large raw content one span at a time, failing with the same errors
    as the viewer."""
    if trace_id is None:
        return
    async with aclosing(stream_trace_spans(trace_gcs, trace_source, trace_id)) as spans:
        async for span in spans:
            yield span
            del span


async def _with_running_usage(
    usage_reader: SpanUsageReader | None, progress: RunProgress
) -> RunProgress:
    """Add running trials' share to the totals.

    Harbor has already added finished trials (`JobStats.increment`), so counting them here would
    count twice; only unfinished trials are picked.

    The screen refetches this every 10 seconds (`RUNNING_POLL_MS` in `api/queries/runs.ts`). The
    reader skips objects it has read, so from the second call on it reads only what appeared since.

    Read failures are swallowed: the value is for observation, and if one failed read hid the trial
    list the screen would lose its purpose.
    """
    running = [
        item.trace_id for item in progress.trials if item.phase not in _SETTLED and item.trace_id
    ]
    if not running or usage_reader is None:
        return progress
    try:
        sums = await usage_reader.sum_usage(running)
    except GCSError as exc:
        logger.error("running usage lookup failed: %s: %s", type(exc).__name__, exc)
        return progress
    usage = progress.usage
    for one in sums.values():
        usage = ProgressUsage(
            tokens_input=add_reported(usage.tokens_input, one.get("tokens_input")),
            tokens_output=add_reported(usage.tokens_output, one.get("tokens_output")),
            tokens_cached=add_reported(usage.tokens_cached, one.get("tokens_cached")),
            cost_usd=add_reported(usage.cost_usd, one.get("cost_usd")),
        )
    return progress.model_copy(update={"usage": usage})
