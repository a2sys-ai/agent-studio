import asyncio
import itertools
from datetime import datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from run_variants import new_variant_id
from studio.api import deps
from studio.api.agents import get_github_client
from studio.api.deps import DEMO_USER
from studio.core.config import DEMO_USER_EMAIL, get_settings
from studio.database.tables import Agent, Role, Run, RunKind, RunStatus, RunVariant
from studio.main import create_app
from studio.models.agent import DEFAULT_RUNTIME
from studio.providers.github import GitHubClient
from studio.services import agents as agents_service
from studio.services.runs import RUNTIMES

REPO = "example-org/mini-swe-agent"

# A full 40-character sha outside the recent commit list.
OFF_LIST_SHA = "a1b2c3d4" * 5

COMMITS = [
    {
        "sha": "3f9a1c2aaaa",
        "commit": {
            "message": "loop-until-done 스텝 상한 조정",
            "committer": {"date": "2026-08-01T10:20:00Z"},
        },
    },
    {
        "sha": "b21d7e4bbbb",
        "commit": {
            "message": "summarize threshold 를 120k 로",
            "committer": {"date": "2026-07-29T02:40:00Z"},
        },
    },
]


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    """demo passes without login as DEMO_USER, since a registration's creator comes from the
    session; authentication itself is covered by the auth tests."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    # A viewer cannot create or edit Experiments, so the writing tests run as a member.
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.MEMBER}))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _github_handler(request: httpx.Request) -> httpx.Response:
    """A GitHub where only REPO's main and exp/compaction exist."""
    path = request.url.path
    if path == f"/repos/{REPO}/branches":
        return httpx.Response(200, json=[{"name": "main"}, {"name": "exp/compaction"}])
    if path in (f"/repos/{REPO}/branches/main", f"/repos/{REPO}/branches/exp/compaction"):
        return httpx.Response(200, json={"name": path.rsplit("/", 1)[-1]})
    if path == f"/repos/{REPO}/commits":
        return httpx.Response(200, json=COMMITS)
    return httpx.Response(404, json={"message": "Not Found"})


def _app(handler=_github_handler):
    app = create_app()

    async def stub():
        async with GitHubClient(token=None, transport=httpx.MockTransport(handler)) as github:
            yield github

    app.dependency_overrides[get_github_client] = stub
    return app


def _demo_experiment(client: TestClient) -> str:
    """The one experiment the seed adds; registration happens within an experiment."""
    return client.get("/api/experiments").json()[0]["id"]


def _url(client: TestClient, path: str = "", *, experiment: str | None = None) -> str:
    return f"/api/experiments/{experiment or _demo_experiment(client)}/agents{path}"


# Names are unique across all experiments, so each test uses a new one; tests about the name
# itself pass it directly.
_names = itertools.count(1)


def _register(client: TestClient, experiment: str | None = None, **overrides) -> httpx.Response:
    payload = {
        "name": f"swe-baseline-{next(_names)}",
        "repo": REPO,
        "branch": "main",
        "description": "기준선",
        "runtime": "deepseek-harness",
    }
    return client.post(_url(client, experiment=experiment), json=payload | overrides)


def _new_experiment(client: TestClient, name: str = "router-lab") -> str:
    return client.post("/api/experiments", json={"name": name}).json()["id"]


def test_register_into_a_missing_experiment_is_not_found():
    with TestClient(_app()) as client:
        response = _register(client, "00000000-0000-4000-8000-000000000000")

    assert response.status_code == 404


def test_the_same_settings_register_twice_under_different_names():
    """Settings (runtime, repo, branch, package_dir, entry_file) do not tell agents apart; the name
    does."""
    settings = {"package_dir": "python", "entry_file": "run.py"}
    with TestClient(_app()) as client:
        first = _register(client, name="swe-a", **settings)
        second = _register(client, name="swe-b", **settings)

    assert (first.status_code, second.status_code) == (201, 201)
    assert first.json()["id"] != second.json()["id"]


def test_a_runtime_without_repo_registers_twice_under_different_names():
    runtime = next(name for name, r in RUNTIMES.items() if not r.requires_repo)
    with TestClient(_app()) as client:
        first = _register(client, runtime=runtime, repo="", branch="")
        again = _register(client, runtime=runtime, repo="", branch="")

    assert (first.status_code, again.status_code) == (201, 201)


def test_register_refuses_a_name_that_is_taken():
    """Names are unique across all experiments, including other experiments."""
    with TestClient(_app()) as client:
        assert _register(client, name="swe-baseline").status_code == 201
        response = _register(
            client, _new_experiment(client), name="swe-baseline", branch="exp/compaction"
        )

    assert response.status_code == 409
    assert response.json()["message"] == agents_service.DUPLICATE_NAME


@pytest.mark.parametrize(
    "name",
    ["Swe-Baseline", "swe baseline", "기준선", "-swe", "swe-", "swe_baseline", "a" * 51, ""],
)
def test_register_refuses_a_name_that_is_not_a_slug(name):
    with TestClient(_app()) as client:
        response = _register(client, name=name)

    assert response.status_code == 422


def test_renaming_to_a_taken_name_is_refused():
    with TestClient(_app()) as client:
        _register(client, name="taken")
        agent_id = _register(client, branch="exp/compaction").json()["id"]

        response = client.patch(_url(client, f"/{agent_id}"), json={"name": "taken"})

    assert response.status_code == 409


def test_list_shows_only_the_agents_of_that_experiment():
    with TestClient(_app()) as client:
        other = _new_experiment(client)
        mine = _register(client, other).json()["id"]
        listed = client.get(_url(client, experiment=other)).json()

    assert [agent["id"] for agent in listed] == [mine]


