from sqlalchemy import func, select

from studio.database.base import build_session_factory
from studio.database.tables import (
    Agent,
    Experiment,
    ExperimentAgent,
    InstallMark,
    Role,
    TaskSet,
    User,
)
from studio.models.auth import SignedInUser
from studio.services.experiments import delete_experiment
from studio.services.install_sample import (
    SAMPLE_AGENT_NAME,
    SAMPLE_EXPERIMENT_NAME,
    SAMPLE_TASK_SET_NAME,
    create_install_sample,
)
from studio.services.runs import RUNTIMES

ADMIN = "admin@example.com"


async def _count(session, table) -> int:
    return await session.scalar(select(func.count()).select_from(table))


async def _counts(session) -> tuple[int, int, int]:
    return (
        await _count(session, Experiment),
        await _count(session, Agent),
        await _count(session, TaskSet),
    )


async def _create(engine, email: str = ADMIN) -> None:
    async with build_session_factory(engine)() as session:
        await create_install_sample(session, email)
        await session.commit()


async def test_an_empty_database_gets_one_experiment_with_one_agent_and_one_task_set(
    sqlite_schema,
):
    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (1, 1, 1)
        experiment = await session.scalar(select(Experiment))
        agent = await session.scalar(select(Agent))
        link = await session.scalar(select(ExperimentAgent))
        assert experiment.name == SAMPLE_EXPERIMENT_NAME
        assert (link.experiment_id, link.agent_id) == (experiment.id, agent.id)
        assert link.archived_at is None


async def test_the_given_admin_owns_the_experiment(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(User(email=ADMIN, name="Ada", role=Role.ADMIN))
        await session.commit()

    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        experiment = await session.scalar(select(Experiment))
        agent = await session.scalar(select(Agent))
        assert experiment.owner == ADMIN
        assert (agent.creator, agent.creator_email) == ("Ada", ADMIN)


async def test_the_agent_runs_without_a_repo(sqlite_schema):
    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        agent = await session.scalar(select(Agent))
    assert agent.name == SAMPLE_AGENT_NAME
    assert RUNTIMES[agent.runtime].requires_repo is False
    assert (agent.repo, agent.branch, agent.package_dir, agent.entry_file) == ("", "", "", "")


async def test_the_task_set_holds_one_task_that_declares_an_image(sqlite_schema):
    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        task_set = await session.scalar(select(TaskSet))
    assert task_set.name == SAMPLE_TASK_SET_NAME
    # terminal-bench 2.0's fix-git declares `docker_image = "alexgshaw/fix-git:20251031"`.
    assert (task_set.dataset, task_set.dataset_version, task_set.task_names) == (
        "terminal-bench",
        "2.0",
        ["fix-git"],
    )


async def test_running_it_again_creates_nothing_more(sqlite_schema):
    await _create(sqlite_schema)
    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (1, 1, 1)
        assert await _count(session, ExperimentAgent) == 1


async def test_a_deleted_sample_does_not_come_back(sqlite_schema):
    await _create(sqlite_schema)
    admin = SignedInUser(email=ADMIN, name="admin", role=Role.ADMIN)
    async with build_session_factory(sqlite_schema)() as session:
        experiment = await session.scalar(select(Experiment))
        await delete_experiment(session, admin, experiment.id)
        task_set = await session.scalar(select(TaskSet))
        await session.delete(task_set)
        await session.commit()

    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (0, 0, 0)


async def test_a_taken_name_skips_the_sample_without_failing(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(TaskSet(name=SAMPLE_TASK_SET_NAME, dataset="d", creator="someone"))
        await session.commit()

    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (0, 0, 1)
        assert await session.get(InstallMark, "sample") is not None


async def test_an_installation_that_already_has_an_admin_gets_no_sample(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(User(email="first@example.com", name="first", role=Role.ADMIN))
        session.add(User(email=ADMIN, name="admin", role=Role.ADMIN))
        await session.commit()

    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (0, 0, 0)
        assert await session.get(InstallMark, "sample") is not None


async def test_a_member_does_not_count_as_an_earlier_admin(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(User(email="member@example.com", name="member", role=Role.MEMBER))
        await session.commit()

    await _create(sqlite_schema)

    async with build_session_factory(sqlite_schema)() as session:
        assert await _counts(session) == (1, 1, 1)
