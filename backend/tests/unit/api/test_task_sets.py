import asyncio
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from run_variants import fresh_variant
from studio.api import deps
from studio.api.deps import DEMO_USER
from studio.core.config import get_settings
from studio.database.tables import Role, Run, RunStatus
from studio.main import create_app

# A name other than the seeded terminal-bench-easy-10; a clash would make creation return 409.
EASY = {
    "name": "regression-5",
    "description": "회귀 확인용 5건",
    "dataset": "terminal-bench",
    "dataset_version": "2.0",
    "task_names": [
        "fix-git",
        "fix-ocaml-gc",
        "git-leak-recovery",
        "git-multibranch",
        "hf-model-inference",
    ],
}


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    """creator comes from the session user; demo passes without login as DEMO_USER.

    Only admins write task sets, so the tests make the demo user an admin.
    """
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.ADMIN}))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _create(client: TestClient, **overrides):
    return client.post("/api/task-sets", json=EASY | overrides)


def insert_run(app, task_set_id: str, task_set_name: str | None = None) -> None:
    """One run row pointing at this task set, inserted directly rather than via submission."""

    async def _insert() -> None:
        async with app.state.session_factory() as session:
            session.add(
                Run(
                    run_id=f"run-of-{task_set_id[:8]}",
                    variant=fresh_variant(),
                    agent="agent-prototype",
                    agent_ref="main",
                    model="openrouter/google/gemini-2.5-flash-lite",
                    benchmark="terminal-bench",
                    subset="2.0",
                    status=RunStatus.COMPLETED,
                    resolved=3,
                    done=5,
                    cost_usd=0.4,
                    task_set_id=UUID(task_set_id),
                    task_set_name=task_set_name,
                )
            )
            await session.commit()

    asyncio.run(_insert())


def test_create_then_list_shows_the_task_set():
    with TestClient(create_app()) as client:
        created = _create(client)
        assert created.status_code == 201

        body = created.json()
        assert body["name"] == EASY["name"]
        assert body["task_names"] == EASY["task_names"]
        # Not locked right after creation; locking is a separate request.
        assert body["locked"] is False
        assert body["run_count"] == 0
        assert body["creator"]

        listed = client.get("/api/task-sets").json()
        row = next(row for row in listed if row["id"] == body["id"])
        # The list gives only the size, since one task set can hold hundreds of tasks.
        assert row["task_count"] == len(EASY["task_names"])
        assert "task_names" not in row


def test_show_gives_the_task_names():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        assert client.get(f"/api/task-sets/{id}").json()["task_names"] == EASY["task_names"]


def test_a_task_set_says_whether_its_dataset_takes_a_verifier_model():
    """The run form uses this value to show the grader model field even when the task set's
    dataset has left the registry list."""
    with TestClient(create_app()) as client:
        review = _create(client, name="review-set", dataset="reviewbench").json()
        easy = _create(client).json()

        listed = {row["id"]: row for row in client.get("/api/task-sets").json()}

    assert review["takes_verifier_model"] is True
    assert easy["takes_verifier_model"] is False
    assert listed[review["id"]]["takes_verifier_model"] is True
    assert listed[easy["id"]]["takes_verifier_model"] is False


@pytest.mark.parametrize(
    ("dataset", "version", "takes"),
    [
        ("terminal-bench", "2.0", True),
        ("terminal-bench/terminal-bench-2-1", "sha256:" + "d" * 64, True),
        ("terminal-bench", "1.0", False),
        ("terminal-bench-sample", "2.0", False),
        ("swebench-verified", "1.0", False),
    ],
)
def test_a_task_set_says_whether_its_runs_take_a_reward_check(dataset, version, takes):
    with TestClient(create_app()) as client:
        created = _create(client, dataset=dataset, dataset_version=version).json()

    assert created["takes_reward_check"] is takes


def test_duplicate_name_is_refused():
    """The name is what run records point at and what a contest is judged on; duplicates would
    hide which one ran."""
    with TestClient(create_app()) as client:
        _create(client)

        again = _create(client, task_names=["fix-git"])

        assert again.status_code == 409


def test_task_names_cannot_be_empty():
    """An empty task set cannot run; passing harbor an empty list runs the whole dataset."""
    with TestClient(create_app()) as client:
        assert _create(client, task_names=[]).status_code == 422


def test_edit_replaces_the_task_names():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        edited = client.patch(f"/api/task-sets/{id}", json={"task_names": ["mailman"]})

        assert edited.status_code == 200
        assert edited.json()["task_names"] == ["mailman"]
        assert edited.json()["task_count"] == 1


