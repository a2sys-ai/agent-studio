"""Rollout API: list and read rollouts, and fork one from a step."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response

from studio.api.agents import GitHub
from studio.api.api_keys import Llm
from studio.api.catalog import OpenRouter, Registry
from studio.api.deps import CurrentUser, Session
from studio.api.runs import GCS
from studio.core.errors import Forbidden
from studio.fork import StepRef
from studio.models.access import Action
from studio.models.rollout import ForkRequest, RolloutOut, StepOut, ToolCallOut, ToolResultOut
from studio.services import access, rollout_records
from studio.services.rollouts import StudioForkExecutor, require_rollout

router = APIRouter(tags=["rollouts"])

# A list not filtered by origin rollout cannot be attributed to any one Experiment.
LIST_NEEDS_ORIGIN = "Specify the original rollout to look it up. Only an admin sees the full list."


async def _caller(request: Request, user: CurrentUser) -> str:
    """The caller's email. Rollout requests are authorized against the run's Experiment:
    `VIEW` for reads, `RUN` for forks."""
    rollout_id = request.path_params.get("rollout_id") or request.query_params.get("forked_from")
    if rollout_id is None:
        if not access.is_admin(user):
            raise Forbidden(LIST_NEEDS_ORIGIN)
        return user.email
    action = Action.VIEW if request.method == "GET" else Action.RUN
    try:
        target = UUID(rollout_id)
    except ValueError:
        return user.email
    async with request.app.state.session_factory() as session:
        await require_rollout(session, user, target, action)
    return user.email


def _executor(
    gcs: GCS, openrouter: OpenRouter, llm: Llm, github: GitHub, registry: Registry
) -> StudioForkExecutor:
    return StudioForkExecutor(
        gcs=gcs, openrouter=openrouter, llm=llm, github=github, registry=registry
    )


Caller = Annotated[str, Depends(_caller)]
Executor = Annotated[StudioForkExecutor, Depends(_executor)]


@router.get("")
async def list_rollouts(
    _caller: Caller,
    db: Session,
    forked_from: UUID | None = None,
    edit_kind: str | None = None,
) -> list[RolloutOut]:
    """List rollouts, filtered by original rollout or edit kind."""
    found = await rollout_records.find(db, forked_from=forked_from, edit_kind=edit_kind)
    return [RolloutOut.of(rollout) for rollout in found]


@router.get("/{rollout_id}")
async def get_rollout(rollout_id: UUID, _caller: Caller, db: Session) -> RolloutOut:
    return RolloutOut.of(await rollout_records.get(db, rollout_id))


@router.get("/{rollout_id}/forks")
async def list_forks(rollout_id: UUID, _caller: Caller, db: Session) -> list[RolloutOut]:
    """Rollouts forked directly from this one, newest first."""
    return [RolloutOut.of(rollout) for rollout in await rollout_records.forks_of(db, rollout_id)]


@router.get("/{rollout_id}/steps/{part}/{step_id}")
async def get_step(
    rollout_id: UUID,
    part: int,
    step_id: int,
    _caller: Caller,
    db: Session,
    fork_executor: Executor,
) -> StepOut:
    """One recorded step, for the fork screen to show original calls and results and take
    edits."""
    found = await rollout_records.step(
        db, rollout_id, StepRef(part=part, step_id=step_id), executor=fork_executor
    )
    return StepOut(
        part=found.ref.part,
        step_id=found.ref.step_id,
        source=found.source,
        message=found.raw.get("message"),
        tool_calls=[
            ToolCallOut(
                tool_call_id=c.tool_call_id,
                function_name=c.function_name,
                arguments=c.arguments,
            )
            for c in found.tool_calls
        ],
        results=[ToolResultOut(call_id=r.call_id, content=r.content) for r in found.results],
        copied=found.copied,
    )


@router.post("/{rollout_id}/forks", status_code=201)
async def create_fork(
    rollout_id: UUID,
    request: ForkRequest,
    response: Response,
    caller: Caller,
    db: Session,
    fork_executor: Executor,
    idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
) -> RolloutOut:
    """Create a forked rollout and start it.

    Keys are per caller. Resending the same fork with the same `Idempotency-Key` gets the first
    one with 200, and a different fork with that key gets 422.
    """
    rollout, created = await rollout_records.fork(
        db,
        rollout_id,
        request.model_dump(mode="json"),
        created_by=caller,
        idempotency_key=idempotency_key,
        executor=fork_executor,
    )
    if not created:
        response.status_code = 200
    return RolloutOut.of(rollout)
