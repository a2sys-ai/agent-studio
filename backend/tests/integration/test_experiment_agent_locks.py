"""Run submission and agent removal lock the same link row. sqlite ignores FOR UPDATE, so unit
tests cannot cover this.
"""

import asyncio

import pytest
from row_locks import waits_for_lock
from sqlalchemy import select

from studio.core.errors import Conflict
from studio.database.base import Base, build_session_factory
from studio.database.tables import (
    Agent,
    Experiment,
    ExperimentAgent,
    Run,
    RunStatus,
    RunVariant,
)
from studio.services import agents as agents_service
from studio.services import runs as runs_service

pytestmark = pytest.mark.integration


@pytest.fixture
async def factory(postgres_engine):
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield build_session_factory(postgres_engine)
    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


async def _linked(factory) -> tuple[Experiment, Agent]:
    async with factory() as session:
        experiment = Experiment(name="lab", owner="alice@example.com")
        agent = Agent(
            name="swe", runtime="deepseek-harness", repo="o/r", branch="main", creator="A"
        )
        session.add_all([experiment, agent])
        await session.flush()
        session.add(ExperimentAgent(experiment_id=experiment.id, agent_id=agent.id))
        await session.commit()
        return experiment, agent


async def _remove(factory, experiment: Experiment, agent: Agent) -> None:
    async with factory() as session:
        await agents_service.remove_agent(session, experiment.id, agent.id)
        await session.commit()


async def test_removing_waits_for_a_submission_and_then_archives(factory, postgres_engine):
    experiment, agent = await _linked(factory)

    async with factory() as submitting:
        await runs_service._lock_link(submitting, experiment.id, agent.id)
        removing = asyncio.create_task(_remove(factory, experiment, agent))
        await waits_for_lock(postgres_engine, removing)
        submitting.add(
            Run(
                run_id="run-locked",
                variant=RunVariant(experiment_id=experiment.id),
                agent_id=agent.id,
                agent="r",
                agent_ref="main",
                model="m",
                benchmark="b",
                subset="",
                status=RunStatus.QUEUED,
                resolved=0,
                done=0,
                cost_usd=0,
            )
        )
        await submitting.commit()
    await removing

    async with factory() as session:
        link = await session.get(ExperimentAgent, (experiment.id, agent.id))

    # Removal runs after the submission, sees that Run, and archives the link instead.
    assert link is not None
    assert link.archived_at is not None


async def test_removing_from_two_experiments_at_once_deletes_the_agent(factory, postgres_engine):
    experiment, agent = await _linked(factory)
    async with factory() as session:
        other = Experiment(name="other", owner="alice@example.com")
        session.add(other)
        await session.flush()
        session.add(ExperimentAgent(experiment_id=other.id, agent_id=agent.id))
        await session.commit()

    async with factory() as first:
        await agents_service.remove_agent(first, experiment.id, agent.id)
        second = asyncio.create_task(_remove(factory, other, agent))
        await waits_for_lock(postgres_engine, second)
        await first.commit()
    await second

    # The one that ends later sees the other's link deletion and deletes the agent;
    # if both saw each other's link, the agent would remain.
    async with factory() as session:
        assert await session.get(Agent, agent.id) is None


async def test_adding_while_the_last_link_is_removed_keeps_the_agent(factory, postgres_engine):
    experiment, agent = await _linked(factory)
    async with factory() as session:
        other = Experiment(name="other", owner="alice@example.com")
        session.add(other)
        await session.commit()

    async with factory() as adding:
        await agents_service.add_agent(adding, other.id, agent.id, added_by="bob@example.com")
        removing = asyncio.create_task(_remove(factory, experiment, agent))
        await waits_for_lock(postgres_engine, removing)
        await adding.commit()
    await removing

    # Removal runs after the link is added, sees the new link, and keeps the agent.
    async with factory() as session:
        assert await session.get(Agent, agent.id) is not None
        assert await session.get(ExperimentAgent, (other.id, agent.id)) is not None


async def test_forced_removal_and_repeat_lock_in_the_same_order(factory, postgres_engine):
    experiment, agent = await _linked(factory)
    async with factory() as session:
        variant = RunVariant(experiment_id=experiment.id)
        session.add(
            Run(
                run_id="run-done",
                variant=variant,
                agent_id=agent.id,
                agent="r",
                agent_ref="main",
                model="m",
                benchmark="b",
                subset="",
                status=RunStatus.COMPLETED,
                resolved=0,
                done=0,
                cost_usd=0,
            )
        )
        await session.commit()
        variant_id = variant.id

    async def remove_with_runs() -> None:
        async with factory() as session:
            await agents_service.remove_agent(session, experiment.id, agent.id, force=True)
            await session.commit()

    async with factory() as repeating:
        # `add_repeat` locks the Run group first, then the link during the submission check.
        await repeating.execute(
            select(RunVariant).where(RunVariant.id == variant_id).with_for_update()
        )
        removing = asyncio.create_task(remove_with_runs())
        await waits_for_lock(postgres_engine, removing)
        await runs_service._lock_link(repeating, experiment.id, agent.id)
        await repeating.commit()
    await removing

    async with factory() as session:
        assert await session.get(ExperimentAgent, (experiment.id, agent.id)) is None
        assert await session.get(RunVariant, variant_id) is None


async def test_losing_a_concurrent_link_is_refused_per_agent(factory, postgres_engine):
    async with factory() as session:
        experiment = Experiment(name="lab", owner="alice@example.com")
        agent = Agent(
            name="swe", runtime="deepseek-harness", repo="o/r", branch="main", creator="A"
        )
        session.add_all([experiment, agent])
        await session.commit()

    async def add(session) -> None:
        await agents_service.add_agents(
            session, experiment.id, [agent.id], added_by="bob@example.com"
        )

    async def add_in_new_session() -> None:
        async with factory() as session:
            await add(session)
            await session.commit()

    async with factory() as first:
        await add(first)
        second = asyncio.create_task(add_in_new_session())
        await waits_for_lock(postgres_engine, second)
        await first.commit()
    with pytest.raises(Conflict) as refused:
        await second

    assert refused.value.detail == [{"agent_id": agent.id, "reason": "already_added"}]
