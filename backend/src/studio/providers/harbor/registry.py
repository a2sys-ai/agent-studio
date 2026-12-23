"""The harbor dataset registry, filling the experiment form's Dataset, Version and Task.

Reads the file harbor 0.25.0 points to (`harbor/constants.py`), so picked values resolve at run
time. Only names and git coordinates are kept from the 14MB file.
"""

import asyncio
import json
import logging
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from studio.core.metrics import MeteredAsyncClient
from studio.models.agent import COMMIT_SHA_PATTERN
from studio.providers.github import GitHubClient, GitHubError, GitHubNotFound

REGISTRY_URL = "https://raw.githubusercontent.com/laude-institute/harbor/main/registry.json"

# Fetches 14MB. The default 10s list timeout cuts off on slow links.
REGISTRY_TIMEOUT = 30.0

# Datasets with '/' in the name (packages) resolve from this registry. URL and key are harbor
# 0.25.0's defaults (`harbor/auth/constants.py`); the key is publishable, so no sign-in is needed.
PACKAGE_REGISTRY_URL = "https://ofhuhcpkvzjlejydnvyd.supabase.co/rest/v1"
PACKAGE_REGISTRY_KEY = "sb_publishable_Z-vuQbpvpG-PStjbh4yE0Q_e-d3MTIH"
# Storage bucket for task archives (tar.gz); `archive_path` on a task version row is under it.
# `SupabaseStorage.download_file` in harbor 0.25.0 `storage/supabase.py` reads the same bucket.
PACKAGE_ARCHIVE_URL = PACKAGE_REGISTRY_URL.removesuffix("/rest/v1") + "/storage/v1/object/packages"

logger = logging.getLogger(__name__)

# `datacurve/deep-swe` on the Hub is a different benchmark with a similar name; do not swap them.
# One failed entry lookup fails the whole list. Failures are not cached, so the next lookup retries.
# registry.json names with '/' are listed from the Hub too (`list_package_datasets`).
PACKAGE_DATASETS = ("terminal-bench/terminal-bench-2-1", "datacurve/deep-swe-1-1")

# Custom dataset repository (the `repo_datasets_repo` setting) in upstream `registry.json` format,
# read with the GitHub token. A version is a commit sha, since `version` labels can be rebuilt.
REPO_DATASETS_BRANCH = "main"
REPO_REGISTRY_FILE = "registry.json"
# Concurrent task.toml reads from GitHub. Reading every task of a version is 500 requests, and
# they share the process's single GitHub client and token with other GitHub requests.
REPO_TASK_READS = 20
GITHUB_PREFIX = "https://github.com/"
# Where some registry.json tasks live (spider2-dbt, bird-bench, code-contests). Public dataset
# repositories, read with git like GitHub ones (`TaskTomlSync`).
HUGGING_FACE_PREFIX = "https://huggingface.co/"
GIT_SUFFIX = ".git"


def repo_datasets_git_url(repo: str) -> str:
    """The git URL harbor clones for a dataset of the `repo_datasets_repo` repo."""
    return f"{GITHUB_PREFIX}{repo}{GIT_SUFFIX}"


def github_repo(git_url: str) -> str:
    """A task's git URL as the `owner/name` the GitHub API takes. A URL not on GitHub comes back
    as is."""
    return git_url.removeprefix(GITHUB_PREFIX).removesuffix(GIT_SUFFIX)


class HarborRegistryError(Exception):
    """The registry could not be reached or answered in an unexpected shape."""


class PackageVersionNotFound(HarborRegistryError):
    """The registry answered, but no version matches the version spec. The request needs fixing."""


@dataclass(frozen=True, slots=True)
class Task:
    """One task in an entry: its name and the git coordinates of its definition."""

    name: str
    git_url: str
    git_commit_id: str
    path: str


@dataclass(frozen=True, slots=True)
class Dataset:
    """One registry entry, one (name, version) pair. Other versions of a name are other entries."""

    name: str
    version: str
    tasks: tuple[Task, ...]
    # The registry.json entry's description. The screen uses it when an admin wrote none.
    description: str = ""

    @property
    def task_names(self) -> tuple[str, ...]:
        return tuple(task.name for task in self.tasks)


