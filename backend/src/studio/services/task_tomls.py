"""DB copy of task.toml files on GitHub. Screens and submission checks read the DB; only the sync
reads GitHub.

Reading the contents API per task would exhaust the server token's hourly limit. Content at a
(repo, commit, path) never changes, so stored files are never re-read; the sync resolves `HEAD` to
a commit and reads only the tasks missing from the DB.
"""

import asyncio
import logging
import time
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from itertools import batched

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.database.tables import TaskToml
from studio.providers.github import GitHubError, read_commit_files, resolve_head
from studio.providers.harbor.registry import (
    GITHUB_PREFIX,
    Dataset,
    HarborRegistryClient,
    HarborRegistryError,
    Task,
    github_repo,
    phase_network_mode,
)
from studio.services import datasets as dataset_profiles

logger = logging.getLogger(__name__)

# Sync interval. Opening an unstored version on the screen runs a cycle right away
# (`TaskTomlSync.request`).
SYNC_SECONDS = 600
# Minimum gap between screen-triggered cycles, so a version whose tasks never store does not start
# one per view. Requests in between are stored together in the next cycle.
REQUEST_SECONDS = 60
# Values per IN clause.
IN_CHUNK = 500
TASK_TOML = "task.toml"
# What registry.json writes in place of a commit. harbor resolves it to the default branch head
# when downloading.
HEAD = "HEAD"

TaskKey = tuple[str, str, str]


def task_key(task: Task, heads: Mapping[str, str]) -> TaskKey | None:
    """Key for finding the DB row: repo, commit and task folder path. For a `HEAD` task the commit
    is the repo head the sync last resolved (`TaskTomlSync.heads`), or None if not resolved yet."""
    repo = github_repo(task.git_url)
    commit = heads.get(repo) if task.git_commit_id == HEAD else task.git_commit_id
    return None if commit is None else (repo, commit, task.path)


async def stored_task_tomls(
    session: AsyncSession, tasks: Sequence[Task], heads: Mapping[str, str]
) -> list[dict | None]:
    """The stored task.toml per task. None for tasks not stored yet or whose file is not TOML."""
    keys = [task_key(task, heads) for task in tasks]
    contents = await _stored(session, [key for key in keys if key is not None])
    return [_parsed(contents.get(key), task) for key, task in zip(keys, tasks, strict=True)]


async def network_restricted_in_house(
    session: AsyncSession,
    registry: HarborRegistryClient,
    name: str,
    sha: str,
    task_names: list[str],
) -> frozenset[str]:
    """Tasks chosen from one custom dataset version whose agent step network is not public.

    `registry.json` declares no network, so this reads the task.toml at that commit, fetching
    unstored tasks rather than assuming them public. Tasks whose version or name cannot be found
    are left out.
    """
    entry = await registry.find_repo_dataset(name, sha)
    if entry is None:
        return frozenset()
    wanted = set(task_names)
    chosen = [task for task in entry.tasks if task.name in wanted]
    # Custom version tasks carry a commit sha, so there is no `HEAD`.
    tomls = await stored_task_tomls(session, chosen, {})
    missing = [task for task, toml in zip(chosen, tomls, strict=True) if toml is None]
    read = iter(await registry.read_task_tomls(missing))
    filled = [toml if toml is not None else next(read) for toml in tomls]
    return frozenset(
        task.name
        for task, toml in zip(chosen, filled, strict=True)
        if phase_network_mode(toml.get("agent"), toml.get("environment")) != "public"
    )


