from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Conflict, NotFound, ValidationFailed
from studio.database.base import naive_utcnow
from studio.database.tables import Agent, Experiment, ExperimentAgent, Run, RunKind, RunVariant
from studio.models.agent import (
    AgentCreate,
    AgentLinkRefusal,
    AgentRead,
    AgentUpdate,
    ExperimentLinkRead,
    SharedAgentRead,
)
from studio.models.auth import SignedInUser
from studio.providers.github import GitHubClient
from studio.services import run_access
from studio.services.experiments import get_experiment
from studio.services.runs import RUNTIMES, TERMINAL, drop_empty_variants, drop_unused_agents

# GitHub returns the same 404 for something missing and something the token cannot see, so the
# message covers both.
REPO_OR_BRANCH_NOT_FOUND = (
    "The repository or branch could not be found. Check the name and access permissions."
)
DUPLICATE_NAME = "An agent with the same name already exists. Use a different name."
ALREADY_ADDED = "This agent is already in this Experiment."
ARCHIVED_IN_EXPERIMENT = (
    "This agent is archived in this Experiment. Use Restore instead of adding the agent again."
)
UNKNOWN_RUNTIME = "This runtime cannot run on this server. Choose a runtime from the list."
REPO_REQUIRED = "This runtime runs an agent from a repository. Enter the Repository and branch."
REPO_NOT_APPLICABLE = (
    "This runtime runs an agent that is in Harbor. Leave GitHub repo, Branch, Package Dir "
    "and Entry file empty."
)
ENTRY_FILE_NOT_APPLICABLE = (
    "This runtime reads the file to run directly from the repository. Leave Entry file empty."
)
AGENT_NOT_FOUND = (
    "The agent could not be found. It may have been deleted; open it again from the list."
)
SOME_AGENTS_REFUSED = (
    "Some agents could not be added, so none were added. Check the marked agents in the list."
)
_REFUSAL_MESSAGE = {
    "already_added": ALREADY_ADDED,
    "archived": ARCHIVED_IN_EXPERIMENT,
    "not_found": AGENT_NOT_FOUND,
}
_REFUSAL_CODE = {
    "already_added": "agent_already_added",
    "archived": "agent_archived_in_experiment",
    "not_found": "agent_not_found",
}
UNFINISHED_RUNS = "This agent has runs that have not finished. Stop them first."


async def register(
    session: AsyncSession,
    github: GitHubClient,
    experiment_id: UUID,
    payload: AgentCreate,
    *,
    creator: str,
    creator_email: str,
    added_by: str,
) -> AgentRead:
    """Create an agent and link it to the Experiment. It is created even if an agent with the same
    settings exists; the two differ by name. Runtimes that fetch from a repo are created only when
    that repo and branch exist on GitHub, since a typo would break the experiment later."""
    # 404 for a missing experiment. Leaving it to the FK below would mix it into a 409.
    await get_experiment(session, experiment_id)
    runtime = RUNTIMES.get(payload.runtime)
    if runtime is None:
        # The table decides the values (`RUNTIMES` in services/runs.py). The column is a string, so
        # without this check any name is saved, and submitting with that row raises a KeyError 500.
        raise ValidationFailed(UNKNOWN_RUNTIME, code="unknown_runtime")
    if runtime.requires_repo:
        if not payload.repo or not payload.branch:
            raise ValidationFailed(REPO_REQUIRED, code="repo_required")
        if payload.entry_file and not runtime.takes_entry_file:
            # That runtime's adapter never reads this argument and `**kwargs` would swallow it, so
            # the registrant would think their file runs.
            raise ValidationFailed(ENTRY_FILE_NOT_APPLICABLE, code="entry_file_not_applicable")
        if not await github.branch_exists(payload.repo, payload.branch):
            raise ValidationFailed(REPO_OR_BRANCH_NOT_FOUND, code="repo_or_branch_not_found")
    elif payload.repo or payload.branch or payload.package_dir or payload.entry_file:
        # What runs is inside harbor, so a stored repo or layout value would go unused yet show on
        # screen as if the run used it.
        raise ValidationFailed(REPO_NOT_APPLICABLE, code="repo_not_applicable")
    await _check_name_free(session, payload.name)

    agent = Agent(
        name=payload.name,
        runtime=payload.runtime,
        repo=payload.repo,
        branch=payload.branch,
        package_dir=payload.package_dir,
        entry_file=payload.entry_file,
        description=payload.description,
        labels=payload.labels,
        creator=creator,
        creator_email=creator_email,
    )
    session.add(agent)
    await _flush_name(session)
    link = ExperimentAgent(experiment_id=experiment_id, agent_id=agent.id, added_by=added_by)
    session.add(link)
    await session.flush()
    return _read(agent, link, run_count=0)


