import io
import json
import tarfile
from base64 import b64encode

import httpx
import pytest

from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import HarborRegistryClient, HarborRegistryError
from studio.services.tasks import TaskNotFound, read_task_definition

REGISTRY = [
    {
        "name": "terminal-bench",
        "version": "2.0",
        "tasks": [
            {
                "name": "fix-git",
                "git_url": "https://github.com/laude-institute/terminal-bench-2.git",
                "git_commit_id": "69671fb",
                "path": "fix-git",
            }
        ],
    },
    {
        "name": "swebench-verified",
        "version": "1.0",
        "tasks": [
            {
                "name": "django__django-15098",
                "git_url": "https://github.com/laude-institute/harbor-datasets.git",
                "git_commit_id": "8672367",
                "path": "datasets/swebench-verified/django__django-15098",
            }
        ],
    },
]

INSTRUCTION = "I just made some changes to my personal site and checked out master."

# tests/config.json of a swebench task, checked against django__django-15098 in
# harbor-datasets@8672367.
TESTS_CONFIG = {
    "repo": "django/django",
    "instance_id": "django__django-15098",
    "patch": "diff --git a/x.py b/x.py\n-old\n+new\n",
    "FAIL_TO_PASS": json.dumps(["test_get_language_from_path_real (i18n.tests.MiscTests)"]),
    "PASS_TO_PASS": json.dumps(["test_round_away_from_one (i18n.tests.UtilsTests)"]),
}

SOLVE_SH = "#!/bin/bash\ngit checkout -b recovery-branch\n"


def _contents(body: str) -> httpx.Response:
    return httpx.Response(
        200, json={"encoding": "base64", "content": b64encode(body.encode()).decode()}
    )


def _github(files: dict[str, str]) -> GitHubClient:
    """Path to body; paths missing from the table are 404."""

    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, body in files.items():
            if request.url.path.endswith(suffix):
                return _contents(body)
        return httpx.Response(404, json={"message": "Not Found"})

    return GitHubClient(token=None, transport=httpx.MockTransport(handler))


def _registry(entries: list[dict] | None = None) -> HarborRegistryClient:
    return HarborRegistryClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=entries or REGISTRY))
    )


async def test_a_swebench_task_carries_its_test_lists_and_gold_diff():
    github = _github({"instruction.md": INSTRUCTION, "tests/config.json": json.dumps(TESTS_CONFIG)})

    async with _registry() as registry, github:
        definition = await read_task_definition(
            registry, github, "swebench-verified", "1.0", "django__django-15098"
        )

    assert definition.instruction == INSTRUCTION
    assert definition.fail_to_pass == ["test_get_language_from_path_real (i18n.tests.MiscTests)"]
    assert definition.pass_to_pass == ["test_round_away_from_one (i18n.tests.UtilsTests)"]
    # gold uses the diff from config.json; solve.sh wraps that diff in a heredoc.
    assert definition.solution == TESTS_CONFIG["patch"]
    assert definition.solution_format == "diff"


async def test_a_task_without_a_tests_config_falls_back_to_the_solution_script():
    github = _github({"instruction.md": INSTRUCTION, "solution/solve.sh": SOLVE_SH})

    async with _registry() as registry, github:
        definition = await read_task_definition(
            registry, github, "terminal-bench", "2.0", "fix-git"
        )

    # FAIL→PASS and PASS→PASS exist only in the swebench family; otherwise leave them empty.
    assert definition.fail_to_pass is None
    assert definition.pass_to_pass is None
    assert definition.solution == SOLVE_SH
    assert definition.solution_format == "script"
    # Left empty where there is no task.toml.
    assert definition.task_toml is None


async def test_a_task_carries_its_task_toml_as_written():
    """The task detail's Environment shows the raw text in its collapsible details."""
    toml = "[agent]\ntimeout_sec = 900.0\n"
    github = _github({"instruction.md": INSTRUCTION, "task.toml": toml})

    async with _registry() as registry, github:
        definition = await read_task_definition(
            registry, github, "terminal-bench", "2.0", "fix-git"
        )

    assert definition.task_toml == toml


