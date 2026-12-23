import httpx
import pytest

from studio.providers.harbor.registry import (
    PACKAGE_REGISTRY_KEY,
    PACKAGE_REGISTRY_URL,
    REGISTRY_URL,
    HarborRegistryClient,
    HarborRegistryError,
    PackageVersionNotFound,
)


def _task(name: str, *, commit: str = "69671fb", path: str | None = None) -> dict:
    return {
        "name": name,
        "git_url": "https://github.com/laude-institute/terminal-bench-2.git",
        "git_commit_id": commit,
        "path": path or name,
    }


REGISTRY = [
    {
        "name": "terminal-bench",
        "version": "2.0",
        "description": "…",
        "tasks": [_task("fix-git"), _task("regex-log")],
    },
    {"name": "swe-lancer-diamond", "version": "ic", "tasks": [_task("14127")]},
]


def _client(handler) -> HarborRegistryClient:
    return HarborRegistryClient(transport=httpx.MockTransport(handler))


async def test_list_datasets_keeps_the_name_version_pair_and_task_names():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == REGISTRY_URL
        return httpx.Response(200, json=REGISTRY)

    async with _client(handler) as registry:
        datasets = await registry.list_datasets()

    assert [(d.name, d.version) for d in datasets] == [
        ("terminal-bench", "2.0"),
        ("swe-lancer-diamond", "ic"),
    ]
    assert [task.name for task in datasets[0].tasks] == ["fix-git", "regex-log"]


async def test_find_task_returns_the_git_coordinates_of_an_exact_name_version_match():
    async with _client(lambda _r: httpx.Response(200, json=REGISTRY)) as registry:
        found = await registry.find_task("terminal-bench", "2.0", "fix-git")

    assert found is not None
    assert (found.dataset, found.version) == ("terminal-bench", "2.0")
    assert found.git_commit_id == "69671fb"
    assert found.path == "fix-git"


async def test_find_task_falls_back_to_another_version_of_the_same_dataset():
    # A dev run recorded a version that has since left the registry (terminal-bench-2-1).
    async with _client(lambda _r: httpx.Response(200, json=REGISTRY)) as registry:
        found = await registry.find_task("terminal-bench", "terminal-bench-2-1", "fix-git")

    assert found is not None
    # The caller must know what was picked instead for the screen to flag the mismatch.
    assert found.version == "2.0"


async def test_find_task_gives_up_when_more_than_one_version_has_that_task():
    ambiguous = [
        {"name": "swe-lancer-diamond", "version": "ic", "tasks": [_task("14127")]},
        {"name": "swe-lancer-diamond", "version": "manager", "tasks": [_task("14127")]},
    ]

    async with _client(lambda _r: httpx.Response(200, json=ambiguous)) as registry:
        # Nothing decides which definition to show, so show none rather than a wrong one.
        assert await registry.find_task("swe-lancer-diamond", "all", "14127") is None


async def test_find_task_is_none_for_a_dataset_the_registry_does_not_have():
    async with _client(lambda _r: httpx.Response(200, json=REGISTRY)) as registry:
        assert await registry.find_task("nonesuch", "1.0", "fix-git") is None


async def test_the_registry_is_fetched_once_and_then_served_from_the_cache():
    calls = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=REGISTRY)

    async with _client(handler) as registry:
        first = await registry.list_datasets()
        second = await registry.list_datasets()

    assert first == second
    assert len(calls) == 1


async def test_a_server_error_raises_a_registry_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    async with _client(handler) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_datasets()


async def test_a_malformed_payload_raises_a_registry_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        # A 200 without version. A malformed shape must still raise an exception that maps to 502.
        return httpx.Response(200, json=[{"name": "x", "tasks": []}])

    async with _client(handler) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_datasets()


async def test_a_body_that_is_not_json_raises_a_registry_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>404</html>")

    async with _client(handler) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_datasets()


async def test_a_transport_failure_raises_a_registry_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    async with _client(handler) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_datasets()


# Per (org, name) in `PACKAGE_DATASETS`: the latest version id, its digest and its tasks.
PACKAGES = {
    ("terminal-bench", "terminal-bench-2-1"): ("dv-1", "7d7bdc1c", ("regex-log", "fix-git")),
    ("datacurve", "deep-swe-1-1"): ("dv-2", "5affcd53", ("abs-module-cache-flags",)),
}


