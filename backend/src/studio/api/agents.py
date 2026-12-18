import asyncio
import re
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from studio.api.deps import CurrentUser, Session, path_uuid
from studio.core.errors import BadGateway, NotFound, ValidationFailed
from studio.database.tables import Agent
from studio.models.access import Action
from studio.models.agent import (
    COMMIT_SHA_PATTERN,
    REPO_PATTERN,
    AgentCreate,
    AgentLinksCreate,
    AgentLinksRefused,
    AgentRead,
    AgentUpdate,
    CommitRead,
    OptionDropsRead,
    OptionDropsRequest,
    RuntimeOptionRead,
    RuntimeRead,
    SharedAgentRead,
)
from studio.models.run import RunSummary
from studio.providers.github import GitHubClient, GitHubCommit, GitHubError, GitHubNotFound
from studio.providers.package_index import PackageIndexClient
from studio.services import agents as service
from studio.services import run_access
from studio.services.agents import REPO_OR_BRANCH_NOT_FOUND, UNKNOWN_RUNTIME
from studio.services.api_keys import find_api_key
from studio.services.latest_versions import SOURCES as LATEST_VERSION_SOURCES
from studio.services.option_drops import option_drops
from studio.services.runs import (
    GITHUB_UNAVAILABLE,
    OPTIONS_CHECKED_VERSIONS,
    RUNTIMES,
    _model_name,
    provider_of,
)


async def guard_experiment(request: Request, user: CurrentUser) -> None:
    """Authorize routes under `/experiments/{experiment_id}` against that Experiment:
    `VIEW` for reads, `RUN` for writes."""
    experiment_id = path_uuid(request, "experiment_id")
    if experiment_id is None:
        return
    action = Action.VIEW if request.method == "GET" else Action.RUN
    async with request.app.state.session_factory() as session:
        await run_access.require_experiment(session, user, experiment_id, action)


router = APIRouter(prefix="/api", tags=["agents"], dependencies=[Depends(guard_experiment)])


def get_github_client(request: Request) -> GitHubClient:
    """Every request shares the one client created at lifespan."""
    return request.app.state.github


GitHub = Annotated[GitHubClient, Depends(get_github_client)]


def get_package_index_client(request: Request) -> PackageIndexClient:
    return request.app.state.package_index


PackageIndex = Annotated[PackageIndexClient, Depends(get_package_index_client)]


async def load_linked_agent(
    experiment_id: UUID, agent_id: UUID, request: Request, _user: CurrentUser
) -> Agent:
    """Read the linked agent with a short-lived session, so requests that wait on GitHub do not
    hold a connection."""
    # Takes `CurrentUser` so the read happens only after sign-in; an unknown id must not leak a 404
    # before the 401.
    async with request.app.state.session_factory() as session:
        agent, _link = await service.linked_agent(session, experiment_id, agent_id)
    return agent


LinkedAgent = Annotated[Agent, Depends(load_linked_agent)]


@router.get("/runtimes")
async def list_runtimes(_user: CurrentUser) -> list[RuntimeRead]:
    """Runtimes this deployment can run, for the registration and submission forms.

    Built from code rather than stored. Requires sign-in because the adapters in use are not public.
    """
    return [
        RuntimeRead(
            name=name,
            requires_repo=runtime.requires_repo,
            takes_entry_file=runtime.takes_entry_file,
            takes_version=runtime.takes_version,
            collects_trace=runtime.collects_trace,
            takes_log_level=runtime.agent_sdk_env,
            takes_config_specs=runtime.takes_config_specs,
            options=[
                RuntimeOptionRead(
                    name=option.name,
                    type=option.type,
                    choices=list(option.choices),
                    since=option.since,
                    until=option.until,
                    value_since=dict(option.value_since),
                    numeric=option.numeric,
                    via_litellm=option.via_litellm,
                    checked_by=option.checked_by,
                    default=option.default,
                )
                for option in runtime.options
            ],
            options_checked_version=OPTIONS_CHECKED_VERSIONS.get(name),
            resolves_latest_version=name in LATEST_VERSION_SOURCES,
        )
        for name, runtime in RUNTIMES.items()
    ]