async def test_the_version_actually_picked_comes_back_so_the_screen_can_flag_a_mismatch():
    github = _github({"instruction.md": INSTRUCTION, "solution/solve.sh": SOLVE_SH})

    async with _registry() as registry, github:
        definition = await read_task_definition(
            registry, github, "terminal-bench", "terminal-bench-2-1", "fix-git"
        )

    assert definition.version == "2.0"
    assert definition.git_commit_id == "69671fb"
    assert definition.path == "fix-git"


async def test_a_task_with_no_solution_file_still_returns_the_statement():
    github = _github({"instruction.md": INSTRUCTION})

    async with _registry() as registry, github:
        definition = await read_task_definition(
            registry, github, "terminal-bench", "2.0", "fix-git"
        )

    assert definition.instruction == INSTRUCTION
    assert definition.solution is None
    assert definition.solution_format is None


async def test_a_task_the_registry_cannot_place_is_rejected():
    github = _github({"instruction.md": INSTRUCTION})

    async with _registry() as registry, github:
        with pytest.raises(TaskNotFound):
            await read_task_definition(registry, github, "terminal-bench", "2.0", "nonesuch")


async def test_a_task_directory_without_an_instruction_is_rejected():
    github = _github({"solution/solve.sh": SOLVE_SH})

    async with _registry() as registry, github:
        with pytest.raises(TaskNotFound):
            await read_task_definition(registry, github, "terminal-bench", "2.0", "fix-git")


ARCHIVE_PATH = "packages/terminal-bench/fix-git/16948b98/dist.tar.gz"


def _archive(files: dict[str, str]) -> bytes:
    """A task bundle (tar.gz) of path to body."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, body in files.items():
            data = body.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


EMPTY_ARCHIVE = _archive({})

# The body storage returns with 400 for a missing object, as observed.
MISSING_OBJECT = {
    "statusCode": "404",
    "error": "not_found",
    "message": "Object not found",
    "code": "NoSuchKey",
}


def _package_registry(
    instruction_rows: list[dict], archive: bytes | httpx.Response = EMPTY_ARCHIVE
) -> HarborRegistryClient:
    """Give `dv-1` for the version lookup, `instruction_rows` for that version's tasks, and
    `archive` at storage's `ARCHIVE_PATH`; storage returns a given response as is."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/storage/v1/object/packages/{ARCHIVE_PATH}"):
            if isinstance(archive, httpx.Response):
                return archive
            return httpx.Response(200, content=archive)
        if request.url.path.endswith("/dataset_version"):
            return httpx.Response(200, json=[{"id": "dv-1"}])
        assert request.url.path.endswith("/dataset_version_task")
        rows = [{"archive_path": ARCHIVE_PATH, **row} for row in instruction_rows]
        return httpx.Response(200, json=[{"task_version": row} for row in rows])

    return HarborRegistryClient(transport=httpx.MockTransport(handler))


# The second name is not in `PACKAGE_DATASETS`; as on submission, the '/' in the name marks a
# package.
@pytest.mark.parametrize("dataset", ["terminal-bench/terminal-bench-2-1", "acme/demo-1"])
async def test_a_package_task_carries_the_registry_instruction_without_git_coordinates(dataset):
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    rows = [{"instruction": INSTRUCTION, "package": package}]
    # Package tasks are not read from GitHub, so everything is 404.
    github = _github({})

    async with _package_registry(rows) as registry, github:
        definition = await read_task_definition(
            registry, github, dataset, "sha256:7d7bdc1c", "fix-git"
        )

    assert definition.dataset == dataset
    assert definition.version == "sha256:7d7bdc1c"
    assert definition.name == "terminal-bench/fix-git"
    assert definition.instruction == INSTRUCTION
    assert (definition.git_url, definition.git_commit_id, definition.path) == ("", "", "")
    assert definition.solution is None


async def test_a_package_task_the_registry_cannot_place_is_rejected():
    github = _github({})

    async with _package_registry([]) as registry, github:
        with pytest.raises(TaskNotFound):
            await read_task_definition(
                registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "nonesuch"
            )


async def test_a_package_task_with_an_empty_instruction_is_rejected():
    # Same as the GitHub path rejecting a task without `instruction.md`.
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    github = _github({})

    async with _package_registry([{"instruction": "", "package": package}]) as registry, github:
        with pytest.raises(TaskNotFound):
            await read_task_definition(
                registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "fix-git"
            )


