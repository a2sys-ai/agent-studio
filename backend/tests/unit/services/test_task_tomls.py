import asyncio
import json
import os
import subprocess
import time
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from studio.core.config import get_settings
from studio.core.errors import ValidationFailed
from studio.database.base import build_session_factory
from studio.database.tables import DatasetPublication, TaskToml
from studio.providers.github import GitHubClient, GitHubError, read_commit_files, sparse_checkout
from studio.providers.harbor.registry import Dataset, HarborRegistryClient, Task
from studio.services import runs, task_tomls
from studio.services.task_tomls import (
    TaskTomlSync,
    network_restricted_in_house,
    stored_task_tomls,
)

REPO_DATASETS_REPO = "example-org/harbor-datasets"
DATASET = "swebench-verified-no-network"
UPSTREAM_REPO = "laude-institute/terminal-bench-2"
TOMLS = {
    "agent-off": '[agent]\nnetwork_mode = "no-network"\ntimeout_sec = 3000\n',
    "legacy-off": "[agent]\ntimeout_sec = 3000\n[environment]\nallow_internet = false\n",
    "undeclared": "[agent]\ntimeout_sec = 3000\n[environment]\ncpus = 1\n",
}
UPSTREAM_TOML = '[metadata]\ndifficulty = "medium"\n'
HUGGING_FACE_URL = "https://huggingface.co/datasets/harborframework/harbor-datasets"


def _git(cwd: Path, *args: str) -> str:
    # Inheriting GIT_DIR from a pre-push hook would touch this repo's config and index.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


class Origin:
    """Local git repos served over `file://`, allowing blobless and by-sha fetches like GitHub."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def commit(self, repo: str, files: dict[str, str | bytes]) -> str:
        """Commit the files as is in that repo and return the sha; create the repo if missing."""
        work = self.root / f"{repo}.git"
        if not work.exists():
            work.mkdir(parents=True)
            _git(work, "init", "-q")
            _git(work, "config", "uploadpack.allowFilter", "true")
            _git(work, "config", "uploadpack.allowAnySHA1InWant", "true")
        for path, text in files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            if isinstance(text, bytes):
                (work / path).write_bytes(text)
            else:
                (work / path).write_text(text)
        _git(work, "add", "-A")
        _git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "m")
        return _git(work, "rev-parse", "HEAD")


@pytest.fixture
def origin(tmp_path, monkeypatch) -> Origin:
    monkeypatch.setattr(sparse_checkout, "GIT_URL", f"file://{tmp_path}/{{repo}}.git")
    return Origin(tmp_path)


def _in_house_files(tomls: dict[str, str]) -> dict[str, str]:
    """One version of the custom dataset repo, with large files that must not be fetched."""
    files = {f"datasets/{DATASET}/{name}/task.toml": text for name, text in tomls.items()}
    files |= {f"datasets/{DATASET}/{name}/environment/data.bin": "x" * 1000 for name in tomls}
    files["datasets/other/one/task.toml"] = "[metadata]\n"
    return files


class FakeGitHub:
    """The custom dataset repo's commits and contents API, recording request paths."""

    def __init__(self, head: str, tomls: dict[str, str]) -> None:
        self.head = head
        self.tomls = tomls
        self.seen: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append(path)
        repo = f"/repos/{REPO_DATASETS_REPO}"
        if path == f"{repo}/commits":
            commit = {"message": "m", "committer": {"date": "2026-11-18T00:00:00Z"}}
            return httpx.Response(200, json=[{"sha": self.head, "commit": commit}])
        if path == f"{repo}/contents/registry.json":
            registry = [
                {
                    "name": DATASET,
                    "version": "1.0",
                    "tasks": [{"name": n, "path": f"datasets/{DATASET}/{n}"} for n in self.tomls],
                }
            ]
            return httpx.Response(200, json=_encoded(json.dumps(registry)))
        if path.startswith(f"{repo}/contents/datasets/{DATASET}/"):
            name = path.removeprefix(f"{repo}/contents/datasets/{DATASET}/").split("/")[0]
            return httpx.Response(200, json=_encoded(self.tomls[name]))
        return httpx.Response(404, json={"message": "Not Found"})


def _encoded(text: str) -> dict:
    return {"encoding": "base64", "content": b64encode(text.encode()).decode()}


def _sync(engine, fake: FakeGitHub, upstream: list[dict] | None = None):
    github = GitHubClient(token=None, transport=httpx.MockTransport(fake))
    registry = HarborRegistryClient(
        github=github,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=upstream or [])),
        repo_datasets_repo=REPO_DATASETS_REPO,
    )
    return TaskTomlSync(build_session_factory(engine), registry, None), registry


