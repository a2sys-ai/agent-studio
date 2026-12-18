import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from run_variants import fresh_variant
from studio.api import deps
from studio.api.deps import DEMO_USER
from studio.core.config import get_settings
from studio.database.tables import Role, Run, RunStatus
from studio.main import create_app
from studio.models.compare import CompareGroupInput
from studio.models.compare_report import CompareReportUpdate
from studio.services import compare_reports

URL = "/api/insights/compare-reports"


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    """The creator comes from the session user; demo passes as DEMO_USER without a login."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    # Viewers cannot save reports.
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.MEMBER}))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def insert_runs(app, *specs: tuple[str, list[str]], batch_id: UUID | None = None) -> list[str]:
    """Insert one finished Run per (agent_ref, tags), bypassing the submission path.

    A group of several Runs must share a `batch_id`, as the compare API requires.
    """
    ids = [uuid4() for _ in specs]

    async def _insert() -> None:
        async with app.state.session_factory() as session:
            for id, (agent_ref, tags) in zip(ids, specs, strict=True):
                session.add(
                    Run(
                        id=id,
                        variant=fresh_variant(),
                        run_id=f"run-{id.hex[:8]}",
                        agent="agent-prototype",
                        agent_ref=agent_ref,
                        tags=tags,
                        batch_id=batch_id,
                        model="openrouter/google/gemini-2.5-flash-lite",
                        benchmark="terminal-bench",
                        subset="2.0",
                        status=RunStatus.COMPLETED,
                        resolved=3,
                        done=5,
                        cost_usd=0.4,
                    )
                )
            await session.commit()

    asyncio.run(_insert())
    return [str(id) for id in ids]


def _payload(client: TestClient, base: list[str], new: list[str], **overrides) -> dict:
    """The report is saved in the experiment of the first Run of the first group."""
    groups = overrides.get("groups") or [{"run_ids": base}]
    return {
        "experiment_id": experiment_of(client, groups[0]["run_ids"][0]),
        "title": "프롬프트 개정 효과",
        "question": "새 시스템 프롬프트가 성공률을 올리는가",
        "primary_metric": "success_rate",
        "groups": [
            {"name": "baseline", "run_ids": base},
            {"name": "new-prompt", "run_ids": new},
        ],
        "base_group": 0,
        "description": "## 메모\n재채점 전 결과다.",
    } | overrides


def _two_groups(app) -> tuple[list[str], list[str]]:
    base = insert_runs(app, ("main", ["nightly"]), ("main", []), batch_id=uuid4())
    return base, insert_runs(app, ("prompt-v2", ["nightly"]))


def test_create_then_show_returns_the_saved_report():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)

        created = client.post(URL, json=_payload(client, base, new))

        assert created.status_code == 201
        body = created.json()
        assert body["title"] == "프롬프트 개정 효과"
        assert body["groups"] == [
            {"name": "baseline", "run_ids": base},
            {"name": "new-prompt", "run_ids": new},
        ]
        assert body["base_group"] == 0
        assert body["creator"]
        assert body["updated_at"] == body["created_at"]
        assert client.get(f"{URL}/{body['id']}").json() == body


def experiment_of(client: TestClient, run_id: str) -> str:
    return client.get(f"/api/runs/{run_id}").json()["experiment_id"]


def test_a_report_stays_in_the_experiment_it_was_saved_in():
    """A baseline from another experiment, even after an edit, does not move the report."""
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        saved_in = experiment_of(client, base[0])
        assert experiment_of(client, new[0]) != saved_in

        created = client.post(URL, json=_payload(client, base, new, base_group=1)).json()
        (extra,) = insert_runs(client.app, ("prompt-v3", []))
        groups = [{"name": "v3", "run_ids": [extra]}, {"name": "new-prompt", "run_ids": new}]
        edited = client.patch(f"{URL}/{created['id']}", json={"groups": groups, "base_group": 0})

        assert created["experiment_id"] == saved_in
        assert edited.json()["experiment_id"] == saved_in
        listed = client.get(URL, params={"experiment_id": saved_in}).json()
        assert [row["id"] for row in listed] == [created["id"]]


def test_list_holds_only_the_reports_of_the_experiment():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        mine = client.post(URL, json=_payload(client, base, new)).json()["id"]
        theirs = client.post(URL, json=_payload(client, new, base)).json()["id"]

        listed = client.get(URL, params={"experiment_id": experiment_of(client, base[0])})

        assert [row["id"] for row in listed.json()] == [mine]
        assert theirs != mine
        assert listed.json()[0]["groups"][0]["run_ids"] == base


def test_list_puts_the_most_recently_saved_first():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        params = {"experiment_id": experiment_of(client, base[0])}
        older = client.post(URL, json=_payload(client, base, new, title="older")).json()["id"]
        newer = client.post(URL, json=_payload(client, base, new, title="newer")).json()["id"]

        assert [row["id"] for row in client.get(URL, params=params).json()] == [newer, older]

        client.patch(f"{URL}/{older}", json={"title": "older, edited"})

        assert [row["id"] for row in client.get(URL, params=params).json()] == [older, newer]


def test_create_without_a_baseline():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)

        created = client.post(URL, json=_payload(client, base, new, base_group=None))

        assert created.status_code == 201
        assert created.json()["base_group"] is None


def test_create_refuses_an_unknown_experiment():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        payload = _payload(client, base, new) | {"experiment_id": str(uuid4())}

        assert client.post(URL, json=payload).status_code == 404


def test_edit_clears_the_baseline_only_when_sent_as_null():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        id = client.post(URL, json=_payload(client, base, new, base_group=1)).json()["id"]

        kept = client.patch(f"{URL}/{id}", json={"title": "제목만"}).json()
        cleared = client.patch(f"{URL}/{id}", json={"base_group": None}).json()

        assert kept["base_group"] == 1
        assert cleared["base_group"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": ""},
        {"primary_metric": "accuracy"},
        {"base_group": 2},
        {"base_group": -1},
    ],
)
def test_create_refuses_an_invalid_report(overrides):
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)

        assert client.post(URL, json=_payload(client, base, new, **overrides)).status_code == 422


def test_create_refuses_a_single_group():
    with TestClient(create_app()) as client:
        base, _ = _two_groups(client.app)
        payload = _payload(client, base, [], groups=[{"name": "baseline", "run_ids": base}])

        assert client.post(URL, json=payload).status_code == 422


def test_create_refuses_a_run_in_two_groups():
    """Nothing the compare API would refuse on reopening gets saved."""
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)

        assert client.post(URL, json=_payload(client, base, base[:1] + new)).status_code == 422


@pytest.mark.parametrize("batches", [(None, None), ("one", "other")])
def test_create_refuses_a_group_the_compare_api_refuses(batches):
    """The compare API returns 422 for such a group, so the report would fail on every open."""
    with TestClient(create_app()) as client:
        ids = {name: uuid4() for name in batches if name}
        mixed = [insert_runs(client.app, ("main", []), batch_id=ids.get(b))[0] for b in batches]
        _, new = _two_groups(client.app)

        assert client.post(URL, json=_payload(client, mixed, new)).status_code == 422


def test_create_refuses_a_group_of_two_conditions():
    with TestClient(create_app()) as client:
        mixed = insert_runs(client.app, ("main", []), ("prompt-v2", []), batch_id=uuid4())
        _, new = _two_groups(client.app)

        assert client.post(URL, json=_payload(client, mixed, new)).status_code == 422


def test_create_refuses_an_unknown_run():
    with TestClient(create_app()) as client:
        base, _ = _two_groups(client.app)

        assert client.post(URL, json=_payload(client, base, [str(uuid4())])).status_code == 404


def test_edit_changes_the_given_fields_and_the_edit_time():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        created = client.post(URL, json=_payload(client, base, new)).json()

        edited = client.patch(
            f"{URL}/{created['id']}",
            json={"title": "개정 효과 (재채점 후)", "primary_metric": "cost_usd", "base_group": 1},
        )

        assert edited.status_code == 200
        body = edited.json()
        assert body["title"] == "개정 효과 (재채점 후)"
        assert body["primary_metric"] == "cost_usd"
        assert body["base_group"] == 1
        assert body["question"] == created["question"]
        assert body["groups"] == created["groups"]
        assert body["created_at"] == created["created_at"]
        assert body["updated_at"] > created["updated_at"]


def test_edit_replaces_the_groups():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        (extra,) = insert_runs(client.app, ("prompt-v3", []))
        id = client.post(URL, json=_payload(client, base, new)).json()["id"]
        groups = [
            {"name": "baseline", "run_ids": base},
            {"name": "new-prompt", "run_ids": new},
            {"name": "v3", "run_ids": [extra]},
        ]

        edited = client.patch(f"{URL}/{id}", json={"groups": groups, "base_group": 2})

        assert edited.status_code == 200
        assert edited.json()["groups"] == groups
        assert edited.json()["base_group"] == 2


def test_edit_refuses_groups_that_drop_the_baseline():
    """Dropping groups alone could leave the saved baseline index out of range."""
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        (extra,) = insert_runs(client.app, ("prompt-v3", []))
        payload = _payload(client, base, new)
        payload["groups"].append({"name": "v3", "run_ids": [extra]})
        id = client.post(URL, json=payload | {"base_group": 2}).json()["id"]

        refused = client.patch(f"{URL}/{id}", json={"groups": payload["groups"][:2]})

        assert refused.status_code == 422
        assert client.get(f"{URL}/{id}").json()["base_group"] == 2


def test_edit_refuses_a_run_in_two_groups():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        created = client.post(URL, json=_payload(client, base, new)).json()
        groups = [{"name": "baseline", "run_ids": base}, {"name": "x", "run_ids": base[:1] + new}]

        refused = client.patch(f"{URL}/{created['id']}", json={"groups": groups})

        assert refused.status_code == 422
        assert client.get(f"{URL}/{created['id']}").json()["groups"] == created["groups"]


def test_edit_refuses_a_group_the_compare_api_refuses():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        id = client.post(URL, json=_payload(client, base, new)).json()["id"]
        groups = [{"name": "baseline", "run_ids": base}, {"name": "x", "run_ids": new}]
        groups[1]["run_ids"] = new + insert_runs(client.app, ("prompt-v2", []))

        assert client.patch(f"{URL}/{id}", json={"groups": groups}).status_code == 422
        assert client.get(f"{URL}/{id}").json()["groups"][1]["name"] == "new-prompt"


def test_edit_refuses_an_unknown_run():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        id = client.post(URL, json=_payload(client, base, new)).json()["id"]
        groups = [{"name": "baseline", "run_ids": base}, {"name": "x", "run_ids": [str(uuid4())]}]

        assert client.patch(f"{URL}/{id}", json={"groups": groups}).status_code == 404


def test_delete_removes_the_report():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        id = client.post(URL, json=_payload(client, base, new)).json()["id"]

        assert client.delete(f"{URL}/{id}").status_code == 204

        assert client.get(f"{URL}/{id}").status_code == 404
        params = {"experiment_id": experiment_of(client, base[0])}
        assert id not in [row["id"] for row in client.get(URL, params=params).json()]


@pytest.mark.parametrize("method", ["get", "patch", "delete"])
def test_unknown_report_is_not_found(method):
    with TestClient(create_app()) as client:
        kwargs = {"json": {"title": "x"}} if method == "patch" else {}

        response = getattr(client, method)(f"{URL}/{uuid4()}", **kwargs)

        assert response.status_code == 404


def test_overlapping_edits_keep_the_baseline_inside_the_groups(monkeypatch):
    """Another edit moves the baseline while this one checks its groups; sqlite ignores FOR UPDATE.

    The saved groups and baseline still stay a pair that one edit checked.
    """
    with TestClient(create_app()) as client:
        runs = insert_runs(client.app, ("main", []), ("prompt-v2", []), ("prompt-v3", []))
        groups = [{"name": f"g{i}", "run_ids": [run]} for i, run in enumerate(runs)]
        id = client.post(URL, json=_payload(client, [], [], groups=groups, base_group=0)).json()[
            "id"
        ]
        factory = client.app.state.session_factory
        check_groups = compare_reports._check_groups

        me = deps.DEMO_USER

        async def check_after_another_edit(session, viewer, payload_groups) -> None:
            async with factory() as other:
                await compare_reports.update(other, me, UUID(id), CompareReportUpdate(base_group=2))
                await other.commit()
            await check_groups(session, viewer, payload_groups)

        monkeypatch.setattr(compare_reports, "_check_groups", check_after_another_edit)

        async def shrink() -> None:
            async with factory() as session:
                fewer = [CompareGroupInput.model_validate(group) for group in groups[:2]]
                await compare_reports.update(
                    session, me, UUID(id), CompareReportUpdate(groups=fewer)
                )
                await session.commit()

        asyncio.run(shrink())

        saved = client.get(f"{URL}/{id}").json()
        assert len(saved["groups"]) == 2
        assert saved["base_group"] == 0


def test_the_task_filter_is_saved_and_edited():
    with TestClient(create_app()) as client:
        base, new = _two_groups(client.app)
        created = client.post(URL, json=_payload(client, base, new)).json()
        edited = client.patch(f"{URL}/{created['id']}", json={"task_filter": "repeats"}).json()

        assert created["task_filter"] == "runs"
        assert edited["task_filter"] == "repeats"
        assert client.patch(f"{URL}/{created['id']}", json={"task_filter": "x"}).status_code == 422