async def test_a_package_task_without_a_tests_config_carries_the_solution_script():
    # The shape of terminal-bench 2.1's fix-git bundle, without tests/config.json.
    archive = _archive(
        {"instruction.md": INSTRUCTION, "solution/solve.sh": SOLVE_SH, "task.toml": "[agent]\n"}
    )
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    github = _github({})

    async with (
        _package_registry([{"instruction": INSTRUCTION, "package": package}], archive) as registry,
        github,
    ):
        definition = await read_task_definition(
            registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "fix-git"
        )

    assert definition.fail_to_pass is None
    assert definition.pass_to_pass is None
    assert definition.solution == SOLVE_SH
    assert definition.solution_format == "script"
    # A Hub task's raw text is the task.toml inside the bundle.
    assert definition.task_toml == "[agent]\n"


# Key shape of DeepSWE v1.1's tests/config.json, checked in the pwntools-tube-multiplexing bundle.
# Lists come as lists, not JSON strings.
DEEPSWE_CONFIG = {
    "base_commit": "0f3a9c1",
    "f2p_node_ids": ["tests/test_tube.py::test_multiplex"],
    "p2p_node_ids": ["tests/test_tube.py::test_recvline"],
    "grade": {},
}
SOLUTION_PATCH = "diff --git a/pwnlib/tubes/tube.py b/pwnlib/tubes/tube.py\n-old\n+new\n"


async def test_a_deepswe_package_task_carries_its_test_lists_and_gold_patch():
    archive = _archive(
        {
            "instruction.md": INSTRUCTION,
            "tests/config.json": json.dumps(DEEPSWE_CONFIG),
            "solution/solution.patch": SOLUTION_PATCH,
            # solve.sh is a script that applies the patch; the diff is used when present.
            "solution/solve.sh": SOLVE_SH,
        }
    )
    package = {"name": "pwntools-tube-multiplexing", "org": {"name": "datacurve"}}
    github = _github({})

    async with (
        _package_registry([{"instruction": INSTRUCTION, "package": package}], archive) as registry,
        github,
    ):
        definition = await read_task_definition(
            registry, github, "datacurve/deep-swe-1-1", "sha256:5affcd53", package["name"]
        )

    assert definition.fail_to_pass == DEEPSWE_CONFIG["f2p_node_ids"]
    assert definition.pass_to_pass == DEEPSWE_CONFIG["p2p_node_ids"]
    assert definition.solution == SOLUTION_PATCH
    assert definition.solution_format == "diff"


async def test_a_package_tests_config_of_an_unknown_shape_is_a_registry_error():
    # A swebench-shaped config in a package bundle has no keys; that differs from no definition
    # (404).
    archive = _archive({"tests/config.json": json.dumps(TESTS_CONFIG)})
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    github = _github({})

    async with (
        _package_registry([{"instruction": INSTRUCTION, "package": package}], archive) as registry,
        github,
    ):
        with pytest.raises(HarborRegistryError):
            await read_task_definition(
                registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "fix-git"
            )


async def test_a_broken_package_archive_is_a_registry_error():
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    github = _github({})

    async with (
        _package_registry(
            [{"instruction": INSTRUCTION, "package": package}], b"not a tarball"
        ) as registry,
        github,
    ):
        with pytest.raises(HarborRegistryError):
            await read_task_definition(
                registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "fix-git"
            )


# 400 is the observed response; 404 is folded in too so as not to depend on that observation.
@pytest.mark.parametrize(
    "missing",
    [httpx.Response(400, json=MISSING_OBJECT), httpx.Response(404, json=MISSING_OBJECT)],
    ids=["400-not-found", "404"],
)
async def test_a_package_task_whose_archive_is_missing_still_returns_the_statement(missing):
    # Same as the GitHub path carrying the instruction of a task without a solution file.
    package = {"name": "fix-git", "org": {"name": "terminal-bench"}}
    github = _github({})

    async with (
        _package_registry([{"instruction": INSTRUCTION, "package": package}], missing) as registry,
        github,
    ):
        definition = await read_task_definition(
            registry, github, "terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", "fix-git"
        )

    assert definition.instruction == INSTRUCTION
    assert definition.fail_to_pass is None
    assert definition.solution is None
    assert definition.solution_format is None