def _upstream(commit: str) -> list[dict]:
    return [
        {
            "name": "terminal-bench",
            "version": "2.0",
            "tasks": [
                {
                    "name": name,
                    "git_url": f"https://github.com/{UPSTREAM_REPO}.git",
                    "git_commit_id": commit,
                    "path": name,
                }
                for name in ("fix-git", "regex-log")
            ],
        }
    ]


async def _rows(engine) -> dict[tuple[str, str], str]:
    async with build_session_factory(engine)() as session:
        rows = await session.scalars(select(TaskToml))
        return {(row.commit_sha, row.path.rpartition("/")[2]): row.content for row in rows}


async def test_the_listed_in_house_head_is_stored_once_without_rest_reads_and_kept(
    sqlite_schema, origin, monkeypatch
):
    """Store the task.toml files at the head the list shows, once and without REST. New commits on
    the custom dataset repo leave that head unchanged until the process restarts or an admin
    refreshes."""
    head = origin.commit(REPO_DATASETS_REPO, _in_house_files(TOMLS))
    fake = FakeGitHub(head, TOMLS)
    sync, registry = _sync(sqlite_schema, fake)

    await sync.once()

    assert await _rows(sqlite_schema) == {(head, name): text for name, text in TOMLS.items()}
    # No REST calls besides the list and registry.json.
    assert sorted(fake.seen) == sorted(
        [
            f"/repos/{REPO_DATASETS_REPO}/commits",
            f"/repos/{REPO_DATASETS_REPO}/contents/registry.json",
        ]
    )

    # With every task stored, the next cycle fetches nothing.
    async def no_fetch(*_args):
        raise AssertionError("fetched again")

    monkeypatch.setattr(task_tomls, "read_commit_files", no_fetch)
    fake.head = origin.commit(REPO_DATASETS_REPO, {f"datasets/{DATASET}/agent-off/task.toml": ""})

    await sync.once()

    assert [dataset.version for dataset in await registry.list_repo_datasets()] == [head]
    assert await _rows(sqlite_schema) == {(head, name): text for name, text in TOMLS.items()}


async def test_a_published_upstream_version_is_stored_per_task_folder(sqlite_schema, origin):
    """A task at the repo root fetches only its folder, not the whole repo."""
    commit = origin.commit(
        UPSTREAM_REPO,
        {
            "fix-git/task.toml": UPSTREAM_TOML,
            "regex-log/task.toml": UPSTREAM_TOML,
            "unlisted/task.toml": UPSTREAM_TOML,
        },
    )
    async with build_session_factory(sqlite_schema)() as session:
        session.add(DatasetPublication(name="terminal-bench", version="2.0"))
        await session.commit()
    sync, registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), _upstream(commit))

    await sync.once()

    [dataset] = [d for d in await registry.list_datasets() if d.name == "terminal-bench"]
    async with build_session_factory(sqlite_schema)() as session:
        tomls = await stored_task_tomls(session, dataset.tasks, sync.heads)
    assert tomls == [{"metadata": {"difficulty": "medium"}}] * 2
    assert set(await _rows(sqlite_schema)) == {(commit, "fix-git"), (commit, "regex-log")}


async def test_a_published_hugging_face_version_is_stored_without_a_token(
    sqlite_schema, origin, monkeypatch
):
    """Tasks on Hugging Face are fetched with git like GitHub ones, keyed by their git URL, and
    without the server's GitHub token: the datasets are public."""
    commit = origin.commit(
        "hugging-face",
        {
            "datasets/spider2-dbt/activity001/task.toml": UPSTREAM_TOML,
            "datasets/code-contests/c-0/task.toml": UPSTREAM_TOML,
        },
    )
    fetched: list[tuple[str, str | None]] = []

    async def read_git_files(url, ref, patterns, token):
        fetched.append((url, token))
        local = f"file://{origin.root}/hugging-face.git"
        return await sparse_checkout.read_git_files(local, ref, patterns, token)

    monkeypatch.setattr(task_tomls, "read_git_files", read_git_files)
    async with build_session_factory(sqlite_schema)() as session:
        session.add(DatasetPublication(name="spider2-dbt", version="1.0"))
        await session.commit()
    upstream = [
        {
            "name": "spider2-dbt",
            "version": "1.0",
            "tasks": [
                {
                    "name": "activity001",
                    "git_url": HUGGING_FACE_URL,
                    "git_commit_id": commit,
                    "path": "datasets/spider2-dbt/activity001",
                }
            ],
        }
    ]
    _unused, registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), upstream)
    sync = TaskTomlSync(build_session_factory(sqlite_schema), registry, "server-github-token")

    await sync.once()

    assert fetched == [(HUGGING_FACE_URL, None)]
    [dataset] = await registry.list_datasets()
    async with build_session_factory(sqlite_schema)() as session:
        tomls = await stored_task_tomls(session, dataset.tasks, sync.heads)
    assert tomls == [{"metadata": {"difficulty": "medium"}}]
    assert set(await _rows(sqlite_schema)) == {(commit, "activity001")}