def test_one_agent_in_two_experiments_is_one_row_listed_in_both():
    """Two links still mean one agent; a name edited in one experiment shows in the other."""
    with TestClient(_app()) as client:
        demo, other = _demo_experiment(client), _new_experiment(client)
        agent_id = _register(client, demo).json()["id"]

        added = client.post(_url(client, f"/{agent_id}", experiment=other))
        client.patch(_url(client, f"/{agent_id}", experiment=demo), json={"name": "renamed"})
        lists = [client.get(_url(client, experiment=exp)).json() for exp in (demo, other)]

        async def _rows():
            async with client.app.state.session_factory() as session:
                return await session.scalar(
                    select(func.count()).select_from(Agent).where(Agent.id == UUID(agent_id))
                )

        rows = asyncio.run(_rows())

    assert added.status_code == 201, added.text
    assert added.json()["experiment_id"] == other
    assert rows == 1
    for listed in lists:
        [mine] = [agent for agent in listed if agent["id"] == agent_id]
        assert mine["name"] == "renamed"


def test_adding_an_agent_already_in_the_experiment_is_409():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        response = client.post(_url(client, f"/{agent_id}"))

    assert response.status_code == 409
    assert response.json()["message"] == agents_service.ALREADY_ADDED


def test_adding_an_unknown_agent_is_404():
    with TestClient(_app()) as client:
        response = client.post(_url(client, "/00000000-0000-0000-0000-000000000000"))

    assert response.status_code == 404


def test_register_then_list_shows_the_agent():
    with TestClient(_app()) as client:
        created = _register(client, name="swe-baseline")
        assert created.status_code == 201

        body = created.json()
        assert body["name"] == "swe-baseline"
        assert body["repo"] == REPO
        assert body["branch"] == "main"
        # The server fills the session user, the fixed user of the demo environment.
        assert body["creator"] == "Demo"
        # The run count is the number of runs pointing at this Agent.
        assert body["run_count"] == 0

        listed = client.get(_url(client))
        assert listed.status_code == 200
        assert body["id"] in [agent["id"] for agent in listed.json()]


def test_list_carries_the_registrant_email_and_null_when_unrecorded():
    with TestClient(_app()) as client:
        recorded = _register(client).json()["id"]
        unrecorded = _register(client).json()["id"]

        async def _forget():
            async with client.app.state.session_factory() as session:
                await session.execute(
                    update(Agent).where(Agent.id == UUID(unrecorded)).values(creator_email=None)
                )
                await session.commit()

        asyncio.run(_forget())
        listed = {agent["id"]: agent for agent in client.get(_url(client)).json()}

    assert listed[recorded]["creator_email"] == DEMO_USER_EMAIL
    assert listed[unrecorded]["creator_email"] is None


def test_package_dir_round_trips_and_defaults_to_the_repo_root():
    """In a monorepo the repo root is not what gets installed, so that location is taken at
    registration."""
    with TestClient(_app()) as client:
        created = _register(client, package_dir="python")
        assert created.json()["package_dir"] == "python"

        # Repos whose root is the package leave it empty.
        plain = _register(client, branch="exp/compaction")
        assert plain.json()["package_dir"] == ""


def test_package_dir_that_climbs_out_of_the_repo_is_rejected():
    """This value goes as is into the GitHub contents API URL path and the Job's install
    location."""
    with TestClient(_app()) as client:
        assert _register(client, package_dir="../other").status_code == 422
        assert _register(client, package_dir="python/../..").status_code == 422
        # A leading slash is outside the repo too; joining with `PurePosixPath` would keep it.
        assert _register(client, package_dir="/etc").status_code == 422

        agent_id = _register(client, package_dir="python").json()["id"]
        climbing = client.patch(_url(client, f"/{agent_id}"), json={"package_dir": ".."})
        assert climbing.status_code == 422
        # Two dots inside a name are part of the name, not a segment.
        named = client.patch(_url(client, f"/{agent_id}"), json={"package_dir": "a..b"})
        assert named.status_code == 200


def test_entry_file_round_trips_and_defaults_to_the_adapter_fallback():
    """An Agent without an entry file name keeps an empty value and gets the adapter's default."""
    with TestClient(_app()) as client:
        created = _register(client, entry_file="run.py")
        assert created.json()["entry_file"] == "run.py"

        plain = _register(client, branch="exp/compaction")
        assert plain.json()["entry_file"] == ""


def test_entry_file_can_be_edited_and_cleared():
    """After registration the file name must be changeable or resettable to the default."""
    with TestClient(_app()) as client:
        agent_id = _register(client, entry_file="run.py").json()["id"]

        patched = client.patch(_url(client, f"/{agent_id}"), json={"entry_file": "app.py"})
        assert patched.status_code == 200
        assert patched.json()["entry_file"] == "app.py"

        cleared = client.patch(_url(client, f"/{agent_id}"), json={"entry_file": ""})
        assert cleared.json()["entry_file"] == ""
        assert client.get(_url(client, f"/{agent_id}")).json()["entry_file"] == ""


def test_labels_round_trip():
    with TestClient(_app()) as client:
        created = _register(client, labels=["baseline", "swe"])
        assert created.status_code == 201
        assert created.json()["labels"] == ["baseline", "swe"]

        # Registering without labels gives an empty list.
        plain = _register(client, branch="exp/compaction")
        assert plain.json()["labels"] == []


def test_register_requires_sign_in_outside_ephemeral_envs(monkeypatch):
    """local and demo (sqlite) pass as the demo user, so point at a real DB to see the rejection.
    The request is cut off with 401 before it uses a session, so it never reaches the DB."""
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = _register(client, "00000000-0000-4000-8000-000000000000")

    assert response.status_code == 401
    assert response.json()["code"] == "sign_in_required"


def test_commits_require_sign_in_outside_ephemeral_envs(monkeypatch):
    """For this route, `CurrentUser` in `load_linked_agent` is the only login check, so even an
    unknown id must be cut off with 401 before reading the DB."""
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()
    base = f"/api/experiments/{uuid4()}/agents/{uuid4()}"

    with TestClient(_app()) as client:
        response = client.get(f"{base}/commits")

    assert response.status_code == 401
    assert response.json()["code"] == "sign_in_required"


def test_register_rejects_a_missing_repo_or_branch():
    with TestClient(_app()) as client:
        response = _register(client, repo="example-org/none")

    assert response.status_code == 422
    assert response.json()["code"] == "repo_or_branch_not_found"


