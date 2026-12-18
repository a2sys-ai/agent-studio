"""Gathers one task definition from its dataset repo on GitHub, or, for package datasets, from the
registry's task version row and task archive.

Kept apart from the run artifact reads in GCS, so one stays visible when the other is down.
"""

import asyncio
import io
import json
import tarfile

from studio.models.task import TaskDefinition
from studio.providers.github import GitHubClient, GitHubError, GitHubNotFound
from studio.providers.harbor.registry import (
    HarborRegistryClient,
    HarborRegistryError,
    TaskLocation,
)

INSTRUCTION_FILE = "instruction.md"
TASK_TOML_FILE = "task.toml"
# Only swebench-style datasets and DeepSWE have it. It holds the test list, with different key names
# in the two.
TESTS_CONFIG_FILE = "tests/config.json"
SOLUTION_FILE = "solution/solve.sh"
# DeepSWE's gold diff. Unlike swebench, its `tests/config.json` has no diff.
SOLUTION_PATCH_FILE = "solution/solution.patch"

GIT_SUFFIX = ".git"
GITHUB_PREFIX = "https://github.com/"


class TaskNotFound(Exception):
    """The registry could not locate the task, or there is no definition where it pointed."""


async def read_task_definition(
    registry: HarborRegistryClient,
    github: GitHubClient,
    dataset: str,
    version: str,
    task: str,
) -> TaskDefinition:
    """The task's description, test list and solution. No description means no definition."""
    # Same rule as submission (`runs._network_restricted`): a dataset name containing '/' is a
    # package.
    if "/" in dataset:
        return await _package_task_definition(registry, dataset, version, task)
    location = await _locate(registry, dataset, version, task)
    repo = _repo_of(location.git_url)
    try:
        instruction = await _read(github, repo, location, INSTRUCTION_FILE)
    except GitHubNotFound as exc:
        raise TaskNotFound(f"{location.path} has no {INSTRUCTION_FILE}") from exc

    tests_config = await _optional(github, repo, location, TESTS_CONFIG_FILE)
    if tests_config is not None:
        fail_to_pass, pass_to_pass, solution = _from_tests_config(tests_config)
        solution_format = "diff"
    else:
        fail_to_pass = pass_to_pass = None
        solution = await _optional(github, repo, location, SOLUTION_FILE)
        solution_format = "script" if solution is not None else None
    task_toml = await _optional(github, repo, location, TASK_TOML_FILE)

    return TaskDefinition(
        dataset=location.dataset,
        version=location.version,
        name=location.name,
        git_url=location.git_url,
        git_commit_id=location.git_commit_id,
        path=location.path,
        instruction=instruction,
        fail_to_pass=fail_to_pass,
        pass_to_pass=pass_to_pass,
        solution=solution,
        solution_format=solution_format,
        task_toml=task_toml,
    )


async def read_task_files(
    registry: HarborRegistryClient,
    github: GitHubClient,
    dataset: str,
    version: str,
    task: str,
    names: tuple[str, ...],
) -> dict[str, str]:
    """Raw contents of the files in `names` that exist in the task directory. Missing files are
    left out.

    A package task's instruction comes from the registry row when the archive lacks it.
    """
    if "/" in dataset:
        found = await registry.find_package_task(dataset, version, task)
        if found is None:
            raise TaskNotFound(f"{dataset}/{task} is not in the package registry")
        archive = await registry.read_package_archive(found.archive_path)
        files = {} if archive is None else _unpacked(archive, names)
        if INSTRUCTION_FILE in names and INSTRUCTION_FILE not in files and found.instruction:
            files[INSTRUCTION_FILE] = found.instruction
        return files
    location = await _locate(registry, dataset, version, task)
    repo = _repo_of(location.git_url)
    read = await asyncio.gather(*(_optional(github, repo, location, name) for name in names))
    return {name: content for name, content in zip(names, read, strict=True) if content is not None}


async def _locate(
    registry: HarborRegistryClient, dataset: str, version: str, task: str
) -> TaskLocation:
    # Custom datasets are not in the upstream registry, so look up coordinates at the recorded
    # commit first; a version that is not a commit sha goes upstream directly.
    location = await registry.find_repo_task(dataset, version, task)
    if location is None:
        location = await registry.find_task(dataset, version, task)
    if location is None:
        raise TaskNotFound(f"{dataset}/{task} is not in the harbor registry")
    return location