async def test_a_hugging_face_fetch_takes_the_commits_blobs_at_once(monkeypatch):
    """The Hugging Face git server does not serve the blobs a partial clone fetches later, so its
    fetch asks for no filter, as harbor 0.25.0 does. GitHub keeps the blobless fetch."""
    fetches: list[tuple[str, ...]] = []

    async def git(_cwd, _env, *args, stdin=None):
        if args[0] == "fetch":
            fetches.append(args)
            raise GitHubError("stop after the fetch")
        return b""

    monkeypatch.setattr(sparse_checkout, "_git", git)
    for url in (HUGGING_FACE_URL, f"https://github.com/{UPSTREAM_REPO}.git"):
        with pytest.raises(GitHubError):
            await sparse_checkout.read_git_files(url, "0" * 40, ["/x"], None)

    assert ["--filter=blob:none" in fetch for fetch in fetches] == [False, True]


async def test_a_head_version_is_stored_by_the_commit_the_branch_head_points_to(
    sqlite_schema, origin
):
    """A version whose registry.json gives `HEAD` instead of a commit. It is stored under the head
    commit harbor fetches at run time, so when the head moves the next cycle stores the new
    commit's task.toml and the screen reads it."""
    first = origin.commit(
        UPSTREAM_REPO, {"fix-git/task.toml": UPSTREAM_TOML, "regex-log/task.toml": UPSTREAM_TOML}
    )
    async with build_session_factory(sqlite_schema)() as session:
        session.add(DatasetPublication(name="terminal-bench", version="2.0"))
        await session.commit()
    sync, registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), _upstream("HEAD"))
    [dataset] = [d for d in await registry.list_datasets() if d.name == "terminal-bench"]

    async with build_session_factory(sqlite_schema)() as session:
        assert await stored_task_tomls(session, dataset.tasks, sync.heads) == [None, None]
    await sync.once()

    assert set(await _rows(sqlite_schema)) == {(first, "fix-git"), (first, "regex-log")}
    second = origin.commit(
        UPSTREAM_REPO, {"fix-git/task.toml": '[metadata]\ndifficulty = "hard"\n'}
    )
    await sync.once()

    async with build_session_factory(sqlite_schema)() as session:
        tomls = await stored_task_tomls(session, dataset.tasks, sync.heads)
    assert [toml["metadata"]["difficulty"] for toml in tomls] == ["hard", "medium"]
    assert {commit for commit, _name in await _rows(sqlite_schema)} == {first, second}


async def test_a_symlinked_task_toml_is_not_read(sqlite_schema, origin, tmp_path):
    """Following a symlink would store server files outside the checkout in the DB."""
    outside = tmp_path / "outside.toml"
    outside.write_text('[metadata]\ndifficulty = "outside"\n')
    origin.commit(UPSTREAM_REPO, {"regex-log/task.toml": UPSTREAM_TOML})
    (origin.root / f"{UPSTREAM_REPO}.git" / "fix-git").mkdir()
    (origin.root / f"{UPSTREAM_REPO}.git" / "fix-git" / "task.toml").symlink_to(outside)
    commit = origin.commit(UPSTREAM_REPO, {})
    sync, _registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), _upstream(commit))
    sync.request("terminal-bench", "2.0")

    await sync.once()

    assert set(await _rows(sqlite_schema)) == {(commit, "regex-log")}


async def test_a_task_read_once_without_a_row_is_not_fetched_again(
    sqlite_schema, origin, monkeypatch
):
    """Tasks without task.toml get no row. The same commit's contents never change, so the next
    cycle does not fetch them again."""
    commit = origin.commit(UPSTREAM_REPO, {"fix-git/task.toml": UPSTREAM_TOML})
    async with build_session_factory(sqlite_schema)() as session:
        session.add(DatasetPublication(name="terminal-bench", version="2.0"))
        await session.commit()
    sync, _registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), _upstream(commit))
    await sync.once()

    async def refuse(*_args):
        raise AssertionError("fetched a commit that was already read")

    monkeypatch.setattr(task_tomls, "read_commit_files", refuse)
    await sync.once()

    assert set(await _rows(sqlite_schema)) == {(commit, "fix-git")}


async def test_requests_from_the_screen_wake_at_most_one_cycle_per_interval(
    sqlite_schema, monkeypatch
):
    """A version with tasks not yet stored wakes the loop on every open; requests in between
    collapse into one cycle."""
    monkeypatch.setattr(task_tomls, "REQUEST_SECONDS", 0.4)
    sync, _registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}))
    cycles: list[float] = []
    second = asyncio.Event()

    async def counted() -> None:
        sync._last_cycle = time.monotonic()
        cycles.append(sync._last_cycle)
        if len(cycles) == 2:
            second.set()

    monkeypatch.setattr(sync, "once", counted)
    loop = asyncio.create_task(sync.forever())
    try:
        for _ in range(10):
            sync.request("terminal-bench", "2.0")
            await asyncio.sleep(0.01)
        assert len(cycles) == 1
        await asyncio.wait_for(second.wait(), 5)
        assert cycles[1] - cycles[0] >= 0.38
    finally:
        loop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop


async def test_a_requested_version_is_stored_without_being_published(sqlite_schema, origin):
    commit = origin.commit(UPSTREAM_REPO, {"fix-git/task.toml": UPSTREAM_TOML})
    sync, _registry = _sync(sqlite_schema, FakeGitHub("0" * 40, {}), _upstream(commit))
    sync.request("terminal-bench", "2.0")

    await sync.once()

    # Tasks without task.toml are not stored.
    assert set(await _rows(sqlite_schema)) == {(commit, "fix-git")}
    assert sync._requested == set()


async def test_a_task_toml_that_is_not_utf8_leaves_the_rest_of_its_commit_stored(
    sqlite_schema, origin
):
    tomls = TOMLS | {"latin1": "x"}
    files = _in_house_files(TOMLS) | {f"datasets/{DATASET}/latin1/task.toml": b"name = '\xe9'\n"}
    head = origin.commit(REPO_DATASETS_REPO, files)
    sync, _registry = _sync(sqlite_schema, FakeGitHub(head, tomls))

    await sync.once()

    assert {name for _commit, name in await _rows(sqlite_schema)} == set(TOMLS)


async def test_a_git_command_that_hangs_is_cut_off(monkeypatch):
    """A server that accepts the connection and sends nothing; without a cut, the sync loop
    hangs."""

    done = asyncio.Event()

    async def silent(_reader, writer):
        await done.wait()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(sparse_checkout, "GIT_URL", f"http://127.0.0.1:{port}/{{repo}}.git")
    monkeypatch.setattr(sparse_checkout, "GIT_SECONDS", 0.2)
    started = time.monotonic()

    async with server:
        with pytest.raises(GitHubError, match=r"longer than 0\.2s"):
            await read_commit_files(REPO_DATASETS_REPO, "0" * 40, ["/x"], None)
        elapsed = time.monotonic() - started
        done.set()

    assert elapsed < 10


async def test_a_ref_that_looks_like_an_option_is_not_run_as_one(origin, tmp_path):
    """git_commit_id in registry.json comes from outside; read as `--upload-pack` it would run that
    command on the server."""
    origin.commit(UPSTREAM_REPO, {"fix-git/task.toml": UPSTREAM_TOML})
    ran = tmp_path / "ran"

    with pytest.raises(GitHubError):
        await read_commit_files(UPSTREAM_REPO, f"--upload-pack=touch {ran}", ["/x"], None)

    assert not ran.exists()


async def test_a_cancelled_git_command_leaves_no_git_process(monkeypatch):
    """When the app cancels the sync task on shutdown, the git there and its `git remote-http`
    child end too."""

    connected, done = asyncio.Event(), asyncio.Event()

    async def silent(_reader, writer):
        connected.set()
        await done.wait()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    monkeypatch.setattr(sparse_checkout, "GIT_URL", url + "{repo}.git")

    async with server:
        fetch = asyncio.create_task(read_commit_files(REPO_DATASETS_REPO, "0" * 40, ["/x"], None))
        await connected.wait()
        fetch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await fetch
        left = subprocess.run(["pgrep", "-f", url], capture_output=True, text=True).stdout
        done.set()

    assert left == ""


async def test_a_commit_that_fails_to_fetch_leaves_the_others_stored(sqlite_schema, origin):
    head = origin.commit(REPO_DATASETS_REPO, _in_house_files(TOMLS))
    async with build_session_factory(sqlite_schema)() as session:
        session.add(DatasetPublication(name="terminal-bench", version="2.0"))
        await session.commit()
    sync, _registry = _sync(sqlite_schema, FakeGitHub(head, TOMLS), _upstream("e" * 40))

    await sync.once()

    assert {commit for commit, _name in await _rows(sqlite_schema)} == {head}


@pytest.mark.parametrize("stored", [True, False])
async def test_in_house_restricted_tasks_follow_the_task_toml_of_that_commit(
    sqlite_schema, origin, stored
):
    """Decide by the stored task.toml and read from GitHub only tasks not stored yet; the decision
    matches packages."""
    tomls = TOMLS | {"not-chosen": '[agent]\nnetwork_mode = "no-network"\n'}
    head = origin.commit(REPO_DATASETS_REPO, _in_house_files(tomls))
    fake = FakeGitHub(head, tomls)
    sync, registry = _sync(sqlite_schema, fake)
    if stored:
        await sync.once()
    fake.seen.clear()

    async with build_session_factory(sqlite_schema)() as session:
        restricted = await network_restricted_in_house(
            session, registry, DATASET, head, ["agent-off", "legacy-off", "undeclared"]
        )

    assert restricted == {"agent-off", "legacy-off"}
    contents = [path for path in fake.seen if "/contents/datasets/" in path]
    assert len(contents) == (0 if stored else 3)