def test_register_defaults_to_the_runtime_that_predates_the_column():
    """A form unaware of this field must still register with the same execution path as before;
    it was the only path before `agents.runtime` existed, and the migration fills existing rows
    with it."""
    with TestClient(_app()) as client:
        response = client.post(_url(client), json={"name": f"swe-baseline-{next(_names)}"})
        assert response.json()["runtime"] == DEFAULT_RUNTIME


def test_register_refuses_a_runtime_the_deployment_does_not_run():
    """The column is a string, so without this check any name would be stored and submitting with
    that row would blow up the table lookup with 500. The list of values is `RUNTIMES` in
    `services/runs.py`."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="claude-code")

    assert response.status_code == 422
    assert response.json()["code"] == "repo_not_applicable"


def test_register_takes_a_builtin_runtime_without_a_repo():
    """Agents inside harbor have no repo to clone; requiring the pair would leave no way to
    register."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="terminus-2", repo="", branch="")

    assert response.status_code == 201
    body = response.json()
    assert body["runtime"] == "terminus-2"
    assert (body["repo"], body["branch"]) == ("", "")


def test_register_refuses_a_repo_on_a_runtime_that_never_clones_one():
    """Accepting it would keep it on screen but unused in runs, so the run would read as having
    run that repo."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="mini-swe-agent")

    assert response.status_code == 422
    assert response.json()["code"] == "repo_not_applicable"


def test_register_refuses_a_repo_runtime_without_the_pair():
    """For runtimes fetched from a repo, that pair is both the identity and the clone address."""
    with TestClient(_app()) as client:
        response = _register(client, repo="", branch="")

    assert response.status_code == 422
    assert response.json()["code"] == "repo_required"


def test_register_refuses_a_repo_layout_on_a_runtime_that_clones_nothing():
    """Submission does not put these two values in that runtime's kwargs; accepting them would
    leave them only on screen and read as the path that runs."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="terminus-2", repo="", branch="", package_dir="python")

    assert response.status_code == 422
    assert response.json()["code"] == "repo_not_applicable"


def test_editing_a_repo_layout_into_a_runtime_that_clones_nothing_is_refused():
    """If edits could set values registration rejects, the check would be bypassed."""
    with TestClient(_app()) as client:
        agent = _register(client, runtime="terminus-2", repo="", branch="").json()

        response = client.patch(_url(client, f"/{agent['id']}"), json={"entry_file": "main.py"})

    assert response.status_code == 422
    assert response.json()["code"] == "repo_not_applicable"


def test_editing_a_runtime_that_clones_nothing_accepts_the_empty_layout_fields():
    """The edit form draws both fields for that runtime's Agents too and sends the stored empty
    strings as is; if the check above blocked that, edits of only the name or description would
    all be 422."""
    with TestClient(_app()) as client:
        agent = _register(client, runtime="terminus-2", repo="", branch="").json()

        response = client.patch(
            _url(client, f"/{agent['id']}"),
            json={"name": "new-name", "package_dir": "", "entry_file": ""},
        )

    assert response.status_code == 200
    assert response.json()["name"] == "new-name"