@router.post("/runtimes/{name}/option-drops")
async def runtime_option_drops(
    name: str, body: OptionDropsRequest, session: Session, user: CurrentUser
) -> OptionDropsRead:
    """Run options LiteLLM drops from the call, per chosen model (`services/option_drops.py`).

    A non-blocking warning for Add runs, not a submission check. Model names are resolved as in
    job.yaml, because LiteLLM's answer depends on the gateway prefix.
    """
    runtime = RUNTIMES.get(name)
    if runtime is None:
        raise NotFound(UNKNOWN_RUNTIME, code="unknown_runtime")
    sent: dict[str, str] = {}
    for model in body.models:
        provider = provider_of(model)
        key = await find_api_key(session, user.email, provider)
        sent[model] = _model_name(runtime, model, provider, key.base_url if key else None)
    # Run in a thread so the first call's LiteLLM import does not block the event loop.
    drops = await asyncio.to_thread(option_drops, runtime, sent, body.agent_options)
    return OptionDropsRead(drops=drops)


@router.get("/agents")
async def list_shared_agents(session: Session, user: CurrentUser) -> list[SharedAgentRead]:
    """Every agent with each link's Experiment, run count and archive state. Links to Experiments
    the user cannot see are left out."""
    return await service.list_shared_agents(session, user)


@router.get("/experiments/{experiment_id}/agents")
async def list_agents(
    experiment_id: UUID, session: Session, _user: CurrentUser, archived: bool = False
) -> list[AgentRead]:
    """Agents linked to the Experiment. By default, links that are not archived; with
    `?archived=true`, only archived ones."""
    return await service.list_agents(session, experiment_id, archived=archived)


@router.post("/experiments/{experiment_id}/agents", status_code=201)
async def register_agent(
    experiment_id: UUID, payload: AgentCreate, session: Session, github: GitHub, user: CurrentUser
) -> AgentRead:
    """Create an Agent and link it to this Experiment."""
    try:
        return await service.register(
            session,
            github,
            experiment_id,
            payload,
            creator=user.name,
            creator_email=user.email,
            added_by=user.email,
        )
    except GitHubError as exc:
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc


@router.post("/experiments/{experiment_id}/agents/{agent_id}", status_code=201)
async def add_agent(
    experiment_id: UUID, agent_id: UUID, session: Session, user: CurrentUser
) -> AgentRead:
    """Link an existing Agent to this Experiment too. 409 when already linked; if that link is
    archived, the 409 message points to restoring it."""
    return await service.add_agent(session, experiment_id, agent_id, added_by=user.email)


@router.post(
    "/experiments/{experiment_id}/agent-links",
    status_code=201,
    responses={404: {"model": AgentLinksRefused}, 409: {"model": AgentLinksRefused}},
)
async def add_agents(
    experiment_id: UUID, payload: AgentLinksCreate, session: Session, user: CurrentUser
) -> list[AgentRead]:
    """Link existing Agents to this Experiment at once. If any is refused nothing is linked, and
    `detail` gives the reason per refused Agent."""
    return await service.add_agents(session, experiment_id, payload.agent_ids, added_by=user.email)


@router.get("/experiments/{experiment_id}/agents/{agent_id}")
async def get_agent(
    experiment_id: UUID, agent_id: UUID, session: Session, _user: CurrentUser
) -> AgentRead:
    return await service.get_agent(session, experiment_id, agent_id)


@router.patch("/experiments/{experiment_id}/agents/{agent_id}")
async def update_agent(
    experiment_id: UUID,
    agent_id: UUID,
    payload: AgentUpdate,
    session: Session,
    _user: CurrentUser,
) -> AgentRead:
    """Changes show in every Experiment using this Agent."""
    return await service.update_agent(session, experiment_id, agent_id, payload)


@router.delete("/experiments/{experiment_id}/agents/{agent_id}", status_code=204)
async def remove(
    experiment_id: UUID, agent_id: UUID, session: Session, _user: CurrentUser, force: bool = False
) -> None:
    """Remove from this Experiment: delete the link if the Experiment has no runs of it, otherwise
    archive it. `?force=true` also deletes this Experiment's run history; other Experiments' stays.
    """
    await service.remove_agent(session, experiment_id, agent_id, force=force)