class TaskTomlSync:
    """Periodic task storing task.toml files of the versions to show: custom repository heads,
    published and pinned versions, and unstored versions the screen opened.

    Each (repo, commit) is fetched once with git, so no REST quota is used. When two pods insert the
    same rows, the later one drops its batch and loses nothing.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        registry: HarborRegistryClient,
        token: str | None,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._token = token
        self._requested: set[tuple[str, str]] = set()
        self._wake = asyncio.Event()
        self._heads: dict[str, str] = {}
        # (repo, commit, path) already fetched. Content never changes, so tasks that produced no row
        # (no task.toml, a symlink, or not UTF-8) are not fetched again every cycle.
        self._read: set[TaskKey] = set()
        self._last_cycle = -float(REQUEST_SECONDS)

    @property
    def heads(self) -> Mapping[str, str]:
        """Head commit last resolved per repo, used by the screen to find rows of `HEAD` tasks."""
        return self._heads

    def request(self, name: str, version: str) -> None:
        """Store this version in the next cycle and wake the cycle now. Called when the screen opens
        an unstored version."""
        self._requested.add((name, version))
        self._wake.set()

    async def forever(self) -> None:
        """Loop that survives a failed cycle, like `sync_unfinished_forever` in services/runs.py."""
        while True:
            self._wake.clear()
            try:
                await self.once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("task.toml sync failed")
            try:
                await asyncio.wait_for(self._wake.wait(), SYNC_SECONDS)
            except TimeoutError:
                continue
            await asyncio.sleep(self._last_cycle + REQUEST_SECONDS - time.monotonic())

    async def once(self) -> None:
        """One cycle. Failing to fetch one (repo, commit) still stores the rest."""
        self._last_cycle = time.monotonic()
        requested = set(self._requested)
        github_tasks = [
            task
            for dataset in await self._wanted(requested)
            for task in dataset.tasks
            if task.git_url.startswith(GITHUB_PREFIX)
        ]
        for repo in sorted(
            {github_repo(t.git_url) for t in github_tasks if t.git_commit_id == HEAD}
        ):
            try:
                self._heads[repo] = await resolve_head(repo, self._token)
            except GitHubError as exc:
                # Keep the previously resolved head, if any.
                logger.warning("HEAD of %s left unresolved in this sync: %s", repo, exc)
        tasks = {key for task in github_tasks if (key := task_key(task, self._heads)) is not None}
        async with self._session_factory() as session:
            stored = await _stored(session, tasks)
        missing: dict[tuple[str, str], list[str]] = defaultdict(list)
        for repo, commit, path in sorted(tasks - stored.keys() - self._read):
            missing[(repo, commit)].append(path)
        for (repo, commit), paths in missing.items():
            try:
                await self._fill(repo, commit, paths)
            except GitHubError as exc:
                logger.warning("task.toml of %s@%s left out of this sync: %s", repo, commit, exc)
        self._requested -= requested

    async def _wanted(self, requested: set[tuple[str, str]]) -> list[Dataset]:
        """Versions to store this cycle. Failing to resolve one still stores the rest."""
        wanted: list[Dataset] = []
        try:
            wanted += await self._registry.list_repo_datasets()
        except GitHubError as exc:
            logger.warning("in-house datasets left out of the task.toml sync: %s", exc)
        async with self._session_factory() as session:
            versions = set(await dataset_profiles.list_publications(session))
            versions |= {
                (name, profile.pinned_version)
                for name, profile in (await dataset_profiles.list_profiles(session)).items()
                if profile.pinned_version
            }
        for name, version in sorted(versions | requested):
            if (found := await self._dataset(name, version)) is not None:
                wanted.append(found)
        return wanted

    async def _dataset(self, name: str, version: str) -> Dataset | None:
        """A custom version (commit sha) or a registry.json version. None for Hub versions, which
        are not on GitHub."""
        try:
            found = await self._registry.find_repo_dataset(name, version)
            if found is None:
                found = next(
                    (
                        dataset
                        for dataset in await self._registry.list_datasets()
                        if dataset.name == name and dataset.version == version
                    ),
                    None,
                )
        except (GitHubError, HarborRegistryError) as exc:
            logger.warning("%s %s left out of the task.toml sync: %s", name, version, exc)
            return None
        return found

    async def _fill(self, repo: str, commit: str, paths: list[str]) -> None:
        """Store one commit's tasks, skipping tasks whose task.toml is missing, a symlink or not
        UTF-8.

        Patterns cover parent folders, since non-cone matching costs files times patterns. Tasks at
        the repository root list only their own folder.
        """
        patterns = sorted(
            {
                f"/{parent}/*/{TASK_TOML}" if parent else f"/{path}/{TASK_TOML}"
                for path in paths
                for parent in [path.rpartition("/")[0]]
            }
        )
        files = await read_commit_files(repo, commit, patterns, self._token)
        rows: list[TaskToml] = []
        for path in paths:
            if (body := files.get(f"{path}/{TASK_TOML}")) is None:
                continue
            try:
                content = body.decode()
            except UnicodeDecodeError as exc:
                # TOML is UTF-8. Skip only this task and store the rest of the commit.
                logger.warning("%s@%s %s/task.toml is not UTF-8: %s", repo, commit, path, exc)
                continue
            rows.append(TaskToml(repo=repo, commit_sha=commit, path=path, content=content))
        if await self._save(rows):
            self._read |= {(repo, commit, path) for path in paths}

    async def _save(self, rows: list[TaskToml]) -> bool:
        """True when stored or nothing to store; False when dropped after another pod's insert."""
        if not rows:
            return True
        async with self._session_factory() as session:
            session.add_all(rows)
            try:
                await session.commit()
            except IntegrityError:
                # Another pod inserted the same rows first. The next cycle stores what is left.
                await session.rollback()
                return False
        return True


async def _stored(session: AsyncSession, keys: Iterable[TaskKey]) -> dict[TaskKey, str]:
    by_commit: dict[tuple[str, str], list[str]] = defaultdict(list)
    for repo, commit, path in set(keys):
        by_commit[(repo, commit)].append(path)
    found: dict[TaskKey, str] = {}
    for (repo, commit), paths in by_commit.items():
        for chunk in batched(paths, IN_CHUNK):
            rows = await session.execute(
                select(TaskToml.path, TaskToml.content).where(
                    TaskToml.repo == repo,
                    TaskToml.commit_sha == commit,
                    TaskToml.path.in_(chunk),
                )
            )
            found.update({(repo, commit, path): content for path, content in rows})
    return found


def _parsed(content: str | None, task: Task) -> dict | None:
    if content is None:
        return None
    try:
        return tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        logger.warning("%s/task.toml is not TOML: %s", task.path, exc)
        return None