def test_a_builtin_runtime_is_registered_without_asking_github():
    """Checking existence for a registration without a repo would send an empty value to GitHub
    and be rejected with 422."""
    asked: list[str] = []

    def watching(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return _github_handler(request)

    with TestClient(_app(watching)) as client:
        assert _register(client, runtime="terminus-2", repo="", branch="").status_code == 201

    assert asked == []


def test_a_builtin_runtime_has_no_commit_history():
    """That runtime's version axis is not a commit. Asking GitHub about an empty repo returns 404,
    making no history and a broken lookup look the same on screen."""
    with TestClient(_app()) as client:
        agent = _register(client, runtime="terminus-2", repo="", branch="").json()

        response = client.get(_url(client, f"/{agent['id']}/commits"))

    assert response.status_code == 200
    assert response.json() == []


def test_register_maps_a_github_outage_to_502():
    def broken(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    with TestClient(_app(broken)) as client:
        response = _register(client)

    assert response.status_code == 502
    assert response.json()["code"] == "github_unavailable"


def test_list_puts_the_latest_registration_first():
    with TestClient(_app()) as client:
        _register(client, name="first", branch="main")
        _register(client, name="second", branch="exp/compaction")

        names = [agent["name"] for agent in client.get(_url(client)).json()]

    # Seed rows go in first at startup, so they come after the two just registered.
    assert names[:2] == ["second", "first"]


def test_description_can_be_edited():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        patched = client.patch(_url(client, f"/{agent_id}"), json={"description": "고친 설명"})
        assert patched.status_code == 200
        assert patched.json()["description"] == "고친 설명"

        fetched = client.get(_url(client, f"/{agent_id}"))
        assert fetched.json()["description"] == "고친 설명"


def test_labels_can_be_edited_without_touching_description():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        patched = client.patch(_url(client, f"/{agent_id}"), json={"labels": ["swe"]})

        assert patched.status_code == 200
        assert patched.json()["labels"] == ["swe"]
        # Only labels were sent, so the description is unchanged.
        assert patched.json()["description"] == "기준선"


def test_package_dir_can_be_edited_without_changing_the_identity():
    """The only way to fix a path entered wrongly at registration; it must not become a new
    Agent."""
    with TestClient(_app()) as client:
        created = _register(client, package_dir="wrong-dir").json()

        patched = client.patch(
            _url(client, f"/{created['id']}"), json={"package_dir": "hello-agent"}
        )

        assert patched.status_code == 200
        assert patched.json()["package_dir"] == "hello-agent"
        # id and (repo, branch) stay the same so run history does not split.
        assert patched.json()["id"] == created["id"]
        assert (patched.json()["repo"], patched.json()["branch"]) == (created["repo"], "main")
        assert client.get(_url(client, f"/{created['id']}")).json()["package_dir"] == "hello-agent"


def test_package_dir_can_be_cleared_back_to_the_repo_root():
    """An empty string means the repo root, not "unchanged"; only None means unchanged."""
    with TestClient(_app()) as client:
        agent_id = _register(client, package_dir="python").json()["id"]

        patched = client.patch(_url(client, f"/{agent_id}"), json={"package_dir": ""})

        assert patched.status_code == 200
        assert patched.json()["package_dir"] == ""


def test_name_can_be_edited_without_touching_the_other_fields():
    with TestClient(_app()) as client:
        agent_id = _register(client, package_dir="python").json()["id"]

        patched = client.patch(_url(client, f"/{agent_id}"), json={"name": "hello-agent"})

        assert patched.status_code == 200
        assert patched.json()["name"] == "hello-agent"
        # Only the name was sent, so the rest is unchanged.
        assert patched.json()["package_dir"] == "python"
        assert patched.json()["description"] == "기준선"


def test_an_unknown_agent_is_404():
    with TestClient(_app()) as client:
        response = client.get(_url(client, "/00000000-0000-0000-0000-000000000000"))

    assert response.status_code == 404


def test_commits_come_from_github():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(_url(client, f"/{agent_id}/commits"))

    assert response.status_code == 200
    shas = [commit["sha"] for commit in response.json()]
    assert shas == ["3f9a1c2aaaa", "b21d7e4bbbb"]


def test_commits_page_reads_older_commits_from_github():
    """Older commits… in Add runs reads the page after the recent list."""
    pages = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/repos/{REPO}/commits":
            pages.append(request.url.params.get("page"))
        return _github_handler(request)

    with TestClient(_app(handler)) as client:
        agent_id = _register(client).json()["id"]

        first = client.get(_url(client, f"/{agent_id}/commits"))
        older = client.get(_url(client, f"/{agent_id}/commits"), params={"page": 2})
        zero = client.get(_url(client, f"/{agent_id}/commits"), params={"page": 0})

    assert first.status_code == older.status_code == 200
    assert pages == ["1", "2"]
    assert zero.status_code == 422


def _include_handler(*, behind_by: int, listed=None):
    """A GitHub answering both the commit list and compare; compare's base is `OFF_LIST_SHA`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/repos/{REPO}/commits":
            return httpx.Response(200, json=COMMITS if listed is None else listed)
        if "/compare/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "behind_by": behind_by,
                    "base_commit": {
                        "sha": OFF_LIST_SHA,
                        "commit": {
                            "message": "summarize threshold 를 60k 로",
                            "committer": {"date": "2026-06-02T04:10:00Z"},
                        },
                    },
                },
            )
        return _github_handler(request)

    return handler


def test_include_appends_a_commit_older_than_the_listed_page():
    """Where the rerun form asks to add the original commit; the list holds only the latest 20."""
    with TestClient(_app(_include_handler(behind_by=0))) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(
            _url(client, f"/{agent_id}/commits"), params={"include": OFF_LIST_SHA}
        )

    assert response.status_code == 200
    shas = [commit["sha"] for commit in response.json()]
    assert shas == ["3f9a1c2aaaa", "b21d7e4bbbb", OFF_LIST_SHA]


def test_include_leaves_out_a_commit_off_the_registered_branch():
    """Not adding it is the answer; the form sees it missing and says that commit cannot be
    chosen."""
    with TestClient(_app(_include_handler(behind_by=1))) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(
            _url(client, f"/{agent_id}/commits"), params={"include": OFF_LIST_SHA}
        )

    assert response.status_code == 200
    shas = [commit["sha"] for commit in response.json()]
    assert shas == ["3f9a1c2aaaa", "b21d7e4bbbb"]


def test_include_of_a_commit_github_does_not_know_leaves_the_list_intact():
    """Turning compare's 404 into the list's 404 would block the whole select because of one
    include."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(
            _url(client, f"/{agent_id}/commits"), params={"include": OFF_LIST_SHA}
        )

    assert response.status_code == 200
    assert len(response.json()) == 2


def test_include_lookup_failing_takes_the_whole_list_to_502():
    """A broken lookup does not mean outside the branch; returning 200 without it would make the
    form say so."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" in request.url.path:
            return httpx.Response(500, json={"message": "boom"})
        return _include_handler(behind_by=0)(request)

    with TestClient(_app(handler)) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(
            _url(client, f"/{agent_id}/commits"), params={"include": OFF_LIST_SHA}
        )

    assert response.status_code == 502
    assert response.json()["code"] == "github_unavailable"


def test_include_of_a_listed_commit_does_not_ask_github_twice():
    listed = [{**COMMITS[0], "sha": OFF_LIST_SHA}]
    compares = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" in request.url.path:
            compares.append(str(request.url))
        return _include_handler(behind_by=0, listed=listed)(request)

    with TestClient(_app(handler)) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(
            _url(client, f"/{agent_id}/commits"), params={"include": OFF_LIST_SHA}
        )

    assert [commit["sha"] for commit in response.json()] == [OFF_LIST_SHA]
    assert compares == []


def test_include_that_is_not_a_full_sha_leaves_the_list_intact():
    """History loaded from a manifest has 7-character shas; rejecting them would cost that run's
    rerun form the whole list."""
    compares = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" in request.url.path:
            compares.append(str(request.url))
        return _github_handler(request)

    with TestClient(_app(handler)) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(_url(client, f"/{agent_id}/commits"), params={"include": "3f9a1c2"})

    assert response.status_code == 200
    assert len(response.json()) == 2
    # Commits cannot be asked about with a value that is not 40 characters; a short sha can match
    # several commits in one repo.
    assert compares == []


def test_branches_fill_the_register_form():
    with TestClient(_app()) as client:
        response = client.get("/api/github/branches", params={"repo": REPO})

    assert response.status_code == 200
    assert response.json() == ["main", "exp/compaction"]


def test_branches_for_a_missing_repo_are_422():
    with TestClient(_app()) as client:
        response = client.get("/api/github/branches", params={"repo": "example-org/none"})

    assert response.status_code == 422
    assert response.json()["code"] == "repo_or_branch_not_found"


def test_commits_fill_the_deploy_form_before_an_agent_exists():
    with TestClient(_app()) as client:
        response = client.get("/api/github/commits", params={"repo": REPO, "branch": "main"})

    assert response.status_code == 200
    assert [row["sha"] for row in response.json()] == ["3f9a1c2aaaa", "b21d7e4bbbb"]


def test_commits_for_a_missing_repo_are_422():
    with TestClient(_app()) as client:
        response = client.get(
            "/api/github/commits", params={"repo": "example-org/none", "branch": "main"}
        )

    assert response.status_code == 422
    assert response.json()["code"] == "repo_or_branch_not_found"


def test_agent_runs_are_empty_for_a_freshly_registered_agent():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        response = client.get(_url(client, f"/{agent_id}/runs"))

    assert response.status_code == 200
    assert response.json() == []


def _insert_run(
    app,
    run_id: str,
    agent_id: str,
    status: RunStatus = RunStatus.COMPLETED,
    *,
    experiment: str | None = None,
    kind: RunKind = RunKind.BENCHMARK,
) -> None:
    """One finished run row. POST /api/runs is the submission path and cannot create such rows.

    Without `experiment`, it goes into the first experiment the agent was linked to.
    """

    async def _insert() -> None:
        async with app.state.session_factory() as session:
            if experiment is None:
                variant_id = await new_variant_id(session, agent_id)
            else:
                variant = RunVariant(experiment_id=UUID(experiment))
                session.add(variant)
                await session.flush()
                variant_id = variant.id
            session.add(
                Run(
                    run_id=run_id,
                    kind=kind,
                    variant_id=variant_id,
                    agent_id=UUID(agent_id),
                    agent="swe-baseline",
                    agent_ref="main",
                    model="m",
                    benchmark="b",
                    subset="all",
                    status=status,
                    resolved=1,
                    done=2,
                    cost_usd=0.0,
                    started_at=datetime(2026, 8, 5, 9, 0),
                    finished_at=datetime(2026, 8, 5, 9, 30),
                )
            )
            await session.commit()

    asyncio.run(_insert())


def test_agent_runs_only_return_runs_pointing_at_that_agent():
    with TestClient(_app()) as client:
        mine = _register(client).json()["id"]
        other = _register(client, branch="exp/compaction").json()["id"]

        _insert_run(client.app, "20260805T090000__swe-baseline__m__b-all__cafe0001", mine)
        # Same name and branch but a different agent_id means someone else's run.
        _insert_run(client.app, "run-other", other)

        listed = client.get(_url(client, f"/{mine}/runs")).json()

    assert [run["run_id"] for run in listed] == [
        "20260805T090000__swe-baseline__m__b-all__cafe0001"
    ]


def test_agent_cards_count_the_runs_that_point_at_them():
    """The card's "run count", counted only by agent_id, not name or branch."""
    with TestClient(_app()) as client:
        registered = _register(client).json()
        mine = registered["id"]
        other = _register(client, branch="exp/compaction").json()["id"]
        # A just-registered Agent is still 0, and write responses must carry that value too.
        assert registered["run_count"] == 0

        _insert_run(client.app, "run-mine-1", mine)
        _insert_run(client.app, "run-mine-2", mine)
        _insert_run(client.app, "run-other", other)

        listed = {agent["id"]: agent["run_count"] for agent in client.get(_url(client)).json()}
        detail = client.get(_url(client, f"/{mine}")).json()

    assert listed[mine] == 2
    assert listed[other] == 1
    assert detail["run_count"] == 2


def test_agent_runs_for_a_missing_agent_are_404():
    with TestClient(_app()) as client:
        response = client.get(_url(client, "/00000000-0000-0000-0000-000000000000/runs"))

    assert response.status_code == 404


def test_an_agent_without_runs_is_deleted():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]

        assert client.delete(_url(client, f"/{agent_id}")).status_code == 204

        assert client.get(_url(client, f"/{agent_id}")).status_code == 404
        assert agent_id not in [agent["id"] for agent in client.get(_url(client)).json()]


