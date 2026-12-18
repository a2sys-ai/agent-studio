import asyncio
import json
import os
import subprocess
import time
from base64 import b64encode
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from studio.database.base import build_session_factory
from studio.database.tables import DatasetPublication, TaskToml
from studio.providers.github import GitHubClient, GitHubError, read_commit_files, sparse_checkout
from studio.providers.harbor.registry import HarborRegistryClient
from studio.services import task_tomls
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
