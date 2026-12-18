from sqlalchemy import delete, select

from studio import main
from studio.core.config import DEMO_USER_EMAIL
from studio.database.tables import Experiment, InstallMark, User
from studio.services.install_sample import SAMPLE_EXPERIMENT_NAME, create_dev_sample

from .helpers import EMAIL, login, new_client, run_on_database

OTHER_EMAIL = "second@example.com"


async def _sample_owners(session) -> list[str]:
    rows = await session.scalars(
        select(Experiment.owner).where(Experiment.name == SAMPLE_EXPERIMENT_NAME)
    )
    return list(rows)


def _delete_sample(client) -> None:
    login(client)
    sample = next(
        e for e in client.get("/api/experiments").json() if e["name"] == SAMPLE_EXPERIMENT_NAME
    )
    assert client.delete(f"/api/experiments/{sample['id']}").status_code == 204


def _delete_task_sets(client) -> None:
    for task_set in client.get("/api/task-sets").json():
        assert client.delete(f"/api/task-sets/{task_set['id']}").status_code == 204


def test_creating_the_initial_admin_creates_the_sample_it_owns(initial_admin):
    with new_client() as client:
        assert login(client).status_code == 200
        names = [e["name"] for e in client.get("/api/experiments").json()]

    assert SAMPLE_EXPERIMENT_NAME in names
    assert run_on_database(_sample_owners) == [EMAIL]


def test_the_initial_admin_owns_the_sample_of_a_local_database_too(initial_admin, monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)

    with new_client():
        pass

    assert run_on_database(_sample_owners) == [EMAIL]


def test_a_local_database_without_an_initial_admin_gives_the_sample_to_the_demo_user(monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)

    with new_client():
        pass

    assert run_on_database(_sample_owners) == [DEMO_USER_EMAIL]


def test_a_server_without_an_initial_admin_has_no_sample():
    with new_client():
        pass

    assert run_on_database(_sample_owners) == []


def test_a_restart_keeps_one_sample(initial_admin):
    with new_client():
        pass
    with new_client():
        pass

    assert run_on_database(_sample_owners) == [EMAIL]


def test_a_deleted_sample_does_not_come_back_on_restart(initial_admin):
    with new_client() as client:
        _delete_sample(client)
    with new_client():
        pass

    assert run_on_database(_sample_owners) == []


def test_an_admin_created_after_the_first_one_was_deleted_gets_no_sample(initial_admin):
    async def delete_admin(session):
        await session.delete(await session.scalar(select(User).where(User.email == EMAIL)))

    with new_client() as client:
        _delete_sample(client)
        _delete_task_sets(client)
    run_on_database(delete_admin)
    initial_admin(email=OTHER_EMAIL)
    with new_client():
        pass

    assert run_on_database(_sample_owners) == []


def test_an_upgraded_installation_with_an_admin_gets_no_sample_for_a_new_admin(initial_admin):
    """An installation from before the sample has an admin and no mark."""

    async def forget_the_sample(session):
        await session.execute(delete(InstallMark))

    with new_client() as client:
        _delete_sample(client)
        _delete_task_sets(client)
    run_on_database(forget_the_sample)
    initial_admin(email=OTHER_EMAIL)
    with new_client():
        pass

    assert run_on_database(_sample_owners) == []