async def add_agent(
    session: AsyncSession, experiment_id: UUID, agent_id: UUID, *, added_by: str
) -> AgentRead:
    """Link an existing agent to this Experiment too. All links share its name and description."""
    [read] = await add_agents(session, experiment_id, [agent_id], added_by=added_by)
    return read


async def add_agents(
    session: AsyncSession, experiment_id: UUID, agent_ids: list[UUID], *, added_by: str
) -> list[AgentRead]:
    await get_experiment(session, experiment_id)
    ids = list(dict.fromkeys(agent_ids))
    # Lock the rows `drop_unused_agents` also locks, so cleanup cannot delete an agent being linked.
    # Locking in id order avoids mutual waits.
    agents = {
        agent.id: agent
        for agent in await session.scalars(
            select(Agent).where(Agent.id.in_(ids)).order_by(Agent.id).with_for_update(read=True)
        )
    }
    known = await _known_links(session, experiment_id, ids)
    refusals = _link_refusals(ids, agents, known)
    if refusals:
        raise _refused(refusals)
    links = [
        ExperimentAgent(experiment_id=experiment_id, agent_id=agent_id, added_by=added_by)
        for agent_id in ids
    ]
    try:
        async with session.begin_nested():
            session.add_all(links)
            await session.flush()
    except IntegrityError as exc:
        # The lookup above cannot see concurrent requests. The primary key is the final judge, and
        # the loser re-reads links created meanwhile to report why.
        refusals = _link_refusals(ids, agents, await _known_links(session, experiment_id, ids))
        if refusals:
            raise _refused(refusals) from exc
        raise Conflict(ALREADY_ADDED, code="agent_already_added") from exc
    return [_read(agents[link.agent_id], link, run_count=0) for link in links]


async def _known_links(
    session: AsyncSession, experiment_id: UUID, ids: list[UUID]
) -> dict[UUID, ExperimentAgent]:
    return {
        link.agent_id: link
        for link in await session.scalars(
            select(ExperimentAgent).where(
                ExperimentAgent.experiment_id == experiment_id, ExperimentAgent.agent_id.in_(ids)
            )
        )
    }


def _link_refusals(
    ids: list[UUID], agents: dict[UUID, Agent], known: dict[UUID, ExperimentAgent]
) -> list[AgentLinkRefusal]:
    refusals: list[AgentLinkRefusal] = []
    for agent_id in ids:
        if agent_id not in agents:
            refusals.append(AgentLinkRefusal(agent_id=agent_id, reason="not_found"))
        elif agent_id in known:
            # An archived link still holds its place; restoring is the only way back, so point
            # there.
            reason = "archived" if known[agent_id].archived_at else "already_added"
            refusals.append(AgentLinkRefusal(agent_id=agent_id, reason=reason))
    return refusals


def _refused(refusals: list[AgentLinkRefusal]) -> Conflict | NotFound:
    message = _REFUSAL_MESSAGE[refusals[0].reason] if len(refusals) == 1 else SOME_AGENTS_REFUSED
    code = _REFUSAL_CODE[refusals[0].reason] if len(refusals) == 1 else "some_agents_refused"
    detail = [refusal.model_dump() for refusal in refusals]
    if all(refusal.reason == "not_found" for refusal in refusals):
        return NotFound(message, detail, code=code)
    return Conflict(message, detail, code=code)