def test_locking_freezes_the_task_names():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        locked = client.patch(f"/api/task-sets/{id}", json={"locked": True})
        assert locked.status_code == 200
        assert locked.json()["locked"] is True

        refused = client.patch(f"/api/task-sets/{id}", json={"task_names": ["mailman"]})
        assert refused.status_code == 409
        assert client.get(f"/api/task-sets/{id}").json()["task_names"] == EASY["task_names"]


def test_unlocking_is_not_a_request_the_schema_accepts():
    """A way back would let the task set run records point at move again. Reject rather than
    silently ignore the value, so no requester reads it as unlocked."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        assert client.patch(f"/api/task-sets/{id}", json={"locked": False}).status_code == 422

        client.patch(f"/api/task-sets/{id}", json={"locked": True})
        assert client.patch(f"/api/task-sets/{id}", json={"locked": False}).status_code == 422
        assert client.get(f"/api/task-sets/{id}").json()["locked"] is True


def test_renaming_a_draft_changes_the_name():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        renamed = client.patch(f"/api/task-sets/{id}", json={"name": "regression-5-v2"})

        assert renamed.status_code == 200
        assert renamed.json()["name"] == "regression-5-v2"


def test_renaming_onto_a_taken_name_is_refused():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        _create(client, name="regression-6")

        refused = client.patch(f"/api/task-sets/{id}", json={"name": "regression-6"})

        assert refused.status_code == 409
        assert refused.json()["code"] == "task_set_name_taken"


def test_locked_task_set_refuses_a_rename():
    """Run records call this task set by name; renaming it would show past runs under another
    name."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        client.patch(f"/api/task-sets/{id}", json={"locked": True})

        refused = client.patch(f"/api/task-sets/{id}", json={"name": "regression-5-v2"})

        assert refused.status_code == 409
        assert refused.json()["code"] == "task_set_locked"
        assert client.get(f"/api/task-sets/{id}").json()["name"] == EASY["name"]


def test_description_stays_editable_after_locking():
    """A note unrelated to what ran; there is often more to write after a contest ends."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        client.patch(f"/api/task-sets/{id}", json={"locked": True})

        edited = client.patch(f"/api/task-sets/{id}", json={"description": "결선에 쓴 집합"})

        assert edited.status_code == 200
        assert edited.json()["description"] == "결선에 쓴 집합"


def test_new_task_sets_are_not_archived():
    with TestClient(create_app()) as client:
        created = _create(client).json()
        assert created["archived"] is False

        listed = client.get("/api/task-sets").json()
        assert next(row for row in listed if row["id"] == created["id"])["archived"] is False


def test_locked_task_set_can_be_archived_and_brought_back():
    """It only hides the set from the experiment definition list without changing what ran, so it
    is exempt from the lock."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        client.patch(f"/api/task-sets/{id}", json={"locked": True})

        archived = client.patch(f"/api/task-sets/{id}", json={"archived": True})
        assert archived.status_code == 200
        assert archived.json()["archived"] is True

        back = client.patch(f"/api/task-sets/{id}", json={"archived": False})
        assert back.status_code == 200
        assert back.json()["archived"] is False


def test_new_task_sets_are_published_unless_asked_otherwise():
    with TestClient(create_app()) as client:
        published = _create(client).json()
        hidden = _create(client, name="regression-hidden", published=False).json()

    assert published["published"] is True
    assert hidden["published"] is False


def test_a_hidden_task_set_is_only_seen_by_admins(monkeypatch):
    """For users outside the list, the task set is missing from the list and has no detail."""
    with TestClient(create_app()) as client:
        shown = _create(client).json()["id"]
        hidden = _create(client, name="regression-hidden", published=False).json()["id"]
        admin_ids = {row["id"] for row in client.get("/api/task-sets").json()}

        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        user_ids = {row["id"] for row in client.get("/api/task-sets").json()}
        user_show = client.get(f"/api/task-sets/{hidden}")

    assert {shown, hidden} <= admin_ids
    assert shown in user_ids
    assert hidden not in user_ids
    assert user_show.status_code == 404


def test_a_locked_task_set_can_be_hidden_and_published_again():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        client.patch(f"/api/task-sets/{id}", json={"locked": True})

        hidden = client.patch(f"/api/task-sets/{id}", json={"published": False})
        shown = client.patch(f"/api/task-sets/{id}", json={"published": True})

    assert hidden.status_code == 200
    assert hidden.json()["published"] is False
    assert shown.json()["published"] is True


