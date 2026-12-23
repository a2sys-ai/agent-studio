import asyncio
import io
import json
import logging
import socket
import zipfile
from base64 import b64encode
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from tempfile import NamedTemporaryFile
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
import yaml
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from kubernetes_asyncio.config import ConfigException
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from demo_data import DEMO_API_KEY
from run_variants import new_variant_id
from studio.api import deps
from studio.api import runs as runs_api
from studio.api.agents import get_github_client, get_package_index_client
from studio.api.api_keys import get_llm_client
from studio.api.catalog import get_openrouter_client, get_registry_client
from studio.api.deps import DEMO_USER, get_current_user, require_dataset_admin
from studio.api.runs import (
    get_gcs_client,
    get_trace_gcs_client,
    get_trace_source_uri,
    get_trace_usage_reader,
    load_run,
)
from studio.api.runs import router as runs_router
from studio.core.config import IN_CLUSTER, ExecutionCluster, Settings, get_settings
from studio.core.errors import BadGateway, Conflict, NotFound
from studio.database.base import naive_utcnow
from studio.database.tables import (
    Agent,
    ExperimentAgent,
    Role,
    Run,
    RunStatus,
    RunVariant,
    User,
)
from studio.main import create_app
from studio.models.run import (
    MAX_CONFIG_SPEC_LENGTH,
    MAX_REPEATS,
    MAX_TAG_LENGTH,
    MAX_TAGS,
)
from studio.models.scoring import SCORING_METHODS
from studio.providers import k8s
from studio.providers.gcp.gcs import GCSClient
from studio.providers.gcp.span import parse_spans
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import (
    PACKAGE_REGISTRY_URL,
    REGISTRY_URL,
    HarborRegistryClient,
)
from studio.providers.llm.openai_compatible import DEFAULT_BASE_URLS, LlmClient
from studio.providers.llm.openrouter import OpenRouterClient
from studio.providers.package_index import PackageIndexClient
from studio.services import bench, execution_clusters, run_bundle
from studio.services import runs as runs_service
from studio.services.api_keys import upsert_api_key
from studio.services.run_bundle import MAX_TRIALS
from studio.services.runs import (
    OVER_CAPACITY,
    RUNTIMES,
    _base_url_env,
    _model_name,
)

# One finished run row. POST is the submission path and cannot create such rows, so it is inserted
# directly.
FINISHED_RUN = {
    "run_id": "ap-under-test",
    "agent": "agent-prototype",
    "agent_ref": "main",
    "agent_git_sha": "9a1b2c3",
    "config": "baseline",
    "config_sha": "c598781c7e85",
    "model": "custom/solar-pro3",
    "benchmark": "bench",
    "subset": "all",
    "status": RunStatus.COMPLETED,
    "resolved": 3,
    "done": 10,
    "cost_usd": 1.25,
    "run_by": "user@example.com",
    "started_at": datetime(2026, 7, 12, 14, 28, 4),
    "finished_at": datetime(2026, 7, 12, 15, 10, 11),
    "source_uri": "gs://example-agent-studio-runs-dev/runs/ap-under-test/",
}

# The screen sends the 40-character sha the GitHub API gave as is; it need not be a real commit.
# It is named because the value must match in the request, the history and the run arguments, and
# 40 characters cannot be matched by eye.
COMMIT_SHA = "fe73d9e1fe73d9e1fe73d9e1fe73d9e1fe73d9e1"

# What the experiment definition screen sends. agent_id must be a registered Agent, so tests fill
# it.
START = {
    "run_name": "gemini-flash-fix-git",
    "commit_sha": COMMIT_SHA,
    "model": "openrouter/google/gemini-2.5-flash-lite",
    "dataset": "terminal-bench",
    "dataset_version": "2.0",
    "task_names": ["fix-git"],
    "n_concurrent_trials": 1,
}


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "local")
    # A viewer cannot create Experiments, so the writing tests run as a member.
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.MEMBER}))
    # Assertions in this file compare model_env exactly. Settings also reads .env (model_config in
    # config.py), so on machines with a token, git credentials would slip in and break tests because
    # of the environment, not the code. Env vars win over the file and an empty value reads as no
    # token; tests of the token path set it again themselves.
    monkeypatch.setenv("GITHUB_TOKEN", "")
    monkeypatch.setenv("REPO_DATASETS_REPO", REPO_DATASETS_REPO)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def insert_run(app, **overrides) -> str:
    """Insert one bench history row directly into the DB and return its id."""

    async def _insert() -> str:
        async with app.state.session_factory() as session:
            run = Run(**(FINISHED_RUN | overrides))
            run.variant_id = await new_variant_id(session, run.agent_id)
            session.add(run)
            await session.commit()
            return str(run.id)

    return asyncio.run(_insert())


def demo_experiment(client: TestClient) -> str:
    """The one experiment the seed adds; all the seed's Agents are linked to it."""
    return client.get("/api/experiments").json()[0]["id"]


def registered_agent(client: TestClient, *, monorepo: bool = False) -> dict:
    """One Agent the seed added; submission requires a registered Agent.

    Submission differs for packages at the repo root and in a subdirectory, so pick one. Agents with
    runs are skipped: FKs keep them from being deleted, and the seed's entry_file would skew kwargs
    assertions.
    """
    agents = client.get(f"/api/experiments/{demo_experiment(client)}/agents").json()
    return next(
        agent
        for agent in agents
        if bool(agent["package_dir"]) is monorepo and agent["run_count"] == 0
    )


def stub_bench_start(monkeypatch, *, raises: Exception | None = None) -> list[dict]:
    """Intercept bench.start and record only the arguments; unit tests never call a real cluster."""
    calls: list[dict] = []

    async def fake_start(**kwargs):
        calls.append(kwargs)
        if raises is not None:
            raise raises
        return bench.BenchRun(run_id=kwargs["run_id"], phase=bench.BenchPhase.PENDING)

    monkeypatch.setattr(bench, "start", fake_start)
    return calls


def stub_bench_purge(monkeypatch, *, raises: Exception | None = None) -> list[str]:
    """Intercept bench.purge and record only run_id; what it clears is covered by the bench
    tests."""
    calls: list[str] = []

    async def fake_purge(run_id, cluster):
        calls.append(run_id)
        if raises is not None:
            raise raises

    monkeypatch.setattr(bench, "purge", fake_purge)
    return calls


def stub_bench_stop(monkeypatch, *, raises: Exception | None = None) -> list[str]:
    calls: list[str] = []

    async def fake_stop(run_id, cluster):
        calls.append(run_id)
        if raises is not None:
            raise raises

    monkeypatch.setattr(bench, "stop", fake_stop)
    return calls


# The upstream response for START's model; the submission path reads the context window here.
MODEL_CATALOG = {
    "data": [
        {
            "id": "google/gemini-2.5-flash-lite",
            "pricing": {"prompt": "0.0000001", "completion": "0.0000004"},
            "context_length": 1048576,
        }
    ]
}


# The list the litellm proxy returns. `max_input_tokens` is not in the OpenAI protocol, and models
# with unknown values lack the field entirely.
PROXY_CATALOG = {
    "data": [
        {"id": "solar-pro4", "object": "model", "max_input_tokens": 524288},
        {"id": "glm", "object": "model"},
    ]
}


# litellm's model info route; gateway model prices and limits are here, not in the list.
PROXY_MODEL_INFO = {
    "data": [
        {
            "model_name": "solar-pro4",
            "model_info": {
                "max_input_tokens": 524288,
                "max_output_tokens": 65536,
                "input_cost_per_token": 0.000002,
                "output_cost_per_token": 0.000008,
                "cache_read_input_token_cost": None,
                "cache_creation_input_token_cost": 0.0000025,
            },
        }
    ],
}


def _proxy_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/v1/model/info":
        return httpx.Response(200, json=PROXY_MODEL_INFO)
    assert request.url.path == "/v1/models"
    return httpx.Response(200, json=PROXY_CATALOG)


def _catalog_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/api/v1/models"
    return httpx.Response(200, json=MODEL_CATALOG)


def _compare_response(request: httpx.Request, *, behind_by: int = 0) -> httpx.Response:
    """One compare response. base is the sha asked about, since submission reads the commit there.

    A non-zero `behind_by` means a commit outside the registered branch.
    """
    sha = request.url.path.split("/compare/")[1].split("...")[0]
    return httpx.Response(
        200,
        json={
            "behind_by": behind_by,
            "base_commit": {
                "sha": sha,
                "commit": {"message": "pin", "committer": {"date": "2026-09-08T01:00:00Z"}},
            },
        },
    )


# The `repo_datasets_repo` setting of an install that has an extra dataset repo.
REPO_DATASETS_REPO = "example-org/harbor-datasets"
IN_HOUSE_DATASETS = ("automationbench", "browsecomp", "reviewbench", "swebench-verified-no-network")
# An entry newly added to the custom dataset repo; it is a custom dataset without being named
# anywhere.
NEW_IN_HOUSE_DATASET = "fresh-bench"


def _in_house_repo(request: httpx.Request) -> httpx.Response:
    """The custom dataset repo. At any commit, registry.json has one task per dataset, and task.toml
    declares no network."""
    path = request.url.path.removeprefix(f"/repos/{REPO_DATASETS_REPO}/")
    if path == "commits":
        commit = {"message": "m", "committer": {"date": "2026-10-08T13:31:00Z"}}
        return httpx.Response(200, json=[{"sha": "e" * 40, "commit": commit}])
    entries = [
        {"name": name, "version": "1.0", "tasks": [{"name": f"{name}-1", "path": f"{name}/t1"}]}
        for name in (*IN_HOUSE_DATASETS, NEW_IN_HOUSE_DATASET)
    ]
    body = (
        json.dumps(entries) if path == "contents/registry.json" else "[agent]\ntimeout_sec = 600\n"
    )
    content = b64encode(body.encode()).decode()
    return httpx.Response(200, json={"encoding": "base64", "content": content})


def _github_handler(request: httpx.Request) -> httpx.Response:
    """Pass both the registration's branch check and the submission's commit check.

    Existence checks themselves are covered by `test_agents.py`, so they pass here.
    """
    if request.url.path.startswith(f"/repos/{REPO_DATASETS_REPO}/"):
        return _in_house_repo(request)
    if "/compare/" in request.url.path:
        return _compare_response(request)
    return httpx.Response(200, json={"name": "main"})


# The latest version a versionless submission gets, and the address asked of the registry;
# `_package_handler` fills them.
LATEST_VERSION = "9.9.1"
PACKAGE_ASKED: list[str] = []


def _package_handler(request: httpx.Request) -> httpx.Response:
    PACKAGE_ASKED.append(str(request.url))
    if request.url.host == "pypi.org":
        return httpx.Response(200, json={"info": {"version": LATEST_VERSION}})
    return httpx.Response(200, json={"version": LATEST_VERSION})


def _submit_app(
    handler=_catalog_handler,
    proxy_handler=_proxy_handler,
    github_handler=_github_handler,
    registry_handler=None,
    package_handler=_package_handler,
):
    """Submission reads the chosen model's context window upstream; an app intercepting both
    upstreams.

    Each provider reads from a different place: openrouter from a list open without auth, the rest
    from that provider's OpenAI-compatible list with the registered key.
    """
    app = create_app()

    async def stub():
        async with OpenRouterClient(transport=httpx.MockTransport(handler)) as openrouter:
            yield openrouter

    async def llm_stub():
        async with LlmClient(transport=httpx.MockTransport(proxy_handler)) as llm:
            yield llm

    async def github_stub():
        transport = httpx.MockTransport(github_handler)
        async with GitHubClient(token=None, transport=transport) as github:
            yield github

    async def package_stub():
        transport = httpx.MockTransport(package_handler)
        async with PackageIndexClient(transport=transport) as packages:
            yield packages

    PACKAGE_ASKED.clear()
    app.dependency_overrides[get_openrouter_client] = stub
    app.dependency_overrides[get_llm_client] = llm_stub
    app.dependency_overrides[get_github_client] = github_stub
    app.dependency_overrides[get_package_index_client] = package_stub

    async def registry_stub():
        # Unless a test provides a registry, the upstream registry counts as unreachable.
        transport = httpx.MockTransport(registry_handler or _registry_unreachable)
        # The registry reads custom datasets through GitHub (`main.py` passes the same client).
        github = GitHubClient(token=None, transport=httpx.MockTransport(github_handler))
        registry_client = HarborRegistryClient(
            github=github, transport=transport, repo_datasets_repo=REPO_DATASETS_REPO
        )
        async with github, registry_client as registry:
            yield registry

    app.dependency_overrides[get_registry_client] = registry_stub
    return app


def _registry_unreachable(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


def test_post_passes_the_models_context_window_to_the_run(monkeypatch):
    """Without this value the agent sends no `usage_update`, so cost, tool calls and compactions
    all come back empty. It is a property of the chosen model, not a screen choice, so the server
    looks it up."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert calls[0]["agent_kwargs"]["model_info"]["max_input_tokens"] == 1048576


def store_api_key(app, provider: str, *, base_url: str | None = None) -> None:
    """Plant a key for that provider. The seed adds only openrouter's, so other providers' models
    are cut off as keyless (422) before reaching the submission path.

    Without `base_url`, only providers with a known official endpoint can read the list.
    """

    async def _store() -> None:
        async with app.state.session_factory() as session:
            await upsert_api_key(
                session, DEMO_USER.email, provider, api_key="sk-proxy-0000", base_url=base_url
            )
            await session.commit()

    asyncio.run(_store())


def test_a_global_key_source_is_refused_and_the_users_own_key_still_submits(monkeypatch):
    """Global keys are not in this release, so `key_source: "global"` is an input error even for
    an admin, on single and batch submissions alike."""
    stub_bench_start(monkeypatch)
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.ADMIN}))

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        body = {**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]}
        refused = client.post("/api/runs", json={**body, "key_source": "global"})
        refused_batch = client.post(
            "/api/runs/batch", json={**body, "repeats": 1, "key_source": "global"}
        )
        mine = client.post("/api/runs", json={**body, "key_source": "user"})

    assert (refused.status_code, refused_batch.status_code) == (422, 422)
    assert (mine.status_code, mine.json()["key_source"]) == (201, "user")


def test_post_does_not_look_up_a_context_window_for_another_provider(monkeypatch):
    """A model missing from openrouter's list. Asking would waste 10 seconds (client timeout), and a
    matching middle segment of the name would send another model's window.

    The name is missing from its own list too; with both paths empty, submission goes on without a
    window.

    The address is planted too: this name cannot be registered without one (registration rejects it
    with `BASE_URL_REQUIRED`), and in that state submission to this runtime is blocked
    (`test_post_rejects_an_agent_sdk_run_whose_key_has_no_address`)."""
    calls = stub_bench_start(monkeypatch)

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("fetched the openrouter model list for another provider's model")

    with TestClient(_submit_app(refuse)) as client:
        agent = builtin_agent(client, "terminus-2")
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "someproxy/google/gemini-2.5-flash-lite",
            },
        )

    assert created.status_code == 201
    assert "model_info" not in (calls[0]["agent_kwargs"] or {})


def test_post_reads_the_context_window_from_another_providers_model_list(monkeypatch):
    """Providers other than openrouter give a window too. It is not in the OpenAI protocol, but the
    litellm proxy gives it as `model_info.max_input_tokens` on the model info route.

    Without it the agent falls back to its own default and cannot decide when to summarize."""
    calls = stub_bench_start(monkeypatch)

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("fetched the openrouter model list for another provider's model")

    with TestClient(_submit_app(refuse)) as client:
        agent = builtin_agent(client, "terminus-2")
        store_api_key(client.app, "litellm", base_url="https://litellm.internal.example/")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "litellm/solar-pro4",
            },
        )

    assert created.status_code == 201
    assert calls[0]["agent_kwargs"]["model_info"]["max_input_tokens"] == 524288


def test_post_reads_the_window_from_the_address_openrouter_was_registered_with(monkeypatch):
    """Even named openrouter, a stored address is the destination. Sending the public list's window
    would make the agent time summaries by a model it never calls."""
    calls = stub_bench_start(monkeypatch)

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("read the public openrouter list for a stored gateway address")

    with TestClient(_submit_app(refuse)) as client:
        agent = builtin_agent(client, "terminus-2")
        store_api_key(client.app, "openrouter", base_url="https://openrouter.invalid")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "openrouter/solar-pro4",
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent_kwargs"]["model_info"]["max_input_tokens"] == 524288
    # Runs call the same address; if the three diverged, the model the screen chose and the one the
    # agent calls would differ.
    assert calls[0]["model_env"]["LITELLM_PROXY_API_BASE"] == "https://openrouter.invalid/v1"


def test_post_submits_without_a_context_window_when_the_provider_omits_it(monkeypatch):
    """Some models in the same list give no window. Submission must go on with that field empty,
    since an empty value would be read by the agent as the window."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        store_api_key(client.app, "litellm", base_url="https://litellm.internal.example/")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "litellm/glm",
            },
        )

    assert created.status_code == 201
    assert "model_info" not in (calls[0]["agent_kwargs"] or {})


def test_post_still_submits_when_the_model_list_cannot_be_read(monkeypatch):
    """One value for observation does not block the run, which stays with the three fields empty."""
    calls = stub_bench_start(monkeypatch)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("openrouter unreachable", request=request)

    with TestClient(_submit_app(unreachable)) as client:
        agent = builtin_agent(client, "terminus-2")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201
    assert "model_info" not in (calls[0]["agent_kwargs"] or {})


# Trimmed from the model info route of a litellm 1.105.1 gateway. Limits are only in each entry's
# `model_info`.
INTERNAL_GATEWAY = "https://litellm.internal.example.com"
SLIMWISE = "litellm/example/glm-53-flash-slimwise"


def _internal_gateway(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/v1/model/info", request.url
    return httpx.Response(
        200,
        json={
            "data": [
                {
                    "model_name": "example/glm-53-flash-slimwise",
                    "model_info": {"max_input_tokens": 1048576, "max_output_tokens": None},
                },
                {
                    "model_name": "example/glm-5.2",
                    "model_info": {"max_input_tokens": None, "max_output_tokens": None},
                },
            ]
        },
    )


def _submit_gateway_run(monkeypatch, runtime: str, model: str, proxy_handler, **extra) -> dict:
    """Submit one run of that runtime with the gateway key and return the arguments sent to
    `bench.start`."""
    calls = stub_bench_start(monkeypatch)
    base_url = INTERNAL_GATEWAY if proxy_handler is _internal_gateway else "https://gw.invalid"
    with TestClient(_submit_app(proxy_handler=proxy_handler)) as client:
        agent = builtin_agent(client, runtime)
        store_api_key(client.app, "litellm", base_url=base_url)
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": model,
                **extra,
            },
        )
    assert created.status_code == 201, created.text
    return calls[0]


def test_post_gives_terminus_2_the_window_the_gateway_reports(monkeypatch):
    """Receives the 1048576 window from the gateway model info as is."""
    call = _submit_gateway_run(monkeypatch, "terminus-2", SLIMWISE, _internal_gateway)

    assert call["agent_kwargs"]["model_info"] == {"max_input_tokens": 1048576}


def test_post_gives_terminus_2_the_limits_the_gateway_lists(monkeypatch):
    """Gateway models use `max_input_tokens` from model info as the window and `max_output_tokens`
    as the output limit."""
    call = _submit_gateway_run(monkeypatch, "terminus-2", "litellm/solar-pro4", _proxy_handler)

    assert call["agent_kwargs"]["model_info"] == {
        "max_input_tokens": 524288,
        "max_output_tokens": 65536,
    }


def test_post_gives_openhands_the_window_and_the_output_limit(monkeypatch):
    """OpenHands uses the output limit as the request's `max_completion_tokens`. Harnesses with a
    place for the limit get it; setting the request budget from it is the harness's behavior."""
    call = _submit_gateway_run(
        monkeypatch, "openhands", "litellm/solar-pro4", _proxy_handler, agent_version="1.11.0"
    )

    assert call["agent_kwargs"]["model_info"] == {
        "max_input_tokens": 524288,
        "max_output_tokens": 65536,
    }


@pytest.mark.parametrize(
    ("runtime", "extra"), [("terminus-2", {}), ("openhands", {"agent_version": "1.11.0"})]
)
def test_post_drops_an_output_limit_as_large_as_the_window(monkeypatch, caplog, runtime, extra):
    """Some gateways list the GLM-family output limit equal to the window. Sending it as the request
    output budget would make vLLM reject the request for exceeding the window with the prompt, so
    the window is passed and the output limit is left unknown."""

    def gateway(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/model/info", request.url
        window = {"max_input_tokens": 1048576, "max_output_tokens": 1048576}
        return httpx.Response(
            200, json={"data": [{"model_name": "example/glm-5.3-flash", "model_info": window}]}
        )

    service_log = logging.getLogger("studio.services.runs")
    service_log.addHandler(caplog.handler)
    try:
        call = _submit_gateway_run(
            monkeypatch, runtime, "litellm/example/glm-5.3-flash", gateway, **extra
        )
    finally:
        service_log.removeHandler(caplog.handler)

    assert call["agent_kwargs"]["model_info"] == {"max_input_tokens": 1048576}
    assert any("not below the context window" in r.getMessage() for r in caplog.records)


def test_post_adds_no_request_output_budget(monkeypatch):
    """studio does not build the request's output budget field (`max_tokens`) itself; a harness
    given the output limit sets its own request budget from it."""
    for runtime, extra in (("terminus-2", {}), ("openhands", {"agent_version": "1.11.0"})):
        call = _submit_gateway_run(
            monkeypatch, runtime, "litellm/solar-pro4", _proxy_handler, **extra
        )

        assert "max_tokens" not in json.dumps(call)


@pytest.mark.parametrize(
    ("runtime", "version", "expected"),
    [
        # codex takes it as `model_context_window` in `config.toml`.
        ("codex", "0.118.0", {"config": {"model_context_window": 524288}}),
        # Our adapter moves it to `model.context_length` for hermes.
        ("hermes", "v2026.9.24", {"context_window": 524288}),
    ],
)
def test_post_gives_the_installed_harnesses_the_whole_window(
    monkeypatch, runtime, version, expected
):
    """Both harnesses summarize on their own at a fraction of the window, so they get the window
    without the output share subtracted."""
    call = _submit_gateway_run(
        monkeypatch, runtime, "litellm/solar-pro4", _proxy_handler, agent_version=version
    )

    assert {key: call["agent_kwargs"][key] for key in expected} == expected


def test_post_gives_claude_code_the_window_as_its_env(monkeypatch):
    """Gateway aliases are IDs Claude Code does not recognize, so it summarizes by this env's
    window."""
    call = _submit_gateway_run(
        monkeypatch, "claude-code", "litellm/solar-pro4", _proxy_handler, agent_version="2.1.0"
    )

    assert call["agent_env"] == {"CLAUDE_CODE_MAX_CONTEXT_TOKENS": "524288"}


def test_post_submits_and_warns_when_the_limits_are_unknown(monkeypatch, caplog):
    """A model whose limits the gateway does not list. Submission is not blocked, and the log notes
    that the harness runs with defaults, along with run_id; without it the run cannot be found."""
    service_log = logging.getLogger("studio.services.runs")
    service_log.addHandler(caplog.handler)
    try:
        call = _submit_gateway_run(
            monkeypatch, "terminus-2", "litellm/example/glm-5.2", _internal_gateway
        )
    finally:
        service_log.removeHandler(caplog.handler)

    assert "model_info" not in (call["agent_kwargs"] or {})
    warned = [r.getMessage() for r in caplog.records if "model limits unknown" in r.getMessage()]
    assert len(warned) == 1
    assert f"run_id={call['run_id']}" in warned[0]
    assert "runtime=terminus-2" in warned[0]
    assert "missing=context_window,max_output_tokens" in warned[0]


def test_post_submits_the_run_and_records_it_as_queued(monkeypatch):
    monkeypatch.setenv("HARBOR_AGENT", "agents.example_acp_agent:ExampleAcpAgent")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201
    body = created.json()
    # Nothing has run yet; later statuses update when the run detail is opened.
    assert body["status"] == "queued"
    assert body["started_at"] is None and body["finished_at"] is None
    assert (body["resolved"], body["done"], body["cost_usd"]) == (0, 0, 0)
    # The chosen Agent and commit are kept in history too; what goes into the run is checked by the
    # call assertions below.
    assert body["agent_id"] == agent["id"]
    assert body["agent_git_sha"] == COMMIT_SHA
    assert body["run_name"] == "gemini-flash-fix-git"
    # Dataset and version are the history's benchmark and subset axes.
    assert (body["benchmark"], body["subset"]) == ("terminal-bench", "2.0")
    # provider is the leading part of the model name; the form does not send it separately.
    assert body["provider"] == "openrouter"

    assert len(calls) == 1
    call = calls[0]
    assert call["agent"] == "agents.deepseek_harness_agent:DeepseekHarnessAgent"
    assert call["model"] == "openrouter/google/gemini-2.5-flash-lite"
    assert call["dataset"] == "terminal-bench"
    assert call["dataset_version"] == "2.0"
    assert call["task_names"] == ["fix-git"]
    assert call["n_concurrent_trials"] == 1
    # The chosen Agent and commit go into the run. The adapter clones this repo in the Job pod,
    # checks out the commit and loads it into the task container.
    assert call["agent_source"] == f"https://github.com/{agent['repo']}.git"
    assert call["agent_ref"] == COMMIT_SHA
    # The seed's Agent has its package at the repo root, so the adapter's default applies.
    assert call["agent_kwargs"] is None
    # The stored key is decrypted into a run-only env var named after the provider.
    assert call["model_env"] == {"OPENROUTER_API_KEY": DEMO_API_KEY}
    # The server creates the run identifier; it becomes the Job name, so it must follow DNS-1123.
    assert call["run_id"] == body["run_id"]
    assert bench._RUN_ID_PATTERN.fullmatch(body["run_id"])
    # Artifacts appear only after the run ends, but their location is fixed at submission. Left
    # empty, the run detail could not find a finished run's results and logs.
    assert body["source_uri"] == bench.result_uri(body["run_id"])


def test_post_records_what_it_ran(monkeypatch):
    """What ran is kept in history; without it there is no basis to rerun with the same settings."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    body = created.json()
    assert body["task_names"] == ["fix-git"]
    assert body["n_concurrent_trials"] == 1


def test_post_carries_the_clone_credential_when_one_is_configured(monkeypatch):
    """Private repos fail at the Job pod's clone without this credential."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-under-test")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    # bench is the one place that knows the value's shape; here only its presence is checked.
    assert calls[0]["model_env"] | bench.git_credential("ghp-under-test") == calls[0]["model_env"]


def test_post_passes_the_package_dir_of_a_monorepo_agent(monkeypatch):
    """Agents installed from somewhere other than the repo root must tell the adapter where."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client, monorepo=True)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["agent_kwargs"] == {"agent_subdir": agent["package_dir"]}


def test_post_passes_the_package_dir_edited_after_registration(monkeypatch):
    """Runs submitted after the path was fixed must use the new path, or the fix means nothing."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client, monorepo=True)
        client.patch(
            f"/api/experiments/{agent['experiment_id']}/agents/{agent['id']}",
            json={"package_dir": "fixed-dir"},
        )

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["agent_kwargs"] == {"agent_subdir": "fixed-dir"}


def test_post_passes_the_entry_file_of_an_agent_that_declares_one(monkeypatch):
    """For an Agent with an entry file set, the name must reach the adapter for that file to run."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        client.patch(
            f"/api/experiments/{agent['experiment_id']}/agents/{agent['id']}",
            json={"entry_file": "run.py"},
        )

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["agent_kwargs"] == {"entry_file": "run.py"}


def test_post_omits_the_agent_kwargs_of_an_agent_that_declares_neither(monkeypatch):
    """With both empty the key is omitted; adding it would change job.yaml from runs before this
    feature."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["agent_kwargs"] is None


def builtin_agent(client: TestClient, runtime: str) -> dict:
    """One Agent of a runtime registered without a repo; the seed has none of this kind.

    Its registration does not call GitHub (`register` in services/agents.py), so this file can
    create it without intercepting that upstream.
    """
    created = client.post(
        f"/api/experiments/{demo_experiment(client)}/agents",
        json={"name": f"{runtime}-baseline", "runtime": runtime, "repo": "", "branch": ""},
    )
    assert created.status_code == 201, created.text
    return created.json()


# A submission without the repo axis. The version is a version number, not a commit, and some
# runtimes take none.
BUILTIN_START = {key: value for key, value in START.items() if key != "commit_sha"}


def test_post_runs_terminus_2_through_its_adapter_without_a_repo(monkeypatch):
    """terminus-2 runs on our adapter that extends harbor's built-in `Terminus2`. Under the upstream
    name, model call response ids would be missing and serving spans could not be found.

    There is no repo axis, so neither clone address nor ref is given; with them the adapter would
    try to fetch a repo."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.terminus_2_agent:Terminus2Agent"
    assert calls[0]["agent_source"] is None
    assert calls[0]["agent_ref"] is None


REVIEWBENCH_START = {
    **BUILTIN_START,
    "dataset": "reviewbench",
    "dataset_version": "c" * 40,
    "task_names": ["axios_axios_10836-9cd706cc"],
}


def _studio_key(monkeypatch, key="sk-studio-0000"):
    """The studio key and address that call the grader model (`config.verifier_api_key`)."""
    monkeypatch.setenv("VERIFIER_API_KEY", key)
    monkeypatch.setenv("VERIFIER_BASE_URL", "https://gateway.invalid/v1")
    monkeypatch.setenv("VERIFIER_MODEL", "litellm/example/glm-5.3-flash")
    get_settings.cache_clear()


_GATEWAY = "https://gateway.invalid/v1"
_KEY_REF = "${JUDGE_API_KEY}"
# `_studio_key`'s judge model without its provider segment.
_JUDGE_MODEL = "example/glm-5.3-flash"


@pytest.mark.parametrize(
    ("dataset", "want"),
    [
        # A grading script calling through the openai SDK; the model is the gateway id as is.
        (
            "bixbench",
            {
                "OPENAI_API_KEY": _KEY_REF,
                "OPENAI_BASE_URL": _GATEWAY,
                "MODEL_NAME": _JUDGE_MODEL,
            },
        ),
        (
            "simpleqa",
            {
                "OPENAI_API_KEY": _KEY_REF,
                "OPENAI_BASE_URL": _GATEWAY,
                "MODEL_NAME": _JUDGE_MODEL,
            },
        ),
        # A grading script calling through litellm; `openai/` makes litellm call the address above.
        (
            "strongreject",
            {
                "OPENAI_API_KEY": _KEY_REF,
                "OPENAI_API_BASE": _GATEWAY,
                "OPENAI_BASE_URL": _GATEWAY,
                "JUDGE_MODEL": f"openai/{_JUDGE_MODEL}",
            },
        ),
        (
            "financeagent",
            {
                "OPENAI_API_KEY": _KEY_REF,
                "OPENAI_API_BASE": _GATEWAY,
                "OPENAI_BASE_URL": _GATEWAY,
                "MODEL_NAME": f"openai/{_JUDGE_MODEL}",
            },
        ),
        # A Hub package whose grading script reads its own names through the openai SDK.
        (
            "scale-ai/swe-atlas-qna",
            {
                "EVAL_API_KEY": _KEY_REF,
                "EVAL_BASE_URL": _GATEWAY,
                "EVAL_MODEL": _JUDGE_MODEL,
            },
        ),
    ],
)
def test_post_fills_the_env_names_each_judge_script_reads(monkeypatch, dataset, want):
    """Upstream LLM-graded datasets keep their tasks as is and get the studio key, address and
    grader model under the names their grading script reads. The key points at the Job pod's single
    `JUDGE_API_KEY`."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "dataset": dataset,
                "dataset_version": "1.0",
                "task_names": ["task-1"],
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )
        detail = client.get(f"/api/runs/{created.json()['id']}")

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"] == want
    assert calls[0]["model_env"]["JUDGE_API_KEY"] == "sk-studio-0000"
    assert detail.json()["verifier_model"] == "example/glm-5.3-flash"


def test_post_fills_the_judge_env_of_the_in_house_browsecomp(monkeypatch):
    """The custom-repo BrowseComp's grading code reads the upstream names (`OPENAI_API_KEY`,
    `OPENAI_BASE_URL`) plus `MODEL_NAME` added by our patch. As a custom dataset, its version is the
    repo commit sha."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "dataset": "browsecomp",
                "dataset_version": "c" * 40,
                "task_names": ["browsecomp__browsecomp-0001"],
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"] == {
        "OPENAI_API_KEY": _KEY_REF,
        "OPENAI_BASE_URL": _GATEWAY,
        "MODEL_NAME": "example/glm-5.3-flash",
    }
    assert calls[0]["model_env"]["JUDGE_API_KEY"] == "sk-studio-0000"


def test_post_fills_the_judge_env_of_the_in_house_browsecomp_plus(monkeypatch):
    """The custom-repo BrowseComp-Plus's grading code reads `OPENAI_API_KEY`, `OPENAI_BASE_URL` and
    the grader model `MODEL_NAME`."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "dataset": "browsecomp-plus",
                "dataset_version": "c" * 40,
                "task_names": ["browsecomp-plus__0001"],
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"] == {
        "OPENAI_API_KEY": _KEY_REF,
        "OPENAI_BASE_URL": _GATEWAY,
        "MODEL_NAME": "example/glm-5.3-flash",
    }
    assert calls[0]["model_env"]["JUDGE_API_KEY"] == "sk-studio-0000"


def test_post_grades_with_the_studio_verifier_model_by_default(monkeypatch):
    """Without a chosen grader model, grading uses the model studio set and the studio key. The
    submitter's key is not used, and the model used is recorded on the run."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )
        detail = client.get(f"/api/runs/{created.json()['id']}")

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"] == {
        "JUDGE_MODEL": "example/glm-5.3-flash",
        "JUDGE_BASE_URL": "https://gateway.invalid/v1",
    }
    assert calls[0]["model_env"]["JUDGE_API_KEY"] == "sk-studio-0000"
    assert detail.json()["verifier_model"] == "example/glm-5.3-flash"


def test_post_takes_the_default_verifier_model_from_its_own_setting(monkeypatch):
    """The default grader model comes from its own setting, `verifier_model`."""
    _studio_key(monkeypatch)
    monkeypatch.setenv("VERIFIER_MODEL", "litellm/example/judge-only")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"]["JUDGE_MODEL"] == "example/judge-only"


def test_post_grades_with_the_studio_model_the_request_names(monkeypatch):
    """The request changes the grader model by an id from `/api/studio-models`."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "verifier_model": "example/other-judge",
            },
        )
        detail = client.get(f"/api/runs/{created.json()['id']}")

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"]["JUDGE_MODEL"] == "example/other-judge"
    assert detail.json()["verifier_model"] == "example/other-judge"


def test_post_rejects_a_verifier_model_that_harbor_would_expand(monkeypatch):
    """harbor resolves `${JUDGE_API_KEY}` to the pod's studio key and sends the model name to the
    gateway."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "verifier_model": "${JUDGE_API_KEY}",
            },
        )

    assert created.status_code == 422
    assert created.json()["message"] == runs_service.VERIFIER_MODEL_INVALID
    assert calls == []


def test_post_rejects_a_verifier_model_for_a_dataset_that_does_not_grade_with_one(monkeypatch):
    """Dropping the received value unused would make the requester think that model graded it."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "verifier_model": "example/glm-5.3-flash",
            },
        )

    assert created.status_code == 422
    assert created.json()["message"] == runs_service.VERIFIER_MODEL_UNUSED
    assert calls == []


def test_post_leaves_the_verifier_env_out_for_a_dataset_that_does_not_grade_with_one(monkeypatch):
    """Grading of tasks that take no grader model must stay as it is."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )
        detail = client.get(f"/api/runs/{created.json()['id']}")

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"] == {}
    assert "JUDGE_API_KEY" not in calls[0]["model_env"]
    assert detail.json()["verifier_model"] is None


def test_post_refuses_a_dataset_that_grades_with_a_model_without_a_studio_address(monkeypatch):
    """Without an address the grading script does not know where to call the model and ends at
    grading, so submission blocks it."""
    _studio_key(monkeypatch)
    monkeypatch.setenv("VERIFIER_BASE_URL", "")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 503
    assert created.json()["message"] == runs_service.NO_STUDIO_VERIFIER_KEY
    assert calls == []


def test_post_refuses_a_dataset_that_grades_with_a_model_without_a_studio_key(monkeypatch):
    """In deployments without a studio key, grading would run keyless and fail, so submission blocks
    it."""
    _studio_key(monkeypatch, key="")
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 503
    assert created.json()["message"] == runs_service.NO_STUDIO_VERIFIER_KEY
    assert calls == []


def _submit_reviewbench(**fields):
    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        return client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                **fields,
            },
        )


def test_post_writes_the_configured_judge_address_and_model_into_the_job_yaml(monkeypatch):
    """The verifier reads the judge address and model from `verifier.env` of the job.yaml, and
    the judge key stays out of `agents[].env`, where the agent under evaluation could read it.
    pi writes its own model key into `agents[].env`, so the judge key would show up there."""
    _studio_key(monkeypatch)
    monkeypatch.setenv("VERIFIER_MODEL", "openai/judge-model")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "pi")
        created = client.post(
            "/api/runs",
            json={
                **REVIEWBENCH_START,
                "commit_sha": COMMIT_SHA,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    configured = {name: "x" for name in bench.REQUIRED_SETTINGS}
    monkeypatch.setattr(bench, "get_settings", lambda: Settings(_env_file=None, **configured))
    request = bench._build_job_request(**calls[0])
    job = yaml.safe_load(request.env["HARBOR_JOB_CONFIG"])
    assert job["verifier"]["env"] == {
        "JUDGE_BASE_URL": _GATEWAY,
        "JUDGE_MODEL": "judge-model",
        "JUDGE_API_KEY": _KEY_REF,
    }
    assert "OPENROUTER_API_KEY" in job["agents"][0]["env"]
    assert "JUDGE_API_KEY" not in job["agents"][0]["env"]
    assert "sk-studio-0000" not in request.env["HARBOR_JOB_CONFIG"]


def test_post_refuses_a_dataset_that_grades_with_a_model_without_a_verifier_model(monkeypatch):
    """With the key and address set but no model, the run would carry an empty model name in
    `verifier.env` and fail only at grading. The submission is refused and says what to set."""
    _studio_key(monkeypatch)
    monkeypatch.setenv("VERIFIER_MODEL", "")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    created = _submit_reviewbench()

    assert created.status_code == 503
    assert created.json()["message"] == runs_service.NO_STUDIO_VERIFIER_MODEL
    assert "VERIFIER_MODEL" in created.json()["message"]
    assert calls == []


def test_post_grades_with_the_requested_model_when_no_verifier_model_is_set(monkeypatch):
    """`verifier_model` in the request still names the judge model on a deployment without a
    default one."""
    _studio_key(monkeypatch)
    monkeypatch.setenv("VERIFIER_MODEL", "")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    created = _submit_reviewbench(verifier_model="judge-model")

    assert created.status_code == 201, created.text
    assert calls[0]["verifier_env"]["JUDGE_MODEL"] == "judge-model"


def test_post_names_the_judge_settings_on_a_deployment_without_any(monkeypatch):
    """A fresh install leaves the judge key, address and model empty. The refusal tells the
    administrator which settings to fill in."""
    _studio_key(monkeypatch, key="")
    monkeypatch.setenv("VERIFIER_BASE_URL", "")
    monkeypatch.setenv("VERIFIER_MODEL", "")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    created = _submit_reviewbench()

    assert created.status_code == 503
    message = created.json()["message"]
    assert "VERIFIER_API_KEY" in message
    assert "VERIFIER_BASE_URL" in message
    assert calls == []


def test_post_asks_terminus_2_to_keep_its_whole_chat(monkeypatch):
    """terminus-2's ATIF does not keep the model's raw response JSON, so the raw text must be kept
    for a fork to restore the conversation the model saw. The record is not split on
    summarization."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent_kwargs"]["store_all_messages"] is True
    assert "trajectory_config" not in calls[0]["agent_kwargs"]


def _option_start(client: TestClient, runtime: str, **extra) -> dict:
    """The submission body for option tests; runtimes that require a version number get one."""
    agent = builtin_agent(client, runtime)
    body = {**BUILTIN_START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]}
    if runs_service.RUNTIMES[runtime].takes_version:
        body["agent_version"] = "1.0.0"
    return body | extra


@pytest.mark.parametrize(
    ("runtime", "options"),
    [
        ("terminus-2", {"reasoning_effort": "low", "temperature": 0, "max_turns": 30}),
        ("openhands", {"reasoning_effort": "high", "temperature": "0.2", "max_iterations": 0}),
        ("claude-code", {"max_turns": 5, "append_system_prompt": "Answer in English. Be brief."}),
    ],
)
def test_post_carries_the_chosen_agent_options_and_records_them(monkeypatch, runtime, options):
    """Chosen options go to the harbor adapter's kwargs and the same values stay on the run row; 0
    is a chosen value too. Without the record, run history alone could not tell which options ran,
    and cloning could not restore them."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        created = client.post(
            "/api/runs", json=_option_start(client, runtime, agent_options=options)
        )
        detail = client.get(f"/api/runs/{created.json()['id']}")

    assert created.status_code == 201, created.text
    assert {name: calls[0]["agent_kwargs"][name] for name in options} == options
    assert detail.json()["agent_options"] == options


@pytest.mark.parametrize(
    "runtime",
    # Repo runtimes (pi) need GitHub to register, so they are not created here. Submissions without
    # a choice build kwargs the same way whatever the runtime (`_agent_kwargs`).
    [
        name
        for name, runtime in runs_service.RUNTIMES.items()
        if runtime.options and not runtime.requires_repo
    ],
)
def test_post_without_agent_options_puts_none_of_them_in_the_job(monkeypatch, runtime):
    """Unchosen items are not in kwargs. Empty values would override harbor's defaults with empty
    ones and change job.yaml of existing submission paths unaware of options (API calls
    included)."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        created = client.post("/api/runs", json=_option_start(client, runtime))

    assert created.status_code == 201, created.text
    names = {option.name for option in runs_service.RUNTIMES[runtime].options}
    assert names.isdisjoint(calls[0]["agent_kwargs"] or {})
    assert created.json()["agent_options"] is None


def test_post_puts_only_the_chosen_agent_options_in_the_job(monkeypatch):
    """Only chosen items are added; the rest are absent from kwargs as in a submission without a
    choice."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(client, "terminus-2")
        plain = client.post("/api/runs", json=body)
        chosen = client.post(
            "/api/runs", json=body | {"agent_options": {"reasoning_effort": "low"}}
        )

    assert plain.status_code == chosen.status_code == 201
    assert calls[1]["agent_kwargs"] == calls[0]["agent_kwargs"] | {"reasoning_effort": "low"}


@pytest.mark.parametrize(
    ("runtime", "options"),
    [
        ("terminus-2", {"reasoning_effort": "extreme"}),  # outside the choices
        ("terminus-2", {"max_turns": "30"}),  # text in an integer field
        ("terminus-2", {"max_turns": 2.5}),
        ("openhands", {"temperature": 0.2}),  # a field harbor declares as str
        ("openhands", {"reasoning_effort": "xhigh"}),  # outside the choices we narrowed
        ("terminus-2", {"max_turns": True}),
        ("terminus-2", {"reasoning_effort": ""}),
        ("claude-code", {"append_system_prompt": "x" * 1001}),
        ("terminus-2", {"Reasoning-Effort": "low"}),
        ("terminus-2", {}),
    ],
)
def test_post_rejects_an_agent_option_value_that_does_not_fit(monkeypatch, runtime, options):
    """Submissions whose value type, choice or shape is off get 422 before the Job starts. harbor
    also checks before the job starts, but only after the Job is up, so the requester would get a
    failed run instead of a 422."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        response = client.post(
            "/api/runs", json=_option_start(client, runtime, agent_options=options)
        )

    assert response.status_code == 422, response.text
    assert calls == []


@pytest.mark.parametrize(
    ("runtime", "options"),
    [
        ("hermes", {"reasoning_effort": "low"}),  # harbor declares it does not take this
        ("codex", {"max_turns": 5}),
        ("browsecomp-plus-parity-agent", {"reasoning_effort": "low"}),
        ("terminus-2", {"session_id": "abc"}),  # in harbor but not in the table
    ],
)
def test_post_rejects_an_agent_option_the_runtime_does_not_take(monkeypatch, runtime, options):
    """Silently dropping names that are not taken would split the recorded options from those that
    ran."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        response = client.post(
            "/api/runs", json=_option_start(client, runtime, agent_options=options)
        )

    assert response.status_code == 422, response.text
    names = ", ".join(sorted(options))
    assert response.json()["code"] == "agent_option_invalid"
    assert response.json()["params"] == {"options": names}
    assert response.json()["message"] == runs_service.AGENT_OPTION_INVALID.format(options=names)
    assert calls == []


@pytest.mark.parametrize(
    ("version", "options", "refused"),
    [
        ("1.0.120", {"reasoning_effort": "high"}, "reasoning_effort"),  # --effort starts at 2.1.38
        ("2.1.100", {"reasoning_effort": "xhigh"}, "reasoning_effort=xhigh"),  # xhigh at 2.1.111
    ],
)
def test_post_rejects_an_option_or_value_the_chosen_version_does_not_take(
    monkeypatch, version, options, refused
):
    """Options the version does not support fail at startup as CLI flags and are silently ignored
    as env. Either way the record and reality split, so they are rejected before the Job starts."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(client, "claude-code", agent_options=options)
        response = client.post("/api/runs", json=body | {"agent_version": version})

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "agent_options_not_applicable"
    assert response.json()["params"] == {"options": refused, "version": version}
    assert response.json()["message"] == runs_service.AGENT_OPTIONS_NOT_APPLICABLE.format(
        options=refused, version=version
    )
    assert calls == []


def test_post_takes_a_value_from_the_version_that_added_it(monkeypatch):
    """Accepted from the value's first version on; versions newer than the last checked one are not
    rejected either."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(client, "claude-code", agent_options={"reasoning_effort": "xhigh"})
        at_start = client.post("/api/runs", json=body | {"agent_version": "2.1.111"})
        newer = client.post("/api/runs", json=body | {"agent_version": "2.1.120"})

    assert at_start.status_code == newer.status_code == 201
    assert [call["agent_kwargs"]["reasoning_effort"] for call in calls] == ["xhigh", "xhigh"]


def test_post_reads_a_shorter_version_as_the_same_version(monkeypatch):
    """`2.1` and `2.1.0` are the same version; a missing trailing 0 is not out of range."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(client, "mini-swe-agent", agent_options={"cost_limit": "3"})
        response = client.post("/api/runs", json=body | {"agent_version": "1.1"})

    assert response.status_code == 201, response.text
    assert calls[0]["agent_kwargs"]["cost_limit"] == "3"


@pytest.mark.parametrize("value", ["abc", "0.2.1", ""])
def test_post_rejects_a_numeric_option_that_is_not_a_number(monkeypatch, value):
    """Options harbor declares as text but that only mean something as numbers. Text would fail or
    be ignored only at run time; harbor gets the text as is."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(client, "openhands")
        bad = client.post("/api/runs", json=body | {"agent_options": {"temperature": value}})
        good = client.post("/api/runs", json=body | {"agent_options": {"temperature": "0.2"}})

    assert bad.status_code == 422, bad.text
    assert good.status_code == 201, good.text
    assert [call["agent_kwargs"]["temperature"] for call in calls] == ["0.2"]


def test_post_rejects_cost_limit_given_both_as_option_and_config_spec(monkeypatch):
    """If both paths set the same value differently, the harness decides which wins, splitting it
    from the record."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        body = _option_start(
            client,
            "mini-swe-agent",
            agent_options={"cost_limit": "1.5"},
            config_specs=["agent.cost_limit=2"],
        )
        response = client.post("/api/runs", json=body | {"agent_version": "2.4.6"})

    assert response.status_code == 422, response.text
    assert response.json()["message"] == runs_service.AGENT_OPTIONS_WITH_CONFIG_SPECS
    assert calls == []


def test_post_records_the_harbor_version_that_named_the_options(monkeypatch):
    """The harbor version decides option names and types; Compare shows this value too."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        created = client.post(
            "/api/runs",
            json=_option_start(client, "terminus-2", agent_options={"max_turns": 5}),
        )
        detail = client.get(f"/api/runs/{created.json()['id']}").json()

    assert detail["harbor_version"] == runs_service.HARBOR_VERSION


@pytest.mark.parametrize(
    ("runtime", "version", "kind"),
    [("terminus-2", None, "runner_image"), ("mini-swe-agent", "1.14.0", "package")],
)
def test_post_tells_the_runner_what_the_harness_version_is(monkeypatch, runtime, version, kind):
    """The runner records the harness version with this kind in the start environment record.
    terminus-2 is code inside the runner image, so the image is the version; runtimes choosing a
    version number record the installed package version."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)
        body = {**BUILTIN_START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]}
        if version:
            body["agent_version"] = version

        client.post("/api/runs", json=body)

    assert calls[0]["agent_ref_kind"] == kind


def test_post_tells_the_runner_that_a_repo_agent_is_versioned_by_commit(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["agent_ref_kind"] == "commit"


def test_post_does_not_send_the_chat_switch_to_an_agent_that_does_not_take_it(monkeypatch):
    """mini-swe-agent's `options_model` lacks that argument, so harbor 0.25.0 would reject it as an
    unknown name before the job starts (`BaseAgent.parse_options`)."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        )

    kwargs = calls[0]["agent_kwargs"] or {}
    assert "store_all_messages" not in kwargs
    assert "trajectory_config" not in kwargs


# Runtimes choosing a version per run and the value their submission sends. Version shapes differ
# per runtime (`hermes` uses the install script's git ref), so one value does not fit all.
INSTALLED_VERSIONS = {
    "mini-swe-agent": "1.14.0",
    "claude-code": "2.1.3",
    "codex": "0.46.0",
    "hermes": "v2026.9.1",
    "openclaw": "2026.8.1",
    "prime-agent": "0.9.8",
}


@pytest.mark.parametrize(("runtime", "version"), INSTALLED_VERSIONS.items())
def test_post_carries_the_version_of_a_runtime_that_installs_per_run(monkeypatch, runtime, version):
    """Installed agents can choose a version per run. Without that string in kwargs harbor would
    install the latest every time, leaving no basis to compare two runs."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": version,
            },
        )

    assert calls[0]["agent_kwargs"]["version"] == version


@pytest.mark.parametrize(
    "runtime", ["terminus-2", "automationbench-parity-agent", "hermes", "openclaw"]
)
def test_post_leaves_no_model_key_name_in_the_agent_env_of_a_job_pod_runtime(monkeypatch, runtime):
    """Agents that look for keys in the Job pod process env: `terminus-2` runs in it, and `hermes`
    reads keys only from that env and moves them to the exec env. The Secret is still created; only
    `agents[].env` is left unwritten, since writing it would export the value into the task
    shell."""
    calls = stub_bench_start(monkeypatch)
    axis = {"agent_version": INSTALLED_VERSIONS[runtime]} if runtime in INSTALLED_VERSIONS else {}

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                **axis,
            },
        )

    assert calls[0]["model_keys_in_agent_env"] is False
    # The value is still sent; not writing the name differs from not sending the key.
    assert "OPENROUTER_API_KEY" in calls[0]["model_env"]


def test_post_keeps_the_agent_sdk_env_conventions_off_another_runtime(monkeypatch):
    """`AGENT_CONTEXT_SIZE` and `AGENT_TRACE` are names the agent SDK defines, so other runtimes
    have no reader for them. The window is not even asked upstream."""
    monkeypatch.setenv("AGENT_TRACE_URI", "gcs://example-agent-traces/spans")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        )

    assert calls[0]["trace_uri"] == ""
    assert "AGENT_CONTEXT_SIZE" not in calls[0]["agent_env"]


def test_post_without_a_selection_leaves_the_agent_catalog_alone(monkeypatch):
    """The default submission. An empty string drops the selection env from job.yaml, and null in
    history means this run chose no selection."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["selection"] == ""
    assert created.json()["harness_selection"] is None


def test_post_rejects_an_unknown_selection_kind(monkeypatch):
    """The five kinds match the list file's fields; letting a typo through would run that kind with
    everything silently on."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "harness_selection": {"toolz": ["read_file"]},
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


def test_post_rejects_a_selection_on_a_runtime_that_cannot_read_it(monkeypatch):
    """A runtime with no reader of that env. Silently dropping it would run tools turned off on
    screen while history says off, so it is rejected by the same rule as log verbosity."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
                "harness_selection": {"tools": ["read_file"]},
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


def test_post_keeps_no_log_on_a_runtime_that_cannot_read_it(monkeypatch):
    """`AGENT_LOG` is an agent SDK convention, so it is not added to the task shell of runtimes that
    do not read it."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        )

    assert response.status_code == 201, response.text
    assert calls[0]["agent_log"] is False


def test_post_carries_the_chosen_timeout_multiplier_and_records_it(monkeypatch):
    """The chosen multiplier goes into the run and the same value stays in history. Without the
    record, clones and forks could not restore it, and trials split by timeouts could not be traced
    back to the multiplier they ran with."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "timeout_multiplier": 2.5,
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["timeout_multiplier"] == 2.5
    assert created.json()["timeout_multiplier"] == 2.5


def test_post_without_a_timeout_multiplier_uses_the_harbor_default(monkeypatch):
    """The default is harbor's 1.0, which goes into the run and stays in history."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["timeout_multiplier"] == 1.0
    assert created.json()["timeout_multiplier"] == 1.0


def test_post_rejects_a_zero_timeout_multiplier(monkeypatch):
    """A multiplier of 0 would make every task deadline 0 seconds."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "timeout_multiplier": 0,
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


def test_post_rejects_an_infinite_timeout_multiplier(monkeypatch):
    """Infinity would go out as null in response JSON, read as a run without a record, and clones
    would restore 1.0.

    The status code is not checked: the 422 handler echoes the rejected input, so infinity and NaN
    become 500 at serialization (`_request_validation` in `core/errors.py`). This test checks only
    that neither a Job nor a run row is created.
    """
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app(), raise_server_exceptions=False) as client:
        agent = registered_agent(client)
        before = len(client.get("/api/runs").json())

        response = client.post(
            "/api/runs",
            content=json.dumps(
                {
                    **START,
                    "agent_id": agent["id"],
                    "experiment_id": agent["experiment_id"],
                    "timeout_multiplier": float("inf"),
                }
            ),
            headers={"content-type": "application/json"},
        )
        after = len(client.get("/api/runs").json())

    assert response.status_code != 201, response.text
    assert calls == []
    assert after == before


def test_post_rejects_a_log_level_on_a_runtime_that_cannot_read_it(monkeypatch):
    """A runtime with no reader of that env. Silently dropping it would split the verbosity in
    history from the one that ran, so it is rejected by the same rule as the version axis."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
                "agent_log_level": "debug",
            },
        )

    assert response.status_code == 422, response.text
    # Rejection comes before submission; otherwise the request would be rejected after the Job is
    # up.
    assert calls == []


def test_post_carries_the_chosen_config_specs_and_records_them(monkeypatch):
    """The `-c` list goes to the mini-swe-agent adapter's arguments and the same value stays in
    history. Without the record, clones could not restore that config, and differences between two
    runs could not be traced to it."""
    calls = stub_bench_start(monkeypatch)
    specs = ["swebench", "agent.step_limit=100"]

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "2.4.6",
                "config_specs": specs,
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent_kwargs"]["config_specs"] == specs
    assert created.json()["config_specs"] == specs


def test_post_without_config_specs_leaves_mini_yaml_alone(monkeypatch):
    """The default choice. Without the argument, the adapter issues harbor's command as is and runs
    with `mini.yaml`."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "2.4.6",
            },
        )

    assert "config_specs" not in calls[0]["agent_kwargs"]
    assert created.json()["config_specs"] is None


def test_post_rejects_config_specs_on_a_runtime_that_cannot_take_them(monkeypatch):
    """Runtimes without an adapter taking it drop the argument silently, so history would show the
    chosen config while the agent runs with its own defaults."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "config_specs": ["swebench"],
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


@pytest.mark.parametrize(
    "spec",
    [
        "/etc/passwd",  # a path is a file in the container, so the record cannot tell what ran
        "../swebench",
        "agent.step_limit",  # neither a name nor `key=value`
        "agent.step_limit=100\nmodel.x=1",  # the screen takes one item per line
        "",
        # The next two would inflate the exec URL to 413 size (`CONFIG_SPEC_PATTERN`).
        "agent.instance_template='x'",
        "agent.instance_template=가",
        # This value passes the pattern and is rejected for exceeding the length cap
        # (`MAX_CONFIG_SPEC_LENGTH`) by 1.
        "agent.instance_template=" + "x" * (MAX_CONFIG_SPEC_LENGTH - 23),
    ],
)
def test_post_rejects_a_config_spec_that_is_neither_a_name_nor_a_key_value(monkeypatch, spec):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "2.4.6",
                "config_specs": [spec],
            },
        )

    assert response.status_code == 422


def test_post_keeps_the_repo_credentials_off_a_runtime_that_clones_nothing(monkeypatch):
    """Clone and private index credentials are used only to fetch the agent repo; on runs without a
    repo they would put unused secrets in that run's Secret."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-under-test")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert list(calls[0]["model_env"]) == ["OPENROUTER_API_KEY"]


def test_post_carries_the_clone_credential_for_an_in_house_dataset(monkeypatch):
    """Custom datasets live in a private repo that harbor clones in the Job pod, so even runtimes
    that fetch no repo need clone credentials for those runs."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-under-test")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)
    in_house = {
        "dataset": "automationbench",
        "dataset_version": "cbdad5072e9f85a5b378d7f907841bc7c4927284",
        "task_names": ["automationbench-1"],
    }
    app = _submit_app(registry_handler=_deepswe_registry())

    with TestClient(app) as client:
        agent = builtin_agent(client, "terminus-2")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                **in_house,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert calls[0]["model_env"][bench.GIT_INSTEAD_OF_KEY] == (
        f"url.https://x-access-token:ghp-under-test@{bench.GIT_REWRITE_HOST}/.insteadOf"
    )


def test_post_records_what_a_builtin_runtime_ran(monkeypatch):
    """What the three history fields mean varies per runtime. Without a repo, that place holds the
    name harbor calls the agent by, and the commit field is empty."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        body = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        ).json()

    assert body["agent"] == "mini-swe-agent"
    assert body["agent_ref"] == "1.14.0"
    assert body["agent_git_sha"] is None


@pytest.mark.parametrize(
    "agent_version",
    [
        "1.14.0; rm -rf /tmp/x",  # what follows the semicolon runs in the same shell
        "1.14.0 --with evil",  # what follows the space becomes a uv argument
        "-1.14.0",  # uv reads a leading '-' as an option
        "",
    ],
)
def test_post_rejects_a_version_that_would_reach_the_install_shell(monkeypatch, agent_version):
    """harbor appends this value unquoted after `uv tool install mini-swe-agent==`; narrowing its
    form is the only guard of that command."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": agent_version,
            },
        )

    assert response.status_code == 422


def test_post_requires_a_version_from_a_runtime_without_a_latest_source(monkeypatch):
    """prime-agent has no source for the latest version; left empty, harbor cannot decide what to
    install."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "prime-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "version_required"


@pytest.mark.parametrize(
    ("runtime", "asked"),
    [
        ("claude-code", "https://registry.npmjs.org/@anthropic-ai%2Fclaude-code/latest"),
        ("mini-swe-agent", "https://pypi.org/pypi/mini-swe-agent/json"),
    ],
)
def test_post_without_a_version_records_the_latest_one(monkeypatch, runtime, asked):
    """An empty version is filled with the latest at submission and recorded like a written one.
    Otherwise what was installed would live only in trial artifacts, leaving no basis to compare
    two runs."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)
        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )
        detail = client.get(f"/api/runs/{response.json()['id']}").json()

    assert response.status_code == 201, response.text
    assert calls[0]["agent_kwargs"]["version"] == LATEST_VERSION
    assert detail["agent_ref"] == LATEST_VERSION
    assert [asked] == PACKAGE_ASKED


def test_post_with_a_failed_latest_lookup_is_a_bad_gateway_and_starts_nothing(monkeypatch):
    calls = stub_bench_start(monkeypatch)
    app = _submit_app(package_handler=lambda _: httpx.Response(503, text="down"))

    with TestClient(app) as client:
        agent = builtin_agent(client, "claude-code")
        before = len(client.get("/api/runs").json())
        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )
        after = len(client.get("/api/runs").json())

    assert response.status_code == 502
    assert "Enter the Version" in response.json()["message"]
    assert calls == []
    assert after == before


def test_post_requires_a_commit_from_a_runtime_that_runs_a_repo(monkeypatch):
    """The commit is the version; without it the adapter cannot decide what to check out."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "commit_required"


def test_post_refuses_a_commit_for_a_runtime_with_no_repo(monkeypatch):
    """Dropping it silently would make the requester think that commit ran, while harbor's built-in
    version actually ran."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "commit_not_applicable"


def test_post_refuses_a_version_a_runtime_cannot_take(monkeypatch):
    """terminus-2 has no install step and nowhere to take a version. With that kwarg harbor would
    silently drop it and run the version the image tag decides."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "2.0.0",
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "version_not_applicable"


def test_post_refuses_a_version_on_a_runtime_whose_version_is_the_commit(monkeypatch):
    """Runtimes fetched from a repo have one version axis, the commit; taking both would leave
    history unable to say which is the run's version."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "version_not_applicable"


def test_post_is_422_when_no_key_is_stored_for_the_models_provider(monkeypatch):
    """The leading part of the model name is the provider; the seed adds only an openrouter key."""
    calls = stub_bench_start(monkeypatch)

    # The commit check precedes the key check; without the stub GitHub would really be called.
    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "anthropic/claude-sonnet-5",
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "no_api_key"
    # Without a key, submission is never reached, so no credits are burned.
    assert calls == []


def test_post_propagates_a_conflict_from_the_cluster(monkeypatch):
    stub_bench_start(monkeypatch, raises=Conflict("run already exists: run-x"))

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 409
    assert response.json()["code"] == "conflict"


def test_a_rejected_submission_leaves_no_row(monkeypatch):
    """The Job starts first, then the row is written; the reverse would leave runs that never
    started in history."""
    stub_bench_start(monkeypatch, raises=Conflict("run already exists: run-x"))

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        before = len(client.get("/api/runs").json())

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

        assert len(client.get("/api/runs").json()) == before


def test_post_rejects_an_agent_id_that_is_not_registered(monkeypatch):
    """A missing Agent would be a 500 from the FK violation, so it is cut off with 422 first."""
    stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        response = client.post(
            "/api/runs",
            json={**START, "agent_id": str(uuid4()), "experiment_id": demo_experiment(client)},
        )

    assert response.status_code == 422
    assert response.json()["message"] == runs_service.UNKNOWN_AGENT


def test_post_rejects_an_archived_agent(monkeypatch):
    """Archive marks something as no longer used; a submission passing that mark would make it
    meaningless."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)
        _archive(client.app, agent["experiment_id"], agent["id"])

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "agent_archived"
    assert response.json()["message"] == runs_service.ARCHIVED_AGENT
    assert calls == []


def test_post_rejects_an_experiment_the_agent_is_not_in(monkeypatch):
    """A Run goes into the chosen Experiment, so agents that Experiment does not use cannot
    submit."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)
        other = client.post("/api/experiments", json={"name": "router-lab"}).json()["id"]

        response = client.post(
            "/api/runs", json={**START, "agent_id": agent["id"], "experiment_id": other}
        )

    assert response.status_code == 422
    assert response.json()["code"] == "agent_not_in_experiment"
    assert response.json()["message"] == runs_service.AGENT_NOT_IN_EXPERIMENT
    assert calls == []


def test_an_agent_deleted_mid_submit_takes_the_job_with_it(monkeypatch):
    """The Agent is deleted between the submission check and starting the Job.

    Without the row nothing knows this Job; unless cleared, it burns credits unnoticed.
    """
    discarded: list[str] = []

    async def fake_discard(run_id: str, cluster: str) -> None:
        discarded.append(run_id)

    monkeypatch.setattr(bench, "discard", fake_discard)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        async def fake_start(**kwargs):
            await _delete_agent(client.app, agent["id"])
            return bench.BenchRun(run_id=kwargs["run_id"], phase=bench.BenchPhase.PENDING)

        monkeypatch.setattr(bench, "start", fake_start)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    assert response.json()["code"] == "submission_target_gone"
    # The started Job is rolled back.
    assert len(discarded) == 1
    assert discarded[0].startswith("run-")
    # Two FKs can break the flush, agents and task_sets, so the cause is not pinned to one.
    assert response.json()["message"] == runs_service.SUBMISSION_TARGET_GONE


async def _delete_agent(app, agent_id: str) -> None:
    """Treated as another session deleting that Agent while the submission session is still open."""
    async with app.state.session_factory() as session:
        await session.execute(
            delete(ExperimentAgent).where(ExperimentAgent.agent_id == UUID(agent_id))
        )
        await session.execute(delete(Agent).where(Agent.id == UUID(agent_id)))
        await session.commit()


def _archive(app, experiment_id: str, agent_id: str) -> None:
    """A state DELETE cannot create: a link without runs is deleted, not archived."""

    async def _set() -> None:
        async with app.state.session_factory() as session:
            link = await session.get(ExperimentAgent, (UUID(experiment_id), UUID(agent_id)))
            link.archived_at = datetime(2026, 8, 13, 15, 0)
            await session.commit()

    asyncio.run(_set())


def test_post_rejects_an_empty_task_list(monkeypatch):
    """Sent empty, harbor would run the whole dataset; swebench-verified has 500 tasks."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_names": [],
            },
        )

    assert response.status_code == 422
    assert calls == []


def make_task_set(client: TestClient, *, locked: bool, **overrides) -> dict:
    """One saved task set; submissions can point at this id instead of names."""
    payload = {
        # Clashing with a seeded name would make creation return 409.
        "name": "regression-2",
        "dataset": "terminal-bench",
        "dataset_version": "2.0",
        "task_names": ["fix-git", "mailman"],
    } | overrides
    # Only admins write task sets; this skips that check and creates as the logged-in user.
    client.app.dependency_overrides[require_dataset_admin] = get_current_user
    created = client.post("/api/task-sets", json=payload).json()
    if locked:
        created = client.patch(f"/api/task-sets/{created['id']}", json={"locked": True}).json()
    client.app.dependency_overrides.pop(require_dataset_admin)
    return created


def test_post_rejects_more_than_sixteen_concurrent_trials(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        accepted = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 16,
            },
        )
        rejected = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 17,
            },
        )

    assert accepted.status_code == 201, accepted.text
    assert rejected.status_code == 422
    assert len(calls) == 1


def test_post_runs_a_locked_task_set_by_reference(monkeypatch):
    """Runs on a contest set point at that task set; that reference is how history and the
    leaderboard group runs on the same basis."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        task_set = make_task_set(client, locked=True)

        created = client.post(
            "/api/runs",
            json={
                "run_name": "hackathon easy",
                "commit_sha": COMMIT_SHA,
                "model": "openrouter/google/gemini-2.5-flash-lite",
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_set_id": task_set["id"],
                "n_concurrent_trials": 1,
            },
        )

    assert created.status_code == 201
    body = created.json()
    assert body["task_set_id"] == task_set["id"]
    # Dataset and version come from the task set too; the request does not send them.
    assert (body["benchmark"], body["subset"]) == ("terminal-bench", "2.0")
    assert calls[0]["dataset"] == "terminal-bench"
    assert calls[0]["dataset_version"] == "2.0"
    assert calls[0]["task_names"] == ["fix-git", "mailman"]


def test_post_records_the_tasks_a_task_set_submission_ran(monkeypatch):
    """Submissions pointing at a task set also keep the expanded list. The reference alone could not
    tell what ran once the set is unlocked or deleted."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        task_set = make_task_set(client, locked=True)

        created = client.post(
            "/api/runs",
            json={
                "commit_sha": COMMIT_SHA,
                "model": "openrouter/google/gemini-2.5-flash-lite",
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_set_id": task_set["id"],
                "n_concurrent_trials": 2,
            },
        )

    body = created.json()
    assert body["task_names"] == ["fix-git", "mailman"]
    assert body["n_concurrent_trials"] == 2


def test_post_locks_a_task_set_it_runs_and_keeps_its_name(monkeypatch):
    """A task set any run points at is frozen, and runs also keep the set's name."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        task_set = make_task_set(client, locked=False)

        response = client.post(
            "/api/runs",
            json={
                "commit_sha": COMMIT_SHA,
                "model": "openrouter/google/gemini-2.5-flash-lite",
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_set_id": task_set["id"],
                "n_concurrent_trials": 1,
            },
        )
        locked = client.get(f"/api/task-sets/{task_set['id']}").json()["locked"]

    assert response.status_code == 201, response.text
    assert response.json()["task_set_name"] == task_set["name"]
    assert locked is True
    assert len(calls) == 1


def test_post_refuses_a_task_set_together_with_a_dataset(monkeypatch):
    """Both are not taken and cross-checked; how to resolve a mismatched pair would vary per
    request."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)
        task_set = make_task_set(client, locked=True)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_set_id": task_set["id"],
            },
        )

    assert response.status_code == 422
    assert calls == []


def test_post_refuses_a_submission_with_neither_shape(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                "commit_sha": COMMIT_SHA,
                "model": "openrouter/google/gemini-2.5-flash-lite",
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 1,
            },
        )

    assert response.status_code == 422
    assert calls == []


def test_post_refuses_an_unknown_task_set(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    # The commit check precedes the task set check; without the stub GitHub would really be called.
    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                "commit_sha": COMMIT_SHA,
                "model": "openrouter/google/gemini-2.5-flash-lite",
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "task_set_id": str(uuid4()),
                "n_concurrent_trials": 1,
            },
        )

    assert response.status_code == 422
    assert calls == []


def cap_total_trials(monkeypatch, limit: int) -> None:
    monkeypatch.setenv("MAX_TOTAL_CONCURRENT_TRIALS", str(limit))
    get_settings.cache_clear()


def test_post_rejects_more_concurrent_trials_than_the_remaining_capacity(monkeypatch):
    calls = stub_bench_start(monkeypatch)
    cap_total_trials(monkeypatch, 100)

    with TestClient(_submit_app()) as client:
        insert_run(client.app, status=RunStatus.RUNNING, n_concurrent_trials=90)
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 10,
            },
        )

    assert response.status_code == 422
    assert response.json()["code"] == "over_capacity"
    # 90 trials and their runner pod use 91 slots. Of the remaining 9, minus this run's runner,
    # up to 8 trials fit.
    assert response.json()["message"] == OVER_CAPACITY.format(available=8)
    assert response.json()["params"] == {"available": 8}
    assert calls == []


def stub_bench_start_failing_at(monkeypatch, *, nth: int, error: Exception) -> list[dict]:
    """A bench.start that fails only on the `nth` call, for the path where a batch stops midway."""
    calls: list[dict] = []

    async def fake_start(**kwargs):
        calls.append(kwargs)
        if len(calls) == nth:
            raise error
        return bench.BenchRun(run_id=kwargs["run_id"], phase=bench.BenchPhase.PENDING)

    monkeypatch.setattr(bench, "start", fake_start)
    return calls


def test_post_batch_makes_one_run_and_one_job_per_repeat(monkeypatch):
    """The repeat unit is the Run. Folding repeats into attempts within one Job would break the
    comparison screen's repeat unit and the per-Run bootstrap."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )

    assert created.status_code == 201
    body = created.json()
    assert body["failed"] is None
    assert len(body["runs"]) == 3
    assert [call["run_id"] for call in calls] == [run["run_id"] for run in body["runs"]]
    # Runs started together form one group; unlike tags, users cannot remove this value.
    assert {run["batch_id"] for run in body["runs"]} == {body["batch_id"]}
    assert [run["run_name"] for run in body["runs"]] == [
        "gemini-flash-fix-git · #1",
        "gemini-flash-fix-git · #2",
        "gemini-flash-fix-git · #3",
    ]


def test_post_batch_carries_the_same_settings_to_every_repeat(monkeypatch):
    """Comparison holds only with the same conditions; only the run identifier differs."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )

    varied = [{key: value for key, value in call.items() if key != "run_id"} for call in calls]
    assert varied[0] == varied[1] == varied[2]


def test_post_batch_of_one_leaves_the_run_name_alone(monkeypatch):
    """A batch started once has no repeats to tell apart; a suffix would create a name history never
    had."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert [run["run_name"] for run in created.json()["runs"]] == ["gemini-flash-fix-git"]


def test_post_batch_names_a_repeat_without_a_run_name_as_null(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "run_name": None,
                "repeats": 2,
                "group_name": "sweep-oct",
            },
        )

    assert [run["run_name"] for run in created.json()["runs"]] == [None, None]


def test_post_batch_puts_the_group_name_on_every_run(monkeypatch):
    """The screen shows the group by this name instead of batch_id."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
                "group_name": "sweep-oct",
            },
        )

    body = created.json()
    assert [run["group_name"] for run in body["runs"]] == ["sweep-oct", "sweep-oct"]
    # The name belongs to the group, which batch_id itself holds.
    assert len({run["batch_id"] for run in body["runs"]}) == 1


def test_post_batch_of_one_makes_no_group(monkeypatch):
    """Started once, there is nothing to group; creating one would add a nameless group per ordinary
    submission."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 201
    body = created.json()
    assert body["batch_id"] is None
    assert [(run["batch_id"], run["group_name"]) for run in body["runs"]] == [(None, None)]
    # Seed history has batches too, so look only at this Agent's rows.
    assert [r for r in listed if r["agent_id"] == agent["id"] and r["batch_id"] is not None] == []


@pytest.mark.parametrize("group_name", [None, "   "])
def test_post_batch_of_many_requires_a_group_name(monkeypatch, group_name):
    """Without a name the screen has no words for the group."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
                "group_name": group_name,
            },
        )

    assert created.status_code == 422
    # Rejection comes before starting the Job.
    assert calls == []


def test_post_batch_trims_the_group_name(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
                "group_name": "  sweep-oct ",
            },
        )

    assert [run["group_name"] for run in created.json()["runs"]] == ["sweep-oct", "sweep-oct"]


def test_post_drops_a_group_name_on_a_submission_with_no_batch(monkeypatch):
    """A name with no group to point at is not kept; otherwise ungrouped runs would pose as a
    group."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "group_name": "sweep-oct",
            },
        )

    body = created.json()
    assert body["batch_id"] is None
    assert body["group_name"] is None


def test_post_batch_stops_when_the_remaining_capacity_runs_out(monkeypatch):
    """Slots are used per Run; checking once would let the rest pass on the first Run's slots."""
    calls = stub_bench_start(monkeypatch)
    # A 2-trial Run uses 3 slots with its runner pod, so only two fit in the remaining 8.
    cap_total_trials(monkeypatch, 8)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 2,
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )

    assert created.status_code == 201
    body = created.json()
    assert len(body["runs"]) == 2
    assert body["failed"]["index"] == 3
    assert body["failed"]["code"] == "over_capacity"
    assert len(calls) == 2


def test_post_batch_stops_at_the_first_failure_and_keeps_what_it_started(monkeypatch):
    """The row is the only thing that knows about an already started Job.

    Rolling it back too would leave a Job running unnoticed.
    """
    calls = stub_bench_start_failing_at(
        monkeypatch, nth=3, error=Conflict("run already exists: ap-under-test")
    )

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 5,
                "group_name": "sweep-oct",
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 201
    body = created.json()
    assert len(body["runs"]) == 2
    assert body["failed"] == {
        "index": 3,
        "model": START["model"],
        "agent_id": agent["id"],
        "commit_sha": COMMIT_SHA,
        "agent_version": None,
        "agent_options": None,
        "harness_selection": None,
        "code": "conflict",
        "message": "run already exists: ap-under-test",
    }
    # The two after the stop are not started.
    assert len(calls) == 3
    recorded = {run["id"] for run in listed}
    assert {run["id"] for run in body["runs"]} <= recorded


def test_a_batch_that_cannot_write_a_row_keeps_the_rows_it_already_wrote(monkeypatch):
    """Stop where a row could not be written.

    Only if the rollback covers just that row does the record of already started Jobs remain.
    """
    stub_bench_start(monkeypatch)
    discarded: list[str] = []

    async def fake_discard(run_id: str, cluster: str) -> None:
        discarded.append(run_id)

    monkeypatch.setattr(bench, "discard", fake_discard)

    minted: list[str] = []
    mint = runs_service._new_run_id

    def fake_new_run_id() -> str:
        # The second gets the first's identifier; run_id is unique, so that row's flush breaks.
        minted.append(minted[0] if minted else mint())
        return minted[-1]

    monkeypatch.setattr(runs_service, "_new_run_id", fake_new_run_id)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 201
    body = created.json()
    assert len(body["runs"]) == 1
    assert body["failed"]["index"] == 2
    # Without the row nothing knows the Job; unless cleared, it burns credits unnoticed.
    assert len(discarded) == 1
    assert [
        r["id"] for r in listed if r["agent_id"] == agent["id"] and r["batch_id"] is not None
    ] == [body["runs"][0]["id"]]


def test_a_batch_stopped_by_an_unexpected_error_still_reports_what_it_started(monkeypatch):
    """Non-AppError exceptions are wrapped too; raising them as is would drop the record of already
    started Jobs from the response."""
    calls = stub_bench_start_failing_at(monkeypatch, nth=2, error=RuntimeError("boom"))

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 201
    body = created.json()
    assert len(body["runs"]) == 1
    assert body["failed"]["index"] == 2
    assert body["failed"]["code"] == "internal_error"
    # Those after the stop are not started.
    assert len(calls) == 2
    assert {run["id"] for run in body["runs"]} <= {run["id"] for run in listed}


def test_a_batch_that_fails_after_starting_a_job_takes_that_job_back(monkeypatch):
    """Cleared even when it is not an IntegrityError; a Job without a row burns credits
    unnoticed."""
    stub_bench_start(monkeypatch)
    discarded: list[str] = []

    async def fake_discard(run_id: str, cluster: str) -> None:
        discarded.append(run_id)

    monkeypatch.setattr(bench, "discard", fake_discard)

    refresh = AsyncSession.refresh
    refreshed: list[object] = []

    async def refresh_failing_second(self, instance, *args, **kwargs):
        refreshed.append(instance)
        if len(refreshed) == 2:
            raise RuntimeError("connection lost")
        return await refresh(self, instance, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "refresh", refresh_failing_second)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )

    assert created.status_code == 201
    body = created.json()
    assert body["failed"]["code"] == "internal_error"
    assert discarded == [refreshed[1].run_id]


def test_post_batch_that_starts_nothing_is_rejected_like_a_single_submission(monkeypatch):
    """A batch that started nothing is not a partial success; the screen must be able to pick the
    same notice."""
    stub_bench_start(monkeypatch, raises=Conflict("run already exists: ap-under-test"))

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 409
    # Seed history has batches too, so look only at this Agent's rows.
    assert [r for r in listed if r["agent_id"] == agent["id"] and r["batch_id"] is not None] == []


@pytest.mark.parametrize("repeats", [0, MAX_REPEATS + 1])
def test_post_batch_rejects_a_repeat_count_outside_the_cap(monkeypatch, repeats):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": repeats,
            },
        )

    assert created.status_code == 422


# Two models to try with the Agent fixed; the second has a different provider.
OTHER_MODEL = "someproxy/google/gemini-2.5-flash-lite"
MODELS_START = {
    **{key: value for key, value in START.items() if key != "model"},
    "models": [START["model"], OTHER_MODEL],
    "group_name": "model-sweep",
}


def test_post_batch_of_models_makes_one_run_per_model_in_one_group(monkeypatch):
    """Runs with the Agent fixed and only the model changed form one group."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert created.status_code == 201
    body = created.json()
    assert body["failed"] is None
    assert [run["model"] for run in body["runs"]] == [START["model"], OTHER_MODEL]
    assert {run["batch_id"] for run in body["runs"]} == {body["batch_id"]}
    assert body["batch_id"] is not None
    assert [run["group_name"] for run in body["runs"]] == ["model-sweep", "model-sweep"]
    assert len(calls) == 2


def test_post_batch_of_models_names_each_run_by_its_model(monkeypatch):
    """Even with Repeats at 1, several models add the model to the name; otherwise names could not
    tell Runs apart."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert [run["run_name"] for run in created.json()["runs"]] == [
        f"gemini-flash-fix-git · {START['model']}",
        f"gemini-flash-fix-git · {OTHER_MODEL}",
    ]


def test_post_batch_of_models_gives_each_run_the_job_of_its_own_model(monkeypatch):
    """The provider, the Job's model and the key env, which vary per model, must be that Run's
    model's.

    Compared with the Job a single submission makes with that model; a misordering would split the
    model in history from the one that ran.
    """
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        single = [
            client.post(
                "/api/runs",
                json={
                    **START,
                    "agent_id": agent["id"],
                    "experiment_id": agent["experiment_id"],
                    "model": model,
                },
            )
            for model in MODELS_START["models"]
        ]
        batch = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert [response.status_code for response in single] == [201, 201]
    assert batch.status_code == 201
    expected = [{k: v for k, v in call.items() if k != "run_id"} for call in calls[:2]]
    actual = [{k: v for k, v in call.items() if k != "run_id"} for call in calls[2:]]
    assert actual == expected
    assert [(run["model"], run["provider"]) for run in batch.json()["runs"]] == [
        (START["model"], "openrouter"),
        (OTHER_MODEL, "someproxy"),
    ]


def test_post_batch_of_models_keeps_everything_but_the_model_the_same(monkeypatch):
    """Conditions outside the changed axis must match for differences to be read as the model's."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )
        first, second = (
            client.get(f"/api/runs/{run['id']}").json() for run in created.json()["runs"]
        )

    for field in ("agent_id", "agent_ref", "agent_git_sha", "task_names", "n_concurrent_trials"):
        assert first[field] == second[field], field
    assert first["model"] != second["model"]


def test_post_batch_of_models_repeats_each_model_in_turn(monkeypatch):
    """Started in repeat order, so even when stopped midway the Run counts per model differ by at
    most one."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
            },
        )

    runs = created.json()["runs"]
    assert [(run["model"], run["run_name"]) for run in runs] == [
        (START["model"], f"gemini-flash-fix-git · {START['model']} · #1"),
        (OTHER_MODEL, f"gemini-flash-fix-git · {OTHER_MODEL} · #1"),
        (START["model"], f"gemini-flash-fix-git · {START['model']} · #2"),
        (OTHER_MODEL, f"gemini-flash-fix-git · {OTHER_MODEL} · #2"),
    ]
    assert len({run["batch_id"] for run in runs}) == 1


def test_post_batch_of_models_with_a_keyless_model_starts_nothing(monkeypatch):
    """Validation finishes for every model before any Job starts; otherwise batches with only some
    models run would remain."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        # No provider key is planted for the second model.

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 422
    assert created.json()["code"] == "no_api_key"
    assert calls == []
    # Seed history has batches too, so look only at this Agent's rows.
    assert [r for r in listed if r["agent_id"] == agent["id"] and r["batch_id"] is not None] == []


def test_post_batch_of_models_says_which_model_it_stopped_at(monkeypatch):
    """With several models, the repeat number alone does not tell where it stopped."""
    calls = stub_bench_start(monkeypatch)
    # A 1-trial Run uses 2 slots with its runner pod, so 7 slots fit three; it stops at the second
    # model's second repeat, the fourth Run.
    cap_total_trials(monkeypatch, 7)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
            },
        )

    body = created.json()
    assert len(body["runs"]) == 3
    assert (body["failed"]["index"], body["failed"]["model"]) == (2, OTHER_MODEL)
    assert body["failed"]["code"] == "over_capacity"
    assert len(calls) == 3


def test_post_batch_of_models_takes_runs_up_to_the_cap(monkeypatch):
    """The cap applies to models times repeats; a product equal to the cap is accepted."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": MAX_REPEATS // 2,
            },
        )

    assert created.status_code == 201
    assert len(created.json()["runs"]) == MAX_REPEATS
    assert len(calls) == MAX_REPEATS


def test_post_batch_of_models_checks_the_commit_once(monkeypatch):
    """The commit check does not depend on the model; doing it per model would repeat the same
    GitHub round trip per model."""
    stub_bench_start(monkeypatch)
    checked: list[str] = []
    check = runs_service._check_commit_on_branch

    async def counting_check(github, runtime, agent, payload):
        checked.append(payload.model)
        await check(github, runtime, agent, payload)

    monkeypatch.setattr(runs_service, "_check_commit_on_branch", counting_check)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert created.status_code == 201
    assert len(checked) == 1


@pytest.mark.parametrize(
    "shape",
    [
        # With both, the requester cannot know which one runs.
        {"model": START["model"]},
        # With neither, there is no model to run.
        {"models": None},
        # A single model is sent as `model`.
        {"models": [START["model"]]},
        # Repeating the same model is done with repeats.
        {"models": [START["model"], START["model"]]},
        # Models times repeats exceeds the per-batch Run cap.
        {"repeats": MAX_REPEATS},
        # Two or more Runs need a group name.
        {"group_name": None},
    ],
)
def test_post_batch_of_models_rejects_a_malformed_model_axis(monkeypatch, shape):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **MODELS_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
                **shape,
            },
        )

    assert created.status_code == 422
    assert calls == []


# Agents to try with the model fixed. Versions come per entry, so they are dropped from the outer
# body.
AGENTS_START = {**BUILTIN_START, "group_name": "agent-sweep"}


def agent_pair(client: TestClient) -> list[dict]:
    """One repo-runtime Agent and one installed-runtime Agent, which take versions in different
    fields."""
    repo = registered_agent(client)
    installed = builtin_agent(client, "mini-swe-agent")
    return [
        {"agent_id": repo["id"], "commit_sha": COMMIT_SHA},
        {"agent_id": installed["id"], "agent_version": INSTALLED_VERSIONS["mini-swe-agent"]},
    ]


def test_post_batch_of_agents_and_models_makes_one_variant_per_combination(monkeypatch):
    """Two agents x two models x two repeats; each combination is one Run with its repeats."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")
        agents = agent_pair(client)
        experiment = demo_experiment(client)
        created = client.post(
            "/api/runs/batch",
            json={
                **{key: value for key, value in AGENTS_START.items() if key != "model"},
                "experiment_id": experiment,
                "agents": agents,
                "models": MODELS_START["models"],
                "repeats": 2,
            },
        )

    assert created.status_code == 201, created.text
    runs = created.json()["runs"]
    assert len(calls) == len(runs) == 8
    assert len({run["variant_id"] for run in runs}) == 4
    assert {run["experiment_id"] for run in runs} == {experiment}
    # Each combination's two repeats form one Run group.
    combos = {}
    for run in runs:
        combos.setdefault((run["agent_id"], run["model"]), set()).add(run["variant_id"])
    assert len(combos) == 4
    assert all(len(variants) == 1 for variants in combos.values())


def test_post_batch_refuses_an_agent_not_in_the_experiment(monkeypatch):
    """If any agent is not linked to the Experiment the submission chose, no Job starts."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agents = agent_pair(client)
        other = client.post("/api/experiments", json={"name": "router-lab"}).json()["id"]
        moved = client.post(
            f"/api/experiments/{other}/agents",
            json={"name": "elsewhere", "runtime": "mini-swe-agent", "repo": "", "branch": ""},
        ).json()
        agents[1]["agent_id"] = moved["id"]
        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )

    assert created.status_code == 422
    assert created.json()["message"] == runs_service.AGENT_NOT_IN_EXPERIMENT
    assert calls == []


def test_post_run_puts_one_run_in_the_experiment_it_names(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        experiment = demo_experiment(client)
        created = client.post(
            "/api/runs", json={**START, "agent_id": agent["id"], "experiment_id": experiment}
        )

    assert created.status_code == 201, created.text
    assert created.json()["experiment_id"] == experiment
    assert created.json()["variant_id"]


def test_post_batch_of_agents_makes_one_run_per_agent_in_one_group(monkeypatch):
    """Runs with the model fixed and only the Agent changed form one group."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agents = agent_pair(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["failed"] is None
    assert [run["agent_id"] for run in body["runs"]] == [agent["agent_id"] for agent in agents]
    assert {run["batch_id"] for run in body["runs"]} == {body["batch_id"]}
    assert body["batch_id"] is not None
    assert [run["group_name"] for run in body["runs"]] == ["agent-sweep", "agent-sweep"]
    # Each Agent's version goes to its own field: a commit for the repo one, a kwargs version
    # number for the installed one.
    assert [call["agent_ref"] for call in calls] == [COMMIT_SHA, None]
    assert calls[1]["agent_kwargs"] == {"version": INSTALLED_VERSIONS["mini-swe-agent"]}


def test_post_batch_of_agents_keeps_everything_but_the_agent_the_same(monkeypatch):
    """Conditions outside the changed axis must match for differences to be read as the Agent's."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agents = agent_pair(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )
        first, second = (
            client.get(f"/api/runs/{run['id']}").json() for run in created.json()["runs"]
        )

    for field in ("model", "benchmark", "subset", "task_names", "n_concurrent_trials"):
        assert first[field] == second[field], field
    assert first["agent_id"] != second["agent_id"]


def test_post_batch_of_agents_and_models_gives_every_combination_the_same_latest_version(
    monkeypatch,
):
    """The version check runs only for each Agent's first combination; filling the latest version
    after that would start the other models' Runs without a version. The lookup is once per Agent
    too."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")
        repo, installed = agent_pair(client)
        installed.pop("agent_version")
        created = client.post(
            "/api/runs/batch",
            json={
                **{key: value for key, value in AGENTS_START.items() if key != "model"},
                "experiment_id": demo_experiment(client),
                "agents": [repo, installed],
                "models": MODELS_START["models"],
                "repeats": 1,
            },
        )
        refs = {
            client.get(f"/api/runs/{run['id']}").json()["agent_ref"]
            for run in created.json()["runs"]
            if run["agent_id"] == installed["agent_id"]
        }

    assert created.status_code == 201, created.text
    assert [call["agent_kwargs"] for call in calls if call["agent_ref"] is None] == [
        {"version": LATEST_VERSION},
        {"version": LATEST_VERSION},
    ]
    assert refs == {LATEST_VERSION}
    assert len(PACKAGE_ASKED) == 1


def test_post_batch_of_models_without_a_version_gives_every_model_the_latest_version(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        store_api_key(client.app, "someproxy", base_url="https://someproxy.invalid")
        agent = builtin_agent(client, "mini-swe-agent")
        created = client.post(
            "/api/runs/batch",
            json={
                **{key: value for key, value in MODELS_START.items() if key != "commit_sha"},
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 1,
            },
        )

    assert created.status_code == 201, created.text
    assert [call["agent_kwargs"]["version"] for call in calls] == [LATEST_VERSION] * 2
    assert len(PACKAGE_ASKED) == 1


def test_post_batch_of_agents_with_an_unversioned_agent_starts_nothing(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        repo, _ = agent_pair(client)
        installed = {"agent_id": builtin_agent(client, "prime-agent")["id"]}

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [repo, installed],
                "repeats": 1,
            },
        )
        listed = client.get("/api/runs").json()

    assert created.status_code == 422
    assert created.json()["code"] == "version_required"
    assert calls == []
    # Seed history has batches too, so look only at these two Agents' rows.
    mine = {repo["agent_id"], installed["agent_id"]}
    assert [r for r in listed if r["agent_id"] in mine and r["batch_id"] is not None] == []


@pytest.mark.parametrize(
    "option", [{"agent_log_level": "debug"}, {"harness_selection": {"tools": []}}]
)
def test_post_batch_of_agents_refuses_agent_sdk_options_outside_the_agents(monkeypatch, option):
    """Only one place is accepted so the outer and entry fields are never read together; on the
    outer body it is 422 before any Job starts."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        repo, installed = agent_pair(client)
        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [repo, installed],
                "repeats": 1,
                **option,
            },
        )

    assert created.status_code == 422, created.text
    assert calls == []


def test_post_batch_of_agents_refuses_agent_sdk_options_on_another_runtime(monkeypatch):
    """On an entry of an Agent not on the agent SDK it is rejected as in a single submission;
    dropping it would make the requester think it ran with that option."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        repo, installed = agent_pair(client)
        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [repo, installed | {"agent_log_level": "debug"}],
                "repeats": 1,
            },
        )

    assert created.status_code == 422, created.text
    assert calls == []


@pytest.mark.parametrize(
    ("option", "message"),
    [
        ({"agent_log_level": "debug"}, runs_service.LOG_LEVEL_NOT_APPLICABLE),
        ({"harness_selection": {"tools": []}}, runs_service.SELECTION_NOT_APPLICABLE),
    ],
)
def test_post_still_rejects_an_option_the_agent_does_not_take(monkeypatch, option, message):
    """Single submissions do not drop received values; dropping them would make the requester think
    it ran with that option."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        _, installed = agent_pair(client)

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "experiment_id": demo_experiment(client),
                "agent_id": installed["agent_id"],
                "agent_version": installed["agent_version"],
                **option,
            },
        )

    assert created.status_code == 422
    assert created.json()["message"] == message
    assert calls == []


def test_post_batch_of_agents_says_which_agent_it_stopped_at(monkeypatch):
    """With several Agents, the repeat number and model alone do not tell where it stopped."""
    calls = stub_bench_start(monkeypatch)
    # A 1-trial Run uses 2 slots with its runner pod, so 7 slots fit three; it stops at the second
    # Agent's second repeat, the fourth Run.
    cap_total_trials(monkeypatch, 7)

    with TestClient(_submit_app()) as client:
        agents = agent_pair(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 2,
            },
        )

    body = created.json()
    assert len(body["runs"]) == 3
    assert (body["failed"]["index"], body["failed"]["agent_id"]) == (2, agents[1]["agent_id"])
    # A batch with two versions of the same Agent needs the version too to tell where it stopped.
    assert body["failed"]["agent_version"] == agents[1]["agent_version"]
    assert body["failed"]["code"] == "over_capacity"
    assert len(calls) == 3


def test_post_batch_of_agents_takes_two_versions_of_one_agent(monkeypatch):
    """Different versions of the same Agent can be compared; duplicates are judged by the Agent and
    version pair."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        installed = builtin_agent(client, "mini-swe-agent")
        agents = [
            {"agent_id": installed["id"], "agent_version": "1.14.0"},
            {"agent_id": installed["id"], "agent_version": "2.4.6"},
        ]

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )

    assert created.status_code == 201, created.text
    assert [run["agent_ref"] for run in created.json()["runs"]] == ["1.14.0", "2.4.6"]
    assert [call["agent_kwargs"] for call in calls] == [{"version": "1.14.0"}, {"version": "2.4.6"}]


def test_post_batch_of_agents_takes_one_agent_with_two_sets_of_options(monkeypatch):
    """The same Agent can be compared with only options changed. Duplicates are judged by Agent,
    version and options, and the name tells Runs apart by options."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        agents = [
            {"agent_id": agent["id"], "agent_options": {"reasoning_effort": "low"}},
            {"agent_id": agent["id"], "agent_options": {"reasoning_effort": "high"}},
        ]

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )

    assert created.status_code == 201, created.text
    runs = created.json()["runs"]
    assert [call["agent_kwargs"]["reasoning_effort"] for call in calls] == ["low", "high"]
    assert [run["run_name"] for run in runs] == [
        f"gemini-flash-fix-git · {agent['name']} reasoning_effort=low",
        f"gemini-flash-fix-git · {agent['name']} reasoning_effort=high",
    ]


def test_post_batch_of_agents_refuses_one_agent_twice_with_the_same_options(monkeypatch):
    """With identical options too, one comparison column would split into two groups; repeat with
    repeats instead."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        same = {"agent_id": agent["id"], "agent_options": {"reasoning_effort": "low"}}

        response = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [same, same],
                "repeats": 1,
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


def test_post_batch_of_agents_refuses_options_outside_the_agents(monkeypatch):
    """Options are taken per entry since runtimes differ per Agent; also given outside, it would be
    unclear which Agent they belong to."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        response = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [
                    {"agent_id": agent["id"], "agent_options": {"reasoning_effort": "low"}},
                    {"agent_id": agent["id"]},
                ],
                "agent_options": {"reasoning_effort": "high"},
                "repeats": 1,
            },
        )

    assert response.status_code == 422, response.text
    assert calls == []


def test_post_batch_of_agents_names_each_run_by_its_agent_and_version(monkeypatch):
    """All models are the same, so the Agent and version must be in the name to tell Runs apart.
    Commits use their first 7 characters."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        repo, installed = agent_pair(client)
        names = {
            agent["id"]: agent["name"]
            for agent in client.get(f"/api/experiments/{demo_experiment(client)}/agents").json()
        }

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": [repo, installed],
                "repeats": 2,
            },
        )

    repo_label = f"{names[repo['agent_id']]} @ {COMMIT_SHA[:7]}"
    installed_label = f"{names[installed['agent_id']]} @ {installed['agent_version']}"
    assert [run["run_name"] for run in created.json()["runs"]] == [
        f"gemini-flash-fix-git · {repo_label} · #1",
        f"gemini-flash-fix-git · {installed_label} · #1",
        f"gemini-flash-fix-git · {repo_label} · #2",
        f"gemini-flash-fix-git · {installed_label} · #2",
    ]


def test_post_batch_of_agents_names_an_unversioned_runtime_by_its_name_alone(monkeypatch):
    """Runtimes without a version axis (`terminus-2`) have both version fields empty, so only the
    name is added."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        _, installed = agent_pair(client)
        terminus = builtin_agent(client, "terminus-2")

        agents = [{"agent_id": terminus["id"]}, installed]

        created = client.post(
            "/api/runs/batch",
            json={
                **AGENTS_START,
                "experiment_id": demo_experiment(client),
                "agents": agents,
                "repeats": 1,
            },
        )

    assert created.status_code == 201, created.text
    assert created.json()["runs"][0]["run_name"] == f"gemini-flash-fix-git · {terminus['name']}"


def test_batch_run_name_keeps_the_repeat_number_when_the_suffix_alone_overflows():
    """A 200-character Agent name and a 100-character version exceed the column width by the suffix
    alone. Then the entry is cut; cutting the number too would make repeats share a name."""
    variant = f"{'a' * 200} @ {'1' * 100}"

    names = [runs_service._repeat_name("sweep", index, 10, variant=variant) for index in (1, 10)]

    assert [len(name or "") for name in names] == [runs_service.RUN_NAME_LIMIT] * 2
    assert [name.startswith(f" · {'a' * 200}") for name in names if name] == [True, True]
    assert [name.rsplit(" · ", 1)[-1] for name in names if name] == ["#1", "#10"]


@pytest.mark.parametrize(
    "shape",
    [
        # With both, the requester cannot know which one runs.
        "with_agent_id",
        # Without any Agent, what to run cannot be decided.
        "no_agent",
        # Versions come per Agent; also given outside, it would be unclear which Agent it belongs
        # to.
        "with_outer_commit",
        # Same for installed version numbers; accepting it would let entry values silently override
        # the version the requester gave.
        "with_outer_version",
        # A single Agent is sent as `agent_id`.
        "one_agent",
        # Repeating the same version of the same Agent is done with repeats.
        "repeated_agent",
        # Agents times repeats exceeds the per-batch Run cap.
        "over_cap",
        # Even with 1 repeat, two Agents mean two Runs, which need a group name.
        "no_group_name",
    ],
)
def test_post_batch_of_agents_rejects_a_malformed_agent_axis(monkeypatch, shape):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agents = agent_pair(client)
        body = {
            **AGENTS_START,
            "experiment_id": demo_experiment(client),
            "agents": agents,
            "repeats": 1,
        }
        if shape == "with_agent_id":
            body["agent_id"] = agents[0]["agent_id"]
        elif shape == "no_agent":
            body.pop("agents")
        elif shape == "with_outer_commit":
            body["commit_sha"] = COMMIT_SHA
        elif shape == "with_outer_version":
            body["agent_version"] = INSTALLED_VERSIONS["mini-swe-agent"]
        elif shape == "one_agent":
            body["agents"] = agents[:1]
        elif shape == "repeated_agent":
            body["agents"] = [agents[0], agents[0]]
        elif shape == "over_cap":
            body["repeats"] = MAX_REPEATS
        else:
            body.pop("group_name")

        created = client.post("/api/runs/batch", json=body)

    assert created.status_code == 422
    # It must be blocked by the request check (`RunBatchStart`); a rejection in the service has no
    # `detail`. Without Agents the service also rejects for missing `agent_id`, so this is what
    # tells the two apart.
    assert "detail" in created.json()
    assert calls == []


def test_post_normalizes_the_tags_it_records(monkeypatch):
    """If stored and filtered values diverged, the same tag would show as two on screen."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "tags": ["  Sweep A ", "sweep-a", "Baseline"],
            },
        )

    assert created.json()["tags"] == ["sweep-a", "baseline"]


def test_post_without_tags_records_an_empty_list(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.json()["tags"] == []


def test_post_batch_puts_the_tags_on_every_repeat(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 2,
                "tags": ["Sweep A"],
                "group_name": "sweep-oct",
            },
        )

    assert [run["tags"] for run in created.json()["runs"]] == [["sweep-a"], ["sweep-a"]]


def test_post_rejects_more_tags_than_a_run_takes(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "tags": [f"tag-{index}" for index in range(MAX_TAGS + 1)],
            },
        )

    assert created.status_code == 422


def test_post_rejects_a_tag_longer_than_the_cap(monkeypatch):
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "tags": ["t" * (MAX_TAG_LENGTH + 1)],
            },
        )

    assert created.status_code == 422


def test_a_run_recorded_before_the_tag_columns_reads_as_empty_and_unbatched():
    with TestClient(create_app()) as client:
        run_id = insert_run(client.app)

        run = client.get(f"/api/runs/{run_id}").json()

    assert run["tags"] == []
    assert run["batch_id"] is None
    assert run["group_name"] is None


def test_patch_replaces_the_tags_of_a_run():
    """Fix tags missed or mistyped at run time in the detail, replacing the whole list."""
    with TestClient(create_app()) as client:
        id = insert_run(client.app, tags=["baseline", "typo"])

        updated = client.patch(f"/api/runs/{id}", json={"tags": ["  Sweep A ", "baseline"]})
        listed = next(run for run in client.get("/api/runs").json() if run["id"] == id)

    assert updated.status_code == 200
    # Normalized by the same rule as at run time (normalize_tags in `models/run.py`).
    assert updated.json()["tags"] == ["sweep-a", "baseline"]
    assert listed["tags"] == ["sweep-a", "baseline"]


def test_patch_with_an_empty_list_takes_every_tag_off():
    with TestClient(create_app()) as client:
        id = insert_run(client.app, tags=["baseline"])

        updated = client.patch(f"/api/runs/{id}", json={"tags": []})

    assert updated.status_code == 200
    assert updated.json()["tags"] == []


@pytest.mark.parametrize(
    "tags",
    [
        [f"tag-{index}" for index in range(MAX_TAGS + 1)],
        ["t" * (MAX_TAG_LENGTH + 1)],
    ],
    ids=["too-many", "too-long"],
)
def test_patch_rejects_tags_a_run_cannot_take_and_keeps_the_old_ones(tags):
    with TestClient(create_app()) as client:
        id = insert_run(client.app, tags=["baseline"])

        updated = client.patch(f"/api/runs/{id}", json={"tags": tags})
        run = client.get(f"/api/runs/{id}").json()

    assert updated.status_code == 422
    assert run["tags"] == ["baseline"]


def test_patch_without_tags_is_rejected():
    """Taking an empty body as "unchanged" would return 200 and make the requester think it was
    fixed."""
    with TestClient(create_app()) as client:
        id = insert_run(client.app)

        updated = client.patch(f"/api/runs/{id}", json={})

    assert updated.status_code == 422


def test_patch_of_an_unknown_run_is_404():
    with TestClient(create_app()) as client:
        updated = client.patch(f"/api/runs/{uuid4()}", json={"tags": ["baseline"]})

    assert updated.status_code == 404


def test_patch_does_not_ask_the_cluster_about_a_running_run(monkeypatch):
    """A tag-only request; it does not ask the cluster or GCS to recover the status."""
    # A raising stub would not do, since `sync_status` swallows every cluster error.
    asked: list[str] = []

    async def record(run_id: str, cluster: str):
        asked.append(run_id)
        return None

    monkeypatch.setattr(bench, "get", record)

    with TestClient(create_app()) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        updated = client.patch(f"/api/runs/{id}", json={"tags": ["baseline"]})

    assert asked == []
    assert updated.status_code == 200
    assert updated.json()["status"] == "running"
    assert updated.json()["tags"] == ["baseline"]


def test_post_accepts_a_submission_that_fills_the_remaining_capacity(monkeypatch):
    calls = stub_bench_start(monkeypatch)
    cap_total_trials(monkeypatch, 100)

    with TestClient(_submit_app()) as client:
        insert_run(client.app, status=RunStatus.RUNNING, n_concurrent_trials=90)
        agent = registered_agent(client)

        # A running run uses 91 slots (90 trials, 1 runner); 8 trials and 1 runner fill the
        # remaining 9.
        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "n_concurrent_trials": 8,
            },
        )

    assert response.status_code == 201
    assert calls[0]["n_concurrent_trials"] == 8


def test_capacity_counts_only_runs_that_have_not_finished(monkeypatch):
    cap_total_trials(monkeypatch, 100)

    with TestClient(create_app()) as client:
        for run_id, status, trials in (
            ("run-running", RunStatus.RUNNING, 30),
            ("run-queued", RunStatus.QUEUED, 20),
            ("run-done", RunStatus.COMPLETED, 50),
        ):
            insert_run(client.app, run_id=run_id, status=status, n_concurrent_trials=trials)

        capacity = client.get("/api/runs/capacity").json()

    # The runner pods of the two running runs are added to the 50 trials.
    assert capacity == {"limit": 100, "in_use": 52, "available": 48}


def test_capacity_still_counts_a_run_that_has_been_running_for_days(monkeypatch):
    """Dropping by age would give the slots of long-running runs to other submissions again; only
    status counts."""
    cap_total_trials(monkeypatch, 100)

    with TestClient(create_app()) as client:
        insert_run(
            client.app,
            status=RunStatus.RUNNING,
            n_concurrent_trials=40,
            created_at=naive_utcnow() - timedelta(days=3),
        )

        capacity = client.get("/api/runs/capacity").json()

    assert capacity["in_use"] == 41


def test_capacity_stays_at_zero_when_the_limit_drops_below_what_is_in_use(monkeypatch):
    cap_total_trials(monkeypatch, 10)

    with TestClient(create_app()) as client:
        insert_run(client.app, status=RunStatus.RUNNING, n_concurrent_trials=30)

        capacity = client.get("/api/runs/capacity").json()

    assert capacity == {"limit": 10, "in_use": 31, "available": 0}


def test_get_orders_by_started_at_descending():
    with TestClient(create_app()) as client:
        insert_run(client.app, run_id="run-earlier", started_at=datetime(2026, 7, 1))
        insert_run(client.app, run_id="run-later", started_at=datetime(2026, 7, 20))

        run_ids = [run["run_id"] for run in client.get("/api/runs").json()]

    assert run_ids.index("run-later") < run_ids.index("run-earlier")


def test_get_puts_a_run_that_has_not_started_on_top_with_null_times():
    with TestClient(create_app()) as client:
        insert_run(client.app, run_id="run-older", started_at=datetime(2026, 7, 1))
        insert_run(
            client.app,
            run_id="run-queued",
            status=RunStatus.QUEUED,
            started_at=None,
            finished_at=None,
        )

        runs = client.get("/api/runs").json()

    queued = next(run for run in runs if run["run_id"] == "run-queued")
    # Without a start time, it sorts by created_at; just inserted, it is on top.
    assert runs[0]["run_id"] == "run-queued"
    assert queued["started_at"] is None
    assert queued["finished_at"] is None


def test_list_leaves_the_task_names_to_the_detail_response():
    """The list does not carry every task name per run. One version can reach 9,644 tasks and this
    query does not limit rows."""
    with TestClient(create_app()) as client:
        run_id = insert_run(client.app, task_names=["fix-git"], n_concurrent_trials=2)

        listed = next(
            run for run in client.get("/api/runs").json() if run["run_id"] == "ap-under-test"
        )
        detail = client.get(f"/api/runs/{run_id}").json()

    assert "task_names" not in listed
    # The concurrency is a single value, so it stays in the list.
    assert listed["n_concurrent_trials"] == 2
    assert detail["task_names"] == ["fix-git"]


def test_list_narrows_to_a_dataset_and_its_version():
    """The Datasets screen's Usage tab gets only runs on this version."""
    with TestClient(create_app()) as client:
        insert_run(client.app, run_id="on-1", benchmark="bench", subset="1.0")
        insert_run(client.app, run_id="on-2", benchmark="bench", subset="2.0")
        insert_run(client.app, run_id="off", benchmark="other", subset="1.0")

        by_dataset = client.get("/api/runs", params={"dataset": "bench"}).json()
        by_version = client.get(
            "/api/runs", params={"dataset": "bench", "dataset_version": "1.0"}
        ).json()

    assert {run["run_id"] for run in by_dataset} == {"on-1", "on-2"}
    assert [run["run_id"] for run in by_version] == ["on-1"]


def test_summary_counts_the_tasks_the_run_meant_to_run():
    """The Score denominator. Dividing by the graded count would make a run with 3 of 6 tasks
    graded 100%."""
    with TestClient(create_app()) as client:
        run_id = insert_run(client.app, task_names=["a", "b", "c"], resolved=1, done=1)

        run = client.get(f"/api/runs/{run_id}").json()
        listed = next(
            row for row in client.get("/api/runs").json() if row["run_id"] == "ap-under-test"
        )

    assert run["task_count"] == 3
    # Names are only in the detail; the list gets only the count.
    assert listed["task_count"] == 3
    assert "task_names" not in listed


def test_get_reads_a_run_recorded_before_the_columns_as_null():
    """History from a manifest and runs submitted before this column. Folding to an empty list or 0
    would read as a run that ran no task."""
    with TestClient(create_app()) as client:
        run_id = insert_run(client.app)

        run = client.get(f"/api/runs/{run_id}").json()

    assert run["task_names"] is None
    assert run["n_concurrent_trials"] is None
    # No count either; folding to 0 would make a run that ran no task.
    assert run["task_count"] is None


# Shape of gs://example-agent-studio-runs-dev/runs/<run_id>/jobs/<run_id>/result.json, checked
# against real runs, one passed and one with an exception.
EVAL_KEY = "agent-prototype__qwen/qwen-2.5-coder-32b__terminal-bench/terminal-bench-2-1"

JOB_RESULT = {
    "stats": {
        "n_errored_trials": 1,
        "evals": {
            EVAL_KEY: {
                "n_trials": 1,
                "n_errors": 1,
                "reward_stats": {"reward": {"1.0": ["fix-git__HFUuhU4"]}},
                "exception_stats": {"RuntimeError": ["regex-log__8i9dHSu"]},
            }
        },
        "cost_usd": None,
    }
}

# The aggregate a stopped run leaves. harbor rewrites it on each trial completion
# (`_on_trial_completed` in harbor `job.py`) and `entrypoint.sh` uploads the disk state on SIGTERM,
# so an aggregate with only finished trials really exists in GCS. It holds only the first trial of
# the progress.
PARTIAL_JOB_RESULT = {
    "stats": {
        "n_errored_trials": 0,
        "evals": {
            EVAL_KEY: {
                "n_trials": 1,
                "n_errors": 0,
                "reward_stats": {"reward": {"1.0": ["fix-git__HFUuhU4"]}},
                "exception_stats": {},
            }
        },
        "cost_usd": None,
    }
}

JOB_LOG = "harbor run --jobs-dir /workspace/jobs\n"

# Object paths under FINISHED_RUN's source_uri. The handler branches on the path httpx decoded; the
# %2F encoding itself is pinned through raw_path in providers/gcp/test_gcs.
_PREFIX = "runs/ap-under-test/jobs/ap-under-test/"


def _object_path(name: str) -> str:
    return f"/storage/v1/b/example-agent-studio-runs-dev/o/{_PREFIX}{name}"


class _FakeCredentials:
    valid = True
    token = "t-1"


def _gcs_transport(handler) -> httpx2.MockTransport:
    """Connect a GCS handler written with httpx to `GCSClient`'s httpx2 transport.

    `GCSClient` uses httpx2 while other provider clients use httpx. Hundreds of GCS handlers in this
    file share the provider handlers' httpx form, so they are converted once here instead of mixing
    both. httpx exceptions a handler raises are re-raised as the httpx2 exception of the same name.
    Streaming responses cannot be converted, so handlers return them in httpx2 and they pass
    through.
    """

    def adapted(request: httpx2.Request) -> httpx2.Response:
        original = httpx.Request(
            request.method, str(request.url), headers=request.headers.raw, content=request.content
        )
        try:
            response = handler(original)
        except httpx.HTTPError as exc:
            raise getattr(httpx2, type(exc).__name__)(str(exc), request=request) from exc
        if isinstance(response, httpx2.Response):
            return response
        return httpx2.Response(
            response.status_code, headers=response.headers.raw, content=response.content
        )

    return httpx2.MockTransport(adapted)


# Artifacts in the trial directory the aggregate above points at, shaped after a real trial.
TRIAL_DIR = "fix-git__HFUuhU4"

TRIAL_RESULT = {
    "task_name": "terminal-bench/fix-git",
    "trial_name": TRIAL_DIR,
    "source": "terminal-bench/terminal-bench-2-1",
    "agent_info": {"model_info": {"name": "qwen/qwen-2.5-coder-32b", "provider": "openrouter"}},
    "agent_result": {
        "n_input_tokens": 35309,
        "n_cache_tokens": None,
        "n_output_tokens": 2243,
        "cost_usd": 0.0,
    },
    "verifier_result": {"rewards": {"reward": 1.0}},
    "exception_info": None,
    "started_at": "2026-07-13T09:30:53.021163Z",
    "finished_at": "2026-07-13T09:32:00.290436Z",
}

TRIAL_CTRF = {
    "results": {
        "tool": {"name": "pytest", "version": "8.4.1"},
        "tests": [
            {"name": "test_outputs.py::test_about_file", "status": "passed", "duration": 0.5}
        ],
    }
}

TRIAL_LOG = "Collecting main service artifacts"
TEST_STDOUT = "2 passed in 0.10s\n"

# The summary the ACP adapter leaves per trial, with values taken from a real trial.
SESSION_ID = "626bcdd4d4c6495fb867f8dfb058e5fc"
TRIAL_ACP_SUMMARY = {
    "registry_entry_id": "example/terminus-2",
    "workspace": "/app",
    "session": {"sessionId": SESSION_ID},
    "events_file": "acp-events.jsonl",
}

# Raw ACP notifications the adapter emitted, one per line, shaped differently per kind.
TRIAL_ACP_EVENTS = (
    '{"jsonrpc":"2.0","method":"session/new","id":1}\n'
    '{"jsonrpc":"2.0","method":"session/update","params":{"sessionUpdate":"agent_message_chunk"}}\n'
)

TRACE_SOURCE_URI = "gs://example-agent-traces/spans"
TRACE_PREFIX = "spans/"
_TRACE_LIST_PATH = "/storage/v1/b/example-agent-traces/o"
_TRACE_READ_PATH = "/storage/v1/b/example-agent-traces/o/"
TRACE_OBJECT = "626bcdd4d4c6495fb867f8dfb058e5fc-0000000000000001.jsonl"
TRACE_JSONL = (
    json.dumps(
        {
            "trace_id": SESSION_ID,
            "span_id": "turn0001",
            "parent_span_id": None,
            "type": "turn",
            "name": "coding-agent",
            "start": 1786366924.0,
            "end": 1786366937.6,
            "ok": None,
            "input": json.dumps("instruction"),
            "output": None,
            "error": None,
            "attrs": "{}",
        }
    )
    + "\n"
    + json.dumps(
        {
            "trace_id": SESSION_ID,
            "span_id": "llm00001",
            "parent_span_id": "turn0001",
            "type": "llm",
            "name": "z-ai/glm-5.2",
            "start": 1786366924.3,
            "end": 1786366929.0,
            "ok": None,
            "input": json.dumps("prompt"),
            "output": json.dumps({"role": "assistant", "content": "answer"}),
            "error": None,
            "attrs": json.dumps({"usage": {"input": 1, "output": 2, "cost": 0.1}}),
        }
    )
    + "\n"
)


# Objects actually in the trial directory and their sizes, returned by the list query.
# `artifacts/env.tar` is not text: it is listed but its raw content does not open.
TRIAL_OBJECTS = {
    "result.json": 512,
    "trial.log": len(TRIAL_LOG),
    "config.json": 300,
    "verifier/ctrf.json": 256,
    "verifier/test-stdout.txt": len(TEST_STDOUT),
    "agent/acp-summary.json": 280,
    "agent/acp-events.jsonl": len(TRIAL_ACP_EVENTS),
    "artifacts/env.tar": 2048,
}

# The second trial in the aggregate. It ended in an exception, so whether a session opened varies
# per run.
SECOND_TRIAL_DIR = "regex-log__8i9dHSu"
SECOND_SESSION_ID = "8a1f0c33f2e04c1b9d77a5e2b1c40f9a"
SECOND_ACP_EVENTS = '{"jsonrpc":"2.0","method":"session/new","id":1}\n'

# What the second trial holds. `exception.txt` is only in the list and the handler does not serve
# it, to create a listed file that cannot be read.
SECOND_TRIAL_OBJECTS = {
    "agent/acp-summary.json": 280,
    "agent/acp-events.jsonl": len(SECOND_ACP_EVENTS),
    "exception.txt": 900,
}

_LISTED = {TRIAL_DIR: TRIAL_OBJECTS, SECOND_TRIAL_DIR: SECOND_TRIAL_OBJECTS}

_LIST_PATH = "/storage/v1/b/example-agent-studio-runs-dev/o"


def _list_body(prefix: str) -> dict:
    """An objects.list response, filtered by prefix like GCS, without an items key when empty."""
    items = [
        {"name": name, "size": str(size)}
        for name, size in (
            (f"{_PREFIX}{trial}/{path}", size)
            for trial, objects in _LISTED.items()
            for path, size in objects.items()
        )
        if name.startswith(prefix)
    ]
    return {"items": items} if items else {}


def _gcs_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == _LIST_PATH:
        return httpx.Response(200, json=_list_body(request.url.params["prefix"]))
    if request.url.path == _object_path("result.json"):
        return httpx.Response(200, json=JOB_RESULT)
    if request.url.path == _object_path("job.log"):
        return httpx.Response(200, text=JOB_LOG)
    if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
        return httpx.Response(200, json=TRIAL_RESULT)
    if request.url.path == _object_path(f"{TRIAL_DIR}/verifier/ctrf.json"):
        return httpx.Response(200, json=TRIAL_CTRF)
    if request.url.path == _object_path(f"{TRIAL_DIR}/config.json"):
        return httpx.Response(200, json={"trial_name": TRIAL_DIR})
    if request.url.path == _object_path(f"{TRIAL_DIR}/trial.log"):
        return httpx.Response(200, text=TRIAL_LOG)
    if request.url.path == _object_path(f"{TRIAL_DIR}/verifier/test-stdout.txt"):
        return httpx.Response(200, text=TEST_STDOUT)
    if request.url.path == _object_path(f"{TRIAL_DIR}/agent/acp-summary.json"):
        return httpx.Response(200, json=TRIAL_ACP_SUMMARY)
    if request.url.path == _object_path(f"{TRIAL_DIR}/agent/acp-events.jsonl"):
        return httpx.Response(200, text=TRIAL_ACP_EVENTS)
    return httpx.Response(404, json={"error": {"code": 404}})


def _llm_line(trace_id, span_id, cost, tokens_in, tokens_out, cached=None, reasoning=None):
    """One `llm` span line, filling only the fields the usage sum reads."""
    usage = {"input": tokens_in, "output": tokens_out, "cost": cost}
    if cached is not None:
        usage["cache_read"] = cached
    attrs = {"usage": usage}
    if reasoning is not None:
        attrs["usage_raw"] = {"completion_tokens_details": {"reasoning_tokens": reasoning}}
    return json.dumps(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": None,
            "type": "llm",
            "name": "z-ai/glm-5.2",
            "start": 1786366924.3,
            "end": 1786366929.0,
            "ok": None,
            "input": json.dumps("prompt"),
            "output": json.dumps("answer"),
            "error": None,
            "attrs": json.dumps(attrs),
        }
    )


def _tool_line(trace_id, span_id):
    """One `tool` span line; the counter looks only at the kind, so no extras are added."""
    return json.dumps(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": None,
            "type": "tool",
            "name": "read_file",
            "start": 1786366925.0,
            "end": 1786366925.4,
            "ok": True,
            "input": json.dumps({"path": "a.txt"}),
            "output": json.dumps("ok"),
            "error": None,
            "attrs": json.dumps({"tool_call_id": span_id}),
        }
    )


def _trace_handler_of(bodies):
    """A handler serving one object per trace, given `{trace_id: jsonl}`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _TRACE_LIST_PATH:
            prefix = request.url.params["prefix"]
            items = [
                {"name": TRACE_PREFIX + _trace_object(one), "size": len(body)}
                for one, body in bodies.items()
                if prefix == TRACE_PREFIX + one
            ]
            return httpx.Response(200, json={"items": items} if items else {})
        for one, body in bodies.items():
            if request.url.path == _TRACE_READ_PATH + TRACE_PREFIX + _trace_object(one):
                return httpx.Response(200, text=body)
        return httpx.Response(404, json={"error": {"code": 404}})

    return handler


def _trace_object(trace_id):
    return f"{trace_id}-0000000000000001.jsonl"


def _trace_gcs_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/storage/v1/b/example-agent-traces/o":
        prefix = request.url.params["prefix"]
        if prefix == TRACE_PREFIX + SESSION_ID:
            return httpx.Response(
                200,
                json={"items": [{"name": TRACE_PREFIX + TRACE_OBJECT, "size": len(TRACE_JSONL)}]},
            )
        return httpx.Response(200, json={})
    path = "/storage/v1/b/example-agent-traces/o/" + TRACE_PREFIX + TRACE_OBJECT
    if request.url.path == path:
        return httpx.Response(200, text=TRACE_JSONL)
    return httpx.Response(404, json={"error": {"code": 404}})


def _app(handler=_gcs_handler, trace_handler=_trace_gcs_handler):
    app = create_app()
    app.state.trace_source_uri = TRACE_SOURCE_URI

    async def stub():
        async with GCSClient(
            "example-agent-studio-runs-dev",
            credentials=_FakeCredentials(),
            transport=_gcs_transport(handler),
        ) as gcs:
            yield gcs

    app.dependency_overrides[get_gcs_client] = stub

    async def trace_stub():
        async with GCSClient(
            "example-agent-traces",
            credentials=_FakeCredentials(),
            transport=_gcs_transport(trace_handler),
        ) as gcs:
            yield gcs

    app.dependency_overrides[get_trace_gcs_client] = trace_stub
    app.dependency_overrides[get_trace_source_uri] = lambda: TRACE_SOURCE_URI
    # One shared reader, as deployed. A new one per request would forget the objects already read,
    # so whether polls read only new ones could not be checked.
    usage_reader = SpanUsageReader(
        GCSClient(
            "example-agent-traces",
            credentials=_FakeCredentials(),
            transport=_gcs_transport(trace_handler),
        ),
        TRACE_SOURCE_URI,
    )
    app.dependency_overrides[get_trace_usage_reader] = lambda: usage_reader
    return app


def test_show_returns_the_run_and_unknown_id_is_404():
    with TestClient(create_app()) as client:
        id = insert_run(client.app)

        shown = client.get(f"/api/runs/{id}")
        missing = client.get("/api/runs/00000000-0000-0000-0000-000000000000")

    assert shown.status_code == 200
    assert shown.json()["run_id"] == FINISHED_RUN["run_id"]
    assert missing.status_code == 404
    assert missing.json()["code"] == "run_not_found"


def test_results_come_from_the_harbor_job_summary():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    # The second trial never reached grading, so it is only in exception_stats.
    assert response.json() == [
        {
            "task": "terminal-bench/fix-git",
            # Going straight from the list to the trace needs the trial name, which the aggregate
            # holds.
            "trial_name": "fix-git__HFUuhU4",
            "reward": 1.0,
            "raw_reward": 1.0,
            "reward_hacking": None,
            "resolved": True,
            "exception": False,
            "exception_type": None,
            "cost": None,
            "model_usage": None,
            "model_order": None,
            "llm_calls": None,
            "tool_calls": None,
            "duration_seconds": None,
        },
        {
            "task": "terminal-bench/regex-log",
            "trial_name": "regex-log__8i9dHSu",
            "reward": 0.0,
            "raw_reward": None,
            "reward_hacking": None,
            "resolved": False,
            "exception": True,
            "exception_type": "RuntimeError",
            "cost": None,
            "model_usage": None,
            "model_order": None,
            "llm_calls": None,
            "tool_calls": None,
            "duration_seconds": None,
        },
    ]


def test_results_carry_each_trials_model_usage_stored_on_the_run():
    """Problem results get that trial's per-serving-model share recorded at finalization; trials
    missing from the map are left empty."""
    rows = [
        {
            "model": "r/p0",
            "tokens_input": 10,
            "tokens_output": 2,
            "tokens_cached": 4,
            "cost_usd": 0.5,
            "llm_calls": 3,
        },
        # Fields finalized before call counts existed have none.
        {
            "model": None,
            "tokens_input": 1,
            "tokens_output": 1,
            "tokens_cached": None,
            "cost_usd": None,
        },
    ]

    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_model_usage={"fix-git__HFUuhU4": rows})

        body = client.get(f"/api/runs/{id}/results").json()

    usage = {item["trial_name"]: item["model_usage"] for item in body}
    assert usage["fix-git__HFUuhU4"] == [rows[0], {**rows[1], "llm_calls": None}]
    assert usage["regex-log__8i9dHSu"] is None


def test_results_carry_each_trials_model_order_stored_on_the_run():
    """Problem results get that trial's call order segments recorded at finalization; trials
    missing from the map are left empty."""
    segments = [
        {"model": "r/p0", "llm_calls": 3},
        {"model": "r/p50", "llm_calls": 1},
        {"model": None, "llm_calls": 1},
        {"model": "r/p0", "llm_calls": 2},
    ]

    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_model_order={"fix-git__HFUuhU4": segments})

        body = client.get(f"/api/runs/{id}/results").json()

    order = {item["trial_name"]: item["model_order"] for item in body}
    assert order["fix-git__HFUuhU4"] == segments
    assert order["regex-log__8i9dHSu"] is None


def test_results_carry_each_trials_call_counts_stored_on_the_run():
    metrics = {"fix-git__HFUuhU4": {"llm_calls": 7, "tool_calls": 12, "tokens_input": 900}}

    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_metrics=metrics)

        body = client.get(f"/api/runs/{id}/results").json()

    counts = {item["trial_name"]: (item["llm_calls"], item["tool_calls"]) for item in body}
    assert counts["fix-git__HFUuhU4"] == (7, 12)
    assert counts["regex-log__8i9dHSu"] == (None, None)


def test_results_carry_each_trials_duration_stored_on_the_run():
    metrics = {"fix-git__HFUuhU4": {"duration_seconds": 67}}

    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_metrics=metrics)

        body = client.get(f"/api/runs/{id}/results").json()

    durations = {item["trial_name"]: item["duration_seconds"] for item in body}
    assert durations == {"fix-git__HFUuhU4": 67, "regex-log__8i9dHSu": None}


@pytest.mark.parametrize(
    ("metrics", "recorded"),
    [
        (None, False),
        ({"fix-git__HFUuhU4": {"tool_calls": 3}}, False),
        ({"fix-git__HFUuhU4": {"tool_calls": 3}, "regex-log__8i9dHSu": {"llm_calls": 2}}, True),
    ],
)
def test_summary_says_whether_any_trial_recorded_llm_calls(metrics, recorded):
    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_metrics=metrics)

        body = client.get("/api/runs").json()

    assert next(run for run in body if run["id"] == id)["llm_calls_recorded"] is recorded


def test_trial_model_order_sorts_calls_by_start_and_merges_runs_of_one_model():
    """Calls are laid out by start time, merging consecutive calls of the same model into one
    segment. Ties sort by model name, so the order objects were read does not change segments.
    Trials without calls have no key."""
    spans = {
        "a": {"model_order": [(3.0, "p0"), (1.0, "p0"), (2.0, None), (4.0, "p50"), (4.0, "p0")]},
        "b": {"model_order": []},
        "c": {},
    }

    assert runs_service._trial_model_order(spans) == {
        "a": [
            {"model": "p0", "llm_calls": 1},
            {"model": None, "llm_calls": 1},
            {"model": "p0", "llm_calls": 2},
            {"model": "p50", "llm_calls": 1},
        ]
    }


def test_results_price_each_problem_from_the_costs_stored_on_the_run():
    """Per-problem cost is written on the row when the run ends, and the lookup reads only that.

    The source is still that trial's `llm` spans; only when it is asked changed, so the rule that
    trials without a key stay empty is the same.
    """
    stored = {TRIAL_DIR: 0.031, RUNNING_TRIAL: 0.07}

    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app, trial_costs=stored)

        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    # A trial in the aggregate with a stored value.
    assert priced[TRIAL_DIR] == pytest.approx(0.031)
    # Trials only in the progress get values from the same map.
    assert priced[RUNNING_TRIAL] == pytest.approx(0.07)
    # Trials missing from the map stay empty; filling 0 would read as running for free.
    assert priced["regex-log__8i9dHSu"] is None


def test_results_do_not_read_the_spans_for_problem_costs():
    """This lookup does not ask spans again; asking per request would download the run's objects on
    every screen visit."""
    with TestClient(_app(_progress_gcs, trace_handler=_forbidden_trace)) as client:
        id = insert_run(client.app, trial_costs={TRIAL_DIR: 0.031})

        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)


def test_results_ask_the_spans_again_when_settling_wrote_an_empty_map():
    """Some runs have no spans uploaded yet at finalization.

    `bench.stop` returns after only deleting the Job, while the pod keeps uploading during the grace
    period. Fixing the value then would freeze an empty map and leave late spans unreflected, so
    only an empty map falls back to the old lookup.
    """
    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, trial_costs={}, finished_at=_finished_ago(minutes=1))

        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)
    assert priced[RUNNING_TRIAL] == pytest.approx(0.07)


def _finished_ago(**elapsed) -> datetime:
    return naive_utcnow() - timedelta(**elapsed)


def test_results_store_the_costs_read_again_once_late_spans_had_time_to_arrive():
    """The reread value is written on the row so later requests do not read spans."""
    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, trial_costs={}, finished_at=_finished_ago(hours=1))

        client.get(f"/api/runs/{id}/results")

        assert _stored_trial_costs(client.app, id) == {
            TRIAL_DIR: pytest.approx(0.031),
            RUNNING_TRIAL: pytest.approx(0.07),
        }


def test_results_answer_with_the_costs_read_again_when_storing_them_fails(monkeypatch):
    """Writing only lightens later requests, so a write failure does not lose the problem list."""

    def failing_update(_table):
        raise SQLAlchemyError("connection pool exhausted")

    monkeypatch.setattr(runs_service, "update", failing_update)
    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, trial_costs={}, finished_at=_finished_ago(hours=1))

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    priced = {item["trial_name"]: item["cost"] for item in response.json()}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)


def test_results_do_not_store_the_costs_while_late_spans_may_still_arrive():
    """Writing right after a stop would fill the map and keep spans uploaded later from being
    reread."""
    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, trial_costs={}, finished_at=_finished_ago(minutes=1))

        client.get(f"/api/runs/{id}/results")

        assert _stored_trial_costs(client.app, id) == {}


def test_results_do_not_ask_the_spans_a_day_after_the_run_finished():
    """Late spans have all arrived by then; rereading gives the same value, so there is no reason to
    fetch objects per request."""
    with TestClient(_app(_progress_gcs, trace_handler=_forbidden_trace)) as client:
        id = insert_run(client.app, trial_costs={}, finished_at=_finished_ago(days=1, minutes=1))

        body = client.get(f"/api/runs/{id}/results").json()

    assert {item["cost"] for item in body} == {None}


def _model_row(llm_calls: int | None, cost_usd: float | None) -> dict:
    return {
        "model": "glm-5.3-flash",
        "tokens_input": 1200,
        "tokens_output": 80,
        "tokens_cached": None,
        "cost_usd": cost_usd,
        "llm_calls": llm_calls,
    }


def test_results_do_not_ask_the_spans_when_settled_llm_spans_carried_no_cost():
    with TestClient(_app(_progress_gcs, trace_handler=_forbidden_trace)) as client:
        id = insert_run(client.app, trial_costs={}, model_usage=[_model_row(3, None)])

        body = client.get(f"/api/runs/{id}/results").json()

    assert {item["cost"] for item in body} == {None}


@pytest.mark.parametrize(
    "model_usage",
    [
        # Spans could not be read or did not exist yet at finalization; late spans may carry cost.
        [_model_row(None, None)],
        # Spans had cost but the map is empty; asking again yields the value.
        [_model_row(3, 0.031)],
        # At least one model seen at finalization had cost; asking again yields the value.
        [_model_row(3, None), {**_model_row(2, 0.031), "model": "glm-5.3"}],
    ],
)
def test_results_still_ask_the_spans_unless_settled_llm_spans_carried_no_cost(model_usage):
    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(
            client.app,
            trial_costs={},
            model_usage=model_usage,
            finished_at=_finished_ago(minutes=1),
        )

        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)


def test_results_do_not_ask_the_spans_for_runs_that_settled_before_this_column():
    """No map at all differs from an empty one. The former are runs that ended before this column,
    which are not recovered; the latter were finalized without values. Treating them alike would
    make all accumulated history scan the span table on every request again."""

    with TestClient(_app(_progress_gcs, trace_handler=_forbidden_trace)) as client:
        id = insert_run(client.app)

        body = client.get(f"/api/runs/{id}/results").json()

    assert {item["cost"] for item in body} == {None}


def test_results_leave_the_cost_empty_for_runs_that_settled_before_this_column():
    """Runs that ended before this column have no map; it stays empty and is not recovered, since
    recovering would bring the lookup back there."""
    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app)

        body = client.get(f"/api/runs/{id}/results").json()

    assert {item["cost"] for item in body} == {None}


def test_reads_release_the_connection_before_reaching_gcs():
    """Holding the connection while waiting on GCS after reading the run would let a few slow
    requests block all DB requests of that pod where the pool is small. No connection may be checked
    out while artifacts are read."""
    checked_out = []
    pool = {}

    def handler(request):
        checked_out.append(pool["engine"].checkedout())
        return _gcs_handler(request)

    with TestClient(_app(handler)) as client:
        pool["engine"] = client.app.state.engine.pool
        id = insert_run(client.app)

        assert client.get(f"/api/runs/{id}/log").status_code == 200

    assert checked_out and set(checked_out) == {0}


def test_bearer_reads_release_the_connection_before_reaching_gcs(monkeypatch):
    """Bearer auth reads the User row. If that query went through the request session, external
    calls would still hold the connection while waiting on GCS even with the test above passing."""
    monkeypatch.setenv("EXTERNAL_API_TOKEN", "external-token-under-test")
    get_settings.cache_clear()
    checked_out = []
    pool = {}

    def handler(request):
        checked_out.append(pool["engine"].checkedout())
        return _gcs_handler(request)

    with TestClient(_app(handler)) as client:
        pool["engine"] = client.app.state.engine.pool
        id = insert_run(client.app)

        async def _register() -> None:
            async with client.app.state.session_factory() as session:
                session.add(User(email="user@example.com", name="User"))
                await session.commit()

        asyncio.run(_register())
        headers = {
            "Authorization": "Bearer external-token-under-test",
            "X-User-Email": "user@example.com",
        }
        assert client.get(f"/api/runs/{id}/log", headers=headers).status_code == 200

    assert checked_out and set(checked_out) == {0}


# Required query values filled in when calling with an unknown id; leaving them out would let 422
# hide the 404 assertion. A route requiring a name missing here stops collection with KeyError.
UNKNOWN_RUN_QUERY = {
    "task": "terminal-bench/fix-git",
    "path": "trial.log",
    "trial": "fix-git__HFUuhU4",
    "span_id": "span-under-test",
}


def loaded_run_reads() -> list[str]:
    """GET routes with `load_run` as a dependency, taken from the route list so new routes
    follow."""
    urls = []
    for route in runs_router.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        if not any(dependency.call is load_run for dependency in route.dependant.dependencies):
            continue
        query = {
            param.name: UNKNOWN_RUN_QUERY[param.name]
            for param in route.dependant.query_params
            if param.field_info.is_required()
        }
        urls.append(route.path + (f"?{urlencode(query)}" if query else ""))
    return urls


def test_the_loaded_run_read_list_is_not_empty():
    """An empty list would make parametrize create no tests, silently dropping the assertions
    below."""
    assert loaded_run_reads()


@pytest.mark.parametrize("path", loaded_run_reads())
def test_reads_of_an_unknown_run_are_404(path):
    """`load_run` is the one place that returns 404 for an unknown id, deciding the response of
    these routes, so they are pinned together here."""
    with TestClient(_app()) as client:
        response = client.get(path.format(id=uuid4()))

    assert response.status_code == 404
    assert response.json()["code"] == "run_not_found"


def test_log_returns_the_raw_job_log():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": JOB_LOG,
        "source": "stored",
        "waiting_reason": None,
        "runner_output": None,
        "exit_reason": None,
    }


# A run whose `job.log` is not in the results yet: the runner uploads it when Harbor ends.
UNPUBLISHED_RUN = {
    "run_id": "ap-elsewhere",
    "source_uri": "gs://example-agent-studio-runs-dev/runs/ap-elsewhere/",
    "status": RunStatus.RUNNING,
    "finished_at": None,
}


def _harbor_environment(monkeypatch, environment: str) -> None:
    configured = get_settings().model_copy(
        update={"harbor_environment": environment, "execution_clusters": []}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)


def _runner_pod(monkeypatch, *, log: str | None = None, waiting: str | None = None) -> list:
    """The cluster as the runner pod of `ap-elsewhere` leaves it. Records each Job asked about.

    No `log` means the log read finds nothing, as it does for a missing Job, a missing pod and a
    container that has not started. No `waiting` means the Job does not exist.
    """
    asked: list[str] = []

    async def read_job_logs(name, *, namespace=None, tail_lines=None, server=None):
        asked.append(name)
        if log is None:
            raise k8s.JobNotFound(f"job {name} has no running container yet", status=404)
        return log

    async def job_pod_waiting_reason(name, *, namespace=None, server=None):
        if waiting is None:
            raise k8s.JobNotFound(f"job {name} not found", status=404)
        return waiting

    monkeypatch.setattr(bench.k8s, "read_job_logs", read_job_logs)
    monkeypatch.setattr(bench.k8s, "job_pod_waiting_reason", job_pod_waiting_reason)
    return asked


def test_log_of_a_running_kubernetes_run_is_its_runner_pod_log(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    asked = _runner_pod(monkeypatch, log="[harbor] trial 1 started\n[harbor] trial 1 done\n")

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "[harbor] trial 1 started\n[harbor] trial 1 done\n",
        "source": "pod",
        "waiting_reason": None,
        "runner_output": None,
        "exit_reason": None,
    }
    assert asked == ["ap-elsewhere"]


def test_log_of_a_kubernetes_run_with_a_stored_job_log_does_not_read_the_pod(monkeypatch):
    """The pod is gone once the Job's TTL passes, so the stored file is the one to read."""
    _harbor_environment(monkeypatch, "kubernetes")
    asked = _runner_pod(monkeypatch, log="pod output\n")

    with TestClient(_app()) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": JOB_LOG,
        "source": "stored",
        "waiting_reason": None,
        "runner_output": None,
        "exit_reason": None,
    }
    assert asked == []


def test_log_of_a_kubernetes_run_whose_image_cannot_be_pulled_says_why(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    _runner_pod(monkeypatch, waiting='ErrImagePull: failed to pull image "runner:missing"')

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    body = response.json()
    assert body["waiting_reason"] == 'ErrImagePull: failed to pull image "runner:missing"'
    assert body["source"] == "pod"
    assert body["content"] == ""


def test_an_empty_pod_log_carries_the_reason_the_pod_has_not_started(monkeypatch):
    """A pod not yet placed on a node has an empty log, not a missing one."""
    _harbor_environment(monkeypatch, "kubernetes")
    _runner_pod(monkeypatch, log="", waiting="Unschedulable: 0/1 nodes are available")

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "",
        "source": "pod",
        "waiting_reason": "Unschedulable: 0/1 nodes are available",
        "runner_output": None,
        "exit_reason": None,
    }


def test_log_of_a_kubernetes_run_without_a_job_log_or_a_job_is_404(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    asked = _runner_pod(monkeypatch)

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 404
    assert response.json()["code"] == "no_artifacts"
    assert asked == ["ap-elsewhere"]


def test_log_of_a_gke_run_without_a_job_log_is_404_without_reading_logs(monkeypatch):
    _harbor_environment(monkeypatch, "gke")

    async def forbidden(*args, **kwargs):
        raise AssertionError("a gke run log reads only the stored job.log")

    monkeypatch.setattr(bench, "read_logs", forbidden)
    monkeypatch.setattr(bench, "pod_waiting_reason", forbidden)

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 404
    assert response.json()["code"] == "no_artifacts"


RUNNER_OUTPUT = (
    "[harbor-runner 01:22:08] job.yaml 기록: /workspace/job.yaml (812 bytes)\n"
    '{"event": "runner_timing", "stage": "harbor", "state": "started"}\n'
)


def _runner_output_path(run_id: str) -> str:
    return f"/storage/v1/b/example-agent-studio-runs-dev/o/runs/{run_id}/jobs/runner-output.log"


def _with_runner_output(run_id: str, *, job_log: bool):
    """The results as a `kubernetes` runner leaves them, with or without Harbor's `job.log`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _runner_output_path(run_id):
            return httpx.Response(200, text=RUNNER_OUTPUT)
        if request.url.path.endswith("/job.log") and not job_log:
            return httpx.Response(404, json={"error": {"code": 404}})
        return _gcs_handler(request)

    return handler


def test_log_of_a_finished_kubernetes_run_carries_the_runner_output_beside_the_job_log(
    monkeypatch,
):
    _harbor_environment(monkeypatch, "kubernetes")
    asked = _runner_pod(monkeypatch)

    with TestClient(_app(_with_runner_output("ap-under-test", job_log=True))) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": JOB_LOG,
        "source": "stored",
        "waiting_reason": None,
        "runner_output": RUNNER_OUTPUT,
        "exit_reason": None,
    }
    assert asked == []


def test_log_of_a_kubernetes_run_with_only_the_runner_output_is_that_output(monkeypatch):
    """Harbor died before writing job.log and the Job is gone: the runner's lines are all left."""
    _harbor_environment(monkeypatch, "kubernetes")
    asked = _runner_pod(monkeypatch)

    with TestClient(_app(_with_runner_output("ap-elsewhere", job_log=False))) as client:
        id = insert_run(client.app, **{**UNPUBLISHED_RUN, "status": RunStatus.FAILED})
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "",
        "source": None,
        "waiting_reason": None,
        "runner_output": RUNNER_OUTPUT,
        "exit_reason": None,
    }
    assert asked == ["ap-elsewhere"]


def test_log_of_a_kubernetes_run_with_a_job_carries_the_runner_output_beside_the_pod_log(
    monkeypatch,
):
    _harbor_environment(monkeypatch, "kubernetes")
    _runner_pod(monkeypatch, log="pod output\n")

    with TestClient(_app(_with_runner_output("ap-elsewhere", job_log=False))) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "pod output\n",
        "source": "pod",
        "waiting_reason": None,
        "runner_output": RUNNER_OUTPUT,
        "exit_reason": None,
    }


@pytest.mark.parametrize("job_log", [True, False])
def test_an_unreadable_runner_output_leaves_the_rest_of_the_log_as_it_was(monkeypatch, job_log):
    _harbor_environment(monkeypatch, "kubernetes")
    _runner_pod(monkeypatch)

    def failing(request: httpx.Request) -> httpx.Response:
        if request.url.path == _runner_output_path("ap-under-test"):
            return httpx.Response(500)
        if request.url.path.endswith("/job.log") and not job_log:
            return httpx.Response(404, json={"error": {"code": 404}})
        return _gcs_handler(request)

    with TestClient(_app(failing)) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/log")

    if job_log:
        assert response.status_code == 200
        assert response.json()["content"] == JOB_LOG
        assert response.json()["runner_output"] is None
    else:
        assert response.status_code == 404


RUNNER_POD_LOG = (
    "[harbor-runner 00:31:20] job.yaml 기록: /workspace/job.yaml (812 bytes)\n"
    "[harbor-runner 00:31:21] checking that the results volume can be written\n"
    "cannot write to file:///var/lib/agent-studio/runs/spans: NotADirectoryError: "
    "[Errno 20] Not a directory\n"
    "[harbor-runner 00:31:21] GCS_SPAN_PREFIX: cannot write to "
    "file:///var/lib/agent-studio/runs/spans, not starting harbor\n"
)
START_ERROR = (
    "StartError (exit code 128): failed to create containerd task: failed to create shim task: "
    "OCI runtime create failed: runc create failed: unable to start container process: error "
    'during container init: exec: "/entrypoint.sh": stat /entrypoint.sh: no such file or directory'
)


class EndedRunnerPod:
    def __init__(self, monkeypatch, *, log: str | None = None, exit_reason: str | None = None):
        self.log = log
        self.exit_reason = exit_reason
        self.gone = log is None and exit_reason is None
        self.asked: list[str] = []
        monkeypatch.setattr(bench.k8s, "read_job_logs", self.read_job_logs)
        monkeypatch.setattr(bench.k8s, "job_pod_exit_reason", self.job_pod_exit_reason)
        monkeypatch.setattr(bench.k8s, "job_pod_waiting_reason", self.job_pod_waiting_reason)

    def delete_job(self) -> None:
        self.gone = True

    async def read_job_logs(self, name, *, namespace=None, tail_lines=None, server=None):
        self.asked.append(name)
        if self.gone:
            raise k8s.JobNotFound(f"job {name} not found", status=404)
        return self.log or ""

    async def job_pod_exit_reason(self, name, *, namespace=None, server=None):
        if self.gone:
            raise k8s.JobNotFound(f"job {name} not found", status=404)
        return self.exit_reason

    async def job_pod_waiting_reason(self, name, *, namespace=None, server=None):
        if self.gone:
            raise k8s.JobNotFound(f"job {name} not found", status=404)
        return None


def _fail_unpublished_run(client: TestClient) -> str:
    id = insert_run(client.app, **UNPUBLISHED_RUN)
    assert client.get(f"/api/runs/{id}").json()["status"] == "failed"
    return id


def test_a_kubernetes_run_that_failed_without_results_keeps_its_runner_log_after_the_job_is_gone(
    monkeypatch,
):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason="Error (exit code 1)")

    with TestClient(_app()) as client:
        id = _fail_unpublished_run(client)
        pod.delete_job()
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": RUNNER_POD_LOG,
        "source": "kept",
        "waiting_reason": None,
        "runner_output": None,
        "exit_reason": "Error (exit code 1)",
    }


def test_a_kubernetes_run_keeps_only_the_tail_of_a_runner_log_longer_than_the_cap(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    last = "[harbor-runner 00:31:21] not starting harbor"
    log = "progress 1%\r" * runs_service.KEPT_RUNNER_LOG_CHARS + "\n" + last + "\n"
    pod = EndedRunnerPod(monkeypatch, log=log, exit_reason="Error (exit code 1)")

    with TestClient(_app()) as client:
        id = _fail_unpublished_run(client)
        pod.delete_job()
        response = client.get(f"/api/runs/{id}/log")

    content = response.json()["content"]
    assert len(content) == runs_service.KEPT_RUNNER_LOG_CHARS
    assert content == log[-runs_service.KEPT_RUNNER_LOG_CHARS :]
    assert content.endswith(f"{last}\n")
    assert response.json()["exit_reason"] == "Error (exit code 1)"


def test_a_kubernetes_run_whose_container_could_not_start_says_why_it_ended(monkeypatch):
    """Such a pod logs nothing; the reason is only in its status."""
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    EndedRunnerPod(monkeypatch, log="", exit_reason=START_ERROR)

    with TestClient(_app()) as client:
        id = _fail_unpublished_run(client)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json()["exit_reason"] == START_ERROR
    assert response.json()["content"] == ""


def test_log_of_a_failed_kubernetes_run_with_nothing_kept_says_why_its_container_ended(
    monkeypatch,
):
    _harbor_environment(monkeypatch, "kubernetes")
    pod = EndedRunnerPod(monkeypatch, log="", exit_reason=START_ERROR)

    with TestClient(_app()) as client:
        id = insert_run(
            client.app,
            **UNPUBLISHED_RUN | {"status": RunStatus.FAILED, "finished_at": datetime(2026, 7, 12)},
        )
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "",
        "source": "pod",
        "waiting_reason": None,
        "runner_output": None,
        "exit_reason": START_ERROR,
    }
    assert pod.asked == ["ap-elsewhere"]


def test_a_kubernetes_run_that_failed_with_a_stored_job_log_keeps_nothing_but_an_eviction(
    monkeypatch,
):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason="Error (exit code 1)")

    with TestClient(_app()) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)
        status = client.get(f"/api/runs/{id}").json()["status"]
        kept = asyncio.run(_kept_failure(client.app, id))

    assert status == "failed"
    assert pod.asked == []
    assert kept == (None, None)


async def _kept_failure(app, id: str) -> tuple[str | None, str | None]:
    async with app.state.session_factory() as session:
        run = await session.get(Run, UUID(id))
        return run.runner_pod_log, run.runner_exit_reason


def test_a_kubernetes_run_whose_pod_was_gone_when_it_failed_keeps_nothing(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    EndedRunnerPod(monkeypatch)

    with TestClient(_app()) as client:
        id = _fail_unpublished_run(client)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 404
    assert response.json()["code"] == "no_artifacts"


def test_a_kubernetes_run_still_fails_when_its_runner_log_cannot_be_read(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)

    async def down(name, **kwargs):
        raise k8s.KubernetesError("api server down", status=503)

    monkeypatch.setattr(bench.k8s, "read_job_logs", down)
    monkeypatch.setattr(bench.k8s, "job_pod_exit_reason", down)

    with TestClient(_app()) as client:
        id = insert_run(client.app, **UNPUBLISHED_RUN)
        response = client.get(f"/api/runs/{id}")
        stored = client.get(f"/api/runs/{id}").json()["status"]

    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert stored == "failed"


def test_a_gke_run_that_fails_does_not_read_its_runner_log(monkeypatch):
    _harbor_environment(monkeypatch, "gke")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    read: list[str] = []

    # Recorded rather than raised: a failed read is only logged, which would hide a raise.
    async def record(run_id, **kwargs):
        read.append(run_id)

    monkeypatch.setattr(bench, "read_logs", record)
    monkeypatch.setattr(bench, "pod_exit_reason", record)

    with TestClient(_app()) as client:
        id = _fail_unpublished_run(client)
        response = client.get(f"/api/runs/{id}/log")

    assert read == []
    assert response.status_code == 404


def test_a_failed_kubernetes_run_with_runner_output_keeps_no_runner_log(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason="Error (exit code 1)")

    with TestClient(_app(_with_runner_output("ap-elsewhere", job_log=False))) as client:
        id = _fail_unpublished_run(client)
        pod.delete_job()
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json() == {
        "content": "",
        "source": None,
        "waiting_reason": None,
        "runner_output": RUNNER_OUTPUT,
        "exit_reason": None,
    }
    assert pod.asked == ["ap-elsewhere"]


EVICTED = "Evicted: The node was low on resource: ephemeral-storage. "


def test_an_evicted_kubernetes_run_with_runner_output_keeps_why_its_pod_ended(monkeypatch):
    """The runner uploads its output on SIGTERM too, so an evicted runner leaves it; the eviction
    is only on the pod, which goes with the Job. Its log lines are not kept, since the stored
    output already holds them."""
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason=EVICTED)

    with TestClient(_app(_with_runner_output("ap-elsewhere", job_log=False))) as client:
        id = _fail_unpublished_run(client)
        pod.delete_job()
        detail = client.get(f"/api/runs/{id}").json()
        kept = asyncio.run(_kept_failure(client.app, id))

    assert kept == (None, EVICTED)
    assert detail["runner_exit_reason"] == EVICTED
    assert pod.asked == []


def test_an_evicted_kubernetes_run_with_a_job_log_still_keeps_why_its_pod_ended(monkeypatch):
    """The runner uploads its job directory on SIGTERM, so an evicted runner may leave Harbor's
    `job.log` too; the eviction is still only on the pod."""
    _harbor_environment(monkeypatch, "kubernetes")
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason=EVICTED)

    def results(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/job.log"):
            return httpx.Response(200, text=JOB_LOG)
        return _with_runner_output("ap-elsewhere", job_log=True)(request)

    with TestClient(_app(results)) as client:
        id = _fail_unpublished_run(client)
        kept = asyncio.run(_kept_failure(client.app, id))

    assert kept == (None, EVICTED)
    assert pod.asked == []


@pytest.mark.parametrize("job_log", [True, False])
def test_a_gke_run_log_does_not_read_the_runner_output(monkeypatch, job_log):
    _harbor_environment(monkeypatch, "gke")
    read: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        read.append(request.url.path)
        return _with_runner_output("ap-under-test", job_log=job_log)(request)

    with TestClient(_app(handler)) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == (200 if job_log else 404)
    if job_log:
        assert response.json()["runner_output"] is None
    assert _runner_output_path("ap-under-test") not in read


def test_artifacts_are_404_when_the_run_has_no_source_uri():
    with TestClient(_app()) as client:
        id = insert_run(client.app, source_uri=None)

        assert client.get(f"/api/runs/{id}/results").status_code == 404
        assert client.get(f"/api/runs/{id}/log").status_code == 404


def test_artifacts_are_404_when_the_object_is_missing_in_gcs():
    # The handler's default branch is 404; pointing at another run directory sends it there.
    with TestClient(_app()) as client:
        id = insert_run(
            client.app,
            run_id="ap-elsewhere",
            source_uri="gs://example-agent-studio-runs-dev/runs/ap-elsewhere/",
        )

        assert client.get(f"/api/runs/{id}/results").status_code == 404


def test_gcs_failure_maps_to_bad_gateway():
    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with TestClient(_app(failing)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 502
    assert response.json()["code"] == "storage_unavailable"


def test_a_malformed_job_summary_maps_to_bad_gateway():
    def malformed(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(200, text="not-json\n")
        return httpx.Response(404)

    with TestClient(_app(malformed)) as client:
        id = insert_run(client.app)

        assert client.get(f"/api/runs/{id}/results").status_code == 502


def test_artifacts_are_404_when_source_uri_points_outside_the_results_bucket():
    """The server does not use its own credentials for a planted path."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("called GCS for a bucket outside the results bucket")

    with TestClient(_app(refuse)) as client:
        id = insert_run(
            client.app,
            run_id="ap-foreign-bucket",
            source_uri="gs://someone-elses-bucket/secret/",
        )

        assert client.get(f"/api/runs/{id}/results").status_code == 404
        assert client.get(f"/api/runs/{id}/log").status_code == 404


def test_problem_joins_the_trial_result_with_its_test_results():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    body = response.json()
    # The random suffix of the trial directory name is recovered from the job aggregate.
    assert body["trial_name"] == TRIAL_DIR
    assert body["resolved"] is True
    # Per-problem cost and tokens are not in the job aggregate, only in the trial.
    assert body["cost_usd"] == 0.0
    assert body["tokens_input"] == 35309
    assert body["tests"] == [
        {"name": "test_outputs.py::test_about_file", "status": "passed", "duration_ms": 500.0}
    ]


def test_a_problem_whose_ctrf_has_no_duration_still_returns_its_tests():
    def ctrf_without_duration(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("ctrf.json"):
            # The DeepSWE v1.1 grader leaves no duration.
            test = {"name": "[f2p] t", "status": "passed", "message": ""}
            return httpx.Response(200, json={"results": {"tests": [test]}})
        return _gcs_handler(request)

    with TestClient(_app(ctrf_without_duration)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    assert response.json()["tests"] == [
        {"name": "[f2p] t", "status": "passed", "duration_ms": None}
    ]


def test_a_problem_without_a_ctrf_file_still_returns_the_trial_result():
    def no_ctrf(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("ctrf.json"):
            return httpx.Response(404, json={"error": {"code": 404}})
        return _gcs_handler(request)

    with TestClient(_app(no_ctrf)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    # Some trials have no ctrf from the grader; a state, not an error.
    assert response.json()["tests"] is None


def test_a_problem_killed_with_exit_137_carries_its_pod_exit():
    """The detail must carry the record that tells OOM from eviction."""
    killed = TRIAL_RESULT | {
        "exception_info": {
            "exception_type": "NonZeroAgentExitCodeError",
            "exception_message": "Command failed (exit 137): acp_runner.py",
        }
    }
    entry = {
        "phase": "Running",
        "reason": None,
        "container_reason": None,
        "message": None,
        "oom_kills": 1,
        "error": None,
    }

    def oom(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(200, json=killed)
        if request.url.path == _object_path(f"{TRIAL_DIR}/pod-exit.json"):
            # Lines of the verifier environment are ignored.
            verifier = entry | {"phase": "Failed", "reason": "Evicted"}
            return httpx.Response(
                200, json={f"{TRIAL_DIR}__env": entry, f"{TRIAL_DIR}__verifier__t": verifier}
            )
        return _gcs_handler(request)

    with TestClient(_app(oom)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    assert response.json()["pod_exit"] == entry


def test_a_problem_without_a_pod_record_leaves_pod_exit_empty():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    assert response.json()["pod_exit"] is None


START_DIGEST = "sha256:" + "d" * 64
START_ENVIRONMENT = {
    "environments": {
        f"{TRIAL_DIR}__env": {
            "image": "alexgshaw/fix-git:20251031",
            "image_id": f"docker.io/alexgshaw/fix-git@{START_DIGEST}",
            "digest": START_DIGEST,
            "reason": None,
        }
    },
    "agent": {"kind": "package", "ref": "2.4.6", "reason": None},
}


def _with_start_environment(body):
    """A trial that left a start environment record; a text `body` is served as is."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/start-environment.json"):
            if isinstance(body, str):
                return httpx.Response(200, text=body)
            return httpx.Response(200, json=body)
        return _gcs_handler(request)

    return handler


def _start_environment(handler, *, runtime: str | None, **overrides):
    """Read the fix-git trial's start environment through the service function, as fork creation
    does."""
    run = Run(**(FINISHED_RUN | overrides))
    run.registered = Agent(name="x", runtime=runtime) if runtime else None

    async def read():
        async with GCSClient(
            "example-agent-studio-runs-dev",
            credentials=_FakeCredentials(),
            transport=_gcs_transport(handler),
        ) as gcs:
            return await runs_service.start_environment(gcs, run, "terminal-bench/fix-git")

    return asyncio.run(read())


def test_start_environment_reads_the_recorded_layers():
    """The basis for a fork to reopen with the same image and harness version."""
    start = _start_environment(_with_start_environment(START_ENVIRONMENT), runtime="mini-swe-agent")

    assert start.model_dump() == {
        "estimated": False,
        "reason": None,
        "images": [
            {
                "session": f"{TRIAL_DIR}__env",
                "image": "alexgshaw/fix-git:20251031",
                "digest": START_DIGEST,
                "reason": None,
            }
        ],
        "agent": {"kind": "package", "ref": "2.4.6", "reason": None},
    }


def test_start_environment_before_the_record_takes_the_commit_from_the_submission():
    """Trials from before the record existed must still be forkable; a repo runtime's version is
    the submitted commit."""
    start = _start_environment(_gcs_handler, runtime="deepseek-harness", agent_git_sha="5eed")

    assert start.estimated is True
    assert start.reason
    assert start.images == []
    assert start.agent.model_dump() == {"kind": "commit", "ref": "5eed", "reason": None}


def test_start_environment_before_the_record_takes_the_package_version_from_the_trial():
    """A version-number runtime's version is what harbor checked after install and left in the
    trial result."""
    versioned = {**TRIAL_RESULT, "agent_info": {**TRIAL_RESULT["agent_info"], "version": "2.4.6"}}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(200, json=versioned)
        return _gcs_handler(request)

    start = _start_environment(handler, runtime="mini-swe-agent")

    assert start.estimated is True
    assert start.agent.model_dump() == {"kind": "package", "ref": "2.4.6", "reason": None}


def test_start_environment_before_the_record_has_no_runner_image_to_offer():
    start = _start_environment(_gcs_handler, runtime="terminus-2")

    assert start.agent.kind == "runner_image"
    assert start.agent.ref is None
    assert start.agent.reason


def test_start_environment_before_the_record_without_a_trial_result_keeps_the_kind():
    """Even without a trial result to read the version number from, the fork must get the version
    kind."""

    def no_result(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(404, json={"error": {"code": 404}})
        return _gcs_handler(request)

    start = _start_environment(no_result, runtime="mini-swe-agent")

    assert start.agent.kind == "package"
    assert start.agent.ref is None
    assert start.agent.reason


def test_start_environment_of_a_run_without_a_runtime_has_no_agent_layer():
    """History whose Agent was deleted or loaded from a manifest has no runtime, so the version kind
    cannot be decided."""
    start = _start_environment(_gcs_handler, runtime=None)

    assert start.estimated is True
    assert start.agent is None


def test_a_malformed_start_environment_is_a_bad_gateway():
    with pytest.raises(BadGateway):
        _start_environment(_with_start_environment("not-json\n"), runtime="mini-swe-agent")


def test_a_task_this_run_did_not_execute_is_404():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/mailman"})

    assert response.status_code == 404


def test_problem_files_lists_what_the_trial_left():
    """File sets differ per trial, so names are not pinned; the prefix is scanned."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/problems/files", params={"task": "terminal-bench/fix-git"}
        )

    assert response.status_code == 200
    files = response.json()
    assert [file["path"] for file in files] == sorted(TRIAL_OBJECTS)
    assert {file["path"]: file["size"] for file in files} == TRIAL_OBJECTS
    # Non-text objects are only listed; opening the raw content would let decoding corrupt it.
    assert [file["path"] for file in files if not file["text"]] == ["artifacts/env.tar"]


def test_problem_files_on_a_trial_with_no_artifacts_is_an_empty_list():
    """Missing artifacts are a state, not an error; the list slot is just empty."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(200, json=JOB_RESULT)
        if request.url.path == _LIST_PATH:
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": {"code": 404}})

    with TestClient(_app(handler)) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/problems/files", params={"task": "terminal-bench/fix-git"}
        )

    assert response.status_code == 200
    assert response.json() == []


def test_problem_raw_serves_a_listed_text_artifact():
    with TestClient(_app()) as client:
        id = insert_run(client.app)
        query = {"task": "terminal-bench/fix-git"}

        log = client.get(f"/api/runs/{id}/problems/raw", params={**query, "path": "trial.log"})
        stdout = client.get(
            f"/api/runs/{id}/problems/raw", params={**query, "path": "verifier/test-stdout.txt"}
        )

    assert log.json()["content"] == TRIAL_LOG
    assert stdout.json()["content"] == TEST_STDOUT


def test_problem_raw_refuses_a_path_the_listing_does_not_hold():
    """Appending a request-given name as is would read outside the trial directory with server
    credentials."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)
        query = {"task": "terminal-bench/fix-git"}

        outside = client.get(
            f"/api/runs/{id}/problems/raw", params={**query, "path": "../../result.json"}
        )
        binary = client.get(
            f"/api/runs/{id}/problems/raw", params={**query, "path": "artifacts/env.tar"}
        )
        missing = client.get(f"/api/runs/{id}/problems/raw", params={**query, "path": "nope.log"})

    assert [outside.status_code, binary.status_code, missing.status_code] == [404, 404, 404]


RUNNING_TRIAL = "chem-rf__Kp3mQz9"
RUNNING_TRACE_ID = "a3f2b1c4d5e6f7a8b9c0d1e2f3a4b5c6"

# The object the progress plugin uploads during a run, in the shape `harbor/plugins/progress.py`
# writes.
PROGRESS = {
    "updated_at": "2026-08-17T04:12:33+00:00",
    "total": 6,
    "trials": [
        {
            "task": "terminal-bench/fix-git",
            "trial": TRIAL_DIR,
            "phase": "done",
            "trace_id": SESSION_ID,
            "reward": 1.0,
            "exception": False,
        },
        {
            "task": "terminal-bench/chem-rf",
            "trial": RUNNING_TRIAL,
            "phase": "agent",
            "trace_id": RUNNING_TRACE_ID,
        },
    ],
    "usage": {
        "tokens_input": 318000,
        "tokens_output": 24000,
        "tokens_cached": None,
        "cost_usd": 0.42,
    },
}


def _progress_gcs(request: httpx.Request) -> httpx.Response:
    if request.url.path == _object_path("progress.json"):
        return httpx.Response(200, json=PROGRESS)
    return _gcs_handler(request)


# Each share written by this run's two traces. Reasoning tokens are not in the aggregate, only in
# spans.
_PRICED_TRACE = _trace_handler_of(
    {
        SESSION_ID: _llm_line(SESSION_ID, "llm00001", 0.031, 12000, 800, 4000, 1500) + "\n",
        RUNNING_TRACE_ID: _llm_line(RUNNING_TRACE_ID, "llm00002", 0.07, 21400, 2600, reasoning=300)
        + "\n",
    }
)


def _forbidden_trace(request: httpx.Request) -> httpx.Response:
    """Fail on the spot when span objects are touched; set on paths whose point is not reading."""
    raise AssertionError(f"read span objects: {request.url.path}")


def _refusing_trace(_request: httpx.Request) -> httpx.Response:
    """A deployment that cannot read span objects; checks finalization is not caught on that
    failure."""
    return httpx.Response(503, json={"error": {"code": 503}})


# A run where only one running trial uploaded spans.
_RUNNING_TRACE = _trace_handler_of(
    {RUNNING_TRACE_ID: _llm_line(RUNNING_TRACE_ID, "llm00002", 0.07, 21400, 2600) + "\n"}
)


def test_progress_lists_the_trials_that_have_started():
    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/progress")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 6
    assert [item["trial"] for item in body["trials"]] == [TRIAL_DIR, RUNNING_TRIAL]
    assert body["trials"][1]["phase"] == "agent"
    # The running trial is not graded yet; filling 0 would read as scoring 0.
    assert body["trials"][1]["reward"] is None


@pytest.mark.parametrize(
    "timing",
    [
        {},
        {
            "benchmark_started_at": "2026-10-09T00:00:00Z",
            "benchmark_finished_at": "2026-10-09T00:01:00Z",
            "judge_started_at": "2026-10-09T00:01:02Z",
            "judge_finished_at": "2026-10-09T00:02:00Z",
        },
    ],
)
def test_progress_preserves_stage_timestamps_and_legacy_absence(timing):
    def handler(request):
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json={**PROGRESS, **timing})
        return _gcs_handler(request)

    with TestClient(_app(handler)) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/progress")
    assert response.status_code == 200
    body = response.json()
    for field in (
        "benchmark_started_at",
        "benchmark_finished_at",
        "judge_started_at",
        "judge_finished_at",
    ):
        assert body[field] == timing.get(field)
    assert body["trials"][0]["reward"] == 1


def test_progress_adds_the_running_trials_usage_to_the_finished_total():
    """harbor sums finished trials' totals, and running trials' shares are in their trace's spans.
    Both count the same amount at different times, so they are merged into one value."""
    with TestClient(_app(_progress_gcs, trace_handler=_RUNNING_TRACE)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/progress")

    usage = response.json()["usage"]
    assert usage["cost_usd"] == pytest.approx(0.49)
    assert usage["tokens_input"] == 339400
    # An axis both sides left empty stays empty.
    assert usage["tokens_cached"] is None


def test_progress_survives_a_span_read_that_fails():
    """This value is for observation. If one failed read hid the trial list, the screen would lose
    its point, and since it polls, a flaky GCS would return 500 every 10 seconds."""
    with TestClient(_app(_progress_gcs, trace_handler=_refusing_trace)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/progress")

    assert response.status_code == 200
    body = response.json()
    assert [item["trial"] for item in body["trials"]] == [TRIAL_DIR, RUNNING_TRIAL]
    # Only the running trials' share could not be added; the aggregate's totals remain.
    assert body["usage"]["cost_usd"] == pytest.approx(0.42)


def test_progress_before_the_first_trial_finishes_has_no_usage_yet():
    """harbor first writes the job aggregate when a trial completes. Progress published before that
    has all four usage axes empty, and rejecting it would make the run's early phase all 502."""
    empty = {key: None for key in PROGRESS["usage"]}

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=PROGRESS | {"usage": empty})
        return _gcs_handler(request)

    with TestClient(_app(gcs)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/progress")

    assert response.status_code == 200
    # Not folded to 0; a run that ran for free differs from one not yet counted.
    assert response.json()["usage"]["cost_usd"] is None


def test_progress_is_absent_until_the_run_publishes_it():
    """This is the case right after submission and for old runs; the screen must be able to fall
    back to the current behavior."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/progress")

    assert response.status_code == 404


def test_trace_uses_the_progress_trace_id_while_the_run_is_going():
    """While running, `acp-summary.json` is not in GCS. Looking only at that file would be 404 until
    the run ends, so the key the progress already holds is checked first."""
    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": RUNNING_TRIAL})

    assert response.status_code == 200
    assert response.json()["trace_id"] == RUNNING_TRACE_ID


def test_trace_falls_back_to_the_trial_artifact_when_progress_has_no_key():
    """Runs the injection did not reach and runs older than this feature are this case."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    assert response.json()["trace_id"] == SESSION_ID


def test_trace_gives_the_session_id_the_trial_recorded():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    body = response.json()
    assert [node["span_id"] for node in body["nodes"]] == ["turn0001", "llm00001"]
    assert body["nodes"][0]["input_chars"] == len(json.dumps("instruction"))


def test_trace_returns_the_spans_in_the_gcs_jsonl_for_that_session():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    body = response.json()
    assert [node["span_id"] for node in body["nodes"]] == ["turn0001", "llm00001"]
    # The parser keeps JSONL native numbers as display numbers too.
    assert body["nodes"][0]["start"] == 1786366924.0
    assert body["nodes"][1]["parent_span_id"] == "turn0001"


def _gcs_with_runlog(response: httpx.Response | None, requested: list[str] | None = None):
    """GCS with `agent/run.jsonl` in the trial artifacts; None means the file is missing."""

    def handler(request: httpx.Request) -> httpx.Response:
        if requested is not None:
            requested.append(request.url.path)
        if request.url.path == _object_path(f"{TRIAL_DIR}/agent/run.jsonl") and response:
            return response
        return _gcs_handler(request)

    return handler


def test_runlog_of_a_runtime_without_one_reads_nothing():
    """Runtimes that leave no run log are null, without looking for the missing file or trace."""
    requested: list[str] = []
    with TestClient(_app(_gcs_with_runlog(None, requested))) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace/runlog", params={"trial": TRIAL_DIR})

    assert response.status_code == 200, response.text
    assert response.json() == {"records": None, "unreadable": False, "truncated": False}
    assert requested == []


def test_trace_span_reads_the_requested_span_from_gcs():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span",
            params={"trial": TRIAL_DIR, "span_id": "llm00001"},
        )

    assert response.status_code == 200
    assert response.json()["span_id"] == "llm00001"


# Keys the agent SDK added to llm span attrs, and one key nobody uses yet.
ATTRS_WITH_NEW_KEYS = {
    "usage": {"input": 10, "output": 2, "cost": 0.1},
    "tool_call_id": None,
    "request_tools": ["read", "bash"],
    "finish_reason": "length",
    "not_known_yet": {"nested": [1, 2]},
}


def _trace_with_new_attrs():
    line = json.loads(_llm_line(SESSION_ID, "llm-new", 0.1, 10, 2))
    line["attrs"] = json.dumps(ATTRS_WITH_NEW_KEYS)
    return _trace_handler_of({SESSION_ID: json.dumps(line) + "\n"})


def test_trace_span_carries_attrs_keys_the_api_does_not_know():
    """attrs are passed without picking keys so new attributes do not change the API model."""
    with TestClient(_app(trace_handler=_trace_with_new_attrs())) as client:
        id = insert_run(client.app)

        listed = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})
        one = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "llm-new"}
        )

    assert listed.status_code == 200, listed.text
    assert one.status_code == 200, one.text
    assert listed.json()["nodes"][0]["attrs"] == ATTRS_WITH_NEW_KEYS
    assert one.json()["attrs"] == ATTRS_WITH_NEW_KEYS


def test_a_bundle_carries_attrs_keys_the_api_does_not_know():
    with TestClient(_app(trace_handler=_trace_with_new_attrs())) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    spans = json.loads(_bundle(response).read(f"{TRIAL_DIR}/spans.json"))
    assert spans[0]["attrs"] == ATTRS_WITH_NEW_KEYS


def test_trace_span_ignores_a_malformed_line_before_the_requested_span():
    target = TRACE_JSONL.splitlines()[1]

    def malformed(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/v1/b/example-agent-traces/o":
            return httpx.Response(
                200,
                json={"items": [{"name": TRACE_PREFIX + TRACE_OBJECT, "size": 1}]},
            )
        return httpx.Response(200, text=f"not-json\n{target}\n")

    with TestClient(_app(trace_handler=malformed)) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span",
            params={"trial": TRIAL_DIR, "span_id": "llm00001"},
        )

    assert response.status_code == 200


def test_trace_span_returns_404_for_an_unknown_span():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span",
            params={"trial": TRIAL_DIR, "span_id": "missing"},
        )

    assert response.status_code == 404


def _one_object_trace(jsonl, reads=None):
    """A trace bucket holding `jsonl` in one object, recording each object read in `reads`."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _TRACE_LIST_PATH:
            return httpx.Response(
                200,
                json={"items": [{"name": TRACE_PREFIX + TRACE_OBJECT, "size": len(jsonl)}]},
            )
        if reads is not None:
            reads.append(request.url.path)
        return httpx.Response(200, text=jsonl)

    return handler


def _llm_line_with_input(span_id, messages):
    row = json.loads(TRACE_JSONL.splitlines()[1])
    return json.dumps({**row, "span_id": span_id, "input": json.dumps(messages)})


def test_trace_keeps_a_span_whose_line_passes_16mb():
    """Lines over 16MB must not be dropped, which would make spans disappear from the list."""
    messages = [
        {"role": "user", "content": "q" * 17_000_000},
        {"role": "assistant", "content": "a"},
    ]
    jsonl = TRACE_JSONL + _llm_line_with_input("big00001", messages) + "\n"

    with TestClient(_app(trace_handler=_one_object_trace(jsonl))) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    big = next(node for node in response.json()["nodes"] if node["span_id"] == "big00001")
    assert big["input_truncated"] is True
    assert big["input_chars"] == len(json.dumps(messages))
    # Only strings in the inner JSON shrank; the screen spreads the fields as they are.
    assert [one["role"] for one in big["input"]] == ["user", "assistant"]
    assert big["usage"]["input_tokens"] == 1


def test_trace_span_reads_a_cut_span_again_with_the_wider_limit(monkeypatch):
    """Searching reads with the list limit, and only truncated spans' objects are reread with the
    wider limit."""
    monkeypatch.setattr(runs_api, "TRACE_BODY_LIMIT", 500)
    messages = [{"role": "user", "content": "q" * 3_000}]
    reads = []
    jsonl = TRACE_JSONL + _llm_line_with_input("big00001", messages) + "\n"

    with TestClient(_app(trace_handler=_one_object_trace(jsonl, reads))) as client:
        id = insert_run(client.app)
        response = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "big00001"}
        )

    assert response.status_code == 200
    assert response.json()["input"] == messages
    assert response.json()["input_truncated"] is False
    assert len(reads) == 2


def test_trace_span_does_not_read_again_when_nothing_was_cut():
    reads = []

    with TestClient(_app(trace_handler=_one_object_trace(TRACE_JSONL, reads))) as client:
        id = insert_run(client.app)
        response = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "llm00001"}
        )

    assert response.status_code == 200
    assert len(reads) == 1


def test_trace_lists_gcs_with_the_trace_id_prefix():
    sent: list[str] = []

    def capture(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/v1/b/example-agent-traces/o":
            sent.append(request.url.params["prefix"])
        return _trace_gcs_handler(request)

    with TestClient(_app(trace_handler=capture)) as client:
        id = insert_run(client.app)

        client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert sent == [TRACE_PREFIX + SESSION_ID]


def test_trace_follows_the_gcs_page_token_until_the_listing_ends():
    requests: list[httpx.Request] = []

    def paged(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/storage/v1/b/example-agent-traces/o":
            return httpx.Response(200, text=TRACE_JSONL)
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json={
                    "items": [{"name": TRACE_PREFIX + TRACE_OBJECT, "size": len(TRACE_JSONL)}],
                    "nextPageToken": "next",
                },
            )
        assert request.url.params["pageToken"] == "next"
        return httpx.Response(200, json={})

    with TestClient(_app(trace_handler=paged)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    assert [node["span_id"] for node in response.json()["nodes"]] == ["turn0001", "llm00001"]


def test_results_leave_the_exception_unknown_when_the_trial_has_no_end_record():
    """The publisher writes the exception flag only at `TrialEvent.END`. Folding trials without that
    record to False would turn "unknown" into "ended without exception", and the screen draws it
    so."""
    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app)

        body = client.get(f"/api/runs/{id}/results").json()

    marks = {item["trial_name"]: item["exception"] for item in body}
    # For trials the aggregate knows, that value is fact.
    assert marks[TRIAL_DIR] is False
    assert marks["regex-log__8i9dHSu"] is True
    # A trial only in the progress and not finished yet is neither true nor false.
    assert marks[RUNNING_TRIAL] is None


def test_results_still_list_the_problems_when_the_span_lookup_fails():
    """Cost is for observation; if one failed lookup hid the problem list, this response would lose
    its point."""
    with TestClient(_app(_progress_gcs, trace_handler=_refusing_trace)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    body = response.json()
    assert [item["trial_name"] for item in body] == [TRIAL_DIR, "regex-log__8i9dHSu", RUNNING_TRIAL]
    # Grading still comes; only cost is empty.
    assert body[0]["reward"] == 1.0
    assert [item["cost"] for item in body] == [None, None, None]


def test_a_run_still_settles_when_the_span_lookup_fails(monkeypatch):
    """Status and grading are already final; one lookup outside the artifacts must not undo them."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_progress_gcs, trace_handler=_refusing_trace)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # JOB_RESULT's exception trial gets no grade, so it ends failed. Grading comes from those
    # artifacts too.
    assert body["status"] == "failed"
    assert (body["done"], body["resolved"]) == (2, 1)
    # Only tokens are empty; this aggregate has all four axes null and got no spans either.
    assert (body["tokens_input"], body["tokens_reasoning"]) == (None, None)


def test_a_trace_is_502_when_trace_gcs_refuses():
    def denied(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": "caller lacks storage.objects.list"}})

    with TestClient(_app(trace_handler=denied)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    # Our credentials are at fault and the requester cannot fix it, so 403 is not passed through.
    assert response.status_code == 502


def test_a_trace_skips_an_invalid_jsonl_span():
    """Broken JSONL lines are skipped and only readable spans are returned."""

    def no_start(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/storage/v1/b/example-agent-traces/o":
            return httpx.Response(
                200,
                json={"items": [{"name": TRACE_PREFIX + TRACE_OBJECT, "size": 1}]},
            )
        return httpx.Response(200, text='{"span_id":"turn0001"}\n')

    with TestClient(_app(trace_handler=no_start)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    assert response.json()["nodes"] == []


def test_a_trace_is_500_not_configured_when_trace_settings_are_missing():
    app = _app()
    # When lifespan finds no settings it leaves no client; this mimics that.
    app.dependency_overrides[get_trace_gcs_client] = lambda: None
    app.dependency_overrides[get_trace_source_uri] = lambda: ""

    with TestClient(app) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 500
    # The receiver must tell a missing deployment value apart from a code crash.
    assert response.json()["code"] == "not_configured"


def test_one_span_is_500_not_configured_when_trace_settings_are_missing():
    """The screen calls this URL after seeing a truncated body. Failing for the same reason as the
    list must give the same code, so whoever sets the deployment value knows what to fix."""
    app = _app()
    app.dependency_overrides[get_trace_gcs_client] = lambda: None
    app.dependency_overrides[get_trace_source_uri] = lambda: ""

    with TestClient(app) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "llm00001"}
        )

    assert response.status_code == 500
    assert response.json()["code"] == "not_configured"


def test_a_trial_without_a_session_has_no_trace_id_and_is_not_an_error():
    def no_session(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("acp-summary.json"):
            return httpx.Response(200, json={"workspace": "/app", "error": {"type": "Timeout"}})
        return _gcs_handler(request)

    with TestClient(_app(no_session)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200
    # The screen must draw this as an empty state, so it is not 404.
    assert response.json() == {"trace_id": None, "nodes": []}


def test_a_trace_of_a_trial_this_run_does_not_have_is_404():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": "mailman__YcZmaZp"})

    assert response.status_code == 404


def test_causes_are_the_rule_labels_of_the_failed_trials():
    """Only the rule labels come back. A trial without a label has no key."""
    judged = {
        "fix-git__HFUuhU4": {"task": "terminal-bench/fix-git", "cause": "provider_error"},
        "regex-log__8i9dHSu": {"task": "terminal-bench/regex-log", "cause": None},
    }
    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_causes=judged)

        response = client.get(f"/api/runs/{id}/causes")

    assert response.status_code == 200, response.text
    assert response.json() == {"terminal-bench/fix-git": "provider_error"}


def test_a_trial_name_that_could_escape_the_trial_directory_is_422():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": "../../job.log"})

    assert response.status_code == 422


def test_a_trial_name_with_a_dollar_sign_is_accepted():
    # Restricting to an allowed character list would reject with 422 the trace of a task using `$`.
    trial = "vuejs__core.d0b513eb.$destroy.32e4796e__AbCdEfG"

    def summary_for(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{trial}/agent/acp-summary.json"):
            return httpx.Response(200, json=TRIAL_ACP_SUMMARY)
        return _gcs_handler(request)

    with TestClient(_app(summary_for)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": trial})

    assert response.status_code == 200
    assert response.json()["trace_id"] == SESSION_ID


def test_a_trace_is_502_when_the_acp_summary_is_not_json():
    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("acp-summary.json"):
            return httpx.Response(200, text="<html>proxy error</html>")
        return _gcs_handler(request)

    with TestClient(_app(broken)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 502


def test_a_problem_is_502_when_gcs_is_unreachable():
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    with TestClient(_app(unreachable)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 502


# Status updates. Submitted runs come in as queued and are recovered from the cluster and artifacts
# when the detail opens. Times from k8s carry an offset, which would mismatch naive columns as is.
JOB_STARTED = datetime(2026, 8, 7, 1, 0, tzinfo=UTC)
JOB_FINISHED = datetime(2026, 8, 7, 2, 30, tzinfo=UTC)


def queued_run(app, **overrides) -> str:
    return insert_run(app, status=RunStatus.QUEUED, started_at=None, finished_at=None, **overrides)


def stub_bench_get(monkeypatch, *, phase=None, raises: Exception | None = None) -> None:
    """Intercepts bench.get so unit tests do not call a real cluster."""

    async def fake_get(run_id: str, cluster: str):
        if raises is not None:
            raise raises
        return bench.BenchRun(
            run_id=run_id,
            phase=phase,
            started_at=JOB_STARTED,
            finished_at=JOB_FINISHED if phase in _ENDED else None,
        )

    monkeypatch.setattr(bench, "get", fake_get)


_ENDED = (bench.BenchPhase.SUCCEEDED, bench.BenchPhase.FAILED)


def _no_gcs(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("read GCS for a run that is still running")


def _stop_gcs(_request: httpx.Request) -> httpx.Response:
    """GCS for the stop path: a run with neither artifacts nor progress.

    It is kept apart from `_no_gcs` because stopping reads the progress once (`_published_progress`
    in `stop_run`). That read finalizes and records finished trials' grades on the row rather than
    recovering a running run, which differs from the `sync_status` invariant.
    """
    return httpx.Response(404)


def _passing_result(request: httpx.Request) -> httpx.Response:
    """A job where both trials passed; in JOB_RESULT one ended with an exception."""
    if request.url.path == _object_path("result.json"):
        return httpx.Response(
            200,
            json={
                "stats": {
                    "n_errored_trials": 0,
                    "evals": {
                        EVAL_KEY: {
                            "reward_stats": {
                                "reward": {"1.0": ["fix-git__HFUuhU4", "regex-log__8i9dHSu"]}
                            },
                            "exception_stats": {},
                        }
                    },
                    # Where harbor sums the usage the agent SDK reported over ACP.
                    "n_input_tokens": 2413,
                    "n_output_tokens": 10,
                    "n_cache_tokens": 2400,
                    "cost_usd": 0.0012,
                }
            },
        )
    return httpx.Response(404, json={"error": {"code": 404}})


def test_show_marks_a_run_running_while_its_job_runs(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_no_gcs)) as client:
        id = queued_run(client.app)

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "running"
    # Stored as UTC with the offset removed; kept, history times would mismatch other rows.
    assert body["started_at"] == "2026-08-07T01:00:00"
    assert body["finished_at"] is None


def test_show_leaves_a_pending_job_queued(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.PENDING)

    with TestClient(_app(_no_gcs)) as client:
        id = queued_run(client.app)

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_fails_a_run_whose_artifacts_report_errored_trials(monkeypatch):
    """phase alone does not tell; harbor exits 0 even when a trial errors."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app()) as client:
        id = queued_run(client.app)

        body = client.get(f"/api/runs/{id}").json()

    # JOB_RESULT's exception trial is not in the grading block. Its 0.0 is a filled value, so it is
    # not aggregated.
    assert body["status"] == "failed"
    assert (body["started_at"], body["finished_at"]) == (
        "2026-08-07T01:00:00",
        "2026-08-07T02:30:00",
    )
    # Grading comes from the same artifacts; one of the two trials passed.
    assert (body["done"], body["resolved"]) == (2, 1)
    # That count tells this run apart from runs whose Job failed. Compare counts graded trials.
    assert body["ungraded_trials"] == 1


def test_show_counts_a_trial_once_when_it_lands_in_both_stats(monkeypatch):
    """When the agent exits with a non-zero code, the trial is in both reward and exception."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def both(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(
                200,
                json={
                    "stats": {
                        "n_errored_trials": 1,
                        "evals": {
                            EVAL_KEY: {
                                "reward_stats": {"reward": {"0.0": ["hello-world__cNABUpb"]}},
                                "exception_stats": {
                                    "NonZeroAgentExitCodeError": ["hello-world__cNABUpb"]
                                },
                            }
                        },
                    }
                },
            )
        return httpx.Response(404, json={"error": {"code": 404}})

    with TestClient(_app(both)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # It reached grading despite the exception; that 0.0 is measured, so it is aggregated.
    assert body["status"] == "completed"
    assert (body["done"], body["resolved"]) == (1, 0)


def _graded_result(request: httpx.Request) -> httpx.Response:
    """A job whose two trials got rewards between 0 and 1, like per-PR augmented F1 scores."""
    if request.url.path == _object_path("result.json"):
        return httpx.Response(
            200,
            json={
                "stats": {
                    "n_errored_trials": 0,
                    "evals": {
                        EVAL_KEY: {
                            "reward_stats": {
                                "reward": {
                                    "0.62": ["fix-git__HFUuhU4"],
                                    "0.28": ["regex-log__8i9dHSu"],
                                }
                            },
                            "exception_stats": {},
                        }
                    },
                }
            },
        )
    return httpx.Response(404, json={"error": {"code": 404}})


def test_show_records_the_reward_sum_of_a_finished_mean_reward_run(monkeypatch):
    """At finalization, mean-reward runs record the sum of per-task rewards.

    The response shows such runs with a mean score.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_graded_result)) as client:
        id = queued_run(client.app, resolved=0, done=0, benchmark="reviewbench")

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "completed"
    assert body["reward_sum"] == pytest.approx(0.9)
    assert body["mean_scored"] is True


def test_show_leaves_the_reward_sum_empty_for_a_pass_rate_run(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_passing_result)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "completed"
    assert body["resolved"] == 2
    assert body["reward_sum"] is None
    assert body["mean_scored"] is False


def test_a_mean_reward_run_is_mean_scored_before_it_has_a_reward_sum(monkeypatch):
    """A running run is a mean-score run by its dataset even while the sum is still empty.

    The screen picks the in-progress score by it.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_no_gcs)) as client:
        id = queued_run(client.app, benchmark="reviewbench")

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "running"
    assert body["reward_sum"] is None
    assert body["mean_scored"] is True


def test_a_run_carries_the_score_config_of_its_dataset(monkeypatch):
    """The screen picks the Success rate or Score view by metric and draws it by range and unit."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_no_gcs)) as client:
        algotune = queued_run(client.app, benchmark="algotune")
        passing = queued_run(client.app, run_id="run-pass-rate")

        scored = client.get(f"/api/runs/{algotune}").json()
        plain = client.get(f"/api/runs/{passing}").json()

    assert scored["mean_scored"] is True
    assert scored["scoring"] == {
        "metric": "mean",
        "reward_min": 0,
        "reward_max": None,
        "pass_threshold": None,
        "bar_max": 4,
        "unit": "x",
    }
    assert plain["mean_scored"] is False
    assert plain["scoring"]["metric"] == "accuracy"


def test_a_run_carries_its_scoring_method_even_when_its_dataset_is_unpublished():
    """Finding the grading method in the dataset list would miss runs of unpublished datasets."""
    with TestClient(create_app()) as client:
        insert_run(client.app, run_id="run-automation", benchmark="automationbench")
        insert_run(client.app, run_id="run-plain", benchmark="bench")

        listed = {run["run_id"]: run for run in client.get("/api/runs").json()}

    assert listed["run-automation"]["scoring_method"] == SCORING_METHODS["automationbench"]
    assert listed["run-plain"]["scoring_method"] is None


# Two swesmith 1.0 tasks sharing their first 32 characters. harbor names trials from the first 32
# characters of the task name's last segment (harbor 0.25.0 `TrialConfig.generate_trial_name`), so
# the two tasks share one name in the aggregate.
# It is a registry dataset, so the eval key's dataset slot has no org.
LONG_TASKS = (
    "oauthlib__oauthlib.1fd52536.combine_file__09vlzwgc",
    "oauthlib__oauthlib.1fd52536.combine_file__0fceycuu",
)
LONG_TRIALS = (
    "oauthlib__oauthlib.1fd52536.comb__Xk3pQ9a",
    "oauthlib__oauthlib.1fd52536.comb__b7Ld2Rt",
)


def _long_task_gcs(request: httpx.Request) -> httpx.Response:
    """A job where both passed, with each trial's `result.json`; the list query returns empty."""
    if request.url.path == _LIST_PATH:
        return httpx.Response(200, json={})
    if request.url.path == _object_path("result.json"):
        return httpx.Response(
            200,
            json={
                "stats": {
                    "n_errored_trials": 0,
                    "evals": {
                        "terminus-2__openrouter/z-ai/glm-5.2__swesmith": {
                            "reward_stats": {"reward": {"1.0": list(LONG_TRIALS)}},
                            "exception_stats": {},
                        }
                    },
                }
            },
        )
    for task, trial in zip(LONG_TASKS, LONG_TRIALS, strict=True):
        if request.url.path == _object_path(f"{trial}/result.json"):
            return httpx.Response(
                200,
                json=TRIAL_RESULT | {"task_name": task, "trial_name": trial, "source": "swesmith"},
            )
    return httpx.Response(404, json={"error": {"code": 404}})


def test_a_settled_run_keeps_tasks_whose_first_32_characters_match_apart(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_long_task_gcs)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()
        results = client.get(f"/api/runs/{id}/results").json()

    # Counted by the truncated name it would be one task, so 1.
    assert (body["done"], body["resolved"]) == (2, 2)
    assert [(row["task"], row["trial_name"]) for row in results] == list(
        zip(LONG_TASKS, LONG_TRIALS, strict=True)
    )


def test_a_problem_is_found_by_its_full_task_name(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_long_task_gcs)) as client:
        id = queued_run(client.app, resolved=0, done=0)
        client.get(f"/api/runs/{id}")

        second = client.get(f"/api/runs/{id}/problems", params={"task": LONG_TASKS[1]}).json()

    # Looked up by the truncated name, the group's first trial would come out.
    assert (second["task"], second["trial_name"]) == (LONG_TASKS[1], LONG_TRIALS[1])


def test_a_bundle_of_the_whole_run_names_tasks_whose_first_32_characters_match_apart(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_long_task_gcs)) as client:
        id = queued_run(client.app, resolved=0, done=0)
        client.get(f"/api/runs/{id}")

        response = client.get(f"/api/runs/{id}/bundle")

    assert response.status_code == 200, response.text
    with _bundle(response) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert [(trial["task"], trial["trial"]) for trial in manifest["trials"]] == list(
        zip(LONG_TASKS, LONG_TRIALS, strict=True)
    )


def test_a_stopped_run_keeps_tasks_whose_first_32_characters_match_apart(monkeypatch):
    """Runs finalized by a stop record the map too; if the aggregate remains, `/results` uses those
    names."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    progress = PROGRESS | {
        "trials": [
            {"task": task, "trial": trial, "phase": "done", "reward": 1.0, "exception": False}
            for task, trial in zip(LONG_TASKS, LONG_TRIALS, strict=True)
        ]
    }

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=progress)
        return _long_task_gcs(request)

    with TestClient(_app(gcs)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None, done=0, resolved=0)
        client.post(f"/api/runs/{id}/stop")

        results = client.get(f"/api/runs/{id}/results").json()

    assert [row["task"] for row in results] == list(LONG_TASKS)


def test_a_task_name_that_was_not_cut_from_the_trial_name_leaves_the_result_alone(monkeypatch):
    """When task.toml's `[task] name` differs from the task id, the name in the trial `result.json`
    differs too.

    Switching to that name would change results of tasks whose last segment is 32 characters or
    fewer, and the screen could not match the task set's names.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def renamed(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(200, json=TRIAL_RESULT | {"task_name": "other/git-repair"})
        return _passing_result(request)

    with TestClient(_app(renamed)) as client:
        id = queued_run(client.app, resolved=0, done=0)
        client.get(f"/api/runs/{id}")

        results = client.get(f"/api/runs/{id}/results").json()

    assert results[0]["task"] == "terminal-bench/fix-git"


def test_show_succeeds_a_run_whose_artifacts_report_no_errored_trials(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_passing_result)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "completed"
    assert (body["done"], body["resolved"]) == (2, 2)
    assert body["ungraded_trials"] == 0
    # Tokens and cost come from the same artifacts; harbor renames them once.
    assert (body["tokens_input"], body["tokens_output"], body["tokens_cached"]) == (2413, 10, 2400)
    assert body["cost_usd"] == 0.0012


def test_show_leaves_unreported_usage_empty(monkeypatch):
    """When the adapter reports no usage, harbor leaves null; filling 0 would make a run
    that ran for free. Only cost_usd is NOT NULL, so it folds to 0."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app()) as client:
        id = queued_run(client.app, cost_usd=1.25, tokens_input=999)

        body = client.get(f"/api/runs/{id}").json()

    assert body["tokens_input"] is None
    assert (body["tokens_output"], body["tokens_cached"]) == (None, None)
    assert body["cost_usd"] == 0


def test_show_fills_the_empty_usage_axes_from_the_trace_spans(monkeypatch):
    """Span sums fill what the job aggregate left empty.

    mini-swe-agent style harnesses do not send ACP `usage_update`, so all four aggregate axes are
    null. Such runs have tokens and cost only in their traces.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = queued_run(client.app, cost_usd=0, tokens_input=None)

        body = client.get(f"/api/runs/{id}").json()

    # The sum of this run's two traces.
    assert (body["tokens_input"], body["tokens_output"]) == (33400, 3400)
    assert body["tokens_cached"] == 4000
    assert body["cost_usd"] == pytest.approx(0.101)
    # Reasoning tokens have no slot in the aggregate, so they always come from here.
    assert body["tokens_reasoning"] == 1800


def test_show_keeps_the_reported_usage_and_only_adds_reasoning(monkeypatch):
    """Reported values are authoritative. Adding span sums would count finished trials twice: the
    aggregate is those trials' totals, while span sums cover all of the run's traces."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=PROGRESS)
        return _passing_result(request)

    with TestClient(_app(gcs, trace_handler=_PRICED_TRACE)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # `_passing_result`'s aggregate values remain as is.
    assert (body["tokens_input"], body["tokens_output"], body["tokens_cached"]) == (2413, 10, 2400)
    assert body["cost_usd"] == 0.0012
    assert body["tokens_reasoning"] == 1800


_SILENT_TRIAL = TRIAL_RESULT | {
    "agent_result": {
        "n_input_tokens": None,
        "n_cache_tokens": None,
        "n_output_tokens": None,
        "cost_usd": None,
    }
}


@pytest.mark.parametrize("phase", [bench.BenchPhase.SUCCEEDED, bench.BenchPhase.FAILED])
def test_settling_takes_the_spans_only_for_the_trial_that_reported_no_usage(monkeypatch, phase):
    """For each finished trial, pick the source that counted more.

    Agent SDK trials that timed out without a final report have calls only in spans. Reported trials
    keep reported values even when spans are smaller. Switching the whole run to span sums would
    lose reported trials' shares on runtimes whose cut calls are not in spans (terminus-2). This
    holds whether the run succeeds or fails.
    """
    stub_bench_get(monkeypatch, phase=phase)
    gcs = _traced_trials({TRIAL_DIR: _SILENT_TRIAL, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 1, SECOND_SESSION_ID: 1}, cached=80)
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # The first trial is from spans (100, 10, 80, 0.01), the second from reported values (35309,
    # 2243, none, 0.0). The job aggregate (2413, 10, 2400, 0.0012) is not used.
    usage = (body["tokens_input"], body["tokens_output"], body["tokens_cached"])
    assert usage == (35409, 2253, 80)
    assert body["cost_usd"] == pytest.approx(0.01)


def test_settling_takes_the_spans_of_a_trial_whose_report_counts_less(monkeypatch):
    """A trial whose spans counted more than its report uses spans; the larger one is picked
    regardless of source."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    short = TRIAL_RESULT | {
        "agent_result": {
            "n_input_tokens": 50,
            "n_cache_tokens": None,
            "n_output_tokens": 5,
            "cost_usd": 0.002,
        }
    }
    gcs = _traced_trials({TRIAL_DIR: short, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 1, SECOND_SESSION_ID: 1})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # The first trial is from spans (100, 10, 0.01), the second from reported values (35309, 2243,
    # 0.0).
    assert (body["tokens_input"], body["tokens_output"]) == (35409, 2253)
    assert body["cost_usd"] == pytest.approx(0.01)


def test_settling_counts_nothing_for_a_trial_with_neither_record(monkeypatch):
    """Trials with neither report nor spans add nothing, and other trials' values remain."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: _SILENT_TRIAL, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SECOND_SESSION_ID: 1})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    usage = (body["tokens_input"], body["tokens_output"], body["tokens_cached"])
    assert usage == (35309, 2243, None)
    assert body["cost_usd"] == 0


def test_settling_keeps_the_job_totals_when_a_trial_result_is_unreadable(monkeypatch):
    """If any trial's artifacts could not be read, the job aggregate is used; that trial's report
    may exist only in the aggregate."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 1, SECOND_SESSION_ID: 1})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tokens_input"], body["tokens_output"], body["tokens_cached"]) == (2413, 10, 2400)
    assert body["cost_usd"] == 0.0012


def _trial_with_counters(tool_calls: int, compactions: int) -> dict:
    """A trial left by the ACP adapter; tool and compaction counts are only here, not in the
    aggregate."""
    return TRIAL_RESULT | {
        "agent_result": TRIAL_RESULT["agent_result"]
        | {
            "metadata": {
                "acp": {
                    "latest_usage_update": {
                        "used": 150,
                        "size": 200000,
                        "_meta": {
                            "example.com/toolCalls": tool_calls,
                            "example.com/toolCallsTurn": 2,
                            "example.com/compactions": compactions,
                            "example.com/compactionsTurn": 0,
                        },
                    }
                },
                # The server reads compactions from here and ignores the `_meta` keys above.
                "summarization_count": compactions,
            }
        }
    }


def test_show_sums_the_tool_calls_and_compactions_its_trials_reported(monkeypatch):
    """These values are not in the job aggregate. harbor sums only tokens and cost, so the trial is
    read directly."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials(
        {TRIAL_DIR: _trial_with_counters(9, 1), SECOND_TRIAL_DIR: _trial_with_counters(3, 0)}
    )

    trace_handler = _tool_spans_trace({SESSION_ID: 9, SECOND_SESSION_ID: 3})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tool_calls"], body["compactions"]) == (12, 1)


def test_show_sums_what_the_trials_reported_when_one_of_them_never_ran(monkeypatch):
    """Trials ending with an exception have `agent_result` entirely null, so nothing to report.
    Leaving it empty differs from failing to read: the former means there was nothing to count,
    the latter that we do not know. harbor sums the four tokens by the same rule
    (`compute_token_cost_totals`)."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials(
        {
            TRIAL_DIR: _trial_with_counters(9, 1),
            SECOND_TRIAL_DIR: TRIAL_RESULT | {"agent_result": None},
        }
    )

    trace_handler = _tool_spans_trace({SESSION_ID: 9})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tool_calls"], body["compactions"]) == (9, 1)


def _uncounted_trials(request: httpx.Request) -> httpx.Response:
    """A job where both trials are readable but neither carries `_meta`. Runs on models whose
    upstream does not report the context window size look like this: when the submission cannot
    set `AGENT_CONTEXT_SIZE`, the agent does not send `usage_update`."""
    if request.url.path in (
        _object_path(f"{TRIAL_DIR}/result.json"),
        _object_path("regex-log__8i9dHSu/result.json"),
    ):
        return httpx.Response(200, json=TRIAL_RESULT)
    return _passing_result(request)


def test_show_leaves_the_counters_empty_when_no_trial_reported_them(monkeypatch):
    """Everything was read but nobody reported. Filling 0 would read as a run that never used a
    tool, which says something other than that nothing was reported."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_uncounted_trials)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tool_calls"], body["compactions"]) == (None, None)


def test_show_leaves_the_counters_empty_when_a_trial_could_not_be_read(monkeypatch):
    """Adding only what was read would leave a smaller-than-real value in history, and the run is
    never updated again.

    Once the end state is final, `sync_status` returns on its first line, so this value is set only
    once. Leaving the unknown empty beats a silently wrong number."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def one_missing(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(200, json=_trial_with_counters(9, 1))
        return _passing_result(request)

    with TestClient(_app(one_missing)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # Status and grading are finalized as is; only one observational value could not be read.
    assert body["status"] == "completed"
    assert (body["tool_calls"], body["compactions"]) == (None, None)


def _traced_trials(trials: dict[str, dict]):
    """A run with one trace per trial for `_passing_result`'s two trials; arguments decide the trial
    artifacts."""
    progress = PROGRESS | {
        "trials": [
            {
                "task": "terminal-bench/fix-git",
                "trial": TRIAL_DIR,
                "phase": "done",
                "trace_id": SESSION_ID,
                "reward": 1.0,
                "exception": False,
            },
            {
                "task": "terminal-bench/regex-log",
                "trial": SECOND_TRIAL_DIR,
                "phase": "done",
                "trace_id": SECOND_SESSION_ID,
                "reward": 1.0,
                "exception": False,
            },
        ]
    }

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=progress)
        for name, content in trials.items():
            if request.url.path == _object_path(f"{name}/result.json"):
                return httpx.Response(200, json=content)
        return _passing_result(request)

    return gcs


def _tool_spans_trace(
    counts: dict[str, int], reads: list[str] | None = None, cached: int | None = None
):
    """A handler serving, per trace, an object with one `llm` line and a few `tool` lines."""
    bodies = {
        trace: "\n".join(
            [_llm_line(trace, "llm00001", 0.01, 100, 10, cached=cached)]
            + [_tool_line(trace, f"tool{index:04d}") for index in range(count)]
        )
        + "\n"
        for trace, count in counts.items()
    }
    serve = _trace_handler_of(bodies)

    def handler(request: httpx.Request) -> httpx.Response:
        if reads is not None and request.url.path != _TRACE_LIST_PATH:
            reads.append(request.url.path)
        return serve(request)

    return handler


def _terminus_trial(summarization_count: int) -> dict:
    """A trial left by terminus-2: no ACP notifications, and summary counts in
    `agent_result.metadata`."""
    return TRIAL_RESULT | {
        "agent_result": TRIAL_RESULT["agent_result"]
        | {"metadata": {"n_episodes": 4, "summarization_count": summarization_count}}
    }


def test_show_counts_the_tool_spans_of_trials_that_sent_no_meta(monkeypatch):
    """Runtimes other than the agent SDK do not send `usage_update`, so tool calls are only in
    traces."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 13, SECOND_SESSION_ID: 30})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert body["tool_calls"] == 43
    # This runtime has no slot for compactions; filling 0 would make a run that never compacted.
    assert body["compactions"] is None


def test_show_counts_zero_for_traces_without_tool_spans(monkeypatch):
    """A trace without tool spans means no tools were used; leaving it empty would equal a run
    without traces."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 0, SECOND_SESSION_ID: 0})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert body["tool_calls"] == 0


def test_show_counts_the_tool_spans_even_when_the_meta_reports_tool_calls(monkeypatch):
    """The server no longer reads the `_meta` keys, so the span count is the only source."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: _trial_with_counters(9, 1), SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    # The first trial's `_meta` says 9, but its 11 spans count.
    assert body["tool_calls"] == 41


def test_show_sums_the_terminus_summarization_counts_as_compactions(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: _terminus_trial(2), SECOND_TRIAL_DIR: _terminus_trial(1)})

    trace_handler = _tool_spans_trace({SESSION_ID: 30, SECOND_SESSION_ID: 5})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tool_calls"], body["compactions"]) == (35, 3)


def _stored_trial_metrics(app, id: str) -> dict[str, dict[str, int]] | None:
    """Per-trial token and call counts recorded on the row; not included in the response."""

    async def _read() -> dict[str, dict[str, int]] | None:
        async with app.state.session_factory() as session:
            return (await session.get(Run, UUID(id))).trial_metrics

    return asyncio.run(_read())


def _stored_tool_calls(app, id: str) -> dict[str, dict[str, int]] | None:
    """Per-trial call counts by tool name recorded on the row."""

    async def _read() -> dict[str, dict[str, int]] | None:
        async with app.state.session_factory() as session:
            return (await session.get(Run, UUID(id))).trial_tool_calls

    return asyncio.run(_read())


@pytest.mark.parametrize("phase", [bench.BenchPhase.SUCCEEDED, bench.BenchPhase.FAILED])
def test_settling_stores_tool_calls_by_name_and_an_empty_map_for_no_tools(monkeypatch, phase):
    """Trials that called no tool get an empty map; without the key they would equal trials without
    a record."""
    stub_bench_get(monkeypatch, phase=phase)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 0})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        stored = _stored_tool_calls(client.app, id)

    assert stored == {TRIAL_DIR: {"read_file": 11}, SECOND_TRIAL_DIR: {}}


@pytest.mark.parametrize("phase", [bench.BenchPhase.SUCCEEDED, bench.BenchPhase.FAILED])
def test_settling_stores_each_trial_metrics_from_the_same_span_sums(monkeypatch, phase):
    """Tokens and tool calls come from `result.json` first, then spans; unknown fields have no
    key."""
    stub_bench_get(monkeypatch, phase=phase)
    cached_report = TRIAL_RESULT | {
        "agent_result": TRIAL_RESULT["agent_result"] | {"n_cache_tokens": 30000}
    }
    gcs = _traced_trials({TRIAL_DIR: _trial_with_counters(9, 1), SECOND_TRIAL_DIR: cached_report})

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        metrics = _stored_trial_metrics(client.app, id)

    reported = {
        "tokens_input": 35309,
        "tokens_output": 2243,
        "llm_calls": 1,
        "duration_seconds": 67,
    }
    assert metrics == {
        TRIAL_DIR: reported | {"tool_calls": 11},
        SECOND_TRIAL_DIR: reported | {"tokens_cached": 30000, "tool_calls": 30},
    }


def _stored_trial_rewards(app, id: str) -> dict[str, float] | None:
    async def _read() -> dict[str, float] | None:
        async with app.state.session_factory() as session:
            return (await session.get(Run, UUID(id))).trial_rewards

    return asyncio.run(_read())


@pytest.mark.parametrize("phase", [bench.BenchPhase.SUCCEEDED, bench.BenchPhase.FAILED])
def test_settling_stores_each_trial_reward(monkeypatch, phase):
    """Both finalizing paths record per-trial rewards together with `trial_metrics`."""
    stub_bench_get(monkeypatch, phase=phase)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    with TestClient(_app(gcs)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        rewards = _stored_trial_rewards(client.app, id)

    assert rewards == {TRIAL_DIR: 1.0, SECOND_TRIAL_DIR: 1.0}


def test_settling_leaves_an_ungraded_trial_out_of_the_rewards(monkeypatch):
    """The 0.0 of trials that never reached grading is a value the aggregate filled, so it is not
    recorded as a reward."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            evaluation = {
                "reward_stats": {"reward": {"0.5": [TRIAL_DIR]}},
                "exception_stats": {"AgentTimeoutError": [SECOND_TRIAL_DIR]},
            }
            return httpx.Response(200, json={"stats": {"evals": {EVAL_KEY: evaluation}}})
        return httpx.Response(404, json={"error": {"code": 404}})

    with TestClient(_app(gcs)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        rewards = _stored_trial_rewards(client.app, id)

    assert rewards == {TRIAL_DIR: 0.5}


def test_settling_takes_trial_tokens_from_the_spans_when_the_result_reports_none(monkeypatch):
    """When `agent_result`'s three token fields are all empty, it falls back to span sums."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    silent = TRIAL_RESULT | {
        "agent_result": {"n_input_tokens": None, "n_cache_tokens": None, "n_output_tokens": None}
    }
    gcs = _traced_trials({TRIAL_DIR: silent, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30}, cached=80)
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        metrics = _stored_trial_metrics(client.app, id)

    assert metrics[TRIAL_DIR] == {
        "tokens_input": 100,
        "tokens_output": 10,
        "tokens_cached": 80,
        "llm_calls": 1,
        "tool_calls": 11,
        "duration_seconds": 67,
    }


@pytest.mark.parametrize(
    ("status", "first"),
    [
        # A missing file means that source is absent, so everything spans know is used.
        (404, {"tokens_input": 100, "tokens_output": 10, "llm_calls": 1, "tool_calls": 11}),
        # An unreadable file means the reported value is unknown, so tokens and tool calls are not
        # filled from spans.
        (503, {"llm_calls": 1}),
    ],
)
def test_settling_keeps_span_metrics_only_where_the_result_is_absent(monkeypatch, status, first):
    """A missing `result.json` is told apart from an unreadable one; other trials are not
    affected."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    traced = _traced_trials({SECOND_TRIAL_DIR: TRIAL_RESULT})

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(status, json={"error": {"code": status}})
        return traced(request)

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        metrics = _stored_trial_metrics(client.app, id)

    assert metrics[TRIAL_DIR] == first
    assert metrics[SECOND_TRIAL_DIR] == {
        "tokens_input": 35309,
        "tokens_output": 2243,
        "llm_calls": 1,
        "tool_calls": 30,
        "duration_seconds": 67,
    }


def test_settling_reads_trial_tokens_only_from_the_agent_result(monkeypatch):
    """A broken non-token field keeps the tokens, and a broken token field is not filled from
    spans."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    untitled = {key: value for key, value in TRIAL_RESULT.items() if key != "task_name"}
    garbled = TRIAL_RESULT | {
        "agent_result": TRIAL_RESULT["agent_result"] | {"n_input_tokens": "many"}
    }
    gcs = _traced_trials({TRIAL_DIR: untitled, SECOND_TRIAL_DIR: garbled})

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30}, cached=80)
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        metrics = _stored_trial_metrics(client.app, id)

    assert metrics[TRIAL_DIR] == {
        "tokens_input": 35309,
        "tokens_output": 2243,
        "llm_calls": 1,
        "tool_calls": 11,
        "duration_seconds": 67,
    }
    assert not {"tokens_input", "tokens_output", "tokens_cached"} & metrics[SECOND_TRIAL_DIR].keys()
    assert metrics[SECOND_TRIAL_DIR]["llm_calls"] == 1


def test_settling_counts_a_trial_seen_only_in_the_progress_from_its_spans(monkeypatch):
    """Trials only in the progress, not the aggregate, have no artifacts opened, so spans are all
    there is."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    extra_trace, extra_trial = "a" * 32, "extra-task__Zz9Yy8X"
    traced = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            progress = json.loads(traced(request).content)
            progress["trials"].append(
                progress["trials"][0] | {"trial": extra_trial, "trace_id": extra_trace}
            )
            return httpx.Response(200, json=progress)
        return traced(request)

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30, extra_trace: 5})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        metrics = _stored_trial_metrics(client.app, id)

    assert metrics[extra_trial] == {
        "tokens_input": 100,
        "tokens_output": 10,
        "llm_calls": 1,
        "tool_calls": 5,
    }


def test_settling_a_failed_run_leaves_out_the_trials_that_were_still_running(monkeypatch):
    """Span sums of trials running in a cut-off run stop there, so they are not put in
    `trial_metrics`."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)
    running_trace, running_trial = "b" * 32, "running-task__Rr1Ss2T"
    traced = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            progress = json.loads(traced(request).content)
            progress["trials"].append(
                progress["trials"][0]
                | {"trial": running_trial, "trace_id": running_trace, "phase": "agent"}
            )
            return httpx.Response(200, json=progress)
        return traced(request)

    trace_handler = _tool_spans_trace({SESSION_ID: 11, SECOND_SESSION_ID: 30, running_trace: 5})
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        client.get(f"/api/runs/{id}")
        metrics = _stored_trial_metrics(client.app, id)
        stored = _stored_tool_calls(client.app, id)

    assert set(metrics) == {TRIAL_DIR, SECOND_TRIAL_DIR}
    assert set(stored) == {TRIAL_DIR, SECOND_TRIAL_DIR}


def test_settling_takes_trial_tokens_from_the_result_when_the_spans_are_unreadable(monkeypatch):
    """Trials without span sums fall back to tokens from the `result.json` already read; tool calls
    are unknown."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    with TestClient(_app(gcs, trace_handler=_refusing_trace)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        metrics = _stored_trial_metrics(client.app, id)
        stored = _stored_tool_calls(client.app, id)

    reported = {"tokens_input": 35309, "tokens_output": 2243, "duration_seconds": 67}
    assert metrics == {TRIAL_DIR: reported, SECOND_TRIAL_DIR: reported}
    # Per-name counts are only in spans, so there is no fallback to the result file.
    assert stored == {}


def test_settling_leaves_trial_metrics_empty_when_nothing_could_be_read(monkeypatch):
    """If neither spans nor trial artifacts can be read, the map is empty; status and grading are
    still finalized."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    traced = _traced_trials({})

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path in (
            _object_path(f"{TRIAL_DIR}/result.json"),
            _object_path(f"{SECOND_TRIAL_DIR}/result.json"),
        ):
            return httpx.Response(503, json={"error": {"code": 503}})
        return traced(request)

    with TestClient(_app(gcs, trace_handler=_refusing_trace)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        metrics = _stored_trial_metrics(client.app, id)

    assert metrics == {}


def test_settling_lets_go_of_the_traces_it_just_counted(monkeypatch):
    """Without clearing the slots of finalized runs, every trace seen while the process runs stays.

    Clearing shows up as the next lookup of the same trace reading the objects from scratch. The
    value is the same either way, so this is the only place a missing clear would show.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []

    trace_handler = _tool_spans_trace({SESSION_ID: 0, RUNNING_TRACE_ID: 0}, reads)
    with TestClient(_app(_progress_gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        # The aggregate has an exception trial, so it is finalized as failed; the path is the same
        # either way.
        assert client.get(f"/api/runs/{id}").json()["status"] == "failed"
        settled = list(reads)
        client.get(f"/api/runs/{id}/progress")

    # Finalization reads both traces once and clears the slots.
    assert len(settled) == 2
    # Polling that adds the running trial's totals reads that trace again; without clearing it
    # would be skipped.
    assert len(reads) == 3


def test_settling_asks_again_when_a_span_read_fails_once(monkeypatch):
    """Finalized rows never get another write, so span values must not freeze empty after one
    failed read."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    failed: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path != _TRACE_LIST_PATH and not failed:
            failed.append(request.url.path)
            return httpx.Response(503, json={"error": {"code": 503}})
        return _PRICED_TRACE(request)

    with TestClient(_app(_settled_gcs, trace_handler=flaky)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        stored = _stored_trial_costs(client.app, id)

    assert failed
    assert stored[TRIAL_DIR] == pytest.approx(0.031)


def test_settling_reads_each_span_object_once(monkeypatch):
    """Tool call counts come from the same read as the usage sum; asking separately would download
    another set of the run's span objects on every finalization."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []
    gcs = _traced_trials({TRIAL_DIR: TRIAL_RESULT, SECOND_TRIAL_DIR: TRIAL_RESULT})

    trace_handler = _tool_spans_trace({SESSION_ID: 13, SECOND_SESSION_ID: 30}, reads)
    with TestClient(_app(gcs, trace_handler=trace_handler)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "completed"
    # One object per trace for the two traces; no second read.
    assert len(reads) == 2


def test_show_fails_a_run_whose_job_is_gone_and_left_no_artifacts(monkeypatch):
    """Jobs disappear after their TTL; without artifacts there is nothing more to recover."""
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-gone"))

    # source_uri is unchanged, so the result.json lookup goes to the handler's 404 branch.
    with TestClient(_app()) as client:
        id = queued_run(client.app, run_id="ap-gone")

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "failed"
    # Without artifacts, ungraded trials cannot be counted, so Compare leaves this run out.
    assert body["ungraded_trials"] is None
    # Times come from the cluster; without a Job they stay empty, since the lookup time cannot be
    # recorded as the run time.
    assert (body["started_at"], body["finished_at"]) == (None, None)


def test_show_fails_a_run_whose_job_the_cluster_reports_as_failed(monkeypatch):
    """The aggregate of a run cut off midway has no trace of the trials that never ran, so it looks
    clean."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)

    with TestClient(_app(_passing_result)) as client:
        id = queued_run(client.app)

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "failed"
    # Trials that never ran are missing from the aggregate, so adding it to Compare would change
    # the problem set.
    assert body["ungraded_trials"] is None


def test_show_leaves_the_status_alone_when_the_cluster_cannot_be_reached(monkeypatch):
    """Failing to ask differs from a missing Job; one outage must not freeze the run as failed."""
    stub_bench_get(monkeypatch, raises=bench.BenchUpstreamError("cluster is unreachable"))

    with TestClient(_app()) as client:
        id = queued_run(client.app, run_id="ap-gone")

        response = client.get(f"/api/runs/{id}")

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


def test_show_does_not_confirm_from_artifacts_while_the_cluster_is_unreachable(monkeypatch):
    """With the phase unknown, it does not finalize even when the artifacts look clean.

    The aggregate of a cut-off run has no trace of the trials that never ran, so it looks clean.
    Recording succeeded without confirming whether the Job was FAILED would never reopen that run.
    """
    stub_bench_get(monkeypatch, raises=bench.BenchUpstreamError("cluster is unreachable"))

    with TestClient(_app(_passing_result)) as client:
        id = queued_run(client.app)

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_survives_a_failure_the_bench_layer_does_not_translate(monkeypatch):
    """Without connection settings, ConfigException comes up untranslated to AppError."""
    stub_bench_get(monkeypatch, raises=ConfigException("no kubeconfig"))

    with TestClient(_app()) as client:
        id = queued_run(client.app, run_id="ap-gone")

        response = client.get(f"/api/runs/{id}")

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


def test_show_does_not_read_a_source_uri_outside_the_results_bucket_as_missing(monkeypatch):
    """A place we may not read is not an absence; reading it as absent freezes the run as failed."""
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-foreign-bucket"))

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("called GCS for a bucket outside the results bucket")

    with TestClient(_app(refuse)) as client:
        id = queued_run(
            client.app,
            run_id="ap-foreign-bucket",
            source_uri="gs://someone-elses-bucket/secret/",
        )

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_leaves_the_status_alone_when_gcs_cannot_be_read(monkeypatch):
    """Failing to read also differs from missing artifacts; even with the Job gone it is not
    finalized."""
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-gone"))

    def failing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    with TestClient(_app(failing)) as client:
        id = queued_run(client.app, run_id="ap-gone")

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_waits_for_the_artifacts_of_a_job_that_just_succeeded(monkeypatch):
    """Uploads finish inside the Job, so this window is short; recording succeeded in it would call
    it passed before grading."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app()) as client:
        id = queued_run(client.app, run_id="ap-no-artifacts-yet")

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_leaves_the_status_alone_when_the_job_summary_is_malformed(monkeypatch):
    """Malformed source data can decide neither success nor failure."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    def malformed(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(200, text="not-json\n")
        return httpx.Response(404)

    with TestClient(_app(malformed)) as client:
        id = queued_run(client.app)

        assert client.get(f"/api/runs/{id}").json()["status"] == "queued"


def test_show_does_not_ask_the_cluster_about_a_finished_run(monkeypatch):
    """End states are never reversed; the row is the whole history, so a round trip is waste."""

    async def refuse(run_id: str, cluster: str):
        raise AssertionError(f"asked the cluster about a finished run: {run_id}")

    monkeypatch.setattr(bench, "get", refuse)

    with TestClient(_app(_no_gcs)) as client:
        id = insert_run(client.app)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"


def test_runs_require_sign_in_outside_the_demo_fallback(monkeypatch):
    # Even locally, there is no demo bypass unless it is sqlite (deps._demo_is_allowed).
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(create_app()) as client:
        assert client.get("/api/runs").status_code == 401
        assert client.post("/api/runs", json={**START, "agent_id": str(uuid4())}).status_code == 401
        assert client.patch(f"/api/runs/{uuid4()}", json={"tags": []}).status_code == 401
        # If a dependency reading the run came before the login check, unknown ids would leak as
        # 404.
        assert client.get(f"/api/runs/{uuid4()}/log").status_code == 401


def test_the_git_credential_rides_along_when_a_github_token_is_configured(monkeypatch):
    """Private agent repos are cloned in the Job pod, so their credentials go into the run
    Secret."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201
    assert calls[0]["model_env"][bench.GIT_INSTEAD_OF_KEY] == (
        "url.https://x-access-token:ghp_secret@github.com/.insteadOf"
    )


def test_no_index_credential_is_sent_when_only_one_half_is_configured(monkeypatch):
    """Not sent unless both are set. An empty value would be passed on by the launcher and break
    installs on deployments without the credentials yet."""
    monkeypatch.setenv("AGENT_INDEX_USERNAME", "_json_key_base64")
    monkeypatch.delenv("AGENT_INDEX_PASSWORD", raising=False)
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert bench.AGENT_INDEX_USERNAME_KEY not in calls[0]["model_env"]
    assert bench.AGENT_INDEX_PASSWORD_KEY not in calls[0]["model_env"]


def test_no_git_credential_is_sent_when_no_github_token_is_configured(monkeypatch):
    """Without a token the rule is not sent at all; otherwise credentials holding None would go into
    the Secret."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["model_env"] == {"OPENROUTER_API_KEY": DEMO_API_KEY}


@pytest.mark.parametrize(
    "commit_sha",
    [
        "fe73d9e",  # a short sha can match several commits in the repo
        "--upload-pack=touch /tmp/x",  # git reads a leading '-' as an option
        "FE73D9E1FE73D9E1FE73D9E1FE73D9E1FE73D9E1",  # GitHub does not return uppercase
        "",
    ],
)
def test_post_rejects_a_commit_sha_that_is_not_a_full_hex_sha(monkeypatch, commit_sha):
    """The adapter passes this value to `git checkout --detach`, so its form is narrowed."""
    stub_bench_start(monkeypatch)

    with TestClient(create_app()) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "commit_sha": commit_sha,
            },
        )

    assert response.status_code == 422


def test_post_checks_the_commit_against_the_branch_the_agent_is_locked_to(monkeypatch):
    """Checks that the submitted commit is on the registered branch, the same rule as what the form
    can choose."""
    stub_bench_start(monkeypatch)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" not in request.url.path:
            return httpx.Response(200, json={"name": "main"})
        seen.append(str(request.url))
        return _compare_response(request)

    with TestClient(_submit_app(github_handler=handler)) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 201
    assert seen == [
        f"https://api.github.com/repos/{agent['repo']}/compare/{COMMIT_SHA}...{agent['branch']}"
    ]


def test_post_refuses_a_commit_that_is_not_on_the_agents_branch(monkeypatch):
    """It must be filtered before the Job starts; after that, a commit unrelated to the registered
    branch burns credits."""
    calls = stub_bench_start(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" not in request.url.path:
            return httpx.Response(200, json={"name": "main"})
        return _compare_response(request, behind_by=1)

    with TestClient(_submit_app(github_handler=handler)) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    # The message must name the locked branch so the submitter knows what to fix.
    assert agent["branch"] in response.json()["message"]
    assert calls == []


def test_post_refuses_a_commit_github_does_not_have(monkeypatch):
    """compare is 404 when either the sha or the branch is missing; both are rejected alike."""
    calls = stub_bench_start(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" not in request.url.path:
            return httpx.Response(200, json={"name": "main"})
        return httpx.Response(404, json={"message": "Not Found"})

    with TestClient(_submit_app(github_handler=handler)) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    assert calls == []


def test_post_maps_a_github_outage_on_the_commit_check_to_502(monkeypatch):
    """The submission does not pass; telling it apart from an off-branch commit tells the submitter
    what to redo."""
    calls = stub_bench_start(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if "/compare/" not in request.url.path:
            return httpx.Response(200, json={"name": "main"})
        return httpx.Response(500, json={"message": "boom"})

    with TestClient(_submit_app(github_handler=handler)) as client:
        agent = registered_agent(client)

        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 502
    assert calls == []


def test_post_does_not_ask_github_for_a_runtime_that_has_no_commit_axis(monkeypatch):
    """Runtimes choosing versions by version number have no commit axis, so nothing to ask."""
    stub_bench_start(monkeypatch)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404, json={"message": "Not Found"})

    with TestClient(_submit_app(github_handler=handler)) as client:
        agent = builtin_agent(client, "mini-swe-agent")

        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
            },
        )

    assert response.status_code == 201
    # The custom dataset repo is asked for dataset sources, unrelated to the agent version.
    assert [url for url in seen if REPO_DATASETS_REPO not in url] == []


def test_delete_takes_the_run_out_of_the_history(monkeypatch):
    """It must disappear from history; cleaning only the cluster and keeping the row leaves the list
    unchanged."""
    purged = stub_bench_purge(monkeypatch)

    with TestClient(create_app()) as client:
        id = insert_run(client.app)

        response = client.delete(f"/api/runs/{id}")
        run_ids = [run["run_id"] for run in client.get("/api/runs").json()]

    assert response.status_code == 204
    assert FINISHED_RUN["run_id"] not in run_ids
    # The cluster-side name is run_id, not the UUID PK; Job and Secret are picked by it.
    assert purged == [FINISHED_RUN["run_id"]]


def test_delete_of_the_last_repeat_drops_its_run_variant(monkeypatch):
    """No Run group without repeats is left; otherwise an empty Run appears on the experiment
    screen."""
    stub_bench_purge(monkeypatch)

    with TestClient(create_app()) as client:
        id = insert_run(client.app)
        variant = client.get(f"/api/runs/{id}").json()["variant_id"]

        client.delete(f"/api/runs/{id}")

        async def _variant():
            async with client.app.state.session_factory() as session:
                return await session.get(RunVariant, UUID(variant))

        left = asyncio.run(_variant())

    assert left is None


def test_delete_of_an_unknown_run_is_404(monkeypatch):
    purged = stub_bench_purge(monkeypatch)

    with TestClient(create_app()) as client:
        response = client.delete(f"/api/runs/{uuid4()}")

    assert response.status_code == 404
    assert purged == []


def test_delete_keeps_the_row_when_the_cluster_cleanup_fails(monkeypatch):
    """Deleting the row first would turn a cleanup failure into a trace-free leak; keeping it lets
    the user press again."""
    stub_bench_purge(monkeypatch, raises=bench.BenchUpstreamError("cluster is down"))

    with TestClient(create_app()) as client:
        id = insert_run(client.app)

        response = client.delete(f"/api/runs/{id}")
        run_ids = [run["run_id"] for run in client.get("/api/runs").json()]

    assert response.status_code == 502
    assert FINISHED_RUN["run_id"] in run_ids


def test_stop_finishes_the_run_as_stopped(monkeypatch):
    """Stopped runs stay in history, unlike deleted ones."""
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_stop_gcs)) as client:
        id = insert_run(
            client.app, run_id="run-in-flight", status=RunStatus.RUNNING, finished_at=None
        )

        response = client.post(f"/api/runs/{id}/stop")
        listed = next(
            run for run in client.get("/api/runs").json() if run["run_id"] == "run-in-flight"
        )

    assert response.status_code == 200
    assert response.json()["status"] == "stopped"
    # The stop time is known to us, so it is filled; left empty, the history Duration stays blank
    # forever.
    assert response.json()["finished_at"] is not None
    assert listed["status"] == "stopped"
    assert stopped == ["run-in-flight"]


def test_stop_closes_a_race_where_the_job_disappears_first(monkeypatch):
    """It was running when recovered and vanished at the moment of deletion. Absence is also the
    target state, so only the row is finalized."""
    stub_bench_stop(monkeypatch, raises=NotFound("no such run: ap-under-test"))
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_stop_gcs)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 200
    assert response.json()["status"] == "stopped"


def test_stop_refuses_a_run_whose_job_and_artifacts_are_both_gone(monkeypatch):
    """Without Job and artifacts the recovered status is failed; with nothing to stop, it is 409."""
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-under-test"))

    with TestClient(_app()) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 409
    assert stopped == []


def test_stop_refuses_a_run_that_has_already_finished(monkeypatch):
    """Overwriting with stopped would erase the finalized grading."""
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 409
    assert stopped == []


def test_stop_refuses_a_run_the_cluster_has_already_finished(monkeypatch):
    """The row says running but the run has ended in the cluster. stopped is TERMINAL, so
    overwriting with it would freeze the run's score and cost at 0."""
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_passing_result)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            status=RunStatus.RUNNING,
            resolved=0,
            done=0,
            cost_usd=0,
            finished_at=None,
        )

        response = client.post(f"/api/runs/{id}/stop")
        listed = next(
            run for run in client.get("/api/runs").json() if run["run_id"] == "ap-under-test"
        )

    assert response.status_code == 409
    assert stopped == []
    # It does not freeze as stopped. Recovered values roll back with the 409 (get_session in deps),
    # so the row becomes succeeded on the next update.
    assert listed["status"] != "stopped"
    assert (listed["resolved"], listed["done"]) == (0, 0)


def test_stop_of_an_unknown_run_is_404(monkeypatch):
    stopped = stub_bench_stop(monkeypatch)

    with TestClient(_app()) as client:
        response = client.post(f"/api/runs/{uuid4()}/stop")

    assert response.status_code == 404
    assert stopped == []


def _bundle(response) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(response.content))


@pytest.mark.parametrize("upstream_status", [200, 503])
def test_bundle_removes_its_temporary_file_after_success_or_upstream_failure(
    monkeypatch, tmp_path, upstream_status
):
    monkeypatch.setattr(runs_api, "NamedTemporaryFile", partial(NamedTemporaryFile, dir=tmp_path))

    timestamp = (2026, 9, 18, 14, 40, 0, 4, 261, -1)
    monkeypatch.setattr(run_bundle.time, "localtime", lambda *_: timestamp)

    def handler(request):
        if upstream_status == 503 and request.url.path == _object_path(f"{TRIAL_DIR}/trial.log"):
            return httpx.Response(503)
        return _gcs_handler(request)

    with TestClient(_app(handler)) as client:
        id = insert_run(client.app)
        response = client.get(
            f"/api/runs/{id}/bundle",
            params={"task": "terminal-bench/fix-git"},
            headers={"Range": "bytes=0-10"},
        )

    assert response.status_code == (200 if upstream_status == 200 else 502)
    assert "content-range" not in response.headers
    if upstream_status == 200:
        with _bundle(response) as archive:
            assert archive.testzip() is None
            entries = archive.infolist()
            assert any(entry.filename.endswith("/spans.json") for entry in entries)
            assert any(entry.filename.endswith("/trial.log") for entry in entries)
            assert any(entry.filename == "manifest.json" for entry in entries)
            assert {entry.date_time for entry in entries} == {timestamp[:6]}
            assert {entry.compress_type for entry in entries} == {zipfile.ZIP_DEFLATED}
        assert int(response.headers["content-length"]) == len(response.content)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [OSError, asyncio.CancelledError])
async def test_bundle_removes_its_file_when_sending_fails(tmp_path, error):
    path = tmp_path / "bundle.zip"
    path.write_bytes(b"PK")

    async def fail(_):
        raise error()

    async def receive():
        return {"type": "http.disconnect"}

    with pytest.raises(error):
        await runs_api.ZipResponse(path)(
            {"type": "http", "method": "GET", "headers": []}, receive, fail
        )
    assert not path.exists()


async def test_bundle_cancellation_during_generation_removes_the_file(monkeypatch, tmp_path):
    monkeypatch.setattr(runs_api, "NamedTemporaryFile", partial(NamedTemporaryFile, dir=tmp_path))

    async def get_run(*_):
        return Run(id=uuid4(), **FINISHED_RUN)

    async def run_trials(*_):
        return []

    async def cancel(_run, _trials, output):
        output.write(b"partial archive")
        raise asyncio.CancelledError()

    monkeypatch.setattr(runs_api, "get_run", get_run)
    monkeypatch.setattr(runs_api, "run_trials", run_trials)
    monkeypatch.setattr(runs_api, "build_bundle", cancel)
    with pytest.raises(asyncio.CancelledError):
        await runs_api.bundle(uuid4(), None, None, None, None)
    assert list(tmp_path.iterdir()) == []


def test_bundle_discards_a_partial_file_after_a_storage_stream_breaks(monkeypatch, tmp_path):
    monkeypatch.setattr(runs_api, "NamedTemporaryFile", partial(NamedTemporaryFile, dir=tmp_path))
    closed = []

    class BrokenStream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * (64 * 1024)
            raise httpx2.ReadError("stream interrupted")

        async def aclose(self):
            closed.append(True)

    def handler(request):
        if request.url.path == _object_path(f"{TRIAL_DIR}/trial.log"):
            return httpx2.Response(200, stream=BrokenStream())
        return _gcs_handler(request)

    with TestClient(_app(handler)) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 502
    assert closed == [True]
    assert list(tmp_path.iterdir()) == []


def test_a_problem_bundle_carries_that_trial_trajectory_and_spans():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    bundle = _bundle(response)
    text_objects = [path for path in TRIAL_OBJECTS if not path.endswith(".tar")]
    assert sorted(bundle.namelist()) == sorted(
        [f"{TRIAL_DIR}/{path}" for path in text_objects]
        + [f"{TRIAL_DIR}/spans.json", "manifest.json"]
    )
    # As is: no line is parsed or reserialized.
    assert bundle.read(f"{TRIAL_DIR}/agent/acp-events.jsonl").decode() == TRIAL_ACP_EVENTS
    spans = json.loads(bundle.read(f"{TRIAL_DIR}/spans.json"))
    assert [span["span_id"] for span in spans] == ["turn0001", "llm00001"]
    # Non-text objects are not included and are recorded as omitted.
    assert json.loads(bundle.read("manifest.json"))["trials"][0]["omitted"] == ["artifacts/env.tar"]


def _both_trials_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == _object_path(f"{SECOND_TRIAL_DIR}/agent/acp-summary.json"):
        return httpx.Response(
            200, json=TRIAL_ACP_SUMMARY | {"session": {"sessionId": SECOND_SESSION_ID}}
        )
    if request.url.path == _object_path(f"{SECOND_TRIAL_DIR}/agent/acp-events.jsonl"):
        return httpx.Response(200, text=SECOND_ACP_EVENTS)
    return _gcs_handler(request)


def test_a_run_bundle_carries_every_trial_the_job_ran():
    with TestClient(_app(handler=_both_trials_handler)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle")

    assert response.status_code == 200
    bundle = _bundle(response)
    names = set(bundle.namelist())
    assert f"{TRIAL_DIR}/trial.log" in names
    assert f"{SECOND_TRIAL_DIR}/agent/acp-events.jsonl" in names
    assert {f"{TRIAL_DIR}/spans.json", f"{SECOND_TRIAL_DIR}/spans.json"} <= names
    manifest = json.loads(bundle.read("manifest.json"))
    # The directory name alone does not tell which task it was; the mapping is in the manifest.
    assert [(trial["task"], trial["trial"], trial["trace_id"]) for trial in manifest["trials"]] == [
        ("terminal-bench/fix-git", TRIAL_DIR, SESSION_ID),
        ("terminal-bench/regex-log", SECOND_TRIAL_DIR, SECOND_SESSION_ID),
    ]
    # A listed file could not be read; it is recorded as omitted rather than folded into absence.
    assert manifest["trials"][1]["omitted"] == ["exception.txt"]
    assert "exception.txt" not in manifest["trials"][1]["files"]


def test_a_bundle_manifest_names_the_run_it_came_from():
    with TestClient(_app(handler=_both_trials_handler)) as client:
        id = insert_run(client.app, run_name="야간 회귀")

        response = client.get(f"/api/runs/{id}/bundle")

    assert json.loads(_bundle(response).read("manifest.json"))["run"] == {
        "id": id,
        "run_name": "야간 회귀",
        "agent": "agent-prototype",
        "agent_git_sha": "9a1b2c3",
        "model": "custom/solar-pro3",
        "benchmark": "bench",
        "subset": "all",
        "started_at": "2026-07-12T14:28:04",
    }


def test_a_bundle_is_named_after_the_run_and_the_problem():
    with TestClient(_app(handler=_both_trials_handler)) as client:
        id = insert_run(client.app, run_name="야간 회귀")

        whole = client.get(f"/api/runs/{id}/bundle")
        one = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    # Non-ASCII and spaces cannot go in a latin-1 header; RFC 5987 keeps the name intact.
    assert whole.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''%EC%95%BC%EA%B0%84%20%ED%9A%8C%EA%B7%80.zip"
    )
    assert one.headers["content-disposition"].endswith("-fix-git.zip")


def test_a_trial_without_a_session_carries_no_spans_file():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/agent/acp-summary.json"):
            no_session = {"workspace": "/app", "events_file": "acp-events.jsonl"}
            return httpx.Response(200, json=no_session)
        return _both_trials_handler(request)

    with TestClient(_app(handler=handler)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    bundle = _bundle(response)
    # An empty array would be indistinguishable from zero spans; absence is said by a missing file.
    assert f"{TRIAL_DIR}/{'spans.json'}" not in bundle.namelist()
    assert json.loads(bundle.read("manifest.json"))["trials"][0]["trace_id"] is None


def test_a_trial_whose_files_cannot_be_read_does_not_fail_the_whole_bundle():
    """Many trials have no `agent/acp-summary.json`; one of them mixed in must not fail the whole
    run download."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle")

    assert response.status_code == 200
    manifest = json.loads(_bundle(response).read("manifest.json"))
    second = next(trial for trial in manifest["trials"] if trial["trial"] == SECOND_TRIAL_DIR)
    # This handler serves none of the second trial's files, so all three listed ones are omitted.
    assert second["files"] == []
    assert second["omitted"] == sorted(SECOND_TRIAL_OBJECTS)


def test_a_bundle_fails_instead_of_shipping_a_zip_with_gcs_5xx_folded_in():
    """Folding every unreadable file would turn a 502 into a 200 ZIP, and the receiver would analyze
    truncated artifacts as complete."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/trial.log"):
            return httpx.Response(503)
        return _gcs_handler(request)

    with TestClient(_app(handler=handler)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 502


def test_a_bundle_copies_files_under_their_own_names():
    """Names are not pinned in code; listed paths become the paths inside the ZIP as is."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    bundle = _bundle(response)
    assert bundle.read(f"{TRIAL_DIR}/verifier/test-stdout.txt").decode() == TEST_STDOUT
    assert bundle.read(f"{TRIAL_DIR}/trial.log").decode() == TRIAL_LOG
    files = json.loads(bundle.read("manifest.json"))["trials"][0]["files"]
    assert "verifier/test-stdout.txt" in files


def test_a_bundle_of_a_problem_this_run_did_not_run_is_404():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/mailman"})

    assert response.status_code == 404


def test_a_run_with_more_trials_than_one_bundle_carries_is_422():
    many = {
        "stats": {
            "n_errored_trials": 0,
            "evals": {
                EVAL_KEY: {
                    "reward_stats": {
                        "reward": {
                            "1.0": [f"fix-git__{index:03}" for index in range(MAX_TRIALS + 1)]
                        }
                    },
                    "exception_stats": {},
                }
            },
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(200, json=many)
        return _gcs_handler(request)

    with TestClient(_app(handler=handler)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle")

    assert response.status_code == 422
    assert str(MAX_TRIALS) in response.json()["message"]


def test_a_bundle_is_500_not_configured_when_the_trace_bucket_is_missing():
    app = _app(handler=_both_trials_handler)
    app.dependency_overrides[get_trace_gcs_client] = lambda: None

    with TestClient(app) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})

    # Skipping unreadable spans would make the ZIP look like a trial whose session never opened.
    assert response.status_code == 500
    assert response.json()["code"] == "not_configured"


def _only_progress_gcs(request: httpx.Request) -> httpx.Response:
    """GCS of a stopped run: only the progress remains, with no job aggregate or trial directory.

    `entrypoint.sh` uploads only once after harbor returns, so if the pod dies first, only the
    progress uploaded separately during the run remains.
    """
    if request.url.path == _object_path("progress.json"):
        return httpx.Response(200, json=PROGRESS)
    return httpx.Response(404)


def test_results_fall_back_to_progress_when_a_stopped_run_has_no_summary():
    # If the screen drew an empty list while passed trials' records remain, stopping would mean
    # losing records.
    with TestClient(_app(_only_progress_gcs)) as client:
        id = insert_run(client.app, status=RunStatus.STOPPED, finished_at=None)

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    body = response.json()
    assert [item["task"] for item in body] == ["terminal-bench/fix-git", "terminal-bench/chem-rf"]
    passed = body[0]
    assert passed["reward"] == 1.0
    assert passed["resolved"] is True
    assert passed["exception"] is False
    # The trial running at the stop was not graded; it cannot count as passed, nor may it vanish.
    cut = body[1]
    assert cut["resolved"] is False
    # Not folded to 0. If a trial graded 0 and one never graded got the same value, the screen would
    # draw both as `failed`, mixing up an agent that failed with a run that was cut off.
    assert cut["reward"] is None
    # A missing exception record is neither true nor false. The publisher writes it only at END
    # (`_record` in `harbor/plugins/progress.py`), so cut-off trials have no record, and folding
    # either way would turn the unknown into a claim.
    assert cut["exception"] is None


def test_results_prefer_the_summary_when_both_exist():
    # The job aggregate is authoritative for grading; the progress is for display and must not
    # override it.
    with TestClient(_app(_progress_gcs)) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    # `regex-log__8i9dHSu` is only in the aggregate, not the progress; its row means the aggregate
    # was read.
    names = [item["trial_name"] for item in response.json()]
    assert "regex-log__8i9dHSu" in names


def test_show_records_the_progress_when_it_fails_a_run_with_no_job_and_no_summary(monkeypatch):
    """Finalizing a run with neither Job nor aggregate as failed carries the progress over.

    `_finish` writes only status and times. Stopping there would freeze done, resolved and cost_usd
    at 0, while `/results` falls back to the progress for that run too, showing a Score of 0 with
    rows in the problem list. It is the same loss as stopping, and ordinary polling reaches this
    branch without anyone pressing Stop.
    """
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-under-test"))

    with TestClient(_app(_only_progress_gcs)) as client:
        id = insert_run(
            client.app,
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
            cost_usd=0,
        )

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "failed"
    # Only trials that reached grading are the denominator, counted by the same rule as stopping.
    assert (body["done"], body["resolved"]) == (1, 1)
    assert body["cost_usd"] == 0.42


def test_settling_from_the_summary_does_not_warn_about_a_missing_progress(monkeypatch, caplog):
    """After filling from the aggregate, the progress is read only for trace keys. Its absence loses
    nothing on this path, so it is not a warning; every run older than this feature hits it."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_passing_result)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        with caplog.at_level(logging.WARNING, logger="studio.services.runs"):
            body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "completed"
    # Grading and usage already came from the aggregate.
    assert (body["done"], body["resolved"]) == (2, 2)
    assert body["tokens_input"] == 2413
    assert caplog.text == ""


def _settled_gcs(request: httpx.Request) -> httpx.Response:
    """GCS of a finished run, with both the job aggregate and the progress."""
    if request.url.path == _object_path("progress.json"):
        return httpx.Response(200, json=PROGRESS)
    return _passing_result(request)


def test_settling_from_the_summary_records_what_each_trial_cost(monkeypatch):
    """Finalization is the only moment that knows per-problem cost.

    The same `sum_usage` response carries values per trace. Folding them per run and discarding the
    rest would leave only repeating the same lookup per request to get the breakdown, so they are
    written on the row before folding.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_settled_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)
    # Trials only in the progress, not the aggregate, come in the same response.
    assert priced[RUNNING_TRIAL] == pytest.approx(0.07)
    # Trials not asked for lack of a key have no entry.
    assert priced["regex-log__8i9dHSu"] is None


def test_stopping_a_run_records_what_each_trial_cost(monkeypatch):
    """There are two finalizing paths; stopping is one, so without writing here only stopped runs
    would lack cost."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_only_progress_gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        assert client.post(f"/api/runs/{id}/stop").status_code == 200
        body = client.get(f"/api/runs/{id}/results").json()

    priced = {item["trial_name"]: item["cost"] for item in body}
    assert priced[TRIAL_DIR] == pytest.approx(0.031)
    assert priced[RUNNING_TRIAL] == pytest.approx(0.07)


def test_settling_survives_a_cost_lookup_that_fails_and_leaves_the_costs_empty(monkeypatch):
    """Finalization holds even if one cost lookup fails. The run freezes with an empty map, and cost
    shows empty while the lookup keeps failing, since `_costs` falls back only on an empty map."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)

    with TestClient(_app(_settled_gcs, trace_handler=_refusing_trace)) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        body = client.get(f"/api/runs/{id}/results").json()

    assert {item["cost"] for item in body} == {None}


def _stored_trial_costs(app, id: str) -> dict[str, float] | None:
    """Per-problem costs recorded on the row; the response does not carry this map as is."""

    async def _read() -> dict[str, float] | None:
        async with app.state.session_factory() as session:
            return (await session.get(Run, UUID(id))).trial_costs

    return asyncio.run(_read())


def _trial_artifacts_gcs(artifacts: dict[str, dict], reads: list[str]):
    """Adds trial artifacts to `_settled_gcs`, recording request paths in reads."""

    def handler(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        for name, body in artifacts.items():
            if request.url.path == _object_path(name):
                return httpx.Response(200, json=body)
        return _settled_gcs(request)

    return handler


def _trial_result(cost: float | None) -> dict:
    return TRIAL_RESULT | {"agent_result": TRIAL_RESULT["agent_result"] | {"cost_usd": cost}}


# Shape of a mini-swe-agent trajectory file. The gateway cost is only in assistant responses, and
# the total mini-swe-agent writes itself is 0.0.
MINI_SWE_TRAJECTORY = {
    "info": {"model_stats": {"instance_cost": 0.0}},
    "messages": [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "assistant", "extra": {"response": {"usage": {"cost": 0.05}}}},
        {"role": "user", "content": "<output>ok</output>"},
        {"role": "assistant", "extra": {"response": {"usage": {"cost": 0.06328312}}}},
    ],
}


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        # Includes calls missing from the trace; takes precedence over the span sum (0.031).
        (1.02270488, 1.02270488),
        # 0.0 is a report; it does not fall through to the span sum.
        (0.0, 0.0),
        # The span sum is used only when there is no report.
        (None, 0.031),
    ],
)
def test_settling_prices_each_trial_from_its_reported_cost_before_the_spans(
    monkeypatch, reported, expected
):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []
    artifacts = {
        f"{TRIAL_DIR}/result.json": _trial_result(reported),
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, reads), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        id = queued_run(client.app, resolved=0, done=0)

        assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(expected)
    # Trials with neither report nor spans have no key; this trial is not in the progress, so it has
    # no trace key. Filling 0 would make a trial that ran for free.
    assert SECOND_TRIAL_DIR not in costs
    # Trials only in the progress, not the aggregate, have no artifacts opened, so the span sum
    # stays.
    assert costs[RUNNING_TRIAL] == pytest.approx(0.07)
    # The trajectory file is opened only for mini-swe-agent runs.
    assert not [path for path in reads if path.endswith("mini-swe-agent.trajectory.json")]


def test_settling_a_priced_run_takes_the_span_cost_before_the_reported_one(monkeypatch):
    """A run where the Job pod plugin rewrote span costs with gateway prices (`priced_spans`).
    Reported values are what the agent priced with its own price list (claude-code $0.544, $0.128 at
    gateway prices), so span sums come first. Trials without spans fall back to reported values.

    When every trial has a value, the run cost is their sum too, so the reported run cost and
    per-problem costs do not diverge."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        f"{TRIAL_DIR}/result.json": _trial_result(0.544),
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(0.02),
    }

    app = _app(_trial_artifacts_gcs(artifacts, reads), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "claude-code")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(0.031)
    assert costs[SECOND_TRIAL_DIR] == pytest.approx(0.02)
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))


def test_settling_an_automationbench_parity_run_sums_its_trial_span_costs(monkeypatch):
    """That agent prices only from its own price list, so `cost_usd` comes empty for gateway models.
    Tokens are reported, so the run total would follow that source and freeze at $0.00. With
    `span_cost_first` true, the sum of per-problem span costs becomes the run total."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        # Tokens without cost, like the job aggregate of a local trial.
        "result.json": {
            "stats": {
                "n_errored_trials": 0,
                "evals": {
                    EVAL_KEY: {
                        "reward_stats": {"reward": {"1.0": [TRIAL_DIR]}},
                        "exception_stats": {},
                    }
                },
                "n_input_tokens": 210092,
                "n_output_tokens": 10055,
                "n_cache_tokens": 192896,
                "cost_usd": None,
            }
        },
        f"{TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "automationbench-parity-agent")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(0.031)
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))
    assert body["cost_usd"] > 0


def test_settling_an_automationbench_parity_run_with_a_cut_trial_still_sums_the_rest(monkeypatch):
    """Trials cut off by a timeout cannot write a trajectory, so they have neither spans nor
    reports. If the run total stayed at the reported source's 0, the other trials' costs would
    vanish too. When the reported run cost is 0, the per-problem sum is closer."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        "result.json": {
            "stats": {
                "n_errored_trials": 0,
                "evals": {
                    EVAL_KEY: {
                        "reward_stats": {"reward": {"1.0": [TRIAL_DIR], "0.0": [SECOND_TRIAL_DIR]}},
                        "exception_stats": {},
                    }
                },
                "n_input_tokens": 210092,
                "n_output_tokens": 10055,
                "cost_usd": None,
            }
        },
        f"{TRIAL_DIR}/result.json": _trial_result(None),
        # The cut-off trial. It is not in the progress, so it has no trace key either.
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "automationbench-parity-agent")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert SECOND_TRIAL_DIR not in costs
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))
    assert body["cost_usd"] > 0


@pytest.mark.parametrize("runtime", ["browsecomp-plus-parity-agent", "terminus-2", "openhands"])
def test_settling_a_run_without_a_reported_cost_sums_its_trial_costs(monkeypatch, runtime):
    """A run where a runtime with `span_cost_first` false reported no cost. Only tokens are
    reported, so `_apply_usage` writes the run cost as 0 while per-problem costs fill from span
    sums. The run total must be the per-problem sum so the two do not diverge. Seen as a runtime
    registered without a repo; the rule does not depend on the runtime."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        "result.json": {
            "stats": {
                "n_errored_trials": 0,
                "evals": {
                    EVAL_KEY: {
                        "reward_stats": {"reward": {"1.0": [TRIAL_DIR]}},
                        "exception_stats": {},
                    }
                },
                "n_input_tokens": 210092,
                "n_output_tokens": 10055,
                "n_cache_tokens": 192896,
                "cost_usd": None,
            }
        },
        f"{TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, runtime)
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(0.031)
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))
    assert body["cost_usd"] > 0


def test_settling_a_run_keeps_a_reported_run_cost_above_zero(monkeypatch):
    """A runtime with `span_cost_first` false keeps a non-zero reported run cost, even when the
    per-problem sum is larger. Span sums may miss calls not in spans.

    The finished trial reports 0.5, and the span sum 0.07 of the trial running in the progress
    (`RUNNING_TRIAL`) adds to per-problem costs."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        f"{TRIAL_DIR}/result.json": _trial_result(0.5),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "terminus-2")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(0.5)
    assert sum(costs.values()) > body["cost_usd"] > 0


def test_settling_a_run_keeps_a_trials_reported_zero_cost(monkeypatch):
    """A run whose trial reported cost 0.0 keeps the run cost 0 when `span_cost_first` is false.
    0.0 is a report, so it does not meet the condition for overriding with the per-problem sum (no
    trial reported cost).

    The job aggregate's finished trial is the one reporting 0.0. The span sum 0.07 of the trial
    running in the progress (`RUNNING_TRIAL`) is in per-problem costs, so overriding would make the
    run cost 0.07."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        "result.json": {
            "stats": {
                "n_errored_trials": 0,
                "evals": {
                    EVAL_KEY: {
                        "reward_stats": {"reward": {"1.0": [TRIAL_DIR]}},
                        "exception_stats": {},
                    }
                },
                "n_input_tokens": 35309,
                "n_output_tokens": 2243,
                "cost_usd": 0.0,
            }
        },
        f"{TRIAL_DIR}/result.json": _trial_result(0.0),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "terminus-2")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == 0.0
    assert sum(costs.values()) > 0
    assert body["cost_usd"] == 0


def test_settling_a_priced_run_keeps_the_reported_run_cost_when_a_trial_has_no_cost(monkeypatch):
    """With trials of unknown value, the per-problem sum is lower than real; then the reported run
    cost is used.

    The reported run cost is the sum of values picked per trial (`_per_trial_usage`). In both trials
    reported values counted more than spans, adding 0.544 and an empty value.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        f"{TRIAL_DIR}/result.json": _trial_result(0.544),
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "claude-code")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()

    assert body["cost_usd"] == pytest.approx(0.544)


def test_settling_a_priced_run_keeps_the_reported_cost_first_where_spans_miss_calls(monkeypatch):
    """`terminus-2` has no span for the last call cut off by a timeout. Using span sums rewritten
    with prices first would freeze the cost without that call's share, so that runtime puts
    reported values first even with prices (`Runtime.span_cost_first`)."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        f"{TRIAL_DIR}/result.json": _trial_result(1.02270488),
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(None),
    }

    app = _app(_trial_artifacts_gcs(artifacts, []), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "terminus-2")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        client.get(f"/api/runs/{id}")
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(1.02270488)


ROUTER = "litellm/router-lab/router-length"


def _served_line(span_id, served, cost, tokens_in, tokens_out):
    """One `llm` span line with the serving model (`priced` in `harbor/spans.py`). With served
    None it matches lines from before this change."""
    row = json.loads(_llm_line(SESSION_ID, span_id, cost, tokens_in, tokens_out))
    attrs = json.loads(row["attrs"]) | ({} if served is None else {"served_model": served})
    return json.dumps(row | {"attrs": json.dumps(attrs)})


def _settle_terminus_2(monkeypatch, model: str, lines: list[str]) -> tuple[dict, Run]:
    """Finalize one terminus-2 run and return the response and row. Only the first trial has spans;
    both trials report tokens 35309/2243, and the first trial reports cost 0.0."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    artifacts = {
        "progress.json": PROGRESS | {"priced_spans": True},
        f"{TRIAL_DIR}/result.json": _trial_result(0.0),
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(None),
    }
    trace = _trace_handler_of({SESSION_ID: "\n".join(lines) + "\n"})

    async def _read(app, id) -> Run:
        async with app.state.session_factory() as session:
            return await session.get(Run, UUID(id))

    with TestClient(_app(_trial_artifacts_gcs(artifacts, []), trace_handler=trace)) as client:
        agent = builtin_agent(client, "terminus-2")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]), model=model)
        body = client.get(f"/api/runs/{id}").json()
        row = asyncio.run(_read(client.app, id))
    return body, row


def test_settling_a_router_run_records_each_trials_call_order(monkeypatch):
    """Finalization records serving model segments in span start order; trials without spans have
    no key."""

    def _at(span_id, served, start):
        return json.dumps(
            json.loads(_served_line(span_id, served, 0.001, 10, 1)) | {"start": start}
        )

    _, row = _settle_terminus_2(
        monkeypatch,
        ROUTER,
        [
            _at("llm00003", "router-lab/slimwise-p0", 1786366930.0),
            _at("llm00001", "router-lab/slimwise-p0", 1786366910.0),
            _at("llm00002", "router-lab/slimwise-p50", 1786366920.0),
        ],
    )

    assert row.trial_model_order == {
        TRIAL_DIR: [
            {"model": "router-lab/slimwise-p0", "llm_calls": 1},
            {"model": "router-lab/slimwise-p50", "llm_calls": 1},
            {"model": "router-lab/slimwise-p0", "llm_calls": 1},
        ]
    }


def test_settling_a_router_run_prices_each_call_by_the_model_that_served_it(monkeypatch):
    """Trials that chose a router cost the span sum priced per call at the serving model's price.
    The reported value is 0.0, priced by the requested router name.

    Tokens are kept per model, and shares not in spans go in the None slot, not in any model. For
    both trial and run, the slots sum to the tokens."""
    body, row = _settle_terminus_2(
        monkeypatch,
        ROUTER,
        [
            _served_line("llm00001", "router-lab/slimwise-p0", 0.002, 20000, 1000),
            _served_line("llm00002", "router-lab/slimwise-p50", 0.001, 10000, 500),
        ],
    )

    assert row.trial_costs[TRIAL_DIR] == pytest.approx(0.003)
    assert body["cost_usd"] == pytest.approx(0.003)
    trial = {item["model"]: item for item in row.trial_model_usage[TRIAL_DIR]}
    assert trial["router-lab/slimwise-p0"]["tokens_input"] == 20000
    assert trial["router-lab/slimwise-p50"]["tokens_output"] == 500
    assert (trial[None]["tokens_input"], trial[None]["tokens_output"]) == (5309, 743)
    assert trial[None]["cost_usd"] is None
    for name in (TRIAL_DIR, SECOND_TRIAL_DIR):
        rows = row.trial_model_usage[name]
        assert sum(item["tokens_input"] for item in rows) == 35309
        assert sum(item["tokens_output"] for item in rows) == 2243
    assert [item["model"] for item in row.model_usage] == [
        "router-lab/slimwise-p0",
        "router-lab/slimwise-p50",
        None,
    ]
    assert sum(item["tokens_input"] for item in row.model_usage) == body["tokens_input"]
    assert sum(item["tokens_output"] for item in row.model_usage) == body["tokens_output"]
    # Calls per model are counted as `llm` spans; shares not in spans have unknown call counts.
    assert [(item["model"], item["llm_calls"]) for item in body["model_usage"]] == [
        ("router-lab/slimwise-p0", 1),
        ("router-lab/slimwise-p50", 1),
        (None, None),
    ]


@pytest.mark.parametrize(("cached", "rest"), [(None, None), (300, None)])
def test_a_trials_unrecorded_share_never_goes_below_zero(cached, rest):
    """Picking is by input plus output, so a picked report may count less than spans on the cache
    axis. Axes the report does not know get no remainder, and axes smaller than spans get 0."""
    chosen = {"tokens_input": 1000, "tokens_output": 100, "tokens_cached": cached}
    models = {
        "lab/slimwise-p0": {"tokens_input": 600, "tokens_output": 60, "tokens_cached": 300},
        "lab/slimwise-p50": {"tokens_input": 300, "tokens_output": 30, "tokens_cached": 100},
    }

    rows = {row["model"]: row for row in runs_service._trial_model_usage(chosen, models)}

    assert (rows[None]["tokens_input"], rows[None]["tokens_output"]) == (100, 10)
    assert rows[None]["tokens_cached"] is rest
    assert rows["lab/slimwise-p0"]["tokens_cached"] == 300


def test_settling_a_run_served_by_its_own_model_keeps_its_tokens_and_cost(monkeypatch):
    """Spans of non-router models record the run model as the serving model. Tokens and cost match
    lines from before the serving model was recorded (served None)."""
    model = "litellm/example/glm-53-flash-slimwise"

    def settle(served):
        return _settle_terminus_2(
            monkeypatch,
            model,
            [
                _served_line("llm00001", served, 0.002, 20000, 1000),
                _served_line("llm00002", served, 0.001, 10000, 500),
            ],
        )

    before_body, before = settle(None)
    after_body, after = settle("example/glm-53-flash-slimwise")

    axes = ("tokens_input", "tokens_output", "tokens_cached", "cost_usd")
    assert {axis: after_body[axis] for axis in axes} == {axis: before_body[axis] for axis in axes}
    assert after.trial_costs == before.trial_costs
    # terminus-2 puts reported cost first (`Runtime.span_cost_first`).
    assert after.trial_costs[TRIAL_DIR] == 0.0
    assert [item["model"] for item in after.model_usage] == ["example/glm-53-flash-slimwise", None]
    assert [item["model"] for item in before.model_usage] == [None]


def test_settling_a_mini_swe_agent_run_prices_each_trial_from_its_gateway_costs(monkeypatch):
    """mini-swe-agent records the cost of gateway models as 0.0; the amount is only in the
    trajectory file.

    The run's `cost_usd` is the per-problem sum too. The job aggregate adds that 0.0, so keeping it
    would fix only per-problem costs and leave the run total at $0.00.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []
    artifacts = {
        f"{TRIAL_DIR}/result.json": _trial_result(0.0),
        f"{TRIAL_DIR}/agent/mini-swe-agent.trajectory.json": MINI_SWE_TRAJECTORY,
        # Trials without a trajectory file fall through to `agent_result.cost_usd`.
        f"{SECOND_TRIAL_DIR}/result.json": _trial_result(0.0),
    }

    app = _app(_trial_artifacts_gcs(artifacts, reads), trace_handler=_PRICED_TRACE)
    with TestClient(app) as client:
        agent = builtin_agent(client, "mini-swe-agent")
        id = queued_run(client.app, resolved=0, done=0, agent_id=UUID(agent["id"]))

        body = client.get(f"/api/runs/{id}").json()
        costs = _stored_trial_costs(client.app, id)

    assert body["status"] == "completed"
    assert costs[TRIAL_DIR] == pytest.approx(0.11328312)
    assert costs[SECOND_TRIAL_DIR] == 0.0
    assert costs[RUNNING_TRIAL] == pytest.approx(0.07)
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))
    # Opened once per trial per finalization, the same read as the result.json `_trial_counts`
    # uses.
    for trial in (TRIAL_DIR, SECOND_TRIAL_DIR):
        for name in ("result.json", "agent/mini-swe-agent.trajectory.json"):
            assert reads.count(_object_path(f"{trial}/{name}")) == 1


def test_settling_leaves_the_cost_empty_for_a_trial_whose_result_could_not_be_read(
    monkeypatch, caplog
):
    """Unreadable differs from missing. Falling through to the span sum (0.031) would freeze a value
    possibly lower than reported as if real. Leaving it empty shows the trial missing from the map
    as one to recover.

    Missing trials are logged by name. Finalization happens once, so without the log nothing tells
    when or why that blank appeared."""
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.SUCCEEDED)
    reads: list[str] = []
    artifacts = {f"{SECOND_TRIAL_DIR}/result.json": _trial_result(0.5)}
    settled = _trial_artifacts_gcs(artifacts, reads)

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(503, json={"error": {"code": 503}})
        return settled(request)

    # caplog hooks the service logger directly. The app replaces root handlers at startup
    # (configure_logging in core/logging.py), so catching only on root misses this record.
    service_log = logging.getLogger("studio.services.runs")
    service_log.addHandler(caplog.handler)
    try:
        with TestClient(_app(gcs, trace_handler=_PRICED_TRACE)) as client:
            id = queued_run(client.app, resolved=0, done=0)

            assert client.get(f"/api/runs/{id}").json()["status"] == "completed"
            costs = _stored_trial_costs(client.app, id)
    finally:
        service_log.removeHandler(caplog.handler)

    assert TRIAL_DIR not in costs
    # Values of read trials remain.
    assert costs[SECOND_TRIAL_DIR] == 0.5
    lines = [record.getMessage() for record in caplog.records]
    warned = [line for line in lines if "trial costs" in line]
    assert len(warned) == 1
    assert f"{TRIAL_DIR}: GCSError" in warned[0]
    assert SECOND_TRIAL_DIR not in warned[0]


def test_settling_opens_only_a_few_mini_swe_agent_trajectories_at_once(monkeypatch):
    """A trajectory file reached 15.7MiB. Opening one per trial at once would exceed pod memory
    (512Mi) in a single finalization of 190 trials."""
    live = peak = 0

    async def slow_read(_gcs, _run, _name):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.01)
        live -= 1
        return json.dumps(MINI_SWE_TRAJECTORY)

    monkeypatch.setattr(runs_service, "_read_artifact_streamed", slow_read)
    names = [f"task-{index}__abcdefg" for index in range(20)]

    costs = asyncio.run(runs_service._gateway_costs(None, Run(**FINISHED_RUN), names))

    assert costs == [pytest.approx(0.11328312)] * len(names)
    assert peak == runs_service.TRAJECTORY_READS


def test_settling_opens_only_a_few_trial_results_at_once(monkeypatch):
    """Reading all result files of an 830-trial run at once made nearly all of them GCSError on
    every finalization."""
    live = peak = 0

    async def slow_read(_gcs, _run, name):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.01)
        live -= 1
        return name

    monkeypatch.setattr(runs_service, "_read_artifact", slow_read)
    names = [f"task-{index}__abcdefg" for index in range(40)]

    read = asyncio.run(runs_service._read_trials(None, Run(**FINISHED_RUN), names, "result.json"))

    # The order must match the names so the caller can pair trials.
    assert read == [f"{name}/result.json" for name in names]
    assert peak == runs_service.TRIAL_RESULT_READS


def test_failure_judging_opens_only_a_few_trials_at_once(monkeypatch):
    """Failure classification also reads the same result file per trial; unbatched it would pile up
    like finalization."""
    live = peak = 0

    async def slow_trial(_gcs, _run, _name):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.01)
        live -= 1
        raise runs_service.NotFound("gone")

    names = [f"task-{index}__abcdefg" for index in range(40)]
    trials = [SimpleNamespace(trial=name, phase="done", reward=0.0) for name in names]

    async def progress(_gcs, _run):
        return SimpleNamespace(trials=trials)

    monkeypatch.setattr(runs_service, "finished_trial", slow_trial)
    monkeypatch.setattr(runs_service, "run_progress", progress)
    monkeypatch.setattr(runs_service, "_passed", lambda _trial: False)

    asyncio.run(runs_service._judge_failures(None, Run(**FINISHED_RUN), gcs=None))

    assert peak == runs_service.TRIAL_RESULT_READS


def _stopped_gcs(artifacts: dict[str, dict], reads: list[str]):
    """Adds finished trials' artifacts to `_only_progress_gcs`, recording request paths in reads.

    The progress plugin uploads finished trials' directories in the END hook (`_record` in
    `harbor/plugins/progress.py`), so at a stop those artifacts exist even without a job aggregate.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        reads.append(request.url.path)
        for name, body in artifacts.items():
            if request.url.path == _object_path(name):
                return httpx.Response(200, json=body)
        return _only_progress_gcs(request)

    return handler


def test_stopping_a_run_prices_finished_trials_from_their_reported_cost(monkeypatch):
    """Stopping picks in the same order as a normal end. Writing only the span sum (0.031) would
    make the value the problem detail follows lower by the calls missing from the trace."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    reads: list[str] = []
    artifacts = {f"{TRIAL_DIR}/result.json": _trial_result(1.02270488)}

    with TestClient(_app(_stopped_gcs(artifacts, reads), trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        assert client.post(f"/api/runs/{id}/stop").status_code == 200
        costs = _stored_trial_costs(client.app, id)
        detail = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert costs[TRIAL_DIR] == pytest.approx(1.02270488)
    assert detail.json()["cost_usd"] == pytest.approx(1.02270488)
    # The trial still running has no artifacts, so it is not opened and its span sum stays.
    assert costs[RUNNING_TRIAL] == pytest.approx(0.07)
    assert _object_path(f"{RUNNING_TRIAL}/result.json") not in reads


def test_stopping_takes_the_finished_span_total_when_a_trial_reported_no_usage(monkeypatch):
    """Stopping follows the same rule: only finished trials' span sums are used, not running
    trials' shares."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    artifacts = {f"{TRIAL_DIR}/result.json": _SILENT_TRIAL}

    with TestClient(_app(_stopped_gcs(artifacts, []), trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None)

        assert client.post(f"/api/runs/{id}/stop").status_code == 200
        body = client.get(f"/api/runs/{id}").json()

    # One trace of the finished trial. The progress usage (318000, 24000, None, 0.42) is not used.
    usage = (body["tokens_input"], body["tokens_output"], body["tokens_cached"])
    assert usage == (12000, 800, 4000)
    assert body["cost_usd"] == pytest.approx(0.031)
    # Reasoning tokens come from the same source; the running trial's 300 is not added.
    assert body["tokens_reasoning"] == 1500


def test_stopping_a_mini_swe_agent_run_sums_the_gateway_costs(monkeypatch):
    """A stopped mini-swe-agent run also has `cost_usd` as the per-problem sum. The progress usage
    mixes in the 0.0 mini-swe-agent wrote, summed by harbor."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    reads: list[str] = []
    artifacts = {
        f"{TRIAL_DIR}/result.json": _trial_result(0.0),
        f"{TRIAL_DIR}/agent/mini-swe-agent.trajectory.json": MINI_SWE_TRAJECTORY,
    }

    with TestClient(_app(_stopped_gcs(artifacts, reads), trace_handler=_PRICED_TRACE)) as client:
        agent = builtin_agent(client, "mini-swe-agent")
        id = insert_run(
            client.app, status=RunStatus.RUNNING, finished_at=None, agent_id=UUID(agent["id"])
        )

        body = client.post(f"/api/runs/{id}/stop").json()
        costs = _stored_trial_costs(client.app, id)

    assert costs[TRIAL_DIR] == pytest.approx(0.11328312)
    assert body["cost_usd"] == pytest.approx(sum(costs.values()))
    trajectory = "agent/mini-swe-agent.trajectory.json"
    assert reads.count(_object_path(f"{TRIAL_DIR}/{trajectory}")) == 1
    assert _object_path(f"{RUNNING_TRIAL}/{trajectory}") not in reads


def test_problem_takes_the_cost_the_run_recorded_for_the_trial():
    """Problem detail and problem list give the same value; the artifact's `cost_usd` is 0.0
    (TRIAL_RESULT)."""
    with TestClient(_app()) as client:
        id = insert_run(client.app, trial_costs={TRIAL_DIR: 0.11328312})

        body = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert body.json()["cost_usd"] == pytest.approx(0.11328312)


@pytest.mark.parametrize("recorded", [{}, {SECOND_TRIAL_DIR: 0.1}])
def test_problem_keeps_the_reported_cost_when_the_run_recorded_none_for_the_trial(recorded):
    """Stopping writes the map from spans only, so the map may be empty or miss some trials' keys.
    Following a missing key as blank would blank the problem detail even with a value in the
    artifacts."""

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path(f"{TRIAL_DIR}/result.json"):
            return httpx.Response(200, json=_trial_result(0.42))
        return _gcs_handler(request)

    with TestClient(_app(gcs)) as client:
        id = insert_run(client.app, trial_costs=recorded)

        body = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert body.json()["cost_usd"] == pytest.approx(0.42)


def test_a_settled_run_takes_the_span_sums_when_the_progress_usage_is_empty(monkeypatch):
    """Some runs upload progress with all four axes empty; then the source switch must go to spans.

    Some real `progress.json` files have all four `usage` axes null. If the publisher sent 0,
    the switch would always read "reported" and this path would die, so that case is pinned here.
    """
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-under-test"))
    empty = {key: None for key in PROGRESS["usage"]}

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=PROGRESS | {"usage": empty})
        return httpx.Response(404, json={"error": {"code": 404}})

    with TestClient(_app(gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(
            client.app, status=RunStatus.RUNNING, finished_at=None, done=0, resolved=0, cost_usd=0
        )

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "failed"
    # The sum of this run's two traces.
    assert (body["tokens_input"], body["tokens_output"]) == (33400, 3400)
    assert body["cost_usd"] == pytest.approx(0.101)
    assert body["tokens_reasoning"] == 1800


def test_a_settled_run_keeps_a_reported_zero_instead_of_the_span_sums(monkeypatch):
    """0 is a report. Not using anything is also a fact that source stated, so spans do not override
    it."""
    stub_bench_get(monkeypatch, raises=NotFound("no such run: ap-under-test"))
    zeroed = {"tokens_input": 0, "tokens_output": 0, "tokens_cached": 0, "cost_usd": 0}

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=PROGRESS | {"usage": zeroed})
        return httpx.Response(404, json={"error": {"code": 404}})

    with TestClient(_app(gcs, trace_handler=_PRICED_TRACE)) as client:
        id = insert_run(
            client.app, status=RunStatus.RUNNING, finished_at=None, done=0, resolved=0, cost_usd=0
        )

        body = client.get(f"/api/runs/{id}").json()

    assert (body["tokens_input"], body["cost_usd"]) == (0, 0)
    # Only reasoning tokens have no slot in the aggregate, so they always come from spans.
    assert body["tokens_reasoning"] == 1800


def test_stop_records_the_trials_that_finished_before_the_stop(monkeypatch):
    """Records the stopped run's pass count on the row.

    `sync_status` sends end states back on its first line, so the stop is the only chance to fill
    this value. Left empty, Score and heatmap would be 0 / 0 while the problem list has three rows.
    """
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_only_progress_gcs)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "stopped"
    # Only trials that reached grading are the denominator; one of the two in the progress is still
    # running and not counted.
    assert body["done"] == 1
    assert body["resolved"] == 1
    # Cost and tokens are kept too; left empty, stopping would lose metrics and the money spent so
    # far could not be checked.
    assert body["cost_usd"] == 0.42
    assert body["tokens_input"] == 318000
    assert body["tokens_output"] == 24000
    # Unreported axes are not folded to 0; a slot the adapter left empty differs from 0.
    assert body["tokens_cached"] is None


def test_stop_records_the_reward_sum_of_a_run_scored_by_its_mean_reward(monkeypatch):
    """Datasets scored by mean record the reward sum instead of the pass count as the Score
    numerator."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    scored = {
        **PROGRESS,
        "trials": [
            {"task": "a", "trial": "a__1", "phase": "done", "reward": 0.4, "exception": False},
            {"task": "b", "trial": "b__1", "phase": "done", "reward": 0.25, "exception": False},
            {"task": "c", "trial": "c__1", "phase": "agent"},
        ],
    }

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=scored)
        return httpx.Response(404)

    with TestClient(_app(gcs)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            benchmark="reviewbench",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        body = client.post(f"/api/runs/{id}/stop").json()

    # Only the two that reached grading count; both are below 1, so the pass count is 0.
    assert (body["done"], body["resolved"]) == (2, 0)
    assert body["reward_sum"] == pytest.approx(0.65)


def test_stop_counts_the_best_trial_of_a_task_in_the_reward_sum(monkeypatch):
    """Finalizing by a stop also adds the highest reward per task, as finalizing by job aggregate
    does.

    If the two paths' rules diverged, the same run's Score would depend on which path ended it.
    """
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    scored = {
        **PROGRESS,
        "trials": [
            {"task": "a", "trial": "a__1", "phase": "done", "reward": 0.4, "exception": False},
            {"task": "a", "trial": "a__2", "phase": "done", "reward": 0.7, "exception": False},
            {"task": "b", "trial": "b__1", "phase": "done", "reward": 0.25, "exception": False},
        ],
    }

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=scored)
        return httpx.Response(404)

    with TestClient(_app(gcs)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            benchmark="reviewbench",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        body = client.post(f"/api/runs/{id}/stop").json()

    # The denominator is the task count too; counting trials would lower Score to 0.95 / 3.
    assert body["done"] == 2
    assert body["reward_sum"] == pytest.approx(0.95)


def test_stop_counts_a_task_once_when_two_of_its_trials_pass(monkeypatch):
    """Mean-score runs finalized by a stop also count passes by task; counting trials would exceed
    done."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    scored = {
        **PROGRESS,
        "trials": [
            {"task": "a", "trial": "a__1", "phase": "done", "reward": 1.0, "exception": False},
            {"task": "a", "trial": "a__2", "phase": "done", "reward": 1.0, "exception": False},
            {"task": "b", "trial": "b__1", "phase": "done", "reward": 0.25, "exception": False},
        ],
    }

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            return httpx.Response(200, json=scored)
        return httpx.Response(404)

    with TestClient(_app(gcs)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            benchmark="reviewbench",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        body = client.post(f"/api/runs/{id}/stop").json()

    assert (body["done"], body["resolved"]) == (2, 1)


def test_stop_leaves_the_reward_sum_empty_for_a_run_scored_by_its_pass_rate(monkeypatch):
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_only_progress_gcs)) as client:
        id = insert_run(
            client.app, run_id="ap-under-test", status=RunStatus.RUNNING, finished_at=None
        )

        body = client.post(f"/api/runs/{id}/stop").json()

    assert body["reward_sum"] is None


def test_stop_reads_progress_again_when_a_read_fails_once(monkeypatch):
    """Stopping reads the progress only once; one transient GCS failure must not freeze the pass
    count empty."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    failed: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json") and not failed:
            failed.append(request.url.path)
            return httpx.Response(503, json={"error": {"code": 503}})
        return _only_progress_gcs(request)

    with TestClient(_app(flaky)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        response = client.post(f"/api/runs/{id}/stop")

    assert failed
    body = response.json()
    assert body["status"] == "stopped"
    assert (body["done"], body["resolved"]) == (1, 1)


def test_stop_gives_up_on_progress_after_every_read_fails(monkeypatch):
    """If GCS keeps failing on rereads, the stop ends with empty metrics after a set number of
    tries. Raising here would leave a run whose Job is already deleted but whose response failed,
    so it cannot be pressed again."""
    stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    reads: list[str] = []

    def down(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            reads.append(request.url.path)
            return httpx.Response(503, json={"error": {"code": 503}})
        return httpx.Response(404)

    with TestClient(_app(down)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
        )

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "stopped"
    assert (body["done"], body["resolved"]) == (0, 0)
    assert len(reads) == runs_service.SETTLE_USAGE_ATTEMPTS


def test_stop_survives_a_progress_object_whose_cost_is_not_a_number(monkeypatch):
    """Malformed progress does not block stopping.

    `Run.cost_usd` is Float NOT NULL, so non-numeric values would raise at DB flush after
    `bench.stop` already ran. The Job would be deleted from the cluster while the response fails,
    leaving a run that can neither be reverted nor stopped again. `_published_progress` swallows
    failures to prevent that.
    """
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    def gcs(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("progress.json"):
            broken = PROGRESS["usage"] | {"cost_usd": "0.42 USD"}
            return httpx.Response(200, json=PROGRESS | {"usage": broken})
        return httpx.Response(404)

    with TestClient(_app(gcs)) as client:
        id = insert_run(
            client.app,
            run_id="ap-under-test",
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
            cost_usd=0,
        )

        response = client.post(f"/api/runs/{id}/stop")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "stopped"
    assert stopped == ["ap-under-test"]
    # Validation is all or nothing: one mismatched axis carries over no metric at all. In exchange
    # the stop itself holds.
    assert (body["done"], body["resolved"], body["cost_usd"]) == (0, 0, 0)
    assert body["tokens_input"] is None


def _trial_dir_only_gcs(request: httpx.Request) -> httpx.Response:
    """GCS of a stopped run: progress and trial directories exist, only the job aggregate is
    missing.

    The plugin uploads each directory at `TrialEvent.END` (`_push_settled` in
    `harbor/plugins/progress.py`), so finished trials' artifacts survive a stop. The job aggregate,
    though, is uploaded only after harbor returns, so a stopped run has none.
    """
    if request.url.path == _object_path("progress.json"):
        return httpx.Response(200, json=PROGRESS)
    if request.url.path == _object_path("result.json"):
        return httpx.Response(404)
    return _gcs_handler(request)


def test_problem_finds_the_trial_through_progress_when_there_is_no_summary():
    # If artifacts are in GCS but a missing name makes them 404, a stopped run's trial detail stays
    # empty forever.
    with TestClient(_app(_trial_dir_only_gcs)) as client:
        id = insert_run(client.app, status=RunStatus.STOPPED, finished_at=None)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/fix-git"})

    assert response.status_code == 200
    assert response.json()["trial_name"] == TRIAL_DIR


def test_show_records_the_progress_when_the_cluster_reports_the_job_failed(monkeypatch):
    """Runs the cluster ended as FAILED also carry the progress over on finalization.

    Of the three finalizing paths (Job FAILED, Job missing, aggregate read), only this one used to
    end with `_finish`. Then done, resolved and cost_usd freeze at 0 while `/results` falls back to
    the progress, showing a Score of 0 with rows in the problem list. A Job ending broken is common.
    """
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.FAILED)

    with TestClient(_app(_only_progress_gcs)) as client:
        id = insert_run(
            client.app,
            status=RunStatus.RUNNING,
            finished_at=None,
            done=0,
            resolved=0,
            cost_usd=0,
        )

        body = client.get(f"/api/runs/{id}").json()

    assert body["status"] == "failed"
    assert (body["done"], body["resolved"]) == (1, 1)
    assert body["cost_usd"] == 0.42


def test_problem_is_404_when_the_summary_exists_without_that_task():
    """With an aggregate present, a task missing from it does not make the progress be read again.

    `entrypoint.sh` uploads after harbor returns and has no trap. Returning means every trial ran,
    so the aggregate in GCS is complete. A task missing from it was therefore not run, and reading
    the progress again gains nothing.
    """
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/problems", params={"task": "terminal-bench/nope"})

    assert response.status_code == 404
    assert response.json()["message"] == runs_service.NO_SUCH_PROBLEM


def _partial_summary_gcs(request: httpx.Request) -> httpx.Response:
    """GCS of a stopped run: an aggregate exists but holds only finished trials.

    harbor rewrites the job aggregate on each trial completion (`_on_trial_completed` in harbor
    0.25.0 `job.py`), and on SIGTERM `entrypoint.sh` uploads the disk state without waiting for
    harbor to return. So a stopped run keeps a partial aggregate.
    """
    if request.url.path == _object_path("result.json"):
        # An aggregate with only the progress's first trial; the second was running at the stop.
        return httpx.Response(200, json=PARTIAL_JOB_RESULT)
    if request.url.path == _object_path("progress.json"):
        return httpx.Response(200, json=PROGRESS)
    return httpx.Response(404)


def test_results_add_the_progress_trials_the_partial_summary_is_missing():
    # Reading only the partial aggregate would drop the trial running at the stop from the list;
    # stopping would mean losing records.
    with TestClient(_app(_partial_summary_gcs)) as client:
        id = insert_run(client.app, status=RunStatus.STOPPED, finished_at=None)

        response = client.get(f"/api/runs/{id}/results")

    assert response.status_code == 200
    body = response.json()
    assert [item["task"] for item in body] == ["terminal-bench/fix-git", "terminal-bench/chem-rf"]
    # For trials in the aggregate, its value is authoritative.
    assert (body[0]["reward"], body[0]["resolved"]) == (1.0, True)
    # Trials only in the progress, not the aggregate, were not graded.
    assert body[1]["reward"] is None
    assert body[1]["resolved"] is False


# Three runtimes fetched from a repo that do not read the agent SDK conventions. They run through
# our adapters but different ones, so job.yaml names, kwargs and env differ from the agent SDK
# runtime.

PACK_REPO = "example-org/agent-pack"


def repo_runtime_agent(client: TestClient, runtime: str, **extra) -> dict:
    """One Agent of a repo-requiring runtime; the seed has only the agent SDK one, so it is made
    here."""
    created = client.post(
        f"/api/experiments/{demo_experiment(client)}/agents",
        json={
            "name": f"{runtime}-baseline",
            "runtime": runtime,
            "repo": PACK_REPO,
            "branch": "main",
            **extra,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def test_post_runs_pi_through_our_adapter_with_the_repo_attached(monkeypatch):
    """pi is inside harbor, but the build is in the registered repo. Called by the upstream name,
    the repo would not reach the task container, and the default pi would run without the user's
    build.

    `entry_file` is not sent; that adapter does not take the argument, so registration rejects
    it."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "pi")

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.pi_package_agent:PiPackageAgent"
    assert calls[0]["agent_source"] == f"https://github.com/{PACK_REPO}.git"
    assert calls[0]["agent_ref"] == COMMIT_SHA
    assert "entry_file" not in (calls[0]["agent_kwargs"] or {})


def test_post_gives_pi_the_whole_window_of_a_gateway_model(monkeypatch):
    """pi summarizes on its own at `contextWindow - reserveTokens`, so subtracting the output share
    before passing it would subtract twice. Official endpoint runs carry the same kwargs, but
    without an address the pi adapter does not write `models.json`, so the value is not read
    (`install` in `harbor/agents/pi_package_agent.py`)."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "pi")
        store_api_key(client.app, "litellm", base_url="https://gw.invalid")

        created = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "litellm/solar-pro4",
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent_kwargs"] == {"context_window": 524288, "max_output_tokens": 65536}


def test_post_runs_deepseek_harness_through_our_adapter_with_the_entry_file(monkeypatch):
    """That adapter uses the same entry point convention as the agent SDK runtime. Diverging rules
    would run the same layout with different entry points per runtime."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "deepseek-harness", entry_file="run.py")

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.deepseek_harness_agent:DeepseekHarnessAgent"
    assert calls[0]["agent_source"] == f"https://github.com/{PACK_REPO}.git"
    assert calls[0]["agent_kwargs"] == {"entry_file": "run.py"}


def test_post_runs_acp_through_our_adapter_and_asks_the_job_pod_for_spans(monkeypatch):
    """The `acp` row runs any ACP agent repo through `AcpRepoAgent`, with the repo, commit and
    entry file attached. harbor writes the trajectory from ACP session updates, so the Job pod
    must convert it, or the Trace tab stays empty."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "acp", entry_file="agent.py")

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.acp_repo_agent:AcpRepoAgent"
    assert calls[0]["agent_source"] == f"https://github.com/{PACK_REPO}.git"
    assert calls[0]["agent_ref"] == COMMIT_SHA
    assert calls[0]["agent_kwargs"] == {"entry_file": "agent.py"}
    assert calls[0]["spans_from_dump"] is True
    assert calls[0]["agent_ref_kind"] == "commit"


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness", "openhands-sdk", "acp"])
def test_post_keeps_the_agent_sdk_conventions_off_the_new_repo_runtimes(monkeypatch, runtime):
    """No `parametrize` runtime reads `AGENT_CONTEXT_SIZE` or `AGENT_TRACE`. The window is not even
    asked upstream; a value with nowhere to go should not slow the submission."""
    monkeypatch.setenv("AGENT_TRACE_URI", "gcs://example-agent-traces/spans")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["trace_uri"] == ""
    assert "AGENT_CONTEXT_SIZE" not in calls[0]["agent_env"]


@pytest.mark.parametrize(
    ("runtime", "version"),
    [
        ("mini-swe-agent", "1.14.0"),
        ("openhands", "0.60.0"),
        ("terminus-2", None),
        ("claude-code", INSTALLED_VERSIONS["claude-code"]),
        ("codex", INSTALLED_VERSIONS["codex"]),
        ("hermes", INSTALLED_VERSIONS["hermes"]),
        ("openclaw", INSTALLED_VERSIONS["openclaw"]),
        ("prime-agent", INSTALLED_VERSIONS["prime-agent"]),
    ],
)
def test_post_asks_the_job_pod_to_make_spans_for_builtin_runtimes(monkeypatch, runtime, version):
    """In these rows the agent sends no spans and harbor leaves an ATIF trajectory. Unless the Job
    pod plugin moves it, the Trace screen is empty. Trials without reported cost (such as those
    running at a stop) also have empty per-problem cost (`_trial_cost`)."""
    calls = stub_bench_start(monkeypatch)
    axis = {"agent_version": version} if version else {}

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                **axis,
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["spans_from_dump"] is True
    # Turning on both paths would duplicate the run's spans.
    assert calls[0]["trace_uri"] == ""


@pytest.mark.parametrize("runtime", ["openhands-sdk", "deepseek-harness"])
def test_post_asks_the_job_pod_to_make_spans_for_repo_written_dumps(monkeypatch, runtime):
    """The prefix is sent even for runtimes whose repo writes the dump.

    Not promising it on screen differs from not moving it (`Runtime.collects_trace`). Turning this
    off would lose spans of repos that kept the contract, and the loss would show only as an empty
    Trace screen.
    """
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["spans_from_dump"] is True
    assert calls[0]["trace_uri"] == ""


def test_post_asks_the_job_pod_to_make_spans_for_pi(monkeypatch):
    """`pi` is also fetched from a repo, but harbor writes the dump.

    The upstream `Pi.run` tees into `agent/pi.txt`, which is the dump, and the adapter does not
    override that command. Turning this off empties the Trace screen. Trials without reported cost
    (such as those running at a stop) also have empty per-problem cost (`_trial_cost`).
    """
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "pi")

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["spans_from_dump"] is True
    # Turning on both paths would duplicate the run's spans.
    assert calls[0]["trace_uri"] == ""


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness", "openhands-sdk"])
def test_post_sends_the_model_key_into_the_task_container_for_new_runtimes(monkeypatch, runtime):
    """`parametrize` runtimes run inside the task container. Without the names in `agents[].env`,
    the process cannot find the key and the run stops at authentication."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert calls[0]["model_keys_in_agent_env"] is True


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness", "openhands-sdk"])
def test_a_run_carries_the_runtime_it_ran_on(monkeypatch, runtime):
    """The screen picks per-runtime guidance by this, the empty trace state for example."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )
        shown = client.get(f"/api/runs/{created.json()['id']}")

    assert created.json()["agent_runtime"] == runtime
    assert shown.json()["agent_runtime"] == runtime


def test_post_runs_openhands_sdk_through_our_adapter_with_the_entry_file(monkeypatch):
    """The upstream `OpenHandsSDK` builds a pinned venv from PyPI and calls its own runner. Called
    by that name, the developer's modified repo would not reach the task container."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, "openhands-sdk", entry_file="run.py")

        created = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.openhands_sdk_agent:OpenHandsSdkAgent"
    assert calls[0]["agent_source"] == f"https://github.com/{PACK_REPO}.git"
    assert calls[0]["agent_kwargs"] == {"entry_file": "run.py"}


def test_post_runs_openhands_through_the_halting_adapter(monkeypatch):
    """Baselines also run through our adapter. The upstream class has no way to stop the agent after
    a timeout, so grading and the agent overlap. The adapter inherits upstream as is and only adds
    stopping, so install and run commands match the published baseline. There is no repo axis, so
    no clone address is given."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "openhands")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.11.0",
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["agent"] == "agents.openhands_agent:OpenHandsAgent"
    assert calls[0]["agent_source"] is None
    # Installed runtimes choose the version per run. Unless that string goes to kwargs, harbor
    # installs the latest every time and there is no basis to compare two runs.
    assert calls[0]["agent_kwargs"]["version"] == "1.11.0"


def test_post_sends_the_model_key_into_the_task_container_for_openhands(monkeypatch):
    """`OpenHands` is installed in the task container, finds the key in that exec environment and
    moves the name to `LLM_API_KEY` itself (`model_connection` in `agents/installed/openhands.py`).
    Without the name in `agents[].env` there is nothing to move."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "openhands")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.11.0",
            },
        )

    assert calls[0]["model_keys_in_agent_env"] is True


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness", "openhands-sdk"])
@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_post_accepts_an_address_less_key_on_a_runtime_that_sends_no_provider(
    monkeypatch, runtime, provider
):
    """The two checks above apply only to runtimes reading the agent SDK conventions. Others send
    neither provider name nor address, so neither a missing address nor the official Anthropic API
    as destination blocks the run.

    `anthropic` is included because the `runtime.agent_sdk_env` gate of that rejection is pinned
    only here. Without the gate, `anthropic` runs of the other 6 runtimes would all be blocked with
    422."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)
        store_api_key(client.app, provider)

        submitted = client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": f"{provider}/some-model",
            },
        )

    assert submitted.status_code == 201, submitted.text
    # The names that runtime reads are built ones; they do not go through the SDK table.
    assert calls[0]["model_env"] == {f"{provider.upper()}_API_KEY": "sk-proxy-0000"}


@pytest.mark.parametrize(
    ("runtime", "model_env"),
    [
        ("pi", {"PI_API_KEY": "sk-proxy-0000", "PI_BASE_URL": "https://gateway.invalid/v1"}),
        (
            "deepseek-harness",
            {
                "DEEPSEEK_API_KEY": "sk-proxy-0000",
                "DEEPSEEK_BASE_URL": "https://gateway.invalid/v1",
            },
        ),
        (
            "openhands-sdk",
            {"LLM_API_KEY": "sk-proxy-0000", "LLM_BASE_URL": "https://gateway.invalid/v1"},
        ),
    ],
)
def test_post_keeps_the_provider_env_off_a_runtime_that_does_not_read_it(
    monkeypatch, runtime, model_env
):
    """These two names are agent SDK repo conventions. Sent to a runtime with no reader, they stay
    in the agent process env unused. The names those runtimes read are set by a separate table.

    Key names split by the same condition, which is why a user-chosen name is planted: planting
    `litellm` would make the built name and the SDK table value both `LITELLM_API_KEY`, so the two
    branches could not be told apart. If the branch widened wrongly, these runtimes' keys would go
    under SDK table names that nobody reads."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)
        store_api_key(client.app, "vllm", base_url="https://gateway.invalid")

        client.post(
            "/api/runs",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "vllm/solar-pro4",
            },
        )

    assert calls[0]["agent_provider"] == ""
    assert calls[0]["api_base"] == ""
    assert calls[0]["model_env"] == model_env


# A self-hosted gateway model. The provider name is user-chosen, so it is in neither harbor's
# provider table nor litellm's provider list.
GATEWAY_MODEL = "litellm/solar-pro4"

# Runtimes registered without a repo, and the value the version-choosing ones receive. Submissions
# differ in shape along this axis, so gateway submissions cannot be written as one row.
BUILTIN_VERSIONS = {
    "mini-swe-agent": "1.14.0",
    "openhands": "0.60.0",
    "terminus-2": None,
    "automationbench-parity-agent": None,
    "claude-code": "2.1.3",
    "codex": "0.46.0",
    "hermes": "v2026.9.1",
    "openclaw": "2026.8.1",
    "prime-agent": "0.9.8",
}


def gateway_run(client: TestClient, runtime: str) -> httpx.Response:
    """Create an Agent of that runtime and submit one run with the gateway model."""
    store_api_key(client.app, "litellm", base_url="https://gateway.invalid")
    if runtime in BUILTIN_VERSIONS:
        agent = builtin_agent(client, runtime)
        version = BUILTIN_VERSIONS[runtime]
        body = {**BUILTIN_START, **({"agent_version": version} if version else {})}
    else:
        agent = repo_runtime_agent(client, runtime)
        body = dict(START)

    submitted = client.post(
        "/api/runs",
        json={
            **body,
            "agent_id": agent["id"],
            "experiment_id": agent["experiment_id"],
            "model": GATEWAY_MODEL,
        },
    )
    assert submitted.status_code == 201, submitted.text
    return submitted


@pytest.mark.parametrize(
    ("runtime", "key_env", "url_env"),
    [
        ("openhands", "LLM_API_KEY", "LLM_BASE_URL"),
        ("openhands-sdk", "LLM_API_KEY", "LLM_BASE_URL"),
        ("mini-swe-agent", "OPENAI_API_KEY", "OPENAI_BASE_URL"),
        ("deepseek-harness", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"),
        ("terminus-2", "LITELLM_PROXY_API_KEY", "LITELLM_PROXY_API_BASE"),
        ("automationbench-parity-agent", "LITELLM_PROXY_API_KEY", "LITELLM_PROXY_API_BASE"),
        ("pi", "PI_API_KEY", "PI_BASE_URL"),
        ("prime-agent", "PRIME_AGENT_API_KEY", "PRIME_AGENT_BASE_URL"),
        ("acp", "AGENT_API_KEY", "AGENT_BASE_URL"),
    ],
)
def test_post_names_the_key_and_the_address_the_way_that_runtime_reads_them(
    monkeypatch, runtime, key_env, url_env
):
    """Building the name from the slug gives, for a user-chosen provider, a name in no table, and
    the value only reaches the Secret, read by nobody. The address had no channel at all.

    Names differ per runtime because we do not decide them. Which name is actually read depends on
    whether `resolve_model_connection` in harbor 0.25.0 `agents/agent_auth_resolution.py` leaves it
    in the exec environment."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, runtime)

    assert calls[0]["model_env"] == {
        key_env: "sk-proxy-0000",
        # The stored value has no `/v1`; the address the agent calls must have it.
        url_env: "https://gateway.invalid/v1",
    }


@pytest.mark.parametrize(
    ("runtime", "model", "model_env"),
    [
        # With an address, the whole model string goes into `ANTHROPIC_MODEL` and the SDK appends
        # `/v1/messages` to the base. Keeping the slug would call `litellm/solar-pro4` on the
        # gateway, and adding `/v1` would put the path in twice.
        (
            "claude-code",
            "solar-pro4",
            {
                "ANTHROPIC_API_KEY": "sk-proxy-0000",
                "ANTHROPIC_BASE_URL": "https://gateway.invalid",
            },
        ),
        # The adapter passes only what follows the last `/` as `--model`, so there is no prefix to
        # change.
        (
            "codex",
            GATEWAY_MODEL,
            {"OPENAI_API_KEY": "sk-proxy-0000", "OPENAI_BASE_URL": "https://gateway.invalid/v1"},
        ),
        # Only an `openai` prefix makes it read `OPENAI_*`. Otherwise `hermes` looks for an
        # OpenRouter key and `openclaw` raises `ValueError` before starting.
        (
            "hermes",
            "openai/solar-pro4",
            {"OPENAI_API_KEY": "sk-proxy-0000", "OPENAI_BASE_URL": "https://gateway.invalid/v1"},
        ),
        (
            "openclaw",
            "openai/solar-pro4",
            {"OPENAI_API_KEY": "sk-proxy-0000", "OPENAI_BASE_URL": "https://gateway.invalid/v1"},
        ),
    ],
)
def test_post_sends_a_gateway_model_in_the_shape_that_builtin_agent_reads(
    monkeypatch, runtime, model, model_env
):
    """harbor's built-in agents do not know user-chosen gateway names. Unless the model string and
    address are converted to the shape that adapter reads, the submission passes with 201 and the
    trial dies in the Job pod, while history keeps it as submitted."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        submitted = gateway_run(client, runtime)

    assert calls[0]["model"] == model
    assert calls[0]["model_env"] == model_env
    assert submitted.json()["model"] == GATEWAY_MODEL


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_post_leaves_a_provider_the_runner_already_knows_on_its_own_path(monkeypatch, provider):
    """For keys registered with an official endpoint, both harbor and litellm find the destination
    by prefix alone. Converting it to the gateway shape loses both: `anthropic` would go to an
    OpenAI-compatible shim instead of the native Messages API, and with no address `litellm_proxy`
    would fall back to the OpenAI default and send that provider's key there."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        # Registering without an address leaves this value (`upsert_api_key` in
        # `api/api_keys.py`). What is checked here is what a submission given that value sends.
        store_api_key(client.app, provider, base_url=DEFAULT_BASE_URLS[provider])
        agent = builtin_agent(client, "mini-swe-agent")

        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_version": "1.14.0",
                "model": f"{provider}/some-model",
            },
        )

    assert created.status_code == 201, created.text
    assert calls[0]["model"] == f"{provider}/some-model"
    assert calls[0]["model_env"] == {f"{provider.upper()}_API_KEY": "sk-proxy-0000"}


def test_post_reads_a_known_name_with_another_address_as_a_gateway(monkeypatch):
    """Split by address, not name. An `openai` name with another address is not OpenAI, and keeping
    the prefix would make litellm send that key to api.openai.com."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        store_api_key(client.app, "openai", base_url="https://gateway.invalid")
        agent = builtin_agent(client, "terminus-2")

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": "openai/solar-pro4",
            },
        )

    assert calls[0]["model"] == "litellm_proxy/solar-pro4"
    assert calls[0]["model_env"] == {
        "LITELLM_PROXY_API_KEY": "sk-proxy-0000",
        "LITELLM_PROXY_API_BASE": "https://gateway.invalid/v1",
    }


@pytest.mark.parametrize("runtime", ["openhands", "mini-swe-agent", "terminus-2"])
def test_post_leaves_an_openrouter_submission_on_the_names_it_already_runs(monkeypatch, runtime):
    """openrouter is a name the executor resolves by prefix alone, so the built name already fits
    and both sides know the address. Switching to the table's name would break it: sending
    `OPENAI_API_KEY` to `mini-swe-agent` is a name missing from that provider's `api_key_envs`, so
    harbor does not read it and the adapter stops for lack of a key."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, runtime)
        version = BUILTIN_VERSIONS[runtime]
        axis = {"agent_version": version} if version else {}

        client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                **axis,
            },
        )

    assert calls[0]["model_env"] == {"OPENROUTER_API_KEY": DEMO_API_KEY}
    assert calls[0]["model"] == START["model"]
    # Official endpoints are not asked for gateway prices; span costs stay as the agent wrote them.
    assert calls[0]["model_pricing"] is None


@pytest.mark.parametrize(
    "runtime",
    ["openhands", "openhands-sdk", "mini-swe-agent", "terminus-2", "automationbench-parity-agent"],
)
def test_post_sends_a_model_prefix_litellm_can_resolve(monkeypatch, runtime):
    """For these five the model string reaches litellm as is. A user-chosen slug is not in litellm's
    provider list, so no destination is found and it ends with `LLM Provider NOT provided` before
    any HTTP request. This prefix means "send to the given OpenAI-compatible address" there."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, runtime)

    assert calls[0]["model"] == "litellm_proxy/solar-pro4"


def test_post_runs_the_automationbench_parity_agent_with_the_chosen_gateway_model(monkeypatch):
    """A runtime running the official harness that measured the public AutomationBench scores. The
    submission must pass that adapter's import path and the chosen model for the run to use the
    same harness as the public scores. `test_bench.py` checks that these two go into job.yaml's
    `agents[0]`.

    Key names are not written in `agents[].env`. That adapter calls models through litellm inside
    the Job pod, and litellm reads `LITELLM_PROXY_*` from that process's env."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, "automationbench-parity-agent")

    assert calls[0]["agent"] == "agents.automationbench_agent:AutomationBenchAgent"
    assert calls[0]["model"] == "litellm_proxy/solar-pro4"
    assert calls[0]["model_keys_in_agent_env"] is False


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness"])
def test_post_keeps_the_model_prefix_where_something_else_already_handles_it(monkeypatch, runtime):
    """Rows where something ahead of litellm handles the prefix. The `deepseek-harness` adapter
    strips it, `pi` reads it as a harbor slug and passes it as `--provider`, and the agent SDK
    runtime takes the provider separately as `AGENT_PROVIDER`. Changing it here would change what
    those three receive."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, runtime)

    assert calls[0]["model"] == GATEWAY_MODEL


@pytest.mark.parametrize(
    ("prefix", "expected"), [("openai", "openai/solar-pro4"), ("", "solar-pro4")]
)
def test_model_name_puts_the_prefix_the_runtime_reads_in_place_of_the_slug(prefix, expected):
    """Some harbor adapters read the prefix as the provider to find key and address (`openai`), and
    some send the whole model string to the gateway when an address exists (empty prefix). A
    user-chosen slug sent as is would make the former look for another provider's key and the
    latter call a model named `litellm/solar-pro4`."""
    runtime = replace(RUNTIMES["mini-swe-agent"], gateway_model_prefix=prefix)

    assert _model_name(runtime, GATEWAY_MODEL, "litellm", "https://gateway.invalid") == expected


def test_base_url_env_leaves_the_path_to_a_client_that_appends_it_itself():
    """Stored addresses have no `/v1`. Sending `/v1` to a client that appends `/v1/...` itself would
    put the path in twice and 404."""
    runtime = replace(RUNTIMES["mini-swe-agent"], model_base_url_suffix="")

    assert _base_url_env(runtime, "litellm", "https://gateway.invalid/") == {
        "OPENAI_BASE_URL": "https://gateway.invalid"
    }


def test_post_tells_openclaw_the_output_limit_the_gateway_reports(monkeypatch):
    """OpenClaw sets the output limit of unknown models to 8192, so reasoning models spend it all on
    reasoning and give no answer. The gateway knows the limit, and the submission reads it and
    passes it to the adapter."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, "openclaw")

    assert calls[0]["agent_kwargs"] == {
        "version": BUILTIN_VERSIONS["openclaw"],
        "max_output_tokens": "65536",
    }


def test_post_submits_openclaw_without_a_limit_where_the_gateway_has_no_model_info(monkeypatch):
    """The model info path is litellm-only, so other endpoints 404. One observational value does
    not block the submission; it runs with the agent's default limit."""
    calls = stub_bench_start(monkeypatch)

    def not_litellm(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/model/info":
            return httpx.Response(404)
        return _proxy_handler(request)

    with TestClient(_submit_app(proxy_handler=not_litellm)) as client:
        gateway_run(client, "openclaw")

    assert calls[0]["agent_kwargs"] == {"version": BUILTIN_VERSIONS["openclaw"]}


@pytest.mark.parametrize("runtime", ["claude-code", "codex", "hermes", "mini-swe-agent"])
def test_post_does_not_pass_an_output_limit_to_a_runtime_that_does_not_take_it(
    monkeypatch, runtime
):
    """Sending a limit to the adapter of a runtime with no slot for it would have the constructor
    swallow it as an unknown argument."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, runtime)

    assert "max_output_tokens" not in (calls[0]["agent_kwargs"] or {})


@pytest.mark.parametrize(
    "runtime",
    [
        "claude-code",
        "codex",
        "hermes",
        "openclaw",
        "automationbench-parity-agent",
        "mini-swe-agent",
    ],
)
def test_post_hands_the_gateway_prices_to_the_job_that_writes_the_spans(monkeypatch, runtime):
    """Agents either do not know gateway model prices or price with their own list. The Job pod
    plugin rewrites each span's cost with these prices. An empty cache-read price counts as the
    input price."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        gateway_run(client, runtime)

    assert calls[0]["model_pricing"] == {
        "input": 0.000002,
        "output": 0.000008,
        "cache_read": 0.000002,
        "cache_write": 0.0000025,
    }


def _router_gateway(request: httpx.Request) -> httpx.Response:
    """Model info as seen by a router experiment key (trimmed from real data)."""
    assert request.url.path == "/v1/model/info", request.url
    price = {
        "input_cost_per_token": 1.5e-07,
        "output_cost_per_token": 5e-07,
        "cache_read_input_token_cost": 3e-08,
    }
    names = [
        "router-lab/router-length",
        "router-lab/slimwise-p0",
        "router-lab/slimwise-p50",
        "router-lab/slimwise-p0",
        "example/glm-53-flash-slimwise",
    ]
    return httpx.Response(
        200,
        json={"data": [{"model_name": name, "model_info": price} for name in names]},
    )


ROUTER_HOST = "router.example.internal"
ROUTER_PRICE = {
    "input_cost_per_token": 1.5e-07,
    "output_cost_per_token": 5e-07,
    "cache_read_input_token_cost": 3e-08,
}


def _gateway_entry(name: str, backend: str, api_base: str, price: dict | None = None) -> dict:
    """One gateway model info entry; `litellm_params` is the backend that entry calls."""
    return {
        "model_name": name,
        "litellm_params": {"model": f"hosted_vllm/{backend}", "api_base": api_base},
        "model_info": price or ROUTER_PRICE,
    }


def _router_direct_app(calls: list[str], gateway_data: dict[str, list[dict]]):
    """An app where the router has no model info path (404) and the gateway gives different entries
    per key.

    `gateway_data` maps gateway key to the entries that key sees. None instead of entries rejects
    that key (401). Call order is recorded in `calls`."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/model/info", request.url
        if request.url.host == ROUTER_HOST:
            calls.append("router")
            return httpx.Response(404)
        token = request.headers["authorization"].removeprefix("Bearer ")
        calls.append(token)
        if gateway_data[token] is None:
            return httpx.Response(401)
        return httpx.Response(200, json={"data": gateway_data[token]})

    return _submit_app(proxy_handler=handler)


def _store_keys_in_order(app, keys: list[tuple[str, str, str]]) -> None:
    """Register (provider, key, address) in this order, spacing registration times to pin it."""

    async def _store() -> None:
        async with app.state.session_factory() as session:
            base = datetime(2026, 10, 1)
            for index, (provider, api_key, base_url) in enumerate(keys):
                row = await upsert_api_key(
                    session, DEMO_USER.email, provider, api_key=api_key, base_url=base_url
                )
                row.created_at = base + timedelta(minutes=index)
            await session.commit()

    asyncio.run(_store())


def _submit_router_direct(monkeypatch, gateway_data, gateway_keys) -> tuple[list[dict], list[str]]:
    """Submit one terminus-2 run calling the router directly with the `router-lab` key."""
    monkeypatch.setenv("MODEL_GATEWAY_HOST", "gateway.invalid")
    get_settings.cache_clear()
    bench_calls = stub_bench_start(monkeypatch)
    calls: list[str] = []
    with TestClient(_router_direct_app(calls, gateway_data)) as client:
        agent = builtin_agent(client, "terminus-2")
        _store_keys_in_order(
            client.app,
            [
                ("router-lab", "sk-router", f"http://{ROUTER_HOST}:30080/"),
                *((name, token, "https://gateway.invalid") for name, token in gateway_keys),
            ],
        )
        model = "router-lab/router-length"
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "model": model,
            },
        )
    assert created.status_code == 201, created.text
    return bench_calls, calls


def test_post_prices_a_direct_router_run_from_the_gateway_key_that_knows_the_router(monkeypatch):
    """Routers give no prices. The entry is picked by backend address on a gateway that registered
    the same router. If the first gateway key lacks that router, the next key is tried, since each
    key sees different models."""
    router = f"http://{ROUTER_HOST}:30080/v1"
    other = "http://vllm.example.internal:30080/v1"
    gateway_data = {
        "sk-first": [
            _gateway_entry("example/glm-53-flash-slimwise", "glm-53-flash-slimwise", other)
        ],
        "sk-second": [
            _gateway_entry("router-lab/router-length", "router-length", router),
            _gateway_entry("router-lab/slimwise-p0", "slimwise-p0", router),
            _gateway_entry(
                "router-lab/slimwise-p50",
                "slimwise-p50",
                router,
                {"input_cost_per_token": 1e-07, "output_cost_per_token": 4e-07},
            ),
            _gateway_entry("example/glm-53-flash-slimwise", "glm-53-flash-slimwise", other),
        ],
    }

    bench_calls, calls = _submit_router_direct(
        monkeypatch, gateway_data, [("litellm", "sk-first"), ("example", "sk-second")]
    )

    assert calls == ["router", "sk-first", "sk-second"]
    served = bench_calls[0]["served_models"]
    assert served["slimwise-p0"]["model"] == "router-lab/slimwise-p0"
    assert served["slimwise-p50"]["pricing"]["input"] == 1e-07
    # Routers that put the gateway name in responses as is are found by that name too.
    assert served["example/glm-53-flash-slimwise"]["model"] == "example/glm-53-flash-slimwise"
    assert bench_calls[0]["model_pricing"]["input"] == 1.5e-07


def test_post_skips_a_gateway_key_that_fails_and_prices_from_the_next(monkeypatch):
    """Even if the gateway rejects one key, the submission does not stop and tries the next key."""
    router = f"http://{ROUTER_HOST}:30080/v1"
    gateway_data = {
        "sk-first": None,
        "sk-second": [_gateway_entry("router-lab/slimwise-p0", "slimwise-p0", router)],
    }

    bench_calls, calls = _submit_router_direct(
        monkeypatch, gateway_data, [("litellm", "sk-first"), ("example", "sk-second")]
    )

    assert calls == ["router", "sk-first", "sk-second"]
    assert bench_calls[0]["served_models"]["slimwise-p0"]["pricing"]["input"] == 1.5e-07


def test_post_prices_a_backend_model_from_the_first_gateway_entry_that_calls_it(monkeypatch):
    """When two gateway entries call the same backend model, the first one's name and price are
    used, the same rule as `model_infos` using the first of several same-named entries."""
    router = f"http://{ROUTER_HOST}:30080/v1"
    gateway_data = {
        "sk-first": [
            _gateway_entry("router-lab/slimwise-p0", "slimwise-p0", router),
            _gateway_entry(
                "router-lab/slimwise-p0-copy",
                "slimwise-p0",
                router,
                {"input_cost_per_token": 1e-07, "output_cost_per_token": 4e-07},
            ),
        ]
    }

    bench_calls, _ = _submit_router_direct(monkeypatch, gateway_data, [("litellm", "sk-first")])

    served = bench_calls[0]["served_models"]["slimwise-p0"]
    assert served["model"] == "router-lab/slimwise-p0"
    assert served["pricing"]["input"] == 1.5e-07


def test_post_submits_a_direct_router_run_without_prices_and_warns(monkeypatch, caplog):
    """When no gateway key knows the router, it submits without prices and logs it with the
    run_id."""
    other = "http://vllm.example.internal:30080/v1"
    gateway_data = {
        "sk-first": [
            _gateway_entry("example/glm-53-flash-slimwise", "glm-53-flash-slimwise", other)
        ]
    }
    service_log = logging.getLogger("studio.services.runs")
    service_log.addHandler(caplog.handler)
    try:
        bench_calls, _ = _submit_router_direct(monkeypatch, gateway_data, [("litellm", "sk-first")])
    finally:
        service_log.removeHandler(caplog.handler)

    assert bench_calls[0]["model_pricing"] is None
    assert not bench_calls[0]["served_models"]
    warned = [r.getMessage() for r in caplog.records if "no token prices" in r.getMessage()]
    assert len(warned) == 1
    assert f"run_id={bench_calls[0]['run_id']}" in warned[0]


def test_post_leaves_an_openrouter_run_off_the_gateway(monkeypatch):
    """Official endpoints do not ask the gateway for prices, even with a gateway key."""
    monkeypatch.setenv("MODEL_GATEWAY_HOST", "gateway.invalid")
    get_settings.cache_clear()
    bench_calls = stub_bench_start(monkeypatch)

    def gateway(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"asked the gateway for an openrouter run: {request.url}")

    with TestClient(_submit_app(proxy_handler=gateway)) as client:
        agent = builtin_agent(client, "terminus-2")
        _store_keys_in_order(client.app, [("litellm", "sk-first", "https://gateway.invalid")])
        created = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert created.status_code == 201, created.text
    assert bench_calls[0]["model_pricing"] is None
    assert not bench_calls[0]["served_models"]


def test_post_hands_the_job_the_models_a_router_may_serve_with_their_prices(monkeypatch):
    """Routers put the model chosen per call in responses without a prefix. The Job pod finds the
    gateway model with the same prefix and its price by the last segment of the span's model
    name."""
    call = _submit_gateway_run(monkeypatch, "terminus-2", ROUTER, _router_gateway)

    priced = {"input": 1.5e-07, "output": 5e-07, "cache_read": 3e-08, "cache_write": 1.5e-07}
    assert call["served_models"] == {
        "router-length": {"model": "router-lab/router-length", "pricing": priced},
        "slimwise-p0": {"model": "router-lab/slimwise-p0", "pricing": priced},
        "slimwise-p50": {"model": "router-lab/slimwise-p50", "pricing": priced},
    }
    assert call["model_pricing"] == priced


def test_post_keeps_a_zero_price_as_a_price(monkeypatch):
    """Models the gateway priced at 0 count as 0; models without a price have none."""

    def gateway(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/model/info", request.url
        zero = {"input_cost_per_token": 0.0, "output_cost_per_token": 0.0}
        return httpx.Response(
            200,
            json={
                "data": [
                    {"model_name": "example/glm-5.3-flash", "model_info": zero},
                    {"model_name": "example/glm-5.3-flash-b200", "model_info": {}},
                ]
            },
        )

    free = _submit_gateway_run(monkeypatch, "terminus-2", "litellm/example/glm-5.3-flash", gateway)
    unset = _submit_gateway_run(
        monkeypatch, "terminus-2", "litellm/example/glm-5.3-flash-b200", gateway
    )

    axes = ("input", "output", "cache_read", "cache_write")
    assert free["model_pricing"] == dict.fromkeys(axes, 0.0)
    assert unset["model_pricing"] is None
    assert unset["served_models"]["glm-5.3-flash-b200"]["pricing"] is None


def test_post_hands_no_prices_where_the_gateway_has_no_model_info(monkeypatch):
    """Non-litellm endpoints 404 on that path. Prices are not invented; what the agent wrote
    stays."""
    calls = stub_bench_start(monkeypatch)

    def not_litellm(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/model/info":
            return httpx.Response(404)
        return _proxy_handler(request)

    with TestClient(_submit_app(proxy_handler=not_litellm)) as client:
        gateway_run(client, "mini-swe-agent")

    assert calls[0]["model_pricing"] is None


def test_post_records_the_model_string_the_request_sent(monkeypatch):
    """The prefix kept in history is the name of the key the user chose, while job.yaml's prefix is
    the name litellm resolves the destination by. One string for both would make one of them wrong.
    If history changed, it could not tell what the run ran and there would be no basis to compare
    two runs."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        submitted = gateway_run(client, "openhands")

    assert submitted.json()["model"] == GATEWAY_MODEL
    assert calls[0]["model"] == "litellm_proxy/solar-pro4"


@pytest.mark.parametrize("runtime", ["pi", "deepseek-harness", "openhands-sdk"])
def test_post_keeps_the_index_credential_off_a_runtime_that_does_not_read_it(monkeypatch, runtime):
    """Only the agent SDK runtime's ACP adapter passes these credentials to the `uv sync` exec in
    the task container (`_index_env`). Sent to a runtime with no reader, they stay in the Job pod
    unused."""
    monkeypatch.setenv("AGENT_INDEX_USERNAME", "oauth2accesstoken")
    monkeypatch.setenv("AGENT_INDEX_PASSWORD", "super-secret-token")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-under-test")
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = repo_runtime_agent(client, runtime)

        client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert not [name for name in calls[0]["model_env"] if name.startswith("AGENT_INDEX")]
    # Clone credentials still go; these runtimes also fetch repos in the Job pod. The value is not
    # put in `agents[].env` (`bench._agent_config`), so it does not reach the task container.
    assert bench.GIT_INSTEAD_OF_KEY in calls[0]["model_env"]


def test_trace_has_gcs_cut_the_span_bodies():
    """Limit the raw JSONL body and keep the original length."""
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    # Rows without a length column are whole; marking them truncated would make the screen fetch a
    # nonexistent full body.
    assert response.json()["nodes"][0]["input_truncated"] is False
    assert response.json()["nodes"][0]["input_chars"] == len(json.dumps("instruction"))


def test_one_span_comes_from_its_own_gcs_lookup_with_a_far_larger_limit():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "llm00001"}
        )

    assert response.status_code == 200
    assert response.json()["span_id"] == "llm00001"
    assert response.json()["input_truncated"] is False


def test_a_span_gcs_does_not_have_is_404():
    with TestClient(_app()) as client:
        id = insert_run(client.app)

        response = client.get(
            f"/api/runs/{id}/trace/span", params={"trial": TRIAL_DIR, "span_id": "nope"}
        )

    assert response.status_code == 404


@pytest.mark.parametrize("cancel", [False, True])
async def test_bundle_waits_for_span_writer_before_closing_zip(monkeypatch, tmp_path, cancel):
    started = asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    original = run_bundle._write_span
    written = []
    spans_closed = []

    def blocked_write(member, span):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        assert not member.closed
        original(member, span)
        written.append(span.span_id)

    monkeypatch.setattr(run_bundle, "_write_span", blocked_write)
    node = parse_spans([json.loads(TRACE_JSONL.splitlines()[0])])[0]

    async def spans():
        try:
            yield node
        finally:
            spans_closed.append(True)

    async def trials():
        yield run_bundle.TrialBundle("task", "trial", "trace", {}, [], spans())

    async def build():
        with (tmp_path / "bundle.zip").open("w+b") as output:
            await run_bundle.build_bundle(Run(id=uuid4(), **FINISHED_RUN), trials(), output)

    task = asyncio.create_task(build())
    try:
        await asyncio.wait_for(started.wait(), 2)
        if cancel:
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                assert not task.done()
    finally:
        release.set()
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    else:
        await asyncio.wait_for(task, 2)
        with zipfile.ZipFile(tmp_path / "bundle.zip") as archive:
            assert archive.testzip() is None
            assert json.loads(archive.read("trial/spans.json")) == [node.model_dump()]
    assert written == [node.span_id]
    assert spans_closed == [True]


def test_bundle_keeps_a_unicode_span_body_whole_across_read_chunks(monkeypatch):
    """GCS responses come in chunks; a character split across two chunks does not break the span
    body."""
    row = json.loads(TRACE_JSONL.splitlines()[0])
    line = json.dumps({**row, "output": json.dumps("한글 😀")}, ensure_ascii=False)
    body = (line + "\n").encode()
    original = GCSClient.read_chunks

    async def split(self, source_uri, name):
        async for chunk in original(self, source_uri, name):
            for start in range(0, len(chunk), 3):
                yield chunk[start : start + 3]

    monkeypatch.setattr(GCSClient, "read_chunks", split)

    def handler(request):
        if request.url.path == _TRACE_READ_PATH + TRACE_PREFIX + TRACE_OBJECT:
            return httpx.Response(200, content=body)
        return _trace_gcs_handler(request)

    with TestClient(_app(trace_handler=handler)) as client:
        id = insert_run(client.app)
        response = client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})
    assert response.status_code == 200
    with _bundle(response) as archive:
        assert archive.testzip() is None
        name = next(name for name in archive.namelist() if name.endswith("/spans.json"))
        assert json.loads(archive.read(name))[0]["output"] == "한글 😀"


def test_bundle_removes_temporary_file_after_span_writer_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(runs_api, "NamedTemporaryFile", partial(NamedTemporaryFile, dir=tmp_path))

    def fail(member, _span):
        member.write(b"partial span")
        raise OSError("span write failed")

    monkeypatch.setattr(run_bundle, "_write_span", fail)
    with TestClient(_app()) as client:
        id = insert_run(client.app)
        with pytest.raises(OSError, match="span write failed"):
            client.get(f"/api/runs/{id}/bundle", params={"task": "terminal-bench/fix-git"})
    assert list(tmp_path.iterdir()) == []


# A network-restricted task. DeepSWE is a package dataset with a no-network agent phase.
DEEPSWE = {
    "dataset": "datacurve/deep-swe-1-1",
    "dataset_version": "sha256:5e1f",
    "task_names": ["datacurve/abs-module-cache-flags"],
}
GATEWAY_IP = "10.20.30.40"


def _deepswe_registry(agent_mode="no-network", seen=None, task="datacurve/abs-module-cache-flags"):
    """A package registry; versions are found by digest, and one task of that version declares
    `agent_mode`."""
    org, name = task.split("/")

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if str(request.url) == REGISTRY_URL:
            # An empty registry.json, read only for the tasks that run nowhere.
            return httpx.Response(200, json=[])
        table = str(request.url.copy_with(query=None)).removeprefix(f"{PACKAGE_REGISTRY_URL}/")
        if table == "dataset_version":
            assert request.url.params["content_hash"] == "eq.5e1f"
            assert request.url.params["package.org.name"] == "eq.datacurve"
            assert request.url.params["package.name"] == "eq.deep-swe-1-1"
            return httpx.Response(200, json=[{"id": "dv-1"}])
        assert table == "dataset_version_task"
        assert request.url.params["dataset_version_id"] == "eq.dv-1"
        version = {
            "agent_config": {"network_mode": agent_mode, "allowed_hosts": None},
            "environment_config": {"network_mode": "public"},
            "package": {"name": name, "org": {"name": org}},
        }
        return httpx.Response(200, json=[{"task_version": version}])

    return handler


@pytest.fixture
def gateway_host(monkeypatch):
    """Match the gateway host to the test key address and resolve opened model host names to fixed
    IPs, returning resolved names in order.

    The settings mix in uppercase; host names are case-insensitive, so it is still the same host."""
    monkeypatch.setenv("MODEL_GATEWAY_HOST", "Gateway.Invalid")
    get_settings.cache_clear()
    resolved = []

    async def fake_ipv4(host):
        resolved.append(host)
        return [GATEWAY_IP]

    monkeypatch.setattr(runs_service, "_ipv4_addresses", fake_ipv4)
    return resolved


def _model_info_anywhere(request: httpx.Request) -> httpx.Response:
    """Key addresses differ per test, so path prefixes differ; only model info is served."""
    assert request.url.path.endswith("/v1/model/info"), request.url
    return httpx.Response(200, json=PROXY_MODEL_INFO)


def _restricted_app(registry_handler=None):
    return _submit_app(proxy_handler=_model_info_anywhere, registry_handler=registry_handler)


def _submit_restricted(client, runtime, *, provider="litellm", base_url, dataset=DEEPSWE):
    store_api_key(client.app, provider, base_url=base_url)
    agent = builtin_agent(client, runtime)
    version = BUILTIN_VERSIONS[runtime]
    body = {**BUILTIN_START, **dataset, **({"agent_version": version} if version else {})}
    return client.post(
        "/api/runs",
        json={
            **body,
            "agent_id": agent["id"],
            "experiment_id": agent["experiment_id"],
            "model": f"{provider}/solar-pro4",
        },
    )


@pytest.mark.parametrize(
    "runtime", ["mini-swe-agent", "hermes", "openclaw", "claude-code", "codex", "openhands"]
)
def test_post_opens_the_gateway_ip_for_a_runtime_that_calls_the_model_in_the_task(
    monkeypatch, gateway_host, runtime
):
    """Let the agent in the task container reach the gateway on tasks with a no-network agent phase.
    hermes and openclaw send keys only to the Job pod but call models from the task container."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(client, runtime, base_url="https://gateway.invalid")

    assert response.status_code == 201, response.text
    assert (calls[0]["model_host"], calls[0]["model_host_ips"]) == ("gateway.invalid", [GATEWAY_IP])
    assert gateway_host == ["gateway.invalid"]


def test_post_opens_only_the_host_of_an_address_with_a_port_and_a_path(monkeypatch, gateway_host):
    """harbor rejects allow entries with a port or path when reading job.yaml, so the whole run
    fails to start."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(
            client, "mini-swe-agent", base_url="https://gateway.invalid:8443/proxy"
        )

    assert response.status_code == 201, response.text
    assert gateway_host == ["gateway.invalid"]
    assert (calls[0]["model_host"], calls[0]["model_host_ips"]) == ("gateway.invalid", [GATEWAY_IP])


def test_post_leaves_the_task_network_alone_for_a_runtime_that_calls_the_model_in_the_job_pod(
    monkeypatch, gateway_host
):
    """terminus-2 calls models from the harbor process in the Job pod. There is no reason to widen
    the task pod, nor to visit the registry for the task's network declaration."""
    calls = stub_bench_start(monkeypatch)
    seen = []

    with TestClient(_restricted_app(registry_handler=_deepswe_registry(seen=seen))) as client:
        response = _submit_restricted(client, "terminus-2", base_url="https://gateway.invalid")

    assert response.status_code == 201, response.text
    assert calls[0]["model_host_ips"] is None
    assert seen == []
    assert gateway_host == []


def test_post_opens_the_host_of_a_key_that_is_not_the_gateway(monkeypatch, gateway_host):
    """Open the host the run model's key points at, even if it is not a gateway, and only that host.
    Calling a router without a gateway leaves the serving model the router chose in responses."""
    calls = stub_bench_start(monkeypatch)
    host = "router.example.internal"

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(
            client,
            "mini-swe-agent",
            provider="router-lab",
            base_url=f"http://{host}:30080/",
        )

    assert response.status_code == 201, response.text
    assert (calls[0]["model_host"], calls[0]["model_host_ips"]) == (host, [GATEWAY_IP])
    assert gateway_host == [host]


@pytest.mark.parametrize(
    ("provider", "base_url"),
    [
        # Registrations stored without an address go to the official endpoint.
        ("openai", None),
        # Registrations stored with the official address written out go to the same place.
        ("openrouter", "https://openrouter.ai/api"),
        # Different names with an official destination are the same; public openrouter is also
        # registered under other names.
        ("vllm", "https://openrouter.ai/api"),
        # A trailing dot is the same name in DNS.
        ("vllm", "https://openrouter.ai./api"),
    ],
)
def test_post_refuses_a_restricted_task_with_a_key_at_the_official_api(
    monkeypatch, gateway_host, provider, base_url
):
    """Official addresses are shared CDN IPs; opening one would reach other sites behind that IP."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(
            client, "mini-swe-agent", provider=provider, base_url=base_url
        )

    assert response.status_code == 422, response.text
    # The screen picks its message by code; `validation_failed` shows the message to register a key.
    assert response.json()["code"] == "model_host_not_openable"
    assert response.json()["message"] == runs_service.MODEL_HOST_OFFICIAL
    assert gateway_host == []
    assert calls == []


def test_post_refuses_a_restricted_task_with_a_host_ending_in_a_dot(monkeypatch, gateway_host):
    """The agent calls the trailing-dot name of the stored address, and the task container cannot
    resolve it through a dotless `hostAliases` entry. Opening it would fail every trial of that run
    on model calls."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(
            client,
            "mini-swe-agent",
            provider="router-lab",
            base_url="http://router.example.internal.:30080/",
        )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "model_host_trailing_dot"
    assert response.json()["message"] == runs_service.MODEL_HOST_TRAILING_DOT
    assert gateway_host == []
    assert calls == []


def test_post_refuses_a_restricted_task_with_a_key_that_has_no_address(monkeypatch, gateway_host):
    """With no host to open, it is rejected with 422; sending it as is would fail every trial of
    that run on model calls."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(client, "mini-swe-agent", provider="vllm", base_url=None)

    assert response.status_code == 422, response.text
    # The screen picks its message by code; `validation_failed` shows the message to register a key.
    assert response.json()["code"] == "model_host_missing"
    assert response.json()["message"] == runs_service.MODEL_HOST_MISSING
    assert gateway_host == []
    assert calls == []


@pytest.mark.parametrize(
    ("provider", "base_url"), [("vllm", "https://openrouter.ai/api"), ("openai", None)]
)
def test_post_takes_the_same_key_for_tasks_without_a_network_declaration(
    monkeypatch, gateway_host, provider, base_url
):
    """Tasks without a declaration are accepted without provider limits as now, with job arguments
    unchanged."""
    calls = stub_bench_start(monkeypatch)
    terminal_bench = {
        "dataset": "terminal-bench",
        "dataset_version": "2.0",
        "task_names": ["fix-git"],
    }

    with TestClient(_restricted_app()) as client:
        response = _submit_restricted(
            client, "mini-swe-agent", provider=provider, base_url=base_url, dataset=terminal_bench
        )

    assert response.status_code == 201, response.text
    assert calls[0]["model_host_ips"] is None


def test_post_does_not_open_the_gateway_for_a_package_task_that_keeps_the_network(
    monkeypatch, gateway_host
):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry("public"))) as client:
        response = _submit_restricted(client, "mini-swe-agent", base_url="https://gateway.invalid")

    assert response.status_code == 201, response.text
    assert calls[0]["model_host_ips"] is None


def test_post_fails_when_the_registry_cannot_say_whether_the_task_is_restricted(
    monkeypatch, gateway_host
):
    """Sending without knowing could run a restricted task with no allowance, failing every
    trial."""
    calls = stub_bench_start(monkeypatch)

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with TestClient(_restricted_app(registry_handler=down)) as client:
        response = _submit_restricted(client, "mini-swe-agent", base_url="https://gateway.invalid")

    assert response.status_code == 502, response.text
    assert calls == []


IN_HOUSE_SHA = "d" * 40
NO_NETWORK = {
    "dataset": "swebench-verified-no-network",
    "dataset_version": IN_HOUSE_SHA,
    "task_names": ["django__django-14311"],
}


def _in_house_github(agent_toml: str | None):
    """The custom dataset repo's registry.json and that task's task.toml; None makes GitHub return
    503."""

    def handler(request: httpx.Request) -> httpx.Response:
        prefix = f"/repos/{REPO_DATASETS_REPO}/contents/"
        if not request.url.path.startswith(prefix):
            return _github_handler(request)
        if agent_toml is None:
            return httpx.Response(503)
        path = request.url.path.removeprefix(prefix)
        task = {"name": "django__django-14311", "path": "datasets/x/django__django-14311"}
        body = {
            "registry.json": json.dumps([{"name": NO_NETWORK["dataset"], "tasks": [task]}]),
            f"{task['path']}/task.toml": agent_toml,
        }[path]
        content = b64encode(body.encode()).decode()
        return httpx.Response(200, json={"encoding": "base64", "content": content})

    return handler


def _submit_in_house(monkeypatch, agent_toml, dataset=NO_NETWORK):
    calls = stub_bench_start(monkeypatch)
    app = _submit_app(
        proxy_handler=_model_info_anywhere,
        github_handler=_in_house_github(agent_toml),
        registry_handler=_deepswe_registry(),
    )
    with TestClient(app) as client:
        response = _submit_restricted(
            client, "mini-swe-agent", base_url="https://gateway.invalid", dataset=dataset
        )
    return response, calls


def test_post_opens_the_gateway_ip_for_an_in_house_task_that_blocks_the_agent(
    monkeypatch, gateway_host
):
    """Custom datasets have no declaration in registry.json, so that commit's task.toml is read."""
    response, calls = _submit_in_house(monkeypatch, '[agent]\nnetwork_mode = "no-network"\n')

    assert response.status_code == 201, response.text
    assert (calls[0]["model_host"], calls[0]["model_host_ips"]) == ("gateway.invalid", [GATEWAY_IP])


def test_post_leaves_an_in_house_task_without_a_declaration_alone(monkeypatch, gateway_host):
    response, calls = _submit_in_house(monkeypatch, "[agent]\ntimeout_sec = 3000\n")

    assert response.status_code == 201, response.text
    assert calls[0]["model_host_ips"] is None


def _runs_on_kubernetes(monkeypatch) -> None:
    configured = get_settings().model_copy(update={"harbor_environment": "kubernetes"})
    monkeypatch.setattr(runs_service, "get_settings", lambda: configured)


def test_post_refuses_on_kubernetes_a_dataset_whose_tasks_declare_no_image(
    monkeypatch, gateway_host
):
    """The kubernetes environment runs only a declared image, so every trial would fail."""
    _runs_on_kubernetes(monkeypatch)
    response, calls = _submit_in_house(monkeypatch, '[agent]\nnetwork_mode = "no-network"\n')

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "dataset_image_missing"
    assert response.json()["params"] == {"tasks": "django__django-14311"}
    assert response.json()["message"] == runs_service.DATASET_IMAGE_MISSING.format(
        tasks="django__django-14311"
    )
    assert calls == []


def test_post_takes_on_kubernetes_a_dataset_whose_tasks_declare_an_image(monkeypatch, gateway_host):
    _runs_on_kubernetes(monkeypatch)
    response, calls = _submit_in_house(
        monkeypatch, '[environment]\ndocker_image = "ghcr.io/example/django:1"\n'
    )

    assert response.status_code == 201, response.text
    assert len(calls) == 1


def test_post_on_kubernetes_refuses_only_the_chosen_tasks_without_an_image_by_name(
    monkeypatch, gateway_host
):
    """Every chosen task is checked: choosing only a task with an image is taken even when the
    dataset's first task has none, and choosing both names only the one without."""
    _runs_on_kubernetes(monkeypatch)
    no_image = "[agent]\ntimeout_sec = 3000\n"
    with_image = '[environment]\ndocker_image = "ghcr.io/example/django:1"\n'
    first = {"name": "django__first", "path": "datasets/x/django__first"}
    second = {"name": "django__django-14311", "path": "datasets/x/django__django-14311"}

    def github(request: httpx.Request) -> httpx.Response:
        prefix = f"/repos/{REPO_DATASETS_REPO}/contents/"
        if not request.url.path.startswith(prefix):
            return _github_handler(request)
        body = {
            "registry.json": json.dumps(
                [{"name": NO_NETWORK["dataset"], "tasks": [first, second]}]
            ),
            f"{first['path']}/task.toml": no_image,
            f"{second['path']}/task.toml": with_image,
        }[request.url.path.removeprefix(prefix)]
        content = b64encode(body.encode()).decode()
        return httpx.Response(200, json={"encoding": "base64", "content": content})

    def submit(*tasks: str):
        calls = stub_bench_start(monkeypatch)
        app = _submit_app(
            proxy_handler=_model_info_anywhere,
            github_handler=github,
            registry_handler=_deepswe_registry(),
        )
        with TestClient(app) as client:
            response = _submit_restricted(
                client,
                "terminus-2",
                base_url="https://gateway.invalid",
                dataset={**NO_NETWORK, "task_names": list(tasks)},
            )
        return response, calls

    taken, taken_calls = submit(second["name"])
    refused, refused_calls = submit(first["name"], second["name"])

    assert taken.status_code == 201, taken.text
    assert len(taken_calls) == 1
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "dataset_image_missing"
    assert refused.json()["params"] == {"tasks": first["name"]}
    assert refused_calls == []


@pytest.mark.parametrize(
    ("chosen", "status"),
    [("datacurve/abs-module-cache-flags", 422), ("datacurve/zz-with-image", 201)],
)
def test_post_on_kubernetes_checks_the_chosen_hub_task_declaration(
    monkeypatch, gateway_host, chosen, status
):
    """Hub tasks carry their declaration on the package registry's task version row. The version's
    first task has no image, so only the chosen task decides."""
    _runs_on_kubernetes(monkeypatch)
    calls = stub_bench_start(monkeypatch)
    versions = _deepswe_registry()

    def row(name: str, environment: dict) -> dict:
        version = {
            "metadata": {},
            "agent_config": {},
            "verifier_config": {},
            "environment_config": environment,
            "package": {"name": name, "org": {"name": "datacurve"}},
        }
        return {"task_version": version}

    def registry(request: httpx.Request) -> httpx.Response:
        if "metadata" not in request.url.params.get("select", ""):
            return versions(request)
        rows = [
            row("abs-module-cache-flags", {"cpus": 1}),
            row("zz-with-image", {"docker_image": "ghcr.io/example/zz:1"}),
        ]
        return httpx.Response(200, json=rows)

    with TestClient(_restricted_app(registry_handler=registry)) as client:
        response = _submit_restricted(
            client,
            "terminus-2",
            base_url="https://gateway.invalid",
            dataset={**DEEPSWE, "task_names": [chosen]},
        )

    assert response.status_code == status, response.text
    if status == 422:
        assert response.json()["code"] == "dataset_image_missing"
    assert len(calls) == (status == 201)


def test_post_does_not_read_the_upstream_swebench_verified_declarations(monkeypatch, gateway_host):
    """Tasks of the upstream registry.json live in others' git, so they are not read at submission
    and are taken as undeclared."""
    upstream = {**NO_NETWORK, "dataset": "swebench-verified", "dataset_version": "1.0"}
    response, calls = _submit_in_house(monkeypatch, None, dataset=upstream)

    assert response.status_code == 201, response.text
    assert calls[0]["model_host_ips"] is None


# Whether a dataset is custom and whether the version is a sha are checked separately
# (`bench.check_commit_version`). One rejection per dataset and per version form is enough.
@pytest.mark.parametrize(
    ("dataset", "version"),
    list(
        zip(
            [*IN_HOUSE_DATASETS, NEW_IN_HOUSE_DATASET],
            ["", "main", "1.0", "--upload-pack=touch /tmp/pwned", "main"],
            strict=True,
        )
    ),
)
def test_post_refuses_an_in_house_version_that_is_not_a_commit(monkeypatch, dataset, version):
    """Custom datasets choose versions only by commit sha; rejected with 422 before the Job
    starts."""
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)
    chosen = {"dataset": dataset, "dataset_version": version, "task_names": [f"{dataset}-1"]}
    with TestClient(_submit_app(proxy_handler=_model_info_anywhere)) as client:
        response = _submit_restricted(
            client, "terminus-2", base_url="https://gateway.invalid", dataset=chosen
        )

    assert response.status_code == 422, response.text
    assert "must be a 40-character commit" in response.json()["message"]
    assert calls == []


def test_post_sends_upstream_when_the_in_house_repo_cannot_be_read(monkeypatch):
    """Failing to read the custom dataset repo head does not block upstream dataset submissions."""
    calls = stub_bench_start(monkeypatch)

    def github_down(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith(f"/repos/{REPO_DATASETS_REPO}/"):
            return httpx.Response(503)
        return _github_handler(request)

    with TestClient(_submit_app(github_handler=github_down)) as client:
        agent = builtin_agent(client, "terminus-2")
        response = client.post(
            "/api/runs",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
            },
        )

    assert response.status_code == 201, response.text
    assert len(calls) == 1


@pytest.mark.parametrize("dataset", IN_HOUSE_DATASETS)
def test_post_sends_an_in_house_dataset_as_the_repo_at_its_commit(
    monkeypatch, gateway_host, dataset
):
    """The submission body of a custom dataset takes tasks by commit after the repo address and
    carries clone credentials."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret")
    _studio_key(monkeypatch)
    calls = stub_bench_start(monkeypatch)
    app = _submit_app(
        proxy_handler=_model_info_anywhere,
        registry_handler=_deepswe_registry(),
    )
    chosen = {"dataset": dataset, "dataset_version": IN_HOUSE_SHA, "task_names": [f"{dataset}-1"]}
    with TestClient(app) as client:
        response = _submit_restricted(
            client, "mini-swe-agent", base_url="https://gateway.invalid", dataset=chosen
        )

    assert response.status_code == 201, response.text
    configured = {name: "x" for name in bench.REQUIRED_SETTINGS}
    monkeypatch.setattr(bench, "get_settings", lambda: Settings(_env_file=None, **configured))
    request = bench._build_job_request(**calls[0])
    assert yaml.safe_load(request.env["HARBOR_JOB_CONFIG"])["datasets"] == [
        {
            "repo": f"https://github.com/example-org/harbor-datasets.git@{IN_HOUSE_SHA}",
            "name": dataset,
            "task_names": [f"{dataset}-1"],
        }
    ]
    assert calls[0]["model_env"][bench.GIT_INSTEAD_OF_KEY] == (
        "url.https://x-access-token:ghp_secret@github.com/.insteadOf"
    )
    assert calls[0]["model_host_ips"] is None


def test_post_fails_when_github_cannot_say_whether_an_in_house_task_is_restricted(
    monkeypatch, gateway_host
):
    response, calls = _submit_in_house(monkeypatch, None)

    assert response.status_code == 502, response.text
    assert calls == []


def test_post_fails_when_the_gateway_name_does_not_resolve(monkeypatch, gateway_host):
    """Without the IP there is nothing to open; sending with no allowance fails every trial on model
    calls."""
    calls = stub_bench_start(monkeypatch)

    async def unresolved(host):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(runs_service, "_ipv4_addresses", unresolved)

    with TestClient(_restricted_app(registry_handler=_deepswe_registry())) as client:
        response = _submit_restricted(client, "mini-swe-agent", base_url="https://gateway.invalid")

    assert response.status_code == 502, response.text
    assert response.json()["message"] == runs_service.MODEL_HOST_UNRESOLVED.format(
        host="gateway.invalid"
    )
    assert response.json()["code"] == "model_host_unresolved"
    assert response.json()["params"] == {"host": "gateway.invalid"}
    assert calls == []


def test_the_gateway_name_resolves_to_its_ipv4_addresses_once_each():
    """The GKE patch takes only IPv4 in the allowlist; the same address over several socket types is
    sent once."""
    assert asyncio.run(runs_service._ipv4_addresses("localhost")) == ["127.0.0.1"]


def test_post_refuses_a_package_version_the_registry_does_not_have(monkeypatch, gateway_host):
    """A wrong version spec is a request error; 502 would read as if resubmitting would work."""
    calls = stub_bench_start(monkeypatch)

    def no_such_version(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    with TestClient(_restricted_app(registry_handler=no_such_version)) as client:
        response = _submit_restricted(client, "mini-swe-agent", base_url="https://gateway.invalid")

    assert response.status_code == 422, response.text
    assert response.json()["message"] == (
        runs_service.UNKNOWN_PACKAGE_VERSION.format(
            dataset="datacurve/deep-swe-1-1", version="sha256:5e1f"
        )
    )
    assert response.json()["code"] == "unknown_package_version"
    assert response.json()["params"] == {
        "dataset": "datacurve/deep-swe-1-1",
        "version": "sha256:5e1f",
    }
    assert calls == []


PROD = "agent-studio-prod"
PROD_CLUSTER = {
    "name": PROD,
    "endpoint": "gke-prod.us-central1.gke.goog",
    "max_workflow_runs": 50,
    "harbor_gke_project": "example-agent-studio-prod",
    "harbor_gke_region": "us-central1",
    "harbor_gke_cluster": "agent-studio-prod",
    "max_total_concurrent_trials": 100,
}


def offer_prod(monkeypatch, *, default: str = PROD) -> None:
    """When the deployment offers PROD and the account picks none, it goes to `default`; called
    before creating the app."""
    monkeypatch.setenv("EXECUTION_CLUSTERS", json.dumps([PROD_CLUSTER]))
    monkeypatch.setenv("DEFAULT_EXECUTION_CLUSTER", default)
    get_settings.cache_clear()


def _run_clusters(app, run_ids: list[str]) -> list[str]:
    async def read() -> list[str]:
        async with app.state.session_factory() as session:
            rows = await session.scalars(select(Run).where(Run.run_id.in_(run_ids)))
            return [run.cluster for run in rows]

    return asyncio.run(read())


def _submit(client: TestClient, path: str = "/api/runs", **extra):
    agent = registered_agent(client)
    body = {**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"], **extra}
    return client.post(path, json=body)


def test_a_submission_creates_the_secret_and_job_on_the_accounts_cluster(monkeypatch):
    """Submissions check down to the `server` of k8s calls without intercepting bench."""
    offer_prod(monkeypatch)
    configured = Settings(
        _env_file=None,
        **{name: "x" for name in bench.REQUIRED_SETTINGS},
        execution_clusters=[ExecutionCluster(**PROD_CLUSTER)],
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)
    hosts: list[tuple[str, str | None]] = []

    def record(call: str, server) -> None:
        hosts.append((call, None if server is None else server.host))

    async def create_secret(name, data, *, labels=None, namespace=None, server=None):
        record("create_secret", server)

    async def submit_job(request, *, namespace=None, server=None):
        record("submit_job", server)
        return bench.k8s.JobStatus(name=request.name, phase="pending", uid="uid-1")

    async def own_secret(name, *, owner_uid, namespace=None, server=None):
        record("own_secret", server)

    for fn in (create_secret, submit_job, own_secret):
        monkeypatch.setattr(bench.k8s, fn.__name__, fn)

    with TestClient(_submit_app()) as client:
        response = _submit(client)
        clusters = _run_clusters(client.app, [response.json().get("run_id")])

    assert response.status_code == 201, response.text
    host = PROD_CLUSTER["endpoint"]
    assert hosts == [("create_secret", host), ("submit_job", host), ("own_secret", host)]
    assert clusters == [PROD]


def test_without_execution_clusters_every_submission_stays_in_cluster(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        response = _submit(client)
        clusters = _run_clusters(client.app, [response.json().get("run_id")])

    assert response.status_code == 201, response.text
    assert [call["cluster"] for call in calls] == [IN_CLUSTER]
    assert clusters == [IN_CLUSTER]


def test_a_job_whose_row_cannot_be_saved_is_taken_back_on_the_chosen_cluster(monkeypatch):
    offer_prod(monkeypatch)
    discarded: list[tuple[str, str]] = []

    async def fake_discard(run_id: str, cluster: str) -> None:
        discarded.append((run_id, cluster))

    monkeypatch.setattr(bench, "discard", fake_discard)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)

        async def fake_start(**kwargs):
            await _delete_agent(client.app, agent["id"])
            return bench.BenchRun(run_id=kwargs["run_id"], phase=bench.BenchPhase.PENDING)

        monkeypatch.setattr(bench, "start", fake_start)
        response = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        )

    assert response.status_code == 422
    assert [cluster for _, cluster in discarded] == [PROD]


def test_a_batch_reads_the_account_once_and_puts_every_run_on_one_cluster(monkeypatch):
    offer_prod(monkeypatch)
    calls = stub_bench_start(monkeypatch)
    reads: list[str] = []
    real = execution_clusters.for_account

    async def counted(session, email, settings):
        reads.append(email)
        return await real(session, email, settings)

    monkeypatch.setattr(execution_clusters, "for_account", counted)

    with TestClient(_submit_app()) as client:
        response = _submit(client, "/api/runs/batch", repeats=3, group_name="sweep")
        clusters = _run_clusters(client.app, [run["run_id"] for run in response.json()["runs"]])

    assert response.status_code == 201, response.text
    assert len(reads) == 1
    assert [call["cluster"] for call in calls] == [PROD, PROD, PROD]
    assert clusters == [PROD, PROD, PROD]


def test_a_submission_is_refused_when_the_accounts_cluster_left_the_deployment(monkeypatch):
    """The account still names PROD, but the deployment now offers only in-cluster."""
    monkeypatch.setenv("EXECUTION_CLUSTERS", "[]")
    monkeypatch.setenv("DEFAULT_EXECUTION_CLUSTER", IN_CLUSTER)
    get_settings.cache_clear()
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:

        async def pick_prod() -> None:
            async with client.app.state.session_factory() as session:
                account = await session.scalar(select(User).where(User.email == DEMO_USER.email))
                if account is None:
                    session.add(User(email=DEMO_USER.email, name=DEMO_USER.name, cluster=PROD))
                else:
                    account.cluster = PROD
                await session.commit()

        asyncio.run(pick_prod())
        response = _submit(client, "/api/runs/batch", repeats=1)

    assert response.status_code == 422
    assert response.json()["code"] == "unknown_cluster", response.text
    assert calls == []


def test_a_full_in_cluster_does_not_hold_back_a_submission_to_another_cluster(monkeypatch):
    offer_prod(monkeypatch)
    cap_total_trials(monkeypatch, 10)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        insert_run(client.app, status=RunStatus.RUNNING, n_concurrent_trials=9, cluster=IN_CLUSTER)
        capacity = client.get("/api/runs/capacity").json()
        response = _submit(client)

    assert capacity == {"limit": 100, "in_use": 0, "available": 100}
    assert response.status_code == 201, response.text
    assert [call["cluster"] for call in calls] == [PROD]


def test_a_full_cluster_refuses_the_accounts_submission(monkeypatch):
    cap_total_trials(monkeypatch, 10)
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        insert_run(client.app, status=RunStatus.RUNNING, n_concurrent_trials=9, cluster=IN_CLUSTER)
        capacity = client.get("/api/runs/capacity").json()
        response = _submit(client)

    assert capacity == {"limit": 10, "in_use": 10, "available": 0}
    assert response.json()["code"] == "over_capacity", response.text
    assert calls == []


def test_stop_and_delete_go_to_the_rows_cluster_after_the_account_moves(monkeypatch):
    """The account's cluster is now in-cluster, but the row started on PROD."""
    offer_prod(monkeypatch, default=IN_CLUSTER)
    seen: list[tuple[str, str]] = []

    async def get(run_id, cluster):
        seen.append(("get", cluster))
        return bench.BenchRun(run_id=run_id, phase=bench.BenchPhase.RUNNING)

    async def stop(run_id, cluster):
        seen.append(("stop", cluster))

    async def purge(run_id, cluster):
        seen.append(("purge", cluster))

    for fn in (get, stop, purge):
        monkeypatch.setattr(bench, fn.__name__, fn)

    with TestClient(_app(_stop_gcs)) as client:
        id = insert_run(client.app, status=RunStatus.RUNNING, finished_at=None, cluster=PROD)
        assert client.post(f"/api/runs/{id}/stop").status_code == 200
        assert client.delete(f"/api/runs/{id}").status_code == 204

    assert {call for call, _ in seen} == {"get", "stop", "purge"}
    assert {cluster for _, cluster in seen} == {PROD}


def test_a_run_reads_the_cluster_it_ran_on():
    with TestClient(create_app()) as client:
        id = insert_run(client.app, cluster=PROD)
        listed = next(run for run in client.get("/api/runs").json() if run["id"] == id)
        shown = client.get(f"/api/runs/{id}").json()

    assert listed["cluster"] == shown["cluster"] == PROD