async def list_shared_agents(session: AsyncSession, viewer: SignedInUser) -> list[SharedAgentRead]:
    counts = {
        (agent_id, experiment_id): count
        for agent_id, experiment_id, count in await session.execute(
            select(Run.agent_id, RunVariant.experiment_id, func.count(Run.id))
            .join(RunVariant, Run.variant_id == RunVariant.id)
            .where(Run.agent_id.is_not(None), Run.kind == RunKind.BENCHMARK)
            .group_by(Run.agent_id, RunVariant.experiment_id)
        )
    }
    rows = await session.execute(
        select(Agent, ExperimentAgent, Experiment.name)
        .join(ExperimentAgent, ExperimentAgent.agent_id == Agent.id)
        .join(Experiment, Experiment.id == ExperimentAgent.experiment_id)
        .order_by(Agent.name, ExperimentAgent.added_at, Experiment.name)
    )
    visible = set(await session.scalars(run_access.visible_experiments(viewer)))
    shared: dict[UUID, SharedAgentRead] = {}
    for agent, link, experiment_name in rows.all():
        # Agents with no visible link are left out of the list.
        if link.experiment_id not in visible:
            continue
        if agent.id not in shared:
            shared[agent.id] = SharedAgentRead(
                id=agent.id,
                name=agent.name,
                runtime=agent.runtime,
                repo=agent.repo,
                branch=agent.branch,
                creator=agent.creator,
                links=[],
            )
        shared[agent.id].links.append(
            ExperimentLinkRead(
                experiment_id=link.experiment_id,
                experiment_name=experiment_name,
                run_count=counts.get((agent.id, link.experiment_id), 0),
                archived_at=link.archived_at,
            )
        )
    return list(shared.values())


async def list_agents(
    session: AsyncSession, experiment_id: UUID, *, archived: bool = False
) -> list[AgentRead]:
    """Agents linked to the Experiment, latest link first, which is the screen's "newest" order.

    Archived links are left out of the default list. Nothing returns both, since the screen filter
    is either Active or Archived.
    """
    await get_experiment(session, experiment_id)
    run_count = (
        select(func.count(Run.id))
        .join(RunVariant, Run.variant_id == RunVariant.id)
        .where(
            Run.agent_id == ExperimentAgent.agent_id,
            RunVariant.experiment_id == ExperimentAgent.experiment_id,
        )
        .correlate(ExperimentAgent)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(Agent, ExperimentAgent, run_count)
        .join(ExperimentAgent, ExperimentAgent.agent_id == Agent.id)
        .where(
            ExperimentAgent.experiment_id == experiment_id,
            ExperimentAgent.archived_at.is_not(None)
            if archived
            else ExperimentAgent.archived_at.is_(None),
        )
        .order_by(ExperimentAgent.added_at.desc(), Agent.created_at.desc())
    )
    return [_read(agent, link, run_count=count) for agent, link, count in rows.all()]


async def linked_agent(
    session: AsyncSession, experiment_id: UUID, agent_id: UUID
) -> tuple[Agent, ExperimentAgent]:
    """The agent linked to the Experiment and its link, archived links included. 404 when not
    linked."""
    row = (
        await session.execute(
            select(Agent, ExperimentAgent)
            .join(ExperimentAgent, ExperimentAgent.agent_id == Agent.id)
            .where(ExperimentAgent.experiment_id == experiment_id, Agent.id == agent_id)
        )
    ).one_or_none()
    if row is None:
        raise NotFound(AGENT_NOT_FOUND, code="agent_not_found")
    agent, link = row
    return agent, link