def _package_registry(tags=None, tasks=None, registry=(), packages=PACKAGES):
    """With `tags` or `tasks` given, every package gets that response. `registry` is registry.json,
    and a package missing from `packages` has no latest tag."""
    by_version = {
        f"eq.{version_id}": (org, names) for (org, _), (version_id, _, names) in packages.items()
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == REGISTRY_URL:
            return httpx.Response(200, json=list(registry))
        assert request.headers["apikey"] == PACKAGE_REGISTRY_KEY
        table = str(request.url.copy_with(query=None)).removeprefix(f"{PACKAGE_REGISTRY_URL}/")
        params = request.url.params
        if table == "dataset_version_tag":
            assert params["tag"] == "eq.latest"
            key = (
                params["package.org.name"].removeprefix("eq."),
                params["package.name"].removeprefix("eq."),
            )
            if key not in packages:
                return httpx.Response(200, json=[])
            version_id, digest, _ = packages[key]
            latest = [{"dataset_version": {"id": version_id, "content_hash": digest}}]
            return httpx.Response(200, json=latest if tags is None else tags)
        assert table == "dataset_version_task"
        org, names = by_version[params["dataset_version_id"]]
        rows = [
            {"task_version": {"package": {"name": name, "org": {"name": org}}}} for name in names
        ]
        return httpx.Response(200, json=rows if tasks is None else tasks)

    return handler


async def test_a_package_dataset_is_pinned_by_its_latest_digest_with_org_task_names():
    async with _client(_package_registry()) as registry:
        [terminal_bench, deepswe] = await registry.list_package_datasets()

    assert terminal_bench.name == "terminal-bench/terminal-bench-2-1"
    # latest moves; the version to record is the digest it points at now.
    assert terminal_bench.version == "sha256:7d7bdc1c"
    # The same shape harbor uses to filter a package's tasks.
    assert terminal_bench.task_names == ("terminal-bench/fix-git", "terminal-bench/regex-log")
    # v1.1, not `datacurve/deep-swe` at v1.0.
    assert deepswe.name == "datacurve/deep-swe-1-1"
    assert deepswe.version == "sha256:5affcd53"
    assert deepswe.task_names == ("datacurve/abs-module-cache-flags",)


async def test_a_registry_json_name_with_a_slash_is_listed_from_the_hub():
    """harbor runs such a name as the Hub package, so the Hub's latest digest and `org/name` tasks
    are listed. A name the Hub does not have is left out without failing the list."""
    registry_json = [
        {"name": name, "version": "1.0", "tasks": []}
        for name in ("scale-ai/swe-atlas-qna", "org/missing", "terminal-bench/terminal-bench-2-1")
    ]
    packages = {**PACKAGES, ("scale-ai", "swe-atlas-qna"): ("dv-3", "0e26bc03", ("task-1",))}
    async with _client(_package_registry(registry=registry_json, packages=packages)) as registry:
        listed = await registry.list_package_datasets()

    assert [(entry.name, entry.version, entry.task_names) for entry in listed] == [
        (
            "terminal-bench/terminal-bench-2-1",
            "sha256:7d7bdc1c",
            ("terminal-bench/fix-git", "terminal-bench/regex-log"),
        ),
        ("datacurve/deep-swe-1-1", "sha256:5affcd53", ("datacurve/abs-module-cache-flags",)),
        ("scale-ai/swe-atlas-qna", "sha256:0e26bc03", ("scale-ai/task-1",)),
    ]


async def test_a_hub_outage_for_a_registry_json_name_fails_the_list_without_caching_it():
    """Only a name the Hub has no latest version of is left out. An outage fails the list, so the
    next lookup asks again instead of keeping a list without that name."""
    registry_json = [{"name": "scale-ai/swe-atlas-qna", "version": "1.0", "tasks": []}]
    packages = {**PACKAGES, ("scale-ai", "swe-atlas-qna"): ("dv-3", "0e26bc03", ("task-1",))}
    answers = _package_registry(registry=registry_json, packages=packages)
    down = True

    def handler(request: httpx.Request) -> httpx.Response:
        if down and request.url.params.get("package.name") == "eq.swe-atlas-qna":
            return httpx.Response(503)
        return answers(request)

    async with _client(handler) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_package_datasets()
        down = False
        listed = await registry.list_package_datasets()

    assert [entry.name for entry in listed][-1] == "scale-ai/swe-atlas-qna"


async def test_a_package_dataset_without_a_latest_tag_raises_a_registry_error():
    """A registry problem (502), not `PackageVersionNotFound`, which callers answer as a version
    the request must fix (422)."""
    async with _client(_package_registry(tags=[])) as registry:
        with pytest.raises(HarborRegistryError) as raised:
            await registry.list_package_datasets()

    assert not isinstance(raised.value, PackageVersionNotFound)


async def test_a_redacted_package_task_raises_a_registry_error():
    # Inaccessible tasks come with a null task_version, and harbor rejects that version too.
    async with _client(_package_registry(tasks=[{"task_version": None}])) as registry:
        with pytest.raises(HarborRegistryError):
            await registry.list_package_datasets()


def _versioned_registry(versions: dict[str, dict], tasks: list[dict], seen: list):
    """One version table and its task list. `versions` maps a table name to the filter column and
    the response row."""

    def handler(request: httpx.Request) -> httpx.Response:
        table = str(request.url.copy_with(query=None)).removeprefix(f"{PACKAGE_REGISTRY_URL}/")
        seen.append((table, dict(request.url.params)))
        if table in versions:
            column, value, row = versions[table]
            assert request.url.params[column] == value
            assert request.url.params["package.org.name"] == "eq.datacurve"
            assert request.url.params["package.name"] == "eq.deep-swe-1-1"
            return httpx.Response(200, json=[row])
        assert table == "dataset_version_task"
        assert request.url.params["dataset_version_id"] == "eq.dv-1"
        return httpx.Response(200, json=[{"task_version": task} for task in tasks])

    return handler


def _task_version(name, agent=None, environment=None):
    return {
        "agent_config": agent,
        "environment_config": environment,
        "package": {"name": name, "org": {"name": "datacurve"}},
    }


ALLOWLIST = {"network_mode": "allowlist", "allowed_hosts": ["1.2.3.4"]}


async def test_network_restricted_tasks_follow_the_agent_phase_harbor_resolves():
    """The agent step policy is the `[agent]` declaration first, else the base policy in
    `[environment]`. Without a base mode, it is no-network only when the old `allow_internet` is
    false."""
    tasks = [
        _task_version("agent-off", {"network_mode": "no-network"}, {"network_mode": "public"}),
        _task_version("agent-allowlist", ALLOWLIST),
        _task_version("agent-public", {"network_mode": "public"}, {"network_mode": "no-network"}),
        _task_version("env-off", {"network_mode": None}, {"network_mode": "no-network"}),
        _task_version("legacy-off", {}, {"allow_internet": False}),
        _task_version("legacy-on", {}, {"allow_internet": True}),
        # With allowed hosts but no mode, harbor treats it as public too (and rejects a non-empty
        # list).
        _task_version("hosts-only", {}, {"allow_internet": False, "allowed_hosts": ["1.2.3.4"]}),
        _task_version("undeclared", None, None),
    ]
    seen = []
    versions = {"dataset_version": ("content_hash", "eq.5e1f", {"id": "dv-1"})}
    async with _client(_versioned_registry(versions, tasks, seen)) as registry:
        restricted = await registry.network_restricted_tasks(
            "datacurve/deep-swe-1-1", "sha256:5e1f"
        )

    assert restricted == {
        "datacurve/agent-off",
        "datacurve/agent-allowlist",
        "datacurve/env-off",
        "datacurve/legacy-off",
    }


@pytest.mark.parametrize(
    ("ref", "table", "column", "value", "row"),
    [
        # Same rules as `VersionRef.parse` in harbor 0.25.0; empty means the latest tag.
        ("", "dataset_version_tag", "tag", "eq.latest", {"dataset_version_id": "dv-1"}),
        ("v1.1", "dataset_version_tag", "tag", "eq.v1.1", {"dataset_version_id": "dv-1"}),
        ("3", "dataset_version", "revision", "eq.3", {"id": "dv-1"}),
        ("sha256:5e1f", "dataset_version", "content_hash", "eq.5e1f", {"id": "dv-1"}),
    ],
)
async def test_network_restricted_tasks_read_the_version_harbor_would_run(
    ref, table, column, value, row
):
    seen = []
    handler = _versioned_registry({table: (column, value, row)}, [], seen)
    async with _client(handler) as registry:
        assert await registry.network_restricted_tasks("datacurve/deep-swe-1-1", ref) == set()

    assert [name for name, _ in seen] == [table, "dataset_version_task"]


async def test_an_unknown_package_version_raises_a_registry_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    async with _client(handler) as registry:
        with pytest.raises(PackageVersionNotFound):
            await registry.network_restricted_tasks("datacurve/deep-swe-1-1", "sha256:5e1f")


def _instruction_row(org, name, instruction):
    return {
        "instruction": instruction,
        "archive_path": f"packages/{org}/{name}/8d8d89e2/dist.tar.gz",
        "package": {"name": name, "org": {"name": org}},
    }


@pytest.mark.parametrize(
    "task", ["pwntools-tube-multiplexing", "datacurve/pwntools-tube-multiplexing"]
)
async def test_find_package_task_reads_the_instruction_from_the_registry_row(task):
    """The screen and analyst pass only the last segment; direct API callers pass `org/name`."""
    seen = []
    versions = {"dataset_version": ("content_hash", "eq.5e1f", {"id": "dv-1"})}
    rows = [_instruction_row("datacurve", "pwntools-tube-multiplexing", "Add a tube multiplexer.")]
    async with _client(_versioned_registry(versions, rows, seen)) as registry:
        found = await registry.find_package_task("datacurve/deep-swe-1-1", "sha256:5e1f", task)

    assert found is not None
    assert found.name == "datacurve/pwntools-tube-multiplexing"
    assert found.instruction == "Add a tube multiplexer."
    assert found.archive_path.endswith("/pwntools-tube-multiplexing/8d8d89e2/dist.tar.gz")
    # Fetch only that one name, not every task in the version; each instruction is several KB.
    [_, (_, params)] = seen
    assert params["task_version.package.name"] == "eq.pwntools-tube-multiplexing"


async def test_find_package_task_is_none_for_a_task_of_another_org():
    versions = {"dataset_version": ("content_hash", "eq.5e1f", {"id": "dv-1"})}
    rows = [_instruction_row("datacurve", "fix-git", "x")]
    async with _client(_versioned_registry(versions, rows, [])) as registry:
        found = await registry.find_package_task(
            "datacurve/deep-swe-1-1", "sha256:5e1f", "terminal-bench/fix-git"
        )

    assert found is None


async def test_find_package_task_is_none_when_two_orgs_share_the_short_name():
    """Given only the last segment and two tasks of that name in different orgs, nothing decides
    which definition it is."""
    versions = {"dataset_version": ("content_hash", "eq.5e1f", {"id": "dv-1"})}
    rows = [
        _instruction_row("datacurve", "fix-git", "a"),
        _instruction_row("terminal-bench", "fix-git", "b"),
    ]
    async with _client(_versioned_registry(versions, rows, [])) as registry:
        found = await registry.find_package_task("datacurve/deep-swe-1-1", "sha256:5e1f", "fix-git")

    assert found is None


async def test_find_package_task_names_the_task_from_the_returned_row():
    """If the registry returns another task instead of applying the name filter, do not carry its
    instruction."""
    versions = {"dataset_version": ("content_hash", "eq.5e1f", {"id": "dv-1"})}
    rows = [_instruction_row("datacurve", "other-task", "x")]
    async with _client(_versioned_registry(versions, rows, [])) as registry:
        found = await registry.find_package_task("datacurve/deep-swe-1-1", "sha256:5e1f", "fix-git")

    assert found is None


async def test_find_package_task_is_none_for_an_unknown_version():
    async with _client(lambda _r: httpx.Response(200, json=[])) as registry:
        found = await registry.find_package_task("datacurve/deep-swe-1-1", "sha256:5e1f", "x")

    assert found is None