def test_an_agent_with_runs_is_archived_instead_of_deleted():
    """Run history reads this row's name, so it is not deleted (agent_name in tables/run.py)."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, "run-archived-1", agent_id)

        assert client.delete(_url(client, f"/{agent_id}")).status_code == 204

        detail = client.get(_url(client, f"/{agent_id}"))
        assert detail.status_code == 200
        assert detail.json()["archived_at"] is not None
        # Run history is unchanged.
        assert [run["run_id"] for run in client.get(_url(client, f"/{agent_id}/runs")).json()] == [
            "run-archived-1"
        ]


def test_archived_agents_leave_the_default_list_and_fill_the_archived_one():
    with TestClient(_app()) as client:
        archived = _register(client).json()["id"]
        active = _register(client, branch="exp/compaction").json()["id"]
        _insert_run(client.app, "run-archived-2", archived)

        client.delete(_url(client, f"/{archived}"))

        listed = [agent["id"] for agent in client.get(_url(client)).json()]
        assert archived not in listed
        assert active in listed
        assert [
            agent["id"] for agent in client.get(_url(client), params={"archived": True}).json()
        ] == [archived]


def test_adding_an_agent_whose_link_is_archived_points_at_restore():
    """An archived link keeps its place too; restoring is the only way back."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, "run-archived-3", agent_id)
        client.delete(_url(client, f"/{agent_id}"))

        response = client.post(_url(client, f"/{agent_id}"))

    assert response.status_code == 409
    assert response.json()["message"] == agents_service.ARCHIVED_IN_EXPERIMENT


def _link(client: TestClient, experiment: str, *agent_ids: str) -> httpx.Response:
    return client.post(
        f"/api/experiments/{experiment}/agent-links", json={"agent_ids": list(agent_ids)}
    )


def test_two_existing_agents_are_linked_at_once():
    with TestClient(_app()) as client:
        first = _register(client).json()["id"]
        second = _register(client, branch="exp/compaction").json()["id"]
        other = _new_experiment(client)

        response = _link(client, other, first, second)
        listed = {agent["id"] for agent in client.get(_url(client, experiment=other)).json()}

    assert response.status_code == 201, response.text
    assert [agent["id"] for agent in response.json()] == [first, second]
    assert listed == {first, second}