class HeadRegistry(HarborRegistryClient):
    """registry.json with one dataset whose only task follows `HEAD`, read from GitHub through the
    real client and its per-ref cache. `tomls` is the task.toml per commit; `read_at` records the
    ref of each GitHub read."""

    def __init__(self, tomls: dict[str, str]) -> None:
        self.read_at: list[str] = []

        async def read_file(repo: str, path: str, ref: str) -> str:
            self.read_at.append(ref)
            return tomls[ref]

        super().__init__(github=SimpleNamespace(read_file=read_file))

    async def list_datasets(self) -> list[Dataset]:
        task = Task("t1", "https://github.com/o/r.git", task_tomls.HEAD, "tasks/t1")
        return [Dataset("lawbench", "1.0", (task,))]


def _on_kubernetes_at(monkeypatch, heads) -> None:
    """A `kubernetes` deployment whose repo head is each item of `heads` in turn; an exception
    item is raised instead, and None never answers."""
    configured = get_settings().model_copy(update={"harbor_environment": "kubernetes"})
    monkeypatch.setattr(runs, "get_settings", lambda: configured)
    answers = iter(heads)

    async def resolve_head(repo: str, token: str | None) -> str:
        assert repo == "o/r"
        answer = next(answers)
        if answer is None:
            await asyncio.Event().wait()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(runs, "resolve_head", resolve_head)


async def _check_head_dataset(sqlite_schema, registry: HarborRegistryClient) -> None:
    async with build_session_factory(sqlite_schema)() as session:
        await runs._check_image_declared(
            session, registry, "lawbench", "1.0", ["t1"], in_house=False
        )


async def test_a_submission_refuses_a_stored_head_task_without_an_image(sqlite_schema, monkeypatch):
    """The catalog finds a `HEAD` task's row through the synced head, so submission resolves the
    head too and reaches the same verdict."""
    stored = "a" * 40
    async with build_session_factory(sqlite_schema)() as session:
        session.add(TaskToml(repo="o/r", commit_sha=stored, path="tasks/t1", content="[agent]\n"))
        await session.commit()
    _on_kubernetes_at(monkeypatch, [stored])

    with pytest.raises(ValidationFailed) as refused:
        await _check_head_dataset(sqlite_schema, HeadRegistry({}))

    assert refused.value.code == "dataset_image_missing"


async def test_a_submission_after_the_head_moved_reads_the_new_commits_declaration(
    sqlite_schema, monkeypatch
):
    """The registry client keeps a read per ref for the process, so a read at `HEAD` would keep
    the first verdict after the head moved."""
    before, after = "a" * 40, "b" * 40
    registry = HeadRegistry(
        {before: "[agent]\n", after: '[environment]\ndocker_image = "ghcr.io/example/t1:1"\n'}
    )
    _on_kubernetes_at(monkeypatch, [before, after])

    with pytest.raises(ValidationFailed):
        await _check_head_dataset(sqlite_schema, registry)
    await _check_head_dataset(sqlite_schema, registry)

    assert registry.read_at == [before, after]


@pytest.mark.parametrize("failure", [None, FileNotFoundError("git")], ids=["stalled", "no-git"])
async def test_a_submission_lets_a_head_task_through_when_the_head_cannot_be_resolved(
    sqlite_schema, monkeypatch, failure
):
    """A stalled or missing git leaves the declaration unchecked, as a GitHub outage does."""
    monkeypatch.setattr(runs, "HEAD_RESOLVE_SECONDS", 0.01)
    _on_kubernetes_at(monkeypatch, [failure])
    registry = HeadRegistry({})

    # Its own limit, so a submission that no longer bounds the lookup fails here instead of hanging.
    await asyncio.wait_for(_check_head_dataset(sqlite_schema, registry), 5)

    assert registry.read_at == []


class TasksRegistry(HarborRegistryClient):
    """registry.json with one dataset of the tasks in `tomls`, at a fixed commit, each task.toml
    read from GitHub. A task whose body is None cannot be read. `read` records each path read."""

    def __init__(self, tomls: dict[str, str | None]) -> None:
        self.read: list[str] = []

        async def read_file(repo: str, path: str, ref: str) -> str:
            self.read.append(path)
            body = tomls[path.removeprefix("tasks/").removesuffix("/task.toml")]
            if body is None:
                raise GitHubError("unreadable")
            return body

        super().__init__(github=SimpleNamespace(read_file=read_file))
        self._names = list(tomls)

    async def list_datasets(self) -> list[Dataset]:
        tasks = (Task(n, "https://github.com/o/r.git", "c" * 40, f"tasks/{n}") for n in self._names)
        return [Dataset("lawbench", "1.0", tuple(tasks))]