async def _package_task_definition(
    registry: HarborRegistryClient, dataset: str, version: str, task: str
) -> TaskDefinition:
    """Package tasks have no git coordinates, so those fields are empty. The instruction comes from
    the registry row, the test list and solution from the task archive it points to.

    With `tests/config.json` (DeepSWE) the solution is `solution/solution.patch`, otherwise
    `solution/solve.sh`. Without the archive in storage only the instruction is included.
    """
    found = await registry.find_package_task(dataset, version, task)
    if found is None:
        raise TaskNotFound(f"{dataset}/{task} is not in the package registry")
    if not found.instruction:
        raise TaskNotFound(f"{dataset}/{task} has no instruction in the package registry")

    archive = await registry.read_package_archive(found.archive_path)
    files = (
        {}
        if archive is None
        else _unpacked(
            archive, (TESTS_CONFIG_FILE, SOLUTION_PATCH_FILE, SOLUTION_FILE, TASK_TOML_FILE)
        )
    )
    tests_config = files.get(TESTS_CONFIG_FILE)
    if tests_config is not None:
        fail_to_pass, pass_to_pass = _from_package_tests_config(tests_config)
        solution = files.get(SOLUTION_PATCH_FILE)
        solution_format = "diff" if solution is not None else None
    else:
        fail_to_pass = pass_to_pass = None
        solution = files.get(SOLUTION_FILE)
        solution_format = "script" if solution is not None else None

    return TaskDefinition(
        dataset=dataset,
        version=version,
        name=found.name,
        git_url="",
        git_commit_id="",
        path="",
        instruction=found.instruction,
        fail_to_pass=fail_to_pass,
        pass_to_pass=pass_to_pass,
        solution=solution,
        solution_format=solution_format,
        task_toml=files.get(TASK_TOML_FILE),
    )


def _unpacked(archive: bytes, names: tuple[str, ...]) -> dict[str, str]:
    """Raw contents of the files in `names` present in the task archive. Missing files vary by
    dataset, so they are left out.

    A broken archive is a registry problem, raised as `HarborRegistryError` and folded into a 502.
    """
    found: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            for name in names:
                try:
                    member = bundle.extractfile(name)
                except KeyError:
                    continue
                if member is not None:
                    found[name] = member.read().decode()
    except (tarfile.TarError, OSError, EOFError, UnicodeDecodeError) as exc:
        raise HarborRegistryError(f"unexpected package archive: {exc!r}") from exc
    return found


def _from_package_tests_config(content: str) -> tuple[list[str], list[str]]:
    """The two test lists in DeepSWE's `tests/config.json`. Unlike swebench, the keys are
    `f2p_node_ids` and `p2p_node_ids` and the values are lists, not JSON strings."""
    try:
        payload = json.loads(content)
        fail_to_pass, pass_to_pass = payload["f2p_node_ids"], payload["p2p_node_ids"]
        if not isinstance(fail_to_pass, list) or not isinstance(pass_to_pass, list):
            raise TypeError("node id lists are not lists")
        return fail_to_pass, pass_to_pass
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise HarborRegistryError(f"unexpected {TESTS_CONFIG_FILE} payload: {exc!r}") from exc


def _from_tests_config(content: str) -> tuple[list[str] | None, list[str] | None, str | None]:
    """The two test lists and the gold diff from `tests/config.json`.

    Both lists arrive as strings holding JSON, not lists. A malformed 200 differs from a missing
    definition and is not our bug either, so callers fold it into a 502, not a 404.
    """
    try:
        payload = json.loads(content)
        return (
            json.loads(payload["FAIL_TO_PASS"]),
            json.loads(payload["PASS_TO_PASS"]),
            payload.get("patch"),
        )
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise GitHubError(f"unexpected {TESTS_CONFIG_FILE} payload: {exc!r}") from exc


async def _read(github: GitHubClient, repo: str, location: TaskLocation, name: str) -> str:
    return await github.read_file(repo, f"{location.path}/{name}", location.git_commit_id)


async def _optional(
    github: GitHubClient, repo: str, location: TaskLocation, name: str
) -> str | None:
    """A file some datasets have and others do not. Missing is not an error."""
    try:
        return await _read(github, repo, location, name)
    except GitHubNotFound:
        return None


def _repo_of(git_url: str) -> str:
    """`https://github.com/owner/repo.git` → `owner/repo`."""
    return git_url.removeprefix(GITHUB_PREFIX).removesuffix(GIT_SUFFIX)