def test_one_refused_agent_links_none_of_them():
    with TestClient(_app()) as client:
        demo, other = _demo_experiment(client), _new_experiment(client)
        linked = _register(client, other).json()["id"]
        fresh = _register(client, demo, branch="exp/compaction").json()["id"]

        response = _link(client, other, fresh, linked)
        listed = [agent["id"] for agent in client.get(_url(client, experiment=other)).json()]

    assert response.status_code == 409
    assert response.json()["detail"] == [{"agent_id": linked, "reason": "already_added"}]
    assert response.json()["message"] == agents_service.ALREADY_ADDED
    assert listed == [linked]


def test_link_refusals_name_every_refused_agent_and_its_reason():
    with TestClient(_app()) as client:
        demo = _demo_experiment(client)
        archived = _register(client, demo).json()["id"]
        _insert_run(client.app, "run-archived-7", archived, experiment=demo)
        client.delete(_url(client, f"/{archived}", experiment=demo))
        gone = "00000000-0000-4000-8000-000000000000"

        response = _link(client, demo, archived, gone)

    assert response.status_code == 409
    assert response.json()["message"] == agents_service.SOME_AGENTS_REFUSED
    assert response.json()["detail"] == [
        {"agent_id": archived, "reason": "archived"},
        {"agent_id": gone, "reason": "not_found"},
    ]


def test_linking_only_missing_agents_is_404():
    with TestClient(_app()) as client:
        gone = "00000000-0000-4000-8000-000000000000"
        response = _link(client, _demo_experiment(client), gone)

    assert response.status_code == 404
    assert response.json()["detail"] == [{"agent_id": gone, "reason": "not_found"}]


def test_linking_nothing_is_422():
    with TestClient(_app()) as client:
        response = _link(client, _demo_experiment(client))

    assert response.status_code == 422


def test_shared_agents_list_every_link_with_its_runs_and_archive():
    with TestClient(_app()) as client:
        demo = _demo_experiment(client)
        other = _new_experiment(client, "shared-lab")
        agent_id = _register(client, demo, name="zz-shared").json()["id"]
        _link(client, other, agent_id)
        _insert_run(client.app, "run-shared-1", agent_id, experiment=demo)
        _insert_run(client.app, "run-shared-2", agent_id, experiment=demo)
        # Only benchmarks count, as in the agent detail's Runs field.
        _insert_run(client.app, "run-shared-fork", agent_id, experiment=demo, kind=RunKind.FORK)
        _insert_run(client.app, "run-shared-3", agent_id, experiment=other)
        client.delete(_url(client, f"/{agent_id}", experiment=other))

        shared = client.get("/api/agents").json()
        demo_name = client.get(f"/api/experiments/{demo}").json()["name"]

    [mine] = [agent for agent in shared if agent["id"] == agent_id]
    assert mine["name"] == "zz-shared"
    assert [
        (link["experiment_id"], link["experiment_name"], link["run_count"])
        for link in mine["links"]
    ] == [(demo, demo_name, 2), (other, "shared-lab", 1)]
    assert mine["links"][0]["archived_at"] is None
    assert mine["links"][1]["archived_at"] is not None
    assert [agent["name"] for agent in shared] == sorted(agent["name"] for agent in shared)


def test_archiving_in_one_experiment_leaves_the_other_link_active():
    with TestClient(_app()) as client:
        demo, other = _demo_experiment(client), _new_experiment(client)
        agent_id = _register(client, demo).json()["id"]
        client.post(_url(client, f"/{agent_id}", experiment=other))
        _insert_run(client.app, "run-archived-6", agent_id, experiment=demo)

        client.delete(_url(client, f"/{agent_id}", experiment=demo))

        here = client.get(_url(client, f"/{agent_id}", experiment=demo)).json()
        there = client.get(_url(client, f"/{agent_id}", experiment=other)).json()

    assert here["archived_at"] is not None
    assert there["archived_at"] is None


def test_deleting_an_archived_agent_again_keeps_the_first_archived_at():
    """When it stepped back is the value shown on screen; pressing again must not move it to
    today."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, "run-archived-5", agent_id)
        client.delete(_url(client, f"/{agent_id}"))
        first = client.get(_url(client, f"/{agent_id}")).json()["archived_at"]

        assert client.delete(_url(client, f"/{agent_id}")).status_code == 204

        assert client.get(_url(client, f"/{agent_id}")).json()["archived_at"] == first


def test_restore_brings_the_agent_back_to_the_list():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, "run-archived-4", agent_id)
        client.delete(_url(client, f"/{agent_id}"))

        restored = client.post(_url(client, f"/{agent_id}/restore"))

        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None
        assert agent_id in [agent["id"] for agent in client.get(_url(client)).json()]


def test_force_delete_takes_the_runs_with_it():
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        other = _register(client, branch="exp/compaction").json()["id"]
        _insert_run(client.app, "run-forced-1", agent_id)
        _insert_run(client.app, "run-kept-1", other)

        forced = client.delete(_url(client, f"/{agent_id}"), params={"force": True})

        assert forced.status_code == 204
        assert client.get(_url(client, f"/{agent_id}")).status_code == 404
        # Other agents' runs are untouched.
        assert [run["run_id"] for run in client.get(_url(client, f"/{other}/runs")).json()] == [
            "run-kept-1"
        ]


def test_force_delete_in_one_experiment_keeps_the_runs_of_the_other():
    """Forced deletion removes only that experiment's runs; other experiments' history and links
    remain."""
    with TestClient(_app()) as client:
        demo, other = _demo_experiment(client), _new_experiment(client)
        agent_id = _register(client, demo).json()["id"]
        client.post(_url(client, f"/{agent_id}", experiment=other))
        _insert_run(client.app, "run-forced-here", agent_id, experiment=demo)
        _insert_run(client.app, "run-kept-there", agent_id, experiment=other)

        forced = client.delete(
            _url(client, f"/{agent_id}", experiment=demo), params={"force": True}
        )

        gone = client.get(_url(client, f"/{agent_id}", experiment=demo))
        kept = client.get(_url(client, f"/{agent_id}/runs", experiment=other)).json()
        card = client.get(_url(client, f"/{agent_id}", experiment=other)).json()

    assert forced.status_code == 204
    assert gone.status_code == 404
    assert [run["run_id"] for run in kept] == ["run-kept-there"]
    assert card["run_count"] == 1


def test_removing_the_last_link_deletes_the_agent_and_frees_its_name():
    """An agent with no links or runs left is deleted; keeping it would let an unused agent hold
    the name."""
    with TestClient(_app()) as client:
        demo, other = _demo_experiment(client), _new_experiment(client)
        unused = _register(client, demo, name="unused").json()["id"]
        shared = _register(client, demo, name="shared", branch="exp/compaction").json()["id"]
        client.post(_url(client, f"/{shared}", experiment=other))

        client.delete(_url(client, f"/{unused}", experiment=demo))
        client.delete(_url(client, f"/{shared}", experiment=demo))
        # It stays while another experiment uses it.
        still = client.get(_url(client, f"/{shared}", experiment=other))
        client.delete(_url(client, f"/{shared}", experiment=other))

        async def _left():
            async with client.app.state.session_factory() as session:
                ids = {UUID(unused), UUID(shared)}
                return set(await session.scalars(select(Agent.id).where(Agent.id.in_(ids))))

        left = asyncio.run(_left())
        again = [_register(client, demo, name=name).status_code for name in ("unused", "shared")]

    assert still.status_code == 200
    assert left == set()
    assert again == [201, 201]


def test_force_delete_of_the_last_link_deletes_the_agent():
    with TestClient(_app()) as client:
        agent_id = _register(client, name="forced").json()["id"]
        _insert_run(client.app, "run-forced-3", agent_id)

        client.delete(_url(client, f"/{agent_id}"), params={"force": True})

        again = _register(client, name="forced")

    assert again.status_code == 201


def test_force_delete_drops_the_run_variants_it_empties():
    """No Run group is left without repeats."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, "run-forced-2", agent_id)
        variant = client.get(_url(client, f"/{agent_id}/runs")).json()[0]["variant_id"]

        client.delete(_url(client, f"/{agent_id}"), params={"force": True})

        async def _variant():
            async with client.app.state.session_factory() as session:
                return await session.get(RunVariant, UUID(variant))

        left = asyncio.run(_variant())

    assert left is None


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING])
def test_force_delete_is_refused_while_a_run_has_not_finished(status):
    """Deleting does not stop the Job, which keeps burning credits; stopping the run is the way to
    halt it."""
    with TestClient(_app()) as client:
        agent_id = _register(client).json()["id"]
        _insert_run(client.app, f"run-unfinished-{status.value}", agent_id, status)

        response = client.delete(_url(client, f"/{agent_id}"), params={"force": True})

    assert response.status_code == 409
    assert response.json()["code"] == "agent_has_unfinished_runs"