def test_the_list_carries_the_experiments_its_runs_belong_to():
    with TestClient(create_app()) as client:
        used = _create(client).json()["id"]
        unused = _create(client, name="regression-unused").json()["id"]
        insert_run(client.app, used)

        listed = {row["id"]: row for row in client.get("/api/task-sets").json()}
        shown = client.get(f"/api/task-sets/{used}").json()

    [experiment] = listed[used]["experiments"]
    assert experiment["name"].startswith("시험-")
    assert shown["experiments"] == [experiment]
    assert listed[unused]["experiments"] == []


def test_delete_removes_an_unreferenced_task_set():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        assert client.delete(f"/api/task-sets/{id}").status_code == 204
        assert client.get(f"/api/task-sets/{id}").status_code == 404


def test_delete_leaves_the_runs_with_their_tasks_and_the_set_name():
    """Deleted even when runs point at it; runs lose only the reference and show the set by name
    and task list."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        insert_run(client.app, id, EASY["name"])

        deleted = client.delete(f"/api/task-sets/{id}")
        gone = client.get(f"/api/task-sets/{id}")
        [run] = [
            row for row in client.get("/api/runs").json() if row["run_id"].startswith("run-of")
        ]

    assert (deleted.status_code, gone.status_code) == (204, 404)
    assert (run["task_set_id"], run["task_set_name"]) == (None, EASY["name"])


def test_archiving_hides_the_set_and_unarchiving_keeps_it_hidden():
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]

        archived = client.patch(f"/api/task-sets/{id}", json={"archived": True}).json()
        refused = client.patch(f"/api/task-sets/{id}", json={"published": True})
        back = client.patch(f"/api/task-sets/{id}", json={"archived": False}).json()
        shown = client.patch(f"/api/task-sets/{id}", json={"published": True}).json()

    assert (archived["archived"], archived["published"]) == (True, False)
    assert refused.status_code == 409
    assert (
        refused.json()["message"]
        == "An archived taskset cannot be published. Unarchive it, then publish."
    )
    assert (back["archived"], back["published"]) == (False, False)
    assert shown["published"] is True


def test_a_set_with_a_run_keeps_its_name_and_tasks():
    """A task set referenced by runs is locked: name and tasks are fixed, description and
    visibility can change."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        client.patch(f"/api/task-sets/{id}", json={"locked": True})
        insert_run(client.app, id, EASY["name"])

        renamed = client.patch(f"/api/task-sets/{id}", json={"name": "regression-9"})
        described = client.patch(
            f"/api/task-sets/{id}", json={"description": "고정", "published": False}
        )

    assert renamed.status_code == 409
    assert described.status_code == 200


def test_task_sets_require_sign_in_outside_the_demo_fallback(monkeypatch):
    # Without sqlite there is no demo bypass (deps._demo_is_allowed).
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(create_app()) as client:
        missing = "00000000-0000-0000-0000-000000000000"
        assert client.get("/api/task-sets").status_code == 401
        assert client.post("/api/task-sets", json=EASY).status_code == 401
        assert client.patch(f"/api/task-sets/{missing}", json={"locked": True}).status_code == 401
        assert client.delete(f"/api/task-sets/{missing}").status_code == 401


def test_writes_are_refused_outside_the_admin_list(monkeypatch):
    """Users outside the list cannot create, edit or delete task sets through the API either."""
    with TestClient(create_app()) as client:
        id = _create(client).json()["id"]
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)

        responses = [
            _create(client, name="regression-6"),
            client.patch(f"/api/task-sets/{id}", json={"description": "x"}),
            client.delete(f"/api/task-sets/{id}"),
        ]
        kept = client.get(f"/api/task-sets/{id}")

    assert [response.status_code for response in responses] == [403, 403, 403]
    assert responses[0].json()["message"] == deps.DATASET_ADMIN_ONLY
    assert kept.json()["description"] == EASY["description"]


def test_unknown_task_set_is_not_found():
    with TestClient(create_app()) as client:
        missing = "00000000-0000-0000-0000-000000000000"

        assert client.get(f"/api/task-sets/{missing}").status_code == 404
        assert client.patch(f"/api/task-sets/{missing}", json={"locked": True}).status_code == 404
        assert client.delete(f"/api/task-sets/{missing}").status_code == 404