def _harbor_environment(monkeypatch, environment: str) -> None:
    configured = get_settings().model_copy(update={"harbor_environment": environment})
    monkeypatch.setattr(runs, "get_settings", lambda: configured)


async def _check_tasks(sqlite_schema, registry: TasksRegistry, task_names: list[str]) -> None:
    async with build_session_factory(sqlite_schema)() as session:
        await runs._check_image_declared(
            session, registry, "lawbench", "1.0", task_names, in_house=False
        )


WITH_IMAGE = '[environment]\ndocker_image = "ghcr.io/example/t:1"\n'


async def test_a_submission_names_every_chosen_task_without_an_image(sqlite_schema, monkeypatch):
    """Every chosen task is read, not a sample. A task whose declaration cannot be read is not
    named, and names past `IMAGE_MISSING_SHOWN` are counted."""
    _harbor_environment(monkeypatch, "kubernetes")
    without = [f"no-{i}" for i in range(1, 8)]
    registry = TasksRegistry(
        {"has-image": WITH_IMAGE, "unreadable": None, **dict.fromkeys(without, "[agent]\n")}
    )

    with pytest.raises(ValidationFailed) as refused:
        await _check_tasks(sqlite_schema, registry, ["has-image", "unreadable", *without])

    assert refused.value.code == "dataset_image_missing"
    assert refused.value.params == {"tasks": "no-1, no-2, no-3, no-4, no-5 (+2)"}
    assert len(registry.read) == 9


async def test_a_submission_of_tasks_with_an_image_or_an_unreadable_declaration_is_let_through(
    sqlite_schema, monkeypatch
):
    """Nothing is claimed about a task whose declaration cannot be read; the trial reports it."""
    _harbor_environment(monkeypatch, "kubernetes")
    registry = TasksRegistry({"has-image": WITH_IMAGE, "unreadable": None, "no-1": "[agent]\n"})

    await _check_tasks(sqlite_schema, registry, ["has-image", "unreadable"])

    assert sorted(registry.read) == ["tasks/has-image/task.toml", "tasks/unreadable/task.toml"]


async def test_a_submission_where_task_images_are_built_reads_no_declaration(
    sqlite_schema, monkeypatch
):
    """A `gke` deployment builds a task's image from its Dockerfile, so it checks nothing."""
    _harbor_environment(monkeypatch, "gke")
    registry = TasksRegistry({"no-1": "[agent]\n"})

    await _check_tasks(sqlite_schema, registry, ["no-1"])

    assert registry.read == []


class MixedHeadRegistry(HarborRegistryClient):
    """registry.json with one dataset of a task at a fixed commit and a task that follows `HEAD`."""

    def __init__(self) -> None:
        async def read_file(repo: str, path: str, ref: str) -> str:
            raise AssertionError(f"{path} at {ref} should come from the DB or not be read")

        super().__init__(github=SimpleNamespace(read_file=read_file))

    async def list_datasets(self) -> list[Dataset]:
        fixed = Task("fixed", "https://github.com/o/r.git", "c" * 40, "tasks/fixed")
        moving = Task("moving", "https://github.com/o/r.git", task_tomls.HEAD, "tasks/moving")
        return [Dataset("lawbench", "1.0", (fixed, moving))]


async def test_a_head_that_cannot_be_resolved_leaves_only_its_tasks_unchecked(
    sqlite_schema, monkeypatch
):
    """A task at a fixed commit known to lack an image is still refused when another chosen task's
    head cannot be resolved."""
    async with build_session_factory(sqlite_schema)() as session:
        session.add(
            TaskToml(repo="o/r", commit_sha="c" * 40, path="tasks/fixed", content="[agent]\n")
        )
        await session.commit()
    _on_kubernetes_at(monkeypatch, [FileNotFoundError("git")])

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, MixedHeadRegistry(), "lawbench", "1.0", ["fixed", "moving"], in_house=False
            )

    assert refused.value.params == {"tasks": "fixed"}


async def test_a_head_that_resolves_is_still_checked_when_another_repos_head_fails(
    sqlite_schema, monkeypatch
):
    """Heads are resolved per repo, so one repo's failure does not drop another repo's tasks."""
    resolved = "b" * 40
    async with build_session_factory(sqlite_schema)() as session:
        session.add(TaskToml(repo="o/b", commit_sha=resolved, path="tasks/b", content="[agent]\n"))
        await session.commit()
    _harbor_environment(monkeypatch, "kubernetes")
    asked: list[str] = []

    async def resolve_head(repo: str, token: str | None) -> str:
        asked.append(repo)
        if repo == "o/a":
            raise FileNotFoundError("git")
        return resolved

    monkeypatch.setattr(runs, "resolve_head", resolve_head)

    class TwoHeads(MixedHeadRegistry):
        async def list_datasets(self) -> list[Dataset]:
            tasks = tuple(
                Task(name, f"https://github.com/o/{name}.git", task_tomls.HEAD, f"tasks/{name}")
                for name in ("a", "b")
            )
            return [Dataset("lawbench", "1.0", tasks)]

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, TwoHeads(), "lawbench", "1.0", ["a", "b"], in_house=False
            )

    assert refused.value.params == {"tasks": "b"}
    assert sorted(asked) == ["o/a", "o/b"]