async def get_agent(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> AgentRead:
    agent, link = await linked_agent(session, experiment_id, agent_id)
    return _read(agent, link, run_count=await _run_count(session, experiment_id, agent_id))


async def list_agent_runs(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> list[Run]:
    """Runs of this Agent in this Experiment, newest run date first like the bench history.

    Matched by agent_id only: matching name and branch strings could still be a different Agent.
    """
    await linked_agent(session, experiment_id, agent_id)
    rows = await session.scalars(_runs_in(experiment_id, agent_id).order_by(Run.started_at.desc()))
    return list(rows)


async def update_agent(
    session: AsyncSession, experiment_id: UUID, agent_id: UUID, payload: AgentUpdate
) -> AgentRead:
    """Fields that are None are left alone. Changes show in every Experiment using this agent."""
    agent, link = await linked_agent(session, experiment_id, agent_id)
    # Values refused at registration must not get in through editing. Empty strings are accepted,
    # since that is what the form sends when editing an Agent of this runtime.
    runtime = RUNTIMES[agent.runtime]
    if not runtime.requires_repo and (payload.package_dir or payload.entry_file):
        raise ValidationFailed(REPO_NOT_APPLICABLE, code="repo_not_applicable")
    if payload.entry_file and not runtime.takes_entry_file:
        raise ValidationFailed(ENTRY_FILE_NOT_APPLICABLE, code="entry_file_not_applicable")
    if payload.name is not None and payload.name != agent.name:
        await _check_name_free(session, payload.name)
        agent.name = payload.name
    if payload.package_dir is not None:
        agent.package_dir = payload.package_dir
    if payload.entry_file is not None:
        agent.entry_file = payload.entry_file
    if payload.description is not None:
        agent.description = payload.description
    if payload.labels is not None:
        agent.labels = payload.labels
    await _flush_name(session)
    return _read(agent, link, run_count=await _run_count(session, experiment_id, agent_id))


async def remove_agent(
    session: AsyncSession, experiment_id: UUID, agent_id: UUID, *, force: bool = False
) -> None:
    """Remove the agent from this Experiment: delete the link if the Experiment has no runs of it,
    otherwise archive the link. force also deletes those runs in this Experiment.

    Links and runs in other Experiments are untouched. An agent left with no links and no runs is
    deleted, so an unused agent does not keep holding its globally unique name.
    """
    if force:
        # Adding a repeat (`add_repeat` in `services/runs.py`) locks the Run group, then the link.
        # Locking in the same order avoids deadlocks.
        await session.execute(
            select(RunVariant.id)
            .join(Run, Run.variant_id == RunVariant.id)
            .where(Run.agent_id == agent_id, RunVariant.experiment_id == experiment_id)
            .order_by(RunVariant.id)
            .with_for_update(of=RunVariant)
        )
    # Submission locks and checks the same row (`_lock_link` in `services/runs.py`). Without locking
    # here, the link could go between the check and saving the Run, leaving a Run on a removed link.
    link = await session.scalar(
        select(ExperimentAgent)
        .where(
            ExperimentAgent.experiment_id == experiment_id,
            ExperimentAgent.agent_id == agent_id,
        )
        .with_for_update()
    )
    if link is None:
        raise NotFound(AGENT_NOT_FOUND, code="agent_not_found")
    if force:
        await _delete_runs_in(session, experiment_id, agent_id)
    elif await _run_count(session, experiment_id, agent_id):
        # An already archived link keeps its original time. When it was retired is shown on screen,
        # and moving it to today on a second click would make it false.
        if link.archived_at is None:
            link.archived_at = naive_utcnow()
            await session.flush()
        return

    await session.delete(link)
    await session.flush()
    await drop_unused_agents(session, {agent_id})


async def _delete_runs_in(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> None:
    """Delete run rows of this Agent in this Experiment. GCS artifacts are untouched.

    Refuses while a run is unfinished: its Job would keep running and burning credits after the
    row goes, and stopping the run is the way to end it, so stop it there first.
    """
    runs = list(await session.scalars(_runs_in(experiment_id, agent_id)))
    if any(run.status not in TERMINAL for run in runs):
        raise Conflict(UNFINISHED_RUNS, code="agent_has_unfinished_runs")
    for run in runs:
        await session.delete(run)
    await drop_empty_variants(session, {run.variant_id for run in runs})


async def restore_agent(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> AgentRead:
    """Undo archiving this Experiment's link. Calling it on an active link changes nothing."""
    agent, link = await linked_agent(session, experiment_id, agent_id)
    link.archived_at = None
    await session.flush()
    return _read(agent, link, run_count=await _run_count(session, experiment_id, agent_id))


def _runs_in(experiment_id: UUID, agent_id: UUID):
    return (
        select(Run)
        .join(RunVariant, Run.variant_id == RunVariant.id)
        .where(Run.agent_id == agent_id, RunVariant.experiment_id == experiment_id)
    )


async def _run_count(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> int:
    count = await session.scalar(
        select(func.count()).select_from(_runs_in(experiment_id, agent_id).subquery())
    )
    return count or 0


async def _check_name_free(session: AsyncSession, name: str) -> None:
    if await session.scalar(select(Agent.id).where(Agent.name == name).limit(1)) is not None:
        raise Conflict(DUPLICATE_NAME, code="agent_name_taken")


async def _flush_name(session: AsyncSession) -> None:
    """A prior SELECT cannot see concurrent requests; the name's unique constraint is the final
    judge."""
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(DUPLICATE_NAME, code="agent_name_taken") from exc


def _read(agent: Agent, link: ExperimentAgent, *, run_count: int) -> AgentRead:
    return AgentRead(
        id=agent.id,
        experiment_id=link.experiment_id,
        name=agent.name,
        runtime=agent.runtime,
        repo=agent.repo,
        branch=agent.branch,
        package_dir=agent.package_dir,
        entry_file=agent.entry_file,
        description=agent.description,
        labels=agent.labels,
        creator=agent.creator,
        creator_email=agent.creator_email,
        run_count=run_count,
        created_at=agent.created_at,
        archived_at=link.archived_at,
    )