@dataclass(frozen=True, slots=True)
class PackageDataset:
    """One dataset version from the package registry.

    The version is a digest (`sha256:...`), not a moving tag, so the record shows whether two runs
    used the same version. Task names are `org/name`, the shape harbor filters by.
    """

    name: str
    version: str
    task_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PackageTask:
    """One task in a package version. Package tasks have no git coordinates; the registry's task
    version row holds the instruction. Tests and solutions are only in the `archive_path` archive.
    """

    name: str
    instruction: str
    archive_path: str


@dataclass(frozen=True, slots=True)
class TaskLocation:
    """Everything needed to open one task definition on GitHub, including the entry it came from."""

    dataset: str
    version: str
    name: str
    git_url: str
    git_commit_id: str
    path: str


class HarborRegistryClient:
    """Client for registry.json and the package registry. Keeps each source's list for the life
    of the process.

    The file follows harbor's main branch and moves, so the cached list can drift from what the
    run image fetches. The screen therefore does not block entering values outside the list.
    """

    def __init__(
        self,
        *,
        github: GitHubClient | None = None,
        repo_datasets_repo: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = REGISTRY_TIMEOUT,
    ) -> None:
        self._http = MeteredAsyncClient("harbor_registry", transport=transport, timeout=timeout)
        self._datasets: list[Dataset] | None = None
        self._packages: list[PackageDataset] | None = None
        # The custom repository is read with the GitHub token. Without one there are no custom
        # datasets.
        self._github = github
        self._datasets_repo = repo_datasets_repo
        self._repo_head: list[Dataset] | None = None
        # A commit's content never changes, so caching per sha never goes stale.
        self._repo_at: dict[str, list[Dataset]] = {}
        # task.toml read per (repository, commit, task path). Never stale, for the same reason.
        self._task_tomls: dict[tuple[str, str, str], dict] = {}
        # Task declarations per (package, digest). A digest names fixed content, so never stale.
        self._package_tomls: dict[tuple[str, str], dict[str, dict]] = {}
        # Concurrent task.toml reads, counted here because it shares this object's GitHub client.
        self._repo_reads = asyncio.Semaphore(REPO_TASK_READS)

    async def __aenter__(self) -> "HarborRegistryClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def refresh(self) -> None:
        """Make the next list lookup reread all three sources. Per-commit reads stay valid."""
        self._datasets = None
        self._packages = None
        self._repo_head = None

    async def list_datasets(self) -> list[Dataset]:
        """Every (name, version) in the registry. Served from cache after the first call."""
        if self._datasets is None:
            self._datasets = _parsed(await self._get(REGISTRY_URL))
        return self._datasets

    async def list_package_datasets(self) -> list[PackageDataset]:
        """The latest version of each `PACKAGE_DATASETS` entry and of each registry.json name with
        '/'. Cached after the first call.

        harbor 0.25.0 resolves a name with '/' as a Hub package (`DatasetConfig.is_package`), so a
        registry.json entry with such a name runs as the Hub's version of that name, never as its
        own registry.json version and bare task names. A registry.json name the Hub has no latest
        version of is left out without failing the list; any other failure fails it, so nothing is
        cached.
        """
        if self._packages is None:
            try:
                listed = [await self._package_dataset(name) for name in PACKAGE_DATASETS]
            except PackageVersionNotFound as exc:
                # A configured package without a latest version is the registry's fault, not a
                # request to fix.
                raise HarborRegistryError(str(exc)) from exc
            named = {entry.name for entry in await self.list_datasets() if "/" in entry.name}
            for name in sorted(named - set(PACKAGE_DATASETS)):
                try:
                    listed.append(await self._package_dataset(name))
                except PackageVersionNotFound as exc:
                    logger.warning("%s left out of the package list: %s", name, exc)
            self._packages = listed
        return self._packages

    async def list_repo_datasets(self) -> list[Dataset]:
        """Datasets at the custom repository's `REPO_DATASETS_BRANCH` head. The version is that sha.

        Served from cache after the first call. Like the two lists above, a moved head shows after
        `refresh` or a process restart.
        """
        if self._github is None or not self._datasets_repo:
            return []
        if self._repo_head is None:
            try:
                [head, *_] = await self._github.list_commits(
                    self._datasets_repo, REPO_DATASETS_BRANCH
                )
            except ValueError as exc:
                raise GitHubError(f"{self._datasets_repo} has no commits") from exc
            self._repo_head = await self._repo_datasets(head.sha)
        return self._repo_head

    async def find_repo_dataset(self, name: str, sha: str) -> Dataset | None:
        """The custom dataset at that commit. Opens versions gone from the head through the commit a
        run or task set recorded. None if not sha-shaped or not a commit in the repository."""
        if (
            self._github is None
            or not self._datasets_repo
            or not re.fullmatch(COMMIT_SHA_PATTERN, sha)
        ):
            return None
        try:
            datasets = await self._repo_datasets(sha)
        except GitHubNotFound:
            # A missing commit and a private repository the token cannot read both return 404.
            # Answer as a missing version, but leave a hint for fixing the second case.
            logger.warning(
                "%s at %s is not readable, the commit is missing or the token cannot see it",
                self._datasets_repo,
                sha,
            )
            return None
        return next((entry for entry in datasets if entry.name == name), None)

    async def find_repo_task(self, dataset: str, version: str, task: str) -> TaskLocation | None:
        """A task's coordinates at the commit a run recorded, so the definition it ran opens."""
        entry = await self.find_repo_dataset(dataset, version)
        found = next((t for t in entry.tasks if t.name == task), None) if entry else None
        if entry is None or found is None:
            return None
        return TaskLocation(
            dataset=entry.name,
            version=entry.version,
            name=found.name,
            git_url=found.git_url,
            git_commit_id=found.git_commit_id,
            path=found.path,
        )

    async def read_task_tomls(self, tasks: Sequence[Task]) -> list[dict]:
        """Read each task's task.toml from GitHub at its git coordinates. Any failure raises
        GitHubError or HarborRegistryError. Only tasks missing from the DB copy
        (`services/task_tomls.py`) are read."""
        if self._github is None:
            raise GitHubError("task.toml cannot be read without a GitHub client")

        async def read(task: Task) -> dict:
            async with self._repo_reads:
                return await self._task_toml(
                    github_repo(task.git_url), task.git_commit_id, task.path
                )

        return list(await asyncio.gather(*(read(task) for task in tasks)))

    async def _task_toml(self, repo: str, ref: str, path: str) -> dict:
        assert self._github is not None
        if (repo, ref, path) not in self._task_tomls:
            content = await self._github.read_file(repo, f"{path}/task.toml", ref)
            try:
                self._task_tomls[(repo, ref, path)] = tomllib.loads(content)
            except tomllib.TOMLDecodeError as exc:
                raise HarborRegistryError(f"unexpected {path}/task.toml: {exc}") from exc
        return self._task_tomls[(repo, ref, path)]

    async def _repo_datasets(self, sha: str) -> list[Dataset]:
        """Every `registry.json` entry at that commit.

        Task git coordinates are filled with this repository and commit, as harbor does
        (`GitRepoRegistryClient._spec_to_metadata` in harbor 0.25.0).
        """
        assert self._github is not None
        if sha not in self._repo_at:
            content = await self._github.read_file(self._datasets_repo, REPO_REGISTRY_FILE, sha)
            self._repo_at[sha] = _parsed_repo(
                content, sha, repo_datasets_git_url(self._datasets_repo)
            )
        return self._repo_at[sha]

    async def find_task(self, dataset: str, version: str, task: str) -> TaskLocation | None:
        """The git coordinates of that task definition, or None.

        Exact (name, version) matches come first, then entries of the same name that have the task.
        With more than one there is no basis to choose, so it returns None.
        """
        candidates = [
            (entry, found)
            for entry in await self.list_datasets()
            if entry.name == dataset
            for found in [next((t for t in entry.tasks if t.name == task), None)]
            if found is not None
        ]
        exact = [pair for pair in candidates if pair[0].version == version]
        picked = exact or candidates
        if len(picked) != 1:
            return None
        entry, found = picked[0]
        return TaskLocation(
            dataset=entry.name,
            version=entry.version,
            name=found.name,
            git_url=found.git_url,
            git_commit_id=found.git_commit_id,
            path=found.path,
        )

    async def find_package_task(self, dataset: str, version: str, task: str) -> PackageTask | None:
        """The instruction and archive path of that task in one package version, or None.

        task accepts `org/name` or the last segment; a last segment shared by several orgs returns
        None.
        """
        try:
            version_id = await self._package_version_id(dataset, version)
        except PackageVersionNotFound:
            return None
        short_name = task.rpartition("/")[2]
        rows = await self._get_package(
            "dataset_version_task",
            {
                "select": (
                    "task_version:task_version_id!inner(instruction,archive_path,"
                    "package:package_id!inner(name,org:org_id(name)))"
                ),
                "dataset_version_id": f"eq.{version_id}",
                "task_version.package.name": f"eq.{short_name}",
            },
        )
        try:
            found = [
                PackageTask(
                    name=f"{row['task_version']['package']['org']['name']}/"
                    f"{row['task_version']['package']['name']}",
                    instruction=row["task_version"]["instruction"],
                    archive_path=row["task_version"]["archive_path"],
                )
                for row in rows  # type: ignore[union-attr]
            ]
        except (KeyError, TypeError) as exc:
            raise HarborRegistryError(f"unexpected package registry payload: {exc!r}") from exc
        # Read names from the rows the registry returned, rechecking the filter that was requested.
        picked = [entry for entry in found if task in (entry.name, entry.name.rpartition("/")[2])]
        return picked[0] if len(picked) == 1 else None

    async def _package_dataset(self, name: str) -> PackageDataset:
        # Query shape follows `resolve_dataset_version` (the tag path) and
        # `get_dataset_version_tasks` in harbor 0.25.0 `harbor/db/client.py`.
        org, short_name = name.split("/", 1)
        tags = await self._get_package(
            "dataset_version_tag",
            {
                "select": (
                    "dataset_version:dataset_version_id(id,content_hash),"
                    "package:package_id!inner(name,type,org:org_id!inner(name))"
                ),
                "tag": "eq.latest",
                "package.name": f"eq.{short_name}",
                "package.type": "eq.dataset",
                "package.org.name": f"eq.{org}",
            },
        )
        if tags == []:
            raise PackageVersionNotFound(f"no latest version of {name}")
        try:
            [tag] = tags  # type: ignore[misc]
            version = tag["dataset_version"]
            version_id, content_hash = version["id"], version["content_hash"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HarborRegistryError(f"no latest version of {name}: {exc!r}") from exc

        return PackageDataset(
            name=name,
            version=f"sha256:{content_hash}",
            task_names=await self._package_task_names(version_id),
        )

    async def package_dataset(self, name: str, ref: str) -> PackageDataset:
        """One package version, including pinned versions that are not latest. Raises
        PackageVersionNotFound if missing. Not cached like the lists; called only when the pinned
        version differs from latest."""
        version_id = await self._package_version_id(name, ref)
        return PackageDataset(
            name=name, version=ref, task_names=await self._package_task_names(version_id)
        )

    async def _package_task_names(self, version_id: str) -> tuple[str, ...]:
        rows = await self._get_package(
            "dataset_version_task",
            {
                "select": "task_version:task_version_id(package:package_id(name,org:org_id(name)))",
                "dataset_version_id": f"eq.{version_id}",
            },
        )
        try:
            return tuple(
                sorted(
                    f"{row['task_version']['package']['org']['name']}/"
                    f"{row['task_version']['package']['name']}"
                    for row in rows  # type: ignore[union-attr]
                )
            )
        except (KeyError, TypeError) as exc:
            raise HarborRegistryError(f"unexpected package registry payload: {exc!r}") from exc

    async def network_restricted_tasks(self, name: str, ref: str) -> frozenset[str]:
        """`org/name` of tasks in one package version whose agent phase network is not public.

        Read by harbor 0.25.0's rule (`resolve_trial_network_plan`): the `[agent]` declaration,
        then the `[environment]` base policy.
        """
        version_id = await self._package_version_id(name, ref)
        rows = await self._get_package(
            "dataset_version_task",
            {
                "select": (
                    "task_version:task_version_id(agent_config,environment_config,"
                    "package:package_id(name,org:org_id(name)))"
                ),
                "dataset_version_id": f"eq.{version_id}",
            },
        )
        try:
            return frozenset(
                f"{row['task_version']['package']['org']['name']}/"
                f"{row['task_version']['package']['name']}"
                for row in rows  # type: ignore[union-attr]
                if _agent_network_mode(row["task_version"]) != "public"
            )
        except (KeyError, TypeError) as exc:
            raise HarborRegistryError(f"unexpected package registry payload: {exc!r}") from exc

    async def package_task_tomls(self, name: str, ref: str) -> dict[str, dict]:
        """Each task's declaration in a package version, shaped like task.toml, keyed by `org/name`.
        The task version row's `metadata` and three `*_config` fields hold those task.toml tables.
        A digest (`sha256:...`) is read once per process; a tag can move, so it is read each time.
        """
        if (name, ref) in self._package_tomls:
            return self._package_tomls[(name, ref)]
        tomls = await self._read_package_task_tomls(name, ref)
        if ref.startswith("sha256:"):
            self._package_tomls[(name, ref)] = tomls
        return tomls

    async def _read_package_task_tomls(self, name: str, ref: str) -> dict[str, dict]:
        version_id = await self._package_version_id(name, ref)
        rows = await self._get_package(
            "dataset_version_task",
            {
                "select": (
                    "task_version:task_version_id(metadata,agent_config,verifier_config,"
                    "environment_config,package:package_id(name,org:org_id(name)))"
                ),
                "dataset_version_id": f"eq.{version_id}",
            },
        )
        try:
            return {
                f"{row['task_version']['package']['org']['name']}/"
                f"{row['task_version']['package']['name']}": {
                    "metadata": row["task_version"]["metadata"],
                    "agent": row["task_version"]["agent_config"],
                    "verifier": row["task_version"]["verifier_config"],
                    "environment": row["task_version"]["environment_config"],
                }
                for row in rows  # type: ignore[union-attr]
            }
        except (KeyError, TypeError) as exc:
            raise HarborRegistryError(f"unexpected package registry payload: {exc!r}") from exc

    async def _package_version_id(self, name: str, ref: str) -> str:
        """A version spec to a dataset_version id. Empty means the latest tag.

        Follows `VersionRef.parse` in harbor 0.25.0 `models/package/version_ref.py` and
        `resolve_dataset_version` in `db/client.py`. Digits only is a revision, a `sha256:` prefix
        is a digest, anything else is a tag.
        """
        org, short_name = name.split("/", 1)
        ref = ref or "latest"
        package = {
            "package.name": f"eq.{short_name}",
            "package.type": "eq.dataset",
            "package.org.name": f"eq.{org}",
        }
        joined = "package:package_id!inner(name,type,org:org_id!inner(name))"
        if ref.isdigit():
            table, key, match = "dataset_version", "id", {"revision": f"eq.{ref}"}
        elif ref.startswith("sha256:"):
            digest = ref.removeprefix("sha256:")
            table, key, match = "dataset_version", "id", {"content_hash": f"eq.{digest}"}
        else:
            table, key, match = "dataset_version_tag", "dataset_version_id", {"tag": f"eq.{ref}"}
        found = await self._get_package(table, {"select": f"{key},{joined}", **match, **package})
        if found == []:
            raise PackageVersionNotFound(f"no version {ref!r} of {name}")
        try:
            [row] = found  # type: ignore[misc]
            return row[key]
        except (ValueError, KeyError, TypeError) as exc:
            raise HarborRegistryError(f"no version {ref!r} of {name}: {exc!r}") from exc

    async def read_package_archive(self, archive_path: str) -> bytes | None:
        """The raw task archive (tar.gz) at a task version row's `archive_path`. None if storage
        has no such object.

        Both 400 with a `"error": "not_found"` body and 404 are treated as missing. Other failures
        are raised, as on the GitHub path.
        """
        url = f"{PACKAGE_ARCHIVE_URL}/{archive_path}"
        try:
            response = await self._http.get(url, headers=_package_headers())
        except httpx.HTTPError as exc:
            raise HarborRegistryError(f"package storage unreachable: {exc}") from exc

        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        if response.status_code == httpx.codes.BAD_REQUEST and _missing_object(response):
            return None
        if response.status_code != httpx.codes.OK:
            raise HarborRegistryError(f"HTTP {response.status_code} on {url}")
        return response.content

    async def _get_package(self, table: str, params: dict[str, str]) -> object:
        return await self._get(
            f"{PACKAGE_REGISTRY_URL}/{table}", params=params, headers=_package_headers()
        )

    async def _get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        try:
            response = await self._http.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise HarborRegistryError(f"harbor registry unreachable: {exc}") from exc

        if response.status_code != httpx.codes.OK:
            raise HarborRegistryError(f"HTTP {response.status_code} on {url}")

        try:
            return response.json()
        except json.JSONDecodeError as exc:
            raise HarborRegistryError(f"unexpected registry payload: {exc!r}") from exc


def _missing_object(response: httpx.Response) -> bool:
    try:
        return response.json().get("error") == "not_found"
    except (json.JSONDecodeError, AttributeError):
        return False


def _package_headers() -> dict[str, str]:
    return {"apikey": PACKAGE_REGISTRY_KEY, "Authorization": f"Bearer {PACKAGE_REGISTRY_KEY}"}


def _agent_network_mode(task_version: dict) -> str:
    """The agent phase network mode of one task version: the `[agent]` mode if set, otherwise the
    `[environment]` base policy.

    Without a mode, the base policy is no-network only when the legacy `allow_internet` is false
    (harbor 0.25.0 `_apply_legacy_allow_internet`); `allowed_hosts` without a mode stays public.
    """
    return phase_network_mode(task_version["agent_config"], task_version["environment_config"])


def phase_network_mode(phase: dict | None, environment: dict | None) -> str:
    """Network mode of one agent or verifier phase. The rule is in `_agent_network_mode`.
    harbor decides the verifier phase in the same order (`resolve_verifier_phase_policy`)."""
    phase = phase or {}
    if phase.get("network_mode"):
        return phase["network_mode"]
    environment = environment or {}
    if environment.get("network_mode"):
        return environment["network_mode"]
    if environment.get("allow_internet") is False and environment.get("allowed_hosts") is None:
        return "no-network"
    return "public"


def _parsed_repo(content: str, sha: str, git_url: str) -> list[Dataset]:
    try:
        body = json.loads(content)
        return [
            Dataset(
                name=entry["name"],
                version=sha,
                tasks=tuple(
                    Task(
                        name=task["name"],
                        git_url=git_url,
                        git_commit_id=sha,
                        path=task["path"],
                    )
                    for task in entry["tasks"]
                ),
                description=entry.get("description") or "",
            )
            for entry in body
        ]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise GitHubError(f"unexpected {REPO_REGISTRY_FILE} payload: {exc!r}") from exc


def _parsed(body: object) -> list[Dataset]:
    try:
        return [
            Dataset(
                name=entry["name"],
                version=entry["version"],
                tasks=tuple(
                    Task(
                        name=task["name"],
                        git_url=task["git_url"],
                        git_commit_id=task["git_commit_id"],
                        path=task["path"],
                    )
                    for task in entry["tasks"]
                ),
                description=entry.get("description") or "",
            )
            for entry in body  # type: ignore[union-attr]
        ]
    except (KeyError, TypeError) as exc:
        # A malformed 200 is still a registry problem; it must be 502, not 500.
        raise HarborRegistryError(f"unexpected registry payload: {exc!r}") from exc