async def test_a_submission_reads_at_most_a_few_unstored_tasks_from_github(
    sqlite_schema, monkeypatch
):
    """Each unstored task is one REST read, so a large unstored version reads only
    `UNSTORED_READS` of them and leaves the rest unjudged."""
    _harbor_environment(monkeypatch, "kubernetes")
    monkeypatch.setattr(task_tomls, "UNSTORED_READS", 2)
    names = ["no-1", "no-2", "no-3", "no-4"]
    registry = TasksRegistry(dict.fromkeys(names, "[agent]\n"))

    with pytest.raises(ValidationFailed) as refused:
        await _check_tasks(sqlite_schema, registry, names)

    assert len(registry.read) == 2
    assert refused.value.params == {"tasks": "no-1, no-2"}


class NeverReadRegistry(HarborRegistryClient):
    """registry.json with ds-1000, whose tasks declare an image that cannot be pulled, and a
    Hugging Face dataset. Reading any declaration fails the test."""

    def __init__(self) -> None:
        async def read_file(repo: str, path: str, ref: str) -> str:
            raise AssertionError(f"{path} should not be read")

        super().__init__(github=SimpleNamespace(read_file=read_file))

    async def list_datasets(self) -> list[Dataset]:
        return [
            Dataset(
                "ds-1000", "head", (Task("0", "https://github.com/o/r.git", "c" * 40, "ds/0"),)
            ),
            Dataset("spider2-dbt", "1.0", (Task("dbt-1", HUGGING_FACE_URL, "d" * 40, "dbt/1"),)),
        ]


BUILDERS = {
    "kubernetes": {"harbor_environment": "kubernetes"},
    "kubernetes-buildkit": {
        "harbor_environment": "kubernetes",
        "harbor_task_buildkit_address": "tcp://buildkitd:1234",
        "harbor_task_build_registry": "registry:5000",
    },
    "gke": {"harbor_environment": "gke"},
}


@pytest.mark.parametrize("settings", BUILDERS.values(), ids=BUILDERS.keys())
async def test_a_submission_refuses_a_known_unpullable_dataset_without_reading_it(
    sqlite_schema, monkeypatch, settings
):
    """ds-1000's declared image cannot be pulled, so it is refused as a dataset without an image,
    spending no GitHub read, whether or not the deployment builds task images."""
    configured = get_settings().model_copy(update=settings)
    monkeypatch.setattr(runs, "get_settings", lambda: configured)

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, NeverReadRegistry(), "ds-1000", "head", ["0"], in_house=False
            )

    assert refused.value.code == "dataset_image_missing"
    assert refused.value.params == {"tasks": "0"}


class ComposeRegistry(NeverReadRegistry):
    """registry.json with kumo 1.0, whose every task starts from Compose without an image, and
    seta-env 1.0, where task "890" does (`COMPOSE_WITHOUT_IMAGE`)."""

    async def list_datasets(self) -> list[Dataset]:
        return [
            Dataset(
                "kumo", "1.0", (Task("kumo-0", "https://github.com/o/r.git", "c" * 40, "k/0"),)
            ),
            Dataset(
                "seta-env", "1.0", (Task("890", "https://github.com/o/s.git", "c" * 40, "890"),)
            ),
        ]


COMPOSE_REFUSED = {key: BUILDERS[key] for key in ("kubernetes", "kubernetes-buildkit")}


@pytest.mark.parametrize("settings", COMPOSE_REFUSED.values(), ids=COMPOSE_REFUSED.keys())
@pytest.mark.parametrize(("dataset", "task"), [("kumo", "kumo-0"), ("seta-env", "890")])
async def test_a_submission_refuses_a_known_compose_task_where_the_kubernetes_environment_runs_it(
    sqlite_schema, monkeypatch, settings, dataset, task
):
    """The kubernetes environment refuses a task that starts from Compose without an image, builder
    or not, so the submission is refused as one without an image, spending no GitHub read."""
    configured = get_settings().model_copy(update=settings)
    monkeypatch.setattr(runs, "get_settings", lambda: configured)

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, ComposeRegistry(), dataset, "1.0", [task], in_house=False
            )

    assert refused.value.code == "dataset_image_missing"
    assert refused.value.params == {"tasks": task}


