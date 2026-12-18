"""The sample a new installation starts with, so its first admin can try a Run right away.

It holds no model key: the admin registers their own provider key before starting a Run.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.config import DEMO_USER_EMAIL
from studio.database.tables import (
    Agent,
    Experiment,
    ExperimentAgent,
    InstallMark,
    Role,
    TaskSet,
    User,
)

logger = logging.getLogger(__name__)

SAMPLE_MARK = "sample"

SAMPLE_EXPERIMENT_NAME = "Sample experiment"
SAMPLE_EXPERIMENT_DESCRIPTION = (
    "Does this installation run an agent end to end? Register a provider key in User Settings, "
    "then start a run with the sample agent on the sample task set."
)

# Harbor's built-in agent, so the Agent needs no repo and no GitHub token. It runs inside the
# runner and only drives a shell in the task container, so the task image needs no install step.
SAMPLE_AGENT_NAME = "sample-terminus-2"
SAMPLE_AGENT_RUNTIME = "terminus-2"
SAMPLE_AGENT_DESCRIPTION = "Terminus 2, the agent that comes with Harbor. Needs no repo."

# One task keeps the cost and wait of a trial run small. Its task.toml declares a public
# `[environment] docker_image` (linux/amd64 only), which clusters other than GKE require.
SAMPLE_TASK_SET_NAME = "sample-fix-git"
SAMPLE_TASK_SET = {
    "dataset": "terminal-bench",
    "dataset_version": "2.0",
    "task_names": ["fix-git"],
}
SAMPLE_TASK_SET_DESCRIPTION = (
    "One Terminal-Bench 2.0 task: recover lost changes in a git repository. "
    "Its image is linux/amd64."
)


async def create_install_sample(session: AsyncSession, admin_email: str) -> None:
    """Create the sample Experiment, Agent and Task set, owned by `admin_email`.

    Runs once per database: a mark keeps a deleted sample from coming back. Skipped when another
    admin already exists or a sample name is taken.
    """
    if await session.get(InstallMark, SAMPLE_MARK) is not None:
        return
    session.add(InstallMark(name=SAMPLE_MARK))

    if await _another_admin_exists(session, admin_email):
        logger.info("skipped the install sample: this is not the installation's first admin")
        await session.flush()
        return
    if await _a_name_is_taken(session):
        logger.info("skipped the install sample: one of its names is already in use")
        await session.flush()
        return

    creator = await session.scalar(select(User.name).where(User.email == admin_email))
    creator = creator or admin_email.split("@")[0]
    experiment = Experiment(
        name=SAMPLE_EXPERIMENT_NAME,
        description=SAMPLE_EXPERIMENT_DESCRIPTION,
        owner=admin_email,
    )
    agent = Agent(
        name=SAMPLE_AGENT_NAME,
        runtime=SAMPLE_AGENT_RUNTIME,
        description=SAMPLE_AGENT_DESCRIPTION,
        labels=["sample"],
        creator=creator,
        creator_email=admin_email,
    )
    task_set = TaskSet(
        name=SAMPLE_TASK_SET_NAME,
        description=SAMPLE_TASK_SET_DESCRIPTION,
        creator=creator,
        **SAMPLE_TASK_SET,
    )
    session.add_all([experiment, agent, task_set])
    await session.flush()
    session.add(
        ExperimentAgent(experiment_id=experiment.id, agent_id=agent.id, added_by=admin_email)
    )
    await session.flush()
    logger.info("created the install sample for %s", admin_email)


async def create_dev_sample(session: AsyncSession) -> None:
    """Give a volatile DB the same sample, owned by the user who browses it without signing in.

    Nobody becomes the first admin there, so nothing else would create it.
    """
    await create_install_sample(session, DEMO_USER_EMAIL)


async def _another_admin_exists(session: AsyncSession, admin_email: str) -> bool:
    admins = select(User.id).where(
        User.email != admin_email, User.role.in_([role for role in Role if role.is_admin])
    )
    return await session.scalar(admins.limit(1)) is not None


async def _a_name_is_taken(session: AsyncSession) -> bool:
    taken = await session.scalar(
        select(func.count())
        .select_from(Experiment)
        .where(func.lower(Experiment.name) == SAMPLE_EXPERIMENT_NAME.lower())
    )
    taken += await session.scalar(
        select(func.count()).select_from(Agent).where(Agent.name == SAMPLE_AGENT_NAME)
    )
    taken += await session.scalar(
        select(func.count()).select_from(TaskSet).where(TaskSet.name == SAMPLE_TASK_SET_NAME)
    )
    return bool(taken)
