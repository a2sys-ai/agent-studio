import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from studio.database.base import build_session_factory
from studio.database.tables import Agent, Experiment, ExperimentAgent, RunVariant


def _experiment(**overrides) -> Experiment:
    return Experiment(**{"name": "example-rsi", "owner": "user@example.com"} | overrides)


def _agent(**overrides) -> Agent:
    values = {
        "name": "rsi-coder",
        "runtime": "example-agent",
        "repo": "example-org/rsi-coder",
        "branch": "main",
        "creator": "User",
    }
    return Agent(**values | overrides)


async def test_experiment_names_differ_ignoring_case(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_experiment())
        session.add(_experiment(name="EXAMPLE-RSI"))

        with pytest.raises(IntegrityError):
            await session.commit()


async def test_agent_names_are_unique(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add_all([_agent(), _agent(repo="example-org/other")])

        with pytest.raises(IntegrityError):
            await session.commit()


async def test_the_same_settings_make_two_agents_under_two_names(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add_all([_agent(), _agent(name="again")])
        await session.commit()


async def test_an_experiment_links_an_agent_once(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        experiment, agent = _experiment(), _agent()
        session.add_all([experiment, agent])
        await session.flush()
        session.add(ExperimentAgent(experiment_id=experiment.id, agent_id=agent.id))
        await session.flush()
        session.add(ExperimentAgent(experiment_id=experiment.id, agent_id=agent.id))

        with pytest.raises(IntegrityError):
            await session.flush()


async def test_variant_belongs_to_an_experiment(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        experiment = _experiment()
        variant = RunVariant(experiment=experiment)
        session.add(variant)
        await session.commit()

    assert variant.experiment_id == experiment.id


async def test_new_experiment_is_public(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_experiment())
        await session.commit()
        stored = await session.scalar(text("select visibility from experiments"))

    assert stored == "public"