def test_deleting_a_missing_agent_is_404():
    with TestClient(_app()) as client:
        response = client.delete(_url(client, "/00000000-0000-0000-0000-000000000000"))

    assert response.status_code == 404


def test_runtimes_lists_every_runtime_the_deployment_runs():
    with TestClient(_app()) as client:
        response = client.get("/api/runtimes")

    assert response.status_code == 200
    assert {row["name"] for row in response.json()} == set(RUNTIMES)


def test_runtimes_says_which_ones_need_a_repo():
    """The registration form's repo and branch fields and the submission form's commit picker
    depend on this value."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["pi"]["requires_repo"] is True
    assert rows["deepseek-harness"]["requires_repo"] is True
    assert rows["terminus-2"]["requires_repo"] is False


def test_runtimes_says_which_ones_let_the_form_pick_an_entry_file():
    """For pi, the repo's `package.json` and conventional directories decide what to call. Showing
    that field would keep what the registrant wrote on screen without it ever reaching the run."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["deepseek-harness"]["takes_entry_file"] is True
    assert rows["pi"]["takes_entry_file"] is False


def test_runtimes_says_which_ones_take_a_version():
    """The submission form's version input and whether it can submit depend on this one value. If
    it came false the field would disappear, and the server would reject that versionless
    submission with `VERSION_REQUIRED`."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["mini-swe-agent"]["takes_version"] is True
    assert rows["openhands"]["takes_version"] is True
    # Rows fetched from a repo have one version axis, the commit; opening both would leave history
    # unable to tell which is the run's version.
    assert rows["terminus-2"]["takes_version"] is False


def test_runtimes_says_which_ones_fill_an_empty_version_with_the_latest():
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["claude-code"]["resolves_latest_version"] is True
    assert rows["mini-swe-agent"]["resolves_latest_version"] is True
    assert rows["prime-agent"]["resolves_latest_version"] is False


def test_runtimes_says_which_ones_leave_spans_behind():
    """The empty trace state depends on this value; guiding collection for a runtime with nothing
    to record would be wrong.

    It is not the same as `agent_sdk_env`, because there are two recording paths: spans uploaded by
    the agent SDK, and the Job pod plugin moving the dump harbor leaves (`harbor/spans.py`).
    Everything except `DEFAULT_RUNTIME` and `openhands-sdk` and `deepseek-harness`, whose dump the
    repo writes without a promise, takes the latter path, and those rows do not read `AGENT_TRACE`.
    """
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    leaving = sorted(name for name, row in rows.items() if row["collects_trace"])
    assert leaving == sorted(
        [
            "mini-swe-agent",
            "openhands",
            "pi",
            "terminus-2",
            "automationbench-parity-agent",
            "browsecomp-plus-parity-agent",
            "claude-code",
            "codex",
            "hermes",
            "openclaw",
            "prime-agent",
            "acp",
        ]
    )


def test_runtimes_promise_spans_for_pi_because_harbor_writes_its_dump():
    """`pi` promises it even though it is fetched from a repo; what decides is who writes the dump,
    not the source.

    Upstream `Pi.run` tees the output of `pi --print --mode json` to `agent/pi.txt`, and our adapter
    does not override that command (`harbor/agents/pi_package_agent.py`). The registered repo adds
    only the pi package, so that file is left regardless of the repo.
    """
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["pi"]["collects_trace"] is True
    assert RUNTIMES["pi"].spans_from_dump == "harbor"
    assert RUNTIMES["pi"].requires_repo is True


def test_runtimes_do_not_promise_spans_when_the_repo_writes_the_dump():
    """The Job pod tries to move the dump of `openhands-sdk` and `deepseek-harness` but does not
    promise it.

    The registered repo, not harbor, writes that dump. Even if the contract asks for that shape, the
    repo keeps it, and drawing a span-waiting empty state for runs that did not would mislead. Spans
    from repos that kept it upload as usual; this value only decides the text when there are 0
    spans.
    """
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert rows["openhands-sdk"]["collects_trace"] is False
    assert RUNTIMES["openhands-sdk"].spans_from_dump == "repo"
    assert rows["deepseek-harness"]["collects_trace"] is False
    assert RUNTIMES["deepseek-harness"].spans_from_dump == "repo"


def test_no_runtime_takes_both_span_paths():
    """`agent_sdk_env` and `spans_from_dump` are mutually exclusive.

    A row with both true would record that run's spans twice: those the agent SDK sent and those the
    Job pod moved from the dump pile up in the same place under the same trace id, and the lookup
    sums every llm span of that trace, doubling tokens and cost. That mismatch shows only in the
    screen's numbers after the run ends, so unless caught where the table is edited it reaches
    deployment.
    """
    both = [name for name, row in RUNTIMES.items() if row.agent_sdk_env and row.spans_from_dump]

    assert both == []
    # The moving rows have only two sources. A third value would make `collects_trace` return
    # false without knowing it, so that row would silently lose the promise.
    sources = {row.spans_from_dump for row in RUNTIMES.values()}
    assert sources <= {None, "harbor", "repo"}


def test_no_runtime_swaps_the_model_prefix_without_an_address_to_send():
    """Rows that change the prefix must also have the address name.

    `_model_name` looks at `gateway_model_prefix` and `_base_url_env` at `model_base_url_env`. A row
    with the two out of step would change only the prefix to `litellm_proxy` without sending the
    address, so the provider's key would go to whatever endpoint litellm falls back to, and the
    failure would show only inside the Job pod. An empty prefix that only strips the slug also
    counts as changing: without an address, the receiver sends the stripped name to its own default
    endpoint.

    The rows with a prefix today happen to have both filled, but nothing pins the pair, so it is
    checked here.
    """
    swapped = [
        name
        for name, row in RUNTIMES.items()
        if row.gateway_model_prefix is not None and not row.model_base_url_env
    ]

    assert swapped == []


def test_runtimes_says_which_ones_take_a_log_level():
    """The submission form shows the log verbosity field by this value. If the screen copied the
    table, a field the server accepts but the screen never shows would surface only when someone
    clicks through."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    # Must be the same rows `_check_log_level_axis` rejects by; otherwise submitting a field the
    # screen showed would be 422.
    assert [name for name, row in rows.items() if row["takes_log_level"]] == []