async def test_a_submission_of_a_known_compose_task_is_let_through_where_compose_runs(
    sqlite_schema, monkeypatch
):
    """gke runs Compose tasks, so nothing is refused or read."""
    configured = get_settings().model_copy(update=BUILDERS["gke"])
    monkeypatch.setattr(runs, "get_settings", lambda: configured)

    async with build_session_factory(sqlite_schema)() as session:
        await runs._check_image_declared(
            session, ComposeRegistry(), "kumo", "1.0", ["kumo-0"], in_house=False
        )


@pytest.mark.parametrize("settings", BUILDERS.values(), ids=BUILDERS.keys())
async def test_a_submission_of_an_unstored_hugging_face_task_is_let_through_without_reading_it(
    sqlite_schema, monkeypatch, settings
):
    """A Hugging Face task is read only by the sync, never through the GitHub API at submission.
    Until the sync stores it, it is not judged, like an unreadable GitHub task."""
    configured = get_settings().model_copy(update=settings)
    monkeypatch.setattr(runs, "get_settings", lambda: configured)

    async with build_session_factory(sqlite_schema)() as session:
        await runs._check_image_declared(
            session, NeverReadRegistry(), "spider2-dbt", "1.0", ["dbt-1"], in_house=False
        )


async def test_a_submission_refuses_a_stored_hugging_face_task_without_an_image(
    sqlite_schema, monkeypatch
):
    """Where task images are not built, a stored Hugging Face declaration is judged like a GitHub
    one."""
    _harbor_environment(monkeypatch, "kubernetes")
    async with build_session_factory(sqlite_schema)() as session:
        session.add(
            TaskToml(repo=HUGGING_FACE_URL, commit_sha="d" * 40, path="dbt/1", content="[agent]\n")
        )
        await session.commit()

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, NeverReadRegistry(), "spider2-dbt", "1.0", ["dbt-1"], in_house=False
            )

    assert refused.value.params == {"tasks": "dbt-1"}


@pytest.mark.parametrize(
    "git_url", ["https://gitlab.com/o/r.git", "https://huggingface.co/datasets/o/r"]
)
async def test_a_submission_refuses_an_unreadable_task_that_follows_head_without_resolving_it(
    sqlite_schema, monkeypatch, git_url
):
    """A head is resolved only for GitHub tasks, so a task off GitHub at `HEAD`, whose declaration
    the sync never reads, is not dropped as unresolved and is still refused."""
    _harbor_environment(monkeypatch, "kubernetes")

    async def resolve_head(repo: str, token: str | None) -> str:
        raise AssertionError(f"head of {repo} should not be resolved")

    monkeypatch.setattr(runs, "resolve_head", resolve_head)

    class HeadOffGitHub(NeverReadRegistry):
        async def list_datasets(self) -> list[Dataset]:
            task = Task("dbt-1", git_url, task_tomls.HEAD, "dbt/1")
            return [Dataset("spider2-dbt", "1.0", (task,))]

    with pytest.raises(ValidationFailed) as refused:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, HeadOffGitHub(), "spider2-dbt", "1.0", ["dbt-1"], in_house=False
            )

    assert refused.value.params == {"tasks": "dbt-1"}


class TwoVersionRegistry(NeverReadRegistry):
    """ds-1000 at `head`, which cannot run, and at a version whose task declares an image."""

    async def list_datasets(self) -> list[Dataset]:
        [unpullable, _hugging_face] = await super().list_datasets()
        fine = Task("0", "https://github.com/o/r.git", "e" * 40, "ds/0")
        return [Dataset("ds-1000", "2.0", (fine,)), unpullable]


@pytest.mark.parametrize("settings", BUILDERS.values(), ids=BUILDERS.keys())
@pytest.mark.parametrize("version", [None, ""])
async def test_a_submission_without_a_version_checks_every_version_of_the_name(
    sqlite_schema, monkeypatch, settings, version
):
    """A submission may leave the version out, None or empty, and harbor then picks one; every
    version of the name is checked, so an unrunnable one is refused while naming a runnable one
    passes."""
    configured = get_settings().model_copy(update=settings)
    monkeypatch.setattr(runs, "get_settings", lambda: configured)
    async with build_session_factory(sqlite_schema)() as session:
        session.add(TaskToml(repo="o/r", commit_sha="e" * 40, path="ds/0", content=WITH_IMAGE))
        await session.commit()

    async def check(chosen: str | None) -> None:
        async with build_session_factory(sqlite_schema)() as session:
            await runs._check_image_declared(
                session, TwoVersionRegistry(), "ds-1000", chosen, ["0"], in_house=False
            )

    with pytest.raises(ValidationFailed) as refused:
        await check(version)
    await check("2.0")

    assert refused.value.params == {"tasks": "0"}