@router.post("/experiments/{experiment_id}/agents/{agent_id}/restore")
async def restore(
    experiment_id: UUID, agent_id: UUID, session: Session, _user: CurrentUser
) -> AgentRead:
    """Undo archiving. Kept apart from PATCH, which is a partial update and behaves differently."""
    return await service.restore_agent(session, experiment_id, agent_id)


@router.get("/experiments/{experiment_id}/agents/{agent_id}/runs")
async def list_agent_runs(
    experiment_id: UUID, agent_id: UUID, session: Session, _user: CurrentUser
) -> list[RunSummary]:
    """Run history for the Agent info screen: this Experiment's runs only, same schema as the bench
    history."""
    rows = await service.list_agent_runs(session, experiment_id, agent_id)
    return [RunSummary.model_validate(row) for row in rows]


@router.get("/experiments/{experiment_id}/agents/{agent_id}/commits")
async def list_agent_commits(
    agent: LinkedAgent,
    github: GitHub,
    include: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> list[CommitRead]:
    """Version (commit) history, read from GitHub on each request. `page` goes toward older commits.

    Agents whose runtime does not fetch from a repo get an empty list, so an empty repo does not
    look like a broken lookup. `include` adds that commit when it is a 40-character sha on the
    registered branch, so the rerun form can choose it again. Other values and commits missing or
    outside the branch leave the list as is; a failed `include` lookup makes the whole response a
    502.
    """
    if not agent.repo:
        return []
    try:
        commits = await github.list_commits(agent.repo, agent.branch, page=page)
    except GitHubNotFound as exc:
        # The repo or branch disappeared on GitHub after registration.
        raise NotFound(REPO_OR_BRANCH_NOT_FOUND, code="repo_or_branch_not_found") from exc
    except GitHubError as exc:
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc

    rows = [_commit_read(commit) for commit in commits]
    # Only a 40-character sha can be looked up. Manifest-loaded history has 7-character shas, and
    # refusing them would empty the rerun form's list.
    if include is None or not re.fullmatch(COMMIT_SHA_PATTERN, include):
        return rows
    if any(row.sha == include for row in rows):
        return rows
    try:
        extra = await github.commit_on_branch(agent.repo, agent.branch, include)
    except GitHubNotFound:
        # Treated like a commit outside the branch: return the list and let the form refuse it.
        return rows
    except GitHubError as exc:
        # Not 200 without it: the form would read a broken lookup as "outside the branch".
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc
    return rows if extra is None else [*rows, _commit_read(extra)]


def _commit_read(commit: GitHubCommit) -> CommitRead:
    return CommitRead(sha=commit.sha, message=commit.message, committed_at=commit.committed_at)


@router.get("/github/branches")
async def list_branches(
    repo: Annotated[str, Query(pattern=REPO_PATTERN, max_length=200)],
    github: GitHub,
    _user: CurrentUser,
) -> list[str]:
    """Fill the registration form's branch select. 422 when the repo is missing or not visible.

    It uses the server's GITHUB_TOKEN on the user's behalf, so it is not open without sign-in."""
    try:
        return await github.list_branches(repo)
    except GitHubNotFound as exc:
        raise ValidationFailed(REPO_OR_BRANCH_NOT_FOUND, code="repo_or_branch_not_found") from exc
    except GitHubError as exc:
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc


@router.get("/github/commits")
async def list_commits(
    repo: Annotated[str, Query(pattern=REPO_PATTERN, max_length=200)],
    branch: Annotated[str, Query(min_length=1, max_length=200)],
    github: GitHub,
    _user: CurrentUser,
) -> list[CommitRead]:
    """Up to the latest 20 commits on any repo and branch, newest first. Unlike
    `list_agent_commits`, it needs no registered agent."""
    try:
        commits = await github.list_commits(repo, branch)
    except GitHubNotFound as exc:
        raise ValidationFailed(REPO_OR_BRANCH_NOT_FOUND, code="repo_or_branch_not_found") from exc
    except GitHubError as exc:
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc
    return [_commit_read(commit) for commit in commits]