def test_runtimes_says_which_ones_take_config_specs():
    """The submission form shows the `-c` list field by this value. Must be the same rows
    `_check_config_specs_axis` rejects by; otherwise submitting a field the screen showed would be
    422."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert [name for name, row in rows.items() if row["takes_config_specs"]] == [
        "mini-swe-agent",
        "browsecomp-plus-parity-agent",
    ]


def test_runtimes_list_the_options_each_one_takes():
    """The submission form draws option fields from this list. It must come from the same table
    `_check_agent_options` accepts by; otherwise submitting a field the screen showed would be
    422."""
    with TestClient(_app()) as client:
        rows = {row["name"]: row for row in client.get("/api/runtimes").json()}

    assert {name: [o["name"] for o in row["options"]] for name, row in rows.items()} == {
        name: [option.name for option in runtime.options] for name, runtime in RUNTIMES.items()
    }
    effort = next(o for o in rows["codex"]["options"] if o["name"] == "reasoning_effort")
    assert effort == {
        "name": "reasoning_effort",
        "type": "string",
        "choices": ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
        "since": "0.2.0",
        "until": None,
        "value_since": {"minimal": "0.23.0", "none": "0.58.0", "xhigh": "0.59.0", "max": "0.143.0"},
        "numeric": False,
        "via_litellm": False,
        "checked_by": "source",
        "default": None,
    }
    assert rows["codex"]["options_checked_version"] == "0.171.0"
    assert [o["name"] for o in rows["terminus-2"]["options"] if o["via_litellm"]] == [
        "reasoning_effort",
        "temperature",
    ]


def test_register_refuses_an_entry_file_on_a_runtime_that_reads_the_repo():
    """The pi adapter has nowhere to read that argument. Passing it raises nothing, since `**kwargs`
    in the constructor chain swallows it, so unless rejected here the registrant's file would read
    as the one that runs."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="pi", entry_file="agent.js")

    assert response.status_code == 422
    assert response.json()["code"] == "entry_file_not_applicable"


def test_editing_an_entry_file_into_a_runtime_that_reads_the_repo_is_refused():
    """If edits could set values registration rejects, the check would be bypassed."""
    with TestClient(_app()) as client:
        agent = _register(client, runtime="pi").json()
        response = client.patch(_url(client, f"/{agent['id']}"), json={"entry_file": "agent.js"})

    assert response.status_code == 422
    assert response.json()["code"] == "entry_file_not_applicable"


def test_a_pi_agent_registers_with_the_repo_pair_and_no_entry_file():
    """pi also fetches its build from a GitHub repo, so the pair is required and only the entry
    file is left empty."""
    with TestClient(_app()) as client:
        response = _register(client, runtime="pi", entry_file="")

    assert response.status_code == 201
    body = response.json()
    assert (body["runtime"], body["repo"], body["branch"]) == ("pi", REPO, "main")
    assert body["entry_file"] == ""


def test_commits_release_the_connection_before_reaching_github():
    """Holding the connection while waiting on GitHub after reading the agent would let these
    requests, one per agent on the experiment screen, hold the whole pool and queue every DB
    request on the pod."""
    checked_out = []
    pool = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/repos/{REPO}/commits":
            checked_out.append(pool["engine"].checkedout())
        return _github_handler(request)

    with TestClient(_app(handler)) as client:
        pool["engine"] = client.app.state.engine.pool
        agent_id = _register(client).json()["id"]

        assert client.get(_url(client, f"/{agent_id}/commits")).status_code == 200

    assert checked_out and set(checked_out) == {0}
