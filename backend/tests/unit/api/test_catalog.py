import asyncio
import json
from base64 import b64encode

import httpx
import pytest
from fastapi.testclient import TestClient

from studio import main
from studio.api import catalog as catalog_api
from studio.api import deps
from studio.api.api_keys import get_llm_client
from studio.api.catalog import (
    IMAGE_MISSING_UNRUNNABLE,
    get_openrouter_client,
    get_registry_client,
)
from studio.api.deps import DEMO_USER
from studio.core.config import DEMO_USER_EMAIL, Settings, get_settings
from studio.database.tables import Role, TaskToml
from studio.main import create_app
from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import (
    PACKAGE_REGISTRY_URL,
    HarborRegistryClient,
)
from studio.providers.llm.openai_compatible import LlmClient
from studio.providers.llm.openrouter import OpenRouterClient
from studio.services.api_keys import delete_api_key, upsert_api_key
from studio.services.install_sample import create_dev_sample

REPO_DATASETS_REPO = "example-org/harbor-datasets"

MODELS = {
    "data": [
        {
            "id": "google/gemini-2.5-flash-lite",
            "pricing": {"prompt": "0.0000001", "completion": "0.0000004"},
        }
    ]
}


# Score field of a pass-rate dataset, which has no score info.
PASS_RATE = {
    "scoring": {
        "metric": "accuracy",
        "reward_min": 0,
        "reward_max": 1,
        "pass_threshold": 1,
        "bar_max": 1,
        "unit": "pct",
    },
    "scoring_method": None,
}
REVIEWBENCH_SCORE = {
    "scoring": {
        "metric": "mean",
        "reward_min": 0,
        "reward_max": 1,
        "pass_threshold": 1,
        "bar_max": 1,
        "unit": "pt",
    },
    "scoring_method": (
        "Augmented F1 of PR reviews. Counts findings that match the reference review, plus findings"
        " the grading model judges correct even if absent from the reference"
    ),
}
# automationbench scores the share of passed assertions, so it shares reviewbench's settings.
AUTOMATIONBENCH_SCORE = {
    "scoring": REVIEWBENCH_SCORE["scoring"],
    "scoring_method": "Fraction of assertions passed. Passes only if all pass",
}


def _listed(name, version, task_count, source, *, takes=False, score=None, **overrides) -> dict:
    """One row of `GET /api/datasets`. Admin-written fields default to never written."""
    return {
        "name": name,
        "version": version,
        "latest_version": version,
        "task_count": task_count,
        "source": source,
        "runnable": True,
        "unrunnable_reason": None,
        "unrunnable_code": None,
        "unrunnable_task_count": 0,
        "registry_description": "",
        "title": "",
        "description": "",
        "recommended_use": "",
        "note": "",
        "published": False,
        "published_by": None,
        "published_at": None,
        "takes_verifier_model": takes,
        **(score or PASS_RATE),
        **overrides,
    }


ALL = {"all": "true"}


def _task(name: str) -> dict:
    # Registry tasks always carry a name and the four git coordinates.
    return {
        "name": name,
        "git_url": "https://github.com/laude-institute/terminal-bench-2.git",
        "git_commit_id": "69671fb",
        "path": name,
    }


REGISTRY = [
    {
        "name": "terminal-bench",
        "version": "2.0",
        "description": "Terminal-Bench 2.0",
        "tasks": [_task("fix-git"), _task("regex-log")],
    },
    # An upstream dataset whose grading step calls a model with an OpenAI key.
    {"name": "bixbench", "version": "1.5", "tasks": [_task("bix-1-q1")]},
    # Some entries have '/' in the name. harbor runs such a name as the Hub package, so it is
    # listed from the Hub (`PACKAGE_TAGS`) rather than as this registry.json version.
    {"name": "scale-ai/swe-atlas-qna", "version": "1.0", "tasks": [_task("qna-1")]},
]

# Latest version of each `PACKAGE_DATASETS` entry and registry.json name with '/' by package name,
# and its tasks by version id.
PACKAGE_TAGS = {
    "eq.terminal-bench-2-1": [{"dataset_version": {"id": "dv-1", "content_hash": "7d7bdc1c"}}],
    "eq.deep-swe-1-1": [{"dataset_version": {"id": "dv-2", "content_hash": "5affcd53"}}],
    "eq.swe-atlas-qna": [{"dataset_version": {"id": "dv-3", "content_hash": "0e26bc03"}}],
}
PACKAGE_TASKS = {
    f"eq.{version_id}": [
        {"task_version": {"package": {"name": name, "org": {"name": org}}}} for name in names
    ]
    for version_id, org, names in (
        ("dv-1", "terminal-bench", ("fix-git", "regex-log")),
        ("dv-2", "datacurve", ("abs-module-cache-flags",)),
        ("dv-3", "scale-ai", ("task-6905333b",)),
    )
}


def _registries(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith(f"{PACKAGE_REGISTRY_URL}/dataset_version_tag"):
        return httpx.Response(200, json=PACKAGE_TAGS[request.url.params["package.name"]])
    if url.startswith(f"{PACKAGE_REGISTRY_URL}/dataset_version_task"):
        return httpx.Response(200, json=PACKAGE_TASKS[request.url.params["dataset_version_id"]])
    return httpx.Response(200, json=REGISTRY)


# Head of the custom dataset repo and its registry.json. Task git coordinates are empty because
# readers fill them with this repo and commit.
IN_HOUSE_SHA = "cbdad5072e9f85a5b378d7f907841bc7c4927284"
IN_HOUSE_REGISTRY = [
    {
        "name": "automationbench",
        "version": "1.0.6",
        "description": "",
        "tasks": [
            {"name": name, "path": f"datasets/automationbench/{name}"}
            for name in (
                "automationbench__finance-annual-budget-prep",
                "automationbench__sales-multi-hop-lookup",
            )
        ],
    },
    {
        "name": "reviewbench",
        "version": "1.0",
        "description": "",
        "tasks": [{"name": "axios_axios_1-a", "path": "datasets/reviewbench/axios_axios_1-a"}],
    },
    {"name": "fresh-bench", "version": "1.0", "description": "", "tasks": []},
]


# A commit older than the head; task sets and runs may have recorded this version.
OLD_SHA = "0" * 40
OLD_REGISTRY = [
    {
        "name": "automationbench",
        "version": "1.0.5",
        "description": "",
        "tasks": [{"name": "automationbench__old", "path": "datasets/automationbench/old"}],
    }
]


def _in_house(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == f"/repos/{REPO_DATASETS_REPO}/commits":
        commit = {"message": "m", "committer": {"date": "2026-10-08T13:31:00Z"}}
        return httpx.Response(200, json=[{"sha": IN_HOUSE_SHA, "commit": commit}])
    if path == f"/repos/{REPO_DATASETS_REPO}/contents/registry.json":
        registries = {IN_HOUSE_SHA: IN_HOUSE_REGISTRY, OLD_SHA: OLD_REGISTRY}
        body = registries.get(request.url.params["ref"])
        if body is None:
            return httpx.Response(404, json={"message": "No commit found for the ref"})
        content = b64encode(json.dumps(body).encode()).decode()
        return httpx.Response(200, json={"encoding": "base64", "content": content})
    return httpx.Response(404, json={"message": "Not Found"})


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    """The demo user, logged out, is an admin, so `all` returns the whole registry."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.ADMIN}))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _ok(body):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    return handler


def _fails(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(500, text="upstream down")


def _app(
    models=None,
    registry=None,
    provider_models=None,
    github=None,
    repo_datasets_repo=REPO_DATASETS_REPO,
):
    app = create_app()

    async def llm():
        async with LlmClient(
            transport=httpx.MockTransport(provider_models or _ok({"data": []}))
        ) as client:
            yield client

    async def openrouter():
        async with OpenRouterClient(transport=httpx.MockTransport(models or _ok(MODELS))) as client:
            yield client

    # One client per app as in production (`main.py` puts it on app.state), so the cache lasts
    # across requests.
    harbor_registry = HarborRegistryClient(
        github=GitHubClient(token=None, transport=httpx.MockTransport(github or _in_house)),
        transport=httpx.MockTransport(registry or _registries),
        repo_datasets_repo=repo_datasets_repo,
    )

    app.dependency_overrides[get_llm_client] = llm
    app.dependency_overrides[get_openrouter_client] = openrouter
    app.dependency_overrides[get_registry_client] = lambda: harbor_registry
    return app


def test_models_come_from_the_provider_with_their_price():
    with TestClient(_app()) as client:
        response = client.get("/api/models", params={"provider": "openrouter"})

    assert response.status_code == 200
    [model] = response.json()
    assert model["id"] == "google/gemini-2.5-flash-lite"
    assert model["prompt_usd_per_million"] == pytest.approx(0.1)
    assert model["completion_usd_per_million"] == pytest.approx(0.4)


def test_a_provider_without_a_stored_key_gets_an_empty_list():
    """Without a stored key there is no right to ask upstream; the screen falls back to typing a
    model name."""
    with TestClient(_app()) as client:
        response = client.get("/api/models", params={"provider": "example-proxy"})

    assert response.status_code == 200
    assert response.json() == []


def delete_api_key_row(app, provider: str) -> None:
    """Delete the seeded key of that provider; this is the only way to get no registration."""

    async def _delete() -> None:
        async with app.state.session_factory() as session:
            await delete_api_key(session, "demo@example.com", provider)
            await session.commit()

    asyncio.run(_delete())


def store_api_key(app, provider: str, secret: str = "sk-demo0000", base_url: str | None = None):
    """Plant a key for that provider, replacing the seeded openrouter row."""

    async def _store() -> None:
        async with app.state.session_factory() as session:
            await upsert_api_key(
                session, "demo@example.com", provider, api_key=secret, base_url=base_url
            )
            await session.commit()

    asyncio.run(_store())


def test_a_keyed_provider_lists_its_models_without_a_price():
    """The OpenAI-compatible protocol has no prices; only openrouter returns them too."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [{"id": "gpt-5.6-terra"}]})

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "openai")

        response = client.get("/api/models", params={"provider": "openai"})

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "gpt-5.6-terra",
            "prompt_usd_per_million": None,
            "completion_usd_per_million": None,
            "max_input_tokens": None,
        }
    ]
    # The stored key is decrypted and sent upstream; the list does not open without it.
    assert seen["url"] == "https://api.openai.com/v1/models"
    assert seen["authorization"] == "Bearer sk-demo0000"


def test_a_custom_provider_reads_its_own_base_url():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        # Gateway addresses also get a model info request; only list requests are recorded.
        if request.url.path == "/v1/models":
            seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [{"id": "solar-pro3"}]})

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "example-proxy", base_url="https://llm-proxy.example.com")

        response = client.get("/api/models", params={"provider": "example-proxy"})

    assert [model["id"] for model in response.json()] == ["solar-pro3"]
    assert seen["url"] == "https://llm-proxy.example.com/v1/models"


def test_a_gateway_model_carries_its_context_window_from_the_model_info():
    """Prefills the Context window of workflow steps; only gateway model info has it."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/model/info":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "model_name": "example/glm-5.3-flash",
                            "model_info": {"max_input_tokens": 1048576},
                            "litellm_params": {},
                        }
                    ]
                },
            )
        return httpx.Response(
            200, json={"data": [{"id": "example/glm-5.3-flash"}, {"id": "example/other"}]}
        )

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "litellm", base_url="https://litellm.internal.example.com")

        response = client.get("/api/models", params={"provider": "litellm"})

    assert response.status_code == 200
    assert {m["id"]: m["max_input_tokens"] for m in response.json()} == {
        "example/glm-5.3-flash": 1048576,
        "example/other": None,
    }


def test_a_gateway_model_carries_its_price_from_the_model_info():
    """Prices for providers other than openrouter come only from gateway model info; 0 is free."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/model/info":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "model_name": "z-ai/glm-5.2",
                            "model_info": {
                                "input_cost_per_token": 6e-7,
                                "output_cost_per_token": 2.2e-6,
                            },
                            "litellm_params": {},
                        },
                        {
                            "model_name": "example/glm-5.3-flash",
                            "model_info": {"input_cost_per_token": 0, "output_cost_per_token": 0},
                            "litellm_params": {},
                        },
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "z-ai/glm-5.2"},
                    {"id": "example/glm-5.3-flash"},
                    {"id": "unpriced"},
                ]
            },
        )

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "litellm", base_url="https://litellm.internal.example.com")

        response = client.get("/api/models", params={"provider": "litellm"})

    assert response.status_code == 200
    prices = {
        m["id"]: (m["prompt_usd_per_million"], m["completion_usd_per_million"])
        for m in response.json()
    }
    assert prices["z-ai/glm-5.2"] == pytest.approx((0.6, 2.2))
    assert prices["example/glm-5.3-flash"] == (0, 0)
    assert prices["unpriced"] == (None, None)


def test_a_gateway_without_model_info_still_lists_its_models():
    """Endpoints without a model info route leave only the window empty; if the list fails too,
    there is no model to choose."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/model/info":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": [{"id": "solar-pro3"}]})

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "example-proxy", base_url="https://llm-proxy.example.com")

        response = client.get("/api/models", params={"provider": "example-proxy"})

    assert response.status_code == 200
    assert response.json()[0]["max_input_tokens"] is None


def test_studio_models_read_the_gateway_with_the_studio_key(monkeypatch):
    """Studio pays for Inspection, so the list is read with the verifier key and address, not the
    user's key."""
    monkeypatch.setenv("VERIFIER_API_KEY", "sk-studio-0000")
    monkeypatch.setenv("VERIFIER_BASE_URL", "https://litellm.internal.example.com/v1")
    get_settings.cache_clear()
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": [{"id": "example/glm-5.3-flash"}]})

    with TestClient(_app(provider_models=handler)) as client:
        response = client.get("/api/studio-models")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "example/glm-5.3-flash",
            "prompt_usd_per_million": None,
            "completion_usd_per_million": None,
            "max_input_tokens": None,
        }
    ]
    # The trailing /v1 of the SDK address is stripped before appending; otherwise it would go to
    # /v1/v1/models.
    assert seen["url"] == "https://litellm.internal.example.com/v1/models"
    assert seen["authorization"] == "Bearer sk-studio-0000"
    assert "sk-studio-0000" not in response.text


def test_studio_models_are_empty_without_a_studio_key(monkeypatch):
    monkeypatch.setenv("VERIFIER_API_KEY", "")
    get_settings.cache_clear()
    with TestClient(_app()) as client:
        response = client.get("/api/studio-models")

    assert response.status_code == 200
    assert response.json() == []


def test_studio_models_are_empty_when_the_gateway_address_is_blank(monkeypatch):
    """An empty address means the SDK default; with nowhere to ask, it falls back to manual
    entry."""
    monkeypatch.setenv("VERIFIER_API_KEY", "sk-studio-0000")
    monkeypatch.setenv("VERIFIER_BASE_URL", "")
    get_settings.cache_clear()
    with TestClient(_app()) as client:
        response = client.get("/api/studio-models")

    assert response.status_code == 200
    assert response.json() == []


def test_an_upstream_failure_of_the_studio_models_is_a_bad_gateway(monkeypatch):
    monkeypatch.setenv("VERIFIER_API_KEY", "sk-studio-0000")
    monkeypatch.setenv("VERIFIER_BASE_URL", "https://litellm.internal.example.com/v1")
    get_settings.cache_clear()
    with TestClient(_app(provider_models=_fails)) as client:
        assert client.get("/api/studio-models").status_code == 502


def test_a_rejected_studio_key_is_a_bad_gateway(monkeypatch):
    """The studio key is a deployment setting the screen cannot fix, so 502 like an upstream
    outage."""
    monkeypatch.setenv("VERIFIER_API_KEY", "sk-studio-0000")
    monkeypatch.setenv("VERIFIER_BASE_URL", "https://litellm.internal.example.com/v1")
    get_settings.cache_clear()

    def rejected(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid key"})

    with TestClient(_app(provider_models=rejected)) as client:
        assert client.get("/api/studio-models").status_code == 502


def test_runtime_models_are_the_configured_list(monkeypatch):
    """Adding a model is configuration; the screen's choices grow without rebuilding the
    frontend."""
    monkeypatch.setenv(
        "RUNTIME_MODELS",
        '[{"runtime":"claude","id":"claude-new-1","efforts":["low","high"]},'
        '{"runtime":"codex","id":"gpt-new"}]',
    )
    get_settings.cache_clear()
    with TestClient(_app()) as client:
        response = client.get("/api/runtime-models")

    assert response.status_code == 200
    assert response.json() == [
        {"runtime": "claude", "id": "claude-new-1", "efforts": ["low", "high"]},
        {"runtime": "codex", "id": "gpt-new", "efforts": None},
    ]


def test_runtime_models_default_to_both_runtimes():
    with TestClient(_app()) as client:
        listed = client.get("/api/runtime-models").json()

    assert {m["runtime"] for m in listed} == {"claude", "codex"}
    assert {"runtime": "claude", "id": "claude-fable-5-2", "efforts": None} in listed
    # The first Claude model is New agent's default; adding models keeps the default.
    assert next(m["id"] for m in listed if m["runtime"] == "claude") == "claude-fable-5-1"


def test_openrouter_with_a_stored_address_lists_that_addresss_models():
    """Users name registrations, so a self-hosted gateway may be registered as openrouter. Giving
    the public list then would offer models that gateway lacks, and since runs go to the stored
    address (`_api_base` in services/runs.py), such a run would die inside the Job pod."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            seen["url"] = str(request.url)
        return httpx.Response(200, json={"data": [{"id": "solar-pro4"}]})

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("read the public openrouter list for a stored gateway address")

    app = _app(models=refuse, provider_models=handler)
    with TestClient(app) as client:
        store_api_key(app, "openrouter", base_url="https://gateway.example.com")

        response = client.get("/api/models", params={"provider": "openrouter"})

    assert [model["id"] for model in response.json()] == ["solar-pro4"]
    assert seen["url"] == "https://gateway.example.com/v1/models"


def test_openrouters_official_address_still_gets_the_price():
    """The settings screen's Base URL placeholder is that address. Users who saved it as is must
    keep prices, or the experiment definition's cost fields go blank; the destination is the same
    as a registration without an address."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("read the stored key's endpoint for the public openrouter address")

    app = _app(provider_models=refuse)
    with TestClient(app) as client:
        store_api_key(app, "openrouter", base_url="https://openrouter.ai/api")

        response = client.get("/api/models", params={"provider": "openrouter"})

    assert response.status_code == 200
    [model] = response.json()
    assert model["prompt_usd_per_million"] == pytest.approx(0.1)


def test_openrouter_without_any_stored_key_still_gets_the_public_list():
    """This list opens without a key. The rerun form keeps providers without keys, so this screen
    opens without a registration (`ExperimentFormPage` in the frontend).

    With the key lookup ahead of the branch, only one place masks that absence; if it breaks,
    this screen returns 500."""
    app = _app()
    with TestClient(app) as client:
        delete_api_key_row(app, "openrouter")

        response = client.get("/api/models", params={"provider": "openrouter"})

    assert response.status_code == 200
    [model] = response.json()
    assert model["id"] == "google/gemini-2.5-flash-lite"
    assert model["prompt_usd_per_million"] == pytest.approx(0.1)


def test_a_stored_key_the_provider_rejects_is_422_not_502():
    """Not an upstream outage but a dead key, fixable on the settings screen."""

    def dead(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid key"})

    app = _app(provider_models=dead)
    with TestClient(app) as client:
        store_api_key(app, "openai")

        response = client.get("/api/models", params={"provider": "openai"})

    assert response.status_code == 422
    assert response.json()["code"] == "stored_api_key_rejected"


def test_a_keyed_provider_failure_is_a_bad_gateway():
    app = _app(provider_models=_fails)
    with TestClient(app) as client:
        store_api_key(app, "openai")

        assert client.get("/api/models", params={"provider": "openai"}).status_code == 502


def test_a_provider_failure_is_a_bad_gateway():
    with TestClient(_app(models=_fails)) as client:
        response = client.get("/api/models", params={"provider": "openrouter"})

    assert response.status_code == 502
    assert response.json()["code"] == "models_unavailable"


def test_datasets_carry_the_task_count_not_the_task_names():
    with TestClient(_app()) as client:
        response = client.get("/api/datasets", params=ALL)

    assert response.status_code == 200
    assert response.json() == [
        # The seed publishes the datasets runs use.
        _listed(
            "terminal-bench",
            "2.0",
            2,
            "registry",
            published=True,
            registry_description="Terminal-Bench 2.0",
        ),
        # An upstream dataset whose grading script calls a model also needs a grader model.
        _listed("bixbench", "1.5", 1, "registry", takes=True),
        _listed("terminal-bench/terminal-bench-2-1", "sha256:7d7bdc1c", 2, "hub"),
        _listed("datacurve/deep-swe-1-1", "sha256:5affcd53", 1, "hub"),
        # A registry.json name with '/' runs as the Hub package, so it is listed once, from the
        # Hub, with its `org/name` tasks, and can run. Its grading step calls a model.
        _listed("scale-ai/swe-atlas-qna", "sha256:0e26bc03", 1, "hub", takes=True),
        # A custom dataset repo version is its commit; "1.0.6" in registry.json could point at
        # other tasks once rebuilt under the same name.
        _listed("automationbench", IN_HOUSE_SHA, 2, "inhouse", score=AUTOMATIONBENCH_SCORE),
        # The grading step calls a model, so the screen shows the grader model field.
        _listed("reviewbench", IN_HOUSE_SHA, 1, "inhouse", takes=True, score=REVIEWBENCH_SCORE),
        # Entries newly added to the custom dataset repo are listed too.
        _listed("fresh-bench", IN_HOUSE_SHA, 0, "inhouse"),
    ]


def _publish(client, name: str, version: str, published: bool = True):
    return client.put(f"/api/datasets/{name}/{version}/publication", json={"published": published})


def test_a_user_outside_the_admin_list_sees_only_published_runnable_datasets(monkeypatch):
    with TestClient(_app()) as client:
        _publish(client, "bixbench", "1.5")
        # The registry.json version of a name with '/' is not listed, even when published.
        _publish(client, "scale-ai/swe-atlas-qna", "1.0")
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)

        listed = client.get("/api/datasets")
        everything = client.get("/api/datasets", params=ALL)

    assert [item["name"] for item in listed.json()] == ["terminal-bench", "bixbench"]
    assert everything.status_code == 403


def test_an_admin_without_all_sees_only_published_datasets():
    with TestClient(_app()) as client:
        listed = client.get("/api/datasets")

    assert [item["name"] for item in listed.json()] == ["terminal-bench"]


def test_a_new_installation_publishes_only_its_runnable_datasets(monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)
    with TestClient(_app()) as client:
        everything = client.get("/api/datasets", params=ALL).json()
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets").json()

    assert [(item["name"], item["published"], item["published_by"]) for item in everything] == [
        ("terminal-bench", True, None),
        ("bixbench", True, None),
        ("terminal-bench/terminal-bench-2-1", True, None),
        ("datacurve/deep-swe-1-1", True, None),
        ("scale-ai/swe-atlas-qna", True, None),
        ("automationbench", True, None),
        ("reviewbench", True, None),
        ("fresh-bench", True, None),
    ]
    assert [item["name"] for item in listed] == [
        item["name"] for item in everything if item["runnable"]
    ]


def test_datasets_an_admin_unpublished_stay_unpublished_on_later_lists(monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)
    with TestClient(_app()) as client:
        for item in client.get("/api/datasets").json():
            _publish(client, item["name"], item["version"], published=False)
        client.post("/api/datasets/refresh")
        listed = client.get("/api/datasets").json()

    assert listed == []


def test_default_publication_waits_until_every_source_answers(monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)
    hub_up = False

    def registry(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(PACKAGE_REGISTRY_URL) and not hub_up:
            return httpx.Response(503, text="upstream down")
        return _registries(request)

    with TestClient(_app(registry=registry)) as client:
        while_down = client.get("/api/datasets").json()
        hub_up = True
        client.post("/api/datasets/refresh")
        after = client.get("/api/datasets").json()

    assert while_down == []
    assert "terminal-bench/terminal-bench-2-1" in [item["name"] for item in after]
    assert "bixbench" in [item["name"] for item in after]


def test_default_publication_follows_a_version_pinned_while_it_waited(monkeypatch):
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)
    hub_up = False

    def registry(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(PACKAGE_REGISTRY_URL) and not hub_up:
            return httpx.Response(503, text="upstream down")
        return _registries(request)

    with TestClient(_app(registry=registry)) as client:
        client.put("/api/datasets/automationbench/pinned-version", json={"version": OLD_SHA})
        hub_up = True
        client.post("/api/datasets/refresh")
        listed = {item["name"]: item for item in client.get("/api/datasets").json()}

    assert listed["automationbench"]["version"] == OLD_SHA


def test_a_registry_dataset_is_published_per_version():
    """A registry entry is one name and version; other versions are published separately."""
    two_versions = [
        *REGISTRY,
        {"name": "bixbench", "version": "1.6", "tasks": [_task("bix-1-q1"), _task("bix-2-q1")]},
    ]

    def registry(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(PACKAGE_REGISTRY_URL):
            return _registries(request)
        return httpx.Response(200, json=two_versions)

    with TestClient(_app(registry=registry)) as client:
        _publish(client, "bixbench", "1.6")
        listed = client.get("/api/datasets").json()
        everything = client.get("/api/datasets", params=ALL).json()

    assert [(item["name"], item["version"]) for item in listed] == [
        ("terminal-bench", "2.0"),
        ("bixbench", "1.6"),
    ]
    bixbench = [
        (item["version"], item["published"]) for item in everything if item["name"] == "bixbench"
    ]
    assert bixbench == [("1.5", False), ("1.6", True)]


def test_publishing_records_who_and_when_and_unpublishing_clears_them():
    with TestClient(_app()) as client:
        published = _publish(client, "bixbench", "1.5")
        again = _publish(client, "bixbench", "1.5")
        listed = {item["name"]: item for item in client.get("/api/datasets").json()}
        hidden = _publish(client, "bixbench", "1.5", published=False)

    body = published.json()
    assert (body["name"], body["version"], body["published"], body["published_by"]) == (
        "bixbench",
        "1.5",
        True,
        DEMO_USER_EMAIL,
    )
    assert body["published_at"] is not None
    # A version already published keeps its first publish record.
    assert again.json()["published_at"] == body["published_at"]
    assert listed["bixbench"]["published_by"] == DEMO_USER_EMAIL
    assert hidden.json() == {
        "name": "bixbench",
        "version": "1.5",
        "published": False,
        "published_by": None,
        "published_at": None,
    }


def test_the_profile_text_is_kept_per_name_across_versions():
    with TestClient(_app()) as client:
        saved = client.patch(
            "/api/datasets/bixbench/profile",
            json={"title": "BixBench", "recommended_use": "생물정보 과제"},
        )
        everything = client.get("/api/datasets", params=ALL).json()

    assert (saved.json()["title"], saved.json()["description"]) == ("BixBench", "")
    [bixbench] = [item for item in everything if item["name"] == "bixbench"]
    assert (bixbench["title"], bixbench["recommended_use"]) == ("BixBench", "생물정보 과제")


def test_a_package_dataset_profile_is_saved_under_its_full_name():
    with TestClient(_app()) as client:
        saved = client.patch(
            "/api/datasets/datacurve/deep-swe-1-1/profile", json={"note": "검토 전"}
        )

    assert saved.json()["name"] == "datacurve/deep-swe-1-1"
    assert saved.json()["note"] == "검토 전"


def test_a_user_outside_the_admin_list_cannot_change_a_dataset(monkeypatch):
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
    with TestClient(_app()) as client:
        responses = [
            client.patch("/api/datasets/bixbench/profile", json={"note": "x"}),
            _publish(client, "bixbench", "1.5"),
            client.put("/api/datasets/automationbench/pinned-version", json={"version": OLD_SHA}),
            client.post("/api/datasets/refresh"),
        ]

    assert [response.status_code for response in responses] == [403, 403, 403, 403]
    assert responses[0].json()["message"] == deps.DATASET_ADMIN_ONLY


def test_pinning_an_in_house_version_moves_its_publication():
    """A pinned version shows in the list and can be compared with the latest; publishing moves to
    the new version."""
    with TestClient(_app()) as client:
        _publish(client, "automationbench", IN_HOUSE_SHA)
        pinned = client.put(
            "/api/datasets/automationbench/pinned-version", json={"version": OLD_SHA}
        )
        listed = {item["name"]: item for item in client.get("/api/datasets").json()}
        old_tasks = client.get(f"/api/datasets/automationbench/{OLD_SHA}/tasks")

    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["pinned_version"] == OLD_SHA
    automation = listed["automationbench"]
    assert (automation["version"], automation["latest_version"]) == (OLD_SHA, IN_HOUSE_SHA)
    assert (automation["task_count"], automation["published"]) == (1, True)
    assert [task["name"] for task in old_tasks.json()] == ["automationbench__old"]


def test_pinning_a_hub_version_lists_that_digest():
    def registry(request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(query=None))
        if url == f"{PACKAGE_REGISTRY_URL}/dataset_version":
            assert request.url.params["content_hash"] == "eq.0ld"
            return httpx.Response(200, json=[{"id": "dv-old"}])
        if request.url.params.get("dataset_version_id") == "eq.dv-old":
            task = {"package": {"name": "old-task", "org": {"name": "datacurve"}}}
            return httpx.Response(200, json=[{"task_version": task}])
        return _registries(request)

    with TestClient(_app(registry=registry)) as client:
        pinned = client.put(
            "/api/datasets/datacurve/deep-swe-1-1/pinned-version", json={"version": "sha256:0ld"}
        )
        everything = client.get("/api/datasets", params=ALL).json()

    assert pinned.status_code == 200, pinned.text
    [deepswe] = [item for item in everything if item["name"] == "datacurve/deep-swe-1-1"]
    assert (deepswe["version"], deepswe["latest_version"]) == ("sha256:0ld", "sha256:5affcd53")
    assert (deepswe["task_count"], deepswe["published"]) == (1, False)


@pytest.mark.parametrize(
    ("name", "version"),
    [
        # Registry entries are published per version.
        ("bixbench", "1.5"),
        # A commit missing from the custom dataset repo.
        ("automationbench", "2" * 40),
        # Hub pins only by digest; tags and revisions change the version they point at.
        ("datacurve/deep-swe-1-1", "latest"),
        ("datacurve/deep-swe-1-1", "3"),
    ],
)
def test_pinning_refuses_a_registry_dataset_or_an_unknown_version(name, version):
    with TestClient(_app()) as client:
        response = client.put(f"/api/datasets/{name}/pinned-version", json={"version": version})

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("name", "version"),
    [("automationbench", "2" * 40), ("datacurve/deep-swe-1-1", "latest")],
)
def test_pinning_an_unknown_version_answers_its_own_code(name, version):
    """The screen picks its own sentence in the user's language by this code."""
    with TestClient(_app()) as client:
        response = client.put(f"/api/datasets/{name}/pinned-version", json={"version": version})

    assert (response.status_code, response.json()["code"]) == (422, "version_not_found")


def test_pinning_a_hub_digest_the_registry_lacks_answers_its_own_code():
    def registry(request: httpx.Request) -> httpx.Response:
        if str(request.url.copy_with(query=None)) == f"{PACKAGE_REGISTRY_URL}/dataset_version":
            return httpx.Response(200, json=[])
        return _registries(request)

    with TestClient(_app(registry=registry)) as client:
        response = client.put(
            "/api/datasets/datacurve/deep-swe-1-1/pinned-version", json={"version": "sha256:0ld"}
        )

    assert (response.status_code, response.json()["code"]) == (422, "version_not_found")


def test_pinning_refuses_a_hub_name_the_list_does_not_show():
    """A Hub version can exist for a name the list leaves out (no latest tag, or not a listed
    package), so the pin route refuses it rather than failing to find the listed entry."""

    def registry(request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(query=None))
        if url == f"{PACKAGE_REGISTRY_URL}/dataset_version":
            return httpx.Response(200, json=[{"id": "dv-unlisted"}])
        if request.url.params.get("dataset_version_id") == "eq.dv-unlisted":
            task = {"package": {"name": "task-1", "org": {"name": "acme"}}}
            return httpx.Response(200, json=[{"task_version": task}])
        return _registries(request)

    with TestClient(_app(registry=registry)) as client:
        response = client.put(
            "/api/datasets/acme/unlisted/pinned-version", json={"version": "sha256:abc"}
        )

    assert response.status_code == 422
    assert response.json()["code"] == "registry_not_pinnable"


def test_refresh_makes_the_next_list_read_the_registries_again():
    reads: list[str] = []

    def counted(request: httpx.Request) -> httpx.Response:
        if not str(request.url).startswith(PACKAGE_REGISTRY_URL):
            reads.append("registry.json")
        return _registries(request)

    with TestClient(_app(registry=counted)) as client:
        client.get("/api/datasets")
        client.get("/api/datasets")
        refreshed = client.post("/api/datasets/refresh")
        client.get("/api/datasets")

    assert refreshed.status_code == 204
    assert reads == ["registry.json", "registry.json"]


def test_stats_answer_from_the_database_for_a_name_with_a_slash():
    """The aggregate does not ask the registry, so it answers from run records even when the
    registry is down."""
    with TestClient(_app(registry=_fails)) as client:
        response = client.get("/api/datasets/datacurve/deep-swe-1-1/sha256:5affcd53/stats")

    assert response.status_code == 200
    assert (response.json()["tasks"], response.json()["best"]) == ([], None)


def test_task_runs_take_the_task_as_a_query_for_a_name_with_a_slash():
    """Task names may contain '/' too, so they come as a query. Only run records are read, so it
    answers even when the registry is down."""
    with TestClient(_app(registry=_fails)) as client:
        response = client.get(
            "/api/datasets/datacurve/deep-swe-1-1/sha256:5affcd53/task-runs",
            params={"task": "datacurve/fix-git", "result": "failed"},
        )

    assert response.status_code == 200
    assert response.json() == []


def test_an_in_house_dataset_lists_its_tasks_by_directory_name():
    """harbor filters repo dataset tasks by directory name, so the list must use the same names
    for the chosen tasks to actually run."""
    with TestClient(_app()) as client:
        response = client.get(f"/api/datasets/automationbench/{IN_HOUSE_SHA}/tasks")

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == [
        "automationbench__finance-annual-budget-prep",
        "automationbench__sales-multi-hop-lookup",
    ]


def test_an_in_house_dataset_lists_the_tasks_of_an_older_commit():
    """A task set keeps the commit from its creation as its version; its tasks must still show
    after the head moves."""
    with TestClient(_app()) as client:
        response = client.get(f"/api/datasets/automationbench/{OLD_SHA}/tasks")

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == ["automationbench__old"]


@pytest.mark.parametrize("version", ["1" * 40, "1.0.6"])
def test_an_in_house_version_the_repo_does_not_have_is_404(version):
    with TestClient(_app()) as client:
        response = client.get(f"/api/datasets/automationbench/{version}/tasks")

    assert response.status_code == 404


def test_an_unreadable_in_house_commit_leaves_a_clue_in_the_log(capsys):
    """GitHub also returns 404 when the token cannot read a private repo. The response alone cannot
    tell that from a missing version, so the repo and commit are logged.

    Reads stdout instead of `caplog`: at startup `configure_logging` replaces the root handler (the
    same reason as in `test_harness.py`).
    """
    with TestClient(_app()) as client:
        client.get(f"/api/datasets/automationbench/{'1' * 40}/tasks")

    assert f"{REPO_DATASETS_REPO} at {'1' * 40} is not readable" in capsys.readouterr().out


def test_an_in_house_task_lookup_is_a_bad_gateway_when_github_is_down():
    def github_down(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with TestClient(_app(github=github_down)) as client:
        response = client.get(f"/api/datasets/automationbench/{IN_HOUSE_SHA}/tasks")

    assert response.status_code == 502


def test_the_in_house_repo_is_read_once_and_not_for_upstream_tasks():
    """The client keeps the head and that commit's registry.json like the upstream list. Requests
    asking only about upstream dataset tasks do not call the custom dataset repo."""
    calls: list[str] = []

    def counted(request: httpx.Request) -> httpx.Response:
        # Per-task task.toml files are not the registry, so they are not counted.
        if not request.url.path.endswith("/task.toml"):
            calls.append(request.url.path)
        return _in_house(request)

    with TestClient(_app(github=counted)) as client:
        client.get("/api/datasets/terminal-bench/2.0/tasks")
        assert calls == []
        client.get("/api/datasets")
        client.get("/api/datasets")
        client.get(f"/api/datasets/automationbench/{IN_HOUSE_SHA}/tasks")

    assert calls == [
        f"/repos/{REPO_DATASETS_REPO}/commits",
        f"/repos/{REPO_DATASETS_REPO}/contents/registry.json",
    ]


def test_an_in_house_repo_failure_leaves_the_other_datasets_listed():
    def github_down(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with TestClient(_app(github=github_down)) as client:
        listed = client.get("/api/datasets", params=ALL)

    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == [
        "terminal-bench",
        "bixbench",
        "terminal-bench/terminal-bench-2-1",
        "datacurve/deep-swe-1-1",
        "scale-ai/swe-atlas-qna",
    ]


def test_an_empty_dataset_repo_setting_lists_the_public_datasets(monkeypatch):
    """An install without the extra dataset repo lists the public registries only."""
    asked = []

    def github(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return _in_house(request)

    default = Settings.model_fields["repo_datasets_repo"].default
    with TestClient(_app(github=github, repo_datasets_repo=default)) as client:
        everything = client.get("/api/datasets", params=ALL)
        _publish(client, "bixbench", "1.5")
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets")

    assert default == ""
    assert everything.status_code == 200
    assert [(item["name"], item["source"]) for item in everything.json()] == [
        ("terminal-bench", "registry"),
        ("bixbench", "registry"),
        ("terminal-bench/terminal-bench-2-1", "hub"),
        ("datacurve/deep-swe-1-1", "hub"),
        ("scale-ai/swe-atlas-qna", "hub"),
    ]
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["terminal-bench", "bixbench"]
    assert asked == []


def test_a_package_registry_failure_leaves_the_registry_json_datasets_listed():
    def package_registry_down(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(PACKAGE_REGISTRY_URL):
            return httpx.Response(503, text="upstream down")
        return httpx.Response(200, json=REGISTRY)

    with TestClient(_app(registry=package_registry_down)) as client:
        listed = client.get("/api/datasets", params=ALL)
        tasks = client.get("/api/datasets/terminal-bench/2.0/tasks")

    assert listed.status_code == 200
    assert [(item["name"], item["source"]) for item in listed.json()] == [
        ("terminal-bench", "registry"),
        ("bixbench", "registry"),
        ("automationbench", "inhouse"),
        ("reviewbench", "inhouse"),
        ("fresh-bench", "inhouse"),
    ]
    assert [task["name"] for task in tasks.json()] == ["fix-git", "regex-log"]


def test_tasks_are_listed_per_dataset_version():
    with TestClient(_app()) as client:
        response = client.get("/api/datasets/terminal-bench/2.0/tasks")

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == ["fix-git", "regex-log"]


AUTOMATION_TOML = """
artifacts = ["/app/response.txt", { source = "/app/out", destination = "out" }]

[metadata]
difficulty = "hard"
category = "crm"

[agent]
timeout_sec = 3600.0
network_mode = "no-network"

[verifier]
timeout_sec = 600.0
environment_mode = "separate"

[environment]
build_timeout_sec = 900.0
cpus = 2
memory = "2G"
storage_mb = 10240
"""


def _stored(app, client, *rows: tuple[str, str, str, str]) -> None:
    """Insert task.toml rows the sync would have stored; the sync itself is covered by
    `test_task_tomls.py`."""

    async def insert() -> None:
        async with app.state.session_factory() as session:
            session.add_all(
                TaskToml(repo=repo, commit_sha=commit, path=path, content=content)
                for repo, commit, path, content in rows
            )
            await session.commit()

    client.portal.call(insert)


AUTOMATION_ROW = (
    REPO_DATASETS_REPO,
    IN_HOUSE_SHA,
    "datasets/automationbench/automationbench__finance-annual-budget-prep",
    AUTOMATION_TOML,
)


def test_tasks_carry_the_declarations_of_their_task_toml():
    """Only written fields are carried over; unread tasks have only a name."""
    app = _app()
    with TestClient(app) as client:
        _stored(app, client, AUTOMATION_ROW)
        response = client.get(f"/api/datasets/automationbench/{IN_HOUSE_SHA}/tasks")

    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "automationbench__finance-annual-budget-prep",
            "difficulty": "hard",
            "category": "crm",
            "network_mode": "no-network",
            "environment": {
                # The grading step has no declaration, so it gets the base policy, public.
                "verifier_network_mode": "public",
                "agent_timeout_sec": 3600.0,
                "verifier_timeout_sec": 600.0,
                "build_timeout_sec": 900.0,
                "cpus": 2,
                # The old field "2G" converts to MB as harbor does.
                "memory_mb": 2048,
                "storage_mb": 10240,
                "verifier_environment_mode": "separate",
                "artifacts": ["/app/response.txt", "/app/out"],
            },
        },
        {
            "name": "automationbench__sales-multi-hop-lookup",
            "difficulty": None,
            "category": None,
            "network_mode": None,
            "environment": None,
        },
    ]


def test_an_unstored_version_is_requested_from_the_sync_without_reading_github():
    """If the version the screen opened is not stored, return only names and wake the sync; once
    stored, the declarations show."""
    seen: list[str] = []
    body = '[metadata]\ndifficulty = "medium"\n[environment]\nallow_internet = false\n'

    def github(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return _in_house(request)

    app = _app(github=github)
    with TestClient(app) as client:
        before = client.get("/api/datasets/terminal-bench/2.0/tasks")
        requested = set(app.state.task_toml_sync._requested)
        repo, commit = "laude-institute/terminal-bench-2", "69671fb"
        _stored(app, client, (repo, commit, "fix-git", body))
        response = client.get("/api/datasets/terminal-bench/2.0/tasks")

    assert [path for path in seen if "task.toml" in path] == []
    assert before.json()[0]["difficulty"] is None
    assert ("terminal-bench", "2.0") in requested
    [first, _] = response.json()
    assert (first["difficulty"], first["network_mode"]) == ("medium", "no-network")
    assert first["environment"]["agent_timeout_sec"] is None


def test_task_summaries_count_the_stored_declarations_of_published_versions():
    """Return only the count of published versions in one go, so cards do not call tasks per
    version."""
    app = _app()
    with TestClient(app) as client:
        _publish(client, "automationbench", IN_HOUSE_SHA)
        _stored(app, client, AUTOMATION_ROW)
        response = client.get("/api/datasets/task-summaries")

    assert response.status_code == 200
    [summary] = [item for item in response.json() if item["name"] == "automationbench"]
    assert summary == {
        "name": "automationbench",
        "version": IN_HOUSE_SHA,
        "easy": 0,
        "medium": 0,
        "hard": 1,
        "categories": [{"name": "crm", "count": 1}],
    }


def test_a_package_task_reads_its_declarations_from_the_registry_row():
    """A Hub task version row has metadata and the three config fields; artifacts are not in it."""

    def registries(request: httpx.Request) -> httpx.Response:
        table = str(request.url.copy_with(query=None)).removeprefix(f"{PACKAGE_REGISTRY_URL}/")
        if table == "dataset_version":
            return httpx.Response(200, json=[{"id": "dv-2"}])
        if table == "dataset_version_task" and "metadata" in request.url.params["select"]:
            version = {
                "metadata": {"difficulty": "easy", "category": "swe"},
                "agent_config": {"timeout_sec": 900.0},
                "verifier_config": {"timeout_sec": 720.0},
                "environment_config": {"cpus": 1, "memory_mb": 2048, "allow_internet": True},
                "package": {"name": "abs-module-cache-flags", "org": {"name": "datacurve"}},
            }
            return httpx.Response(200, json=[{"task_version": version}])
        return _registries(request)

    with TestClient(_app(registry=registries)) as client:
        response = client.get("/api/datasets/datacurve/deep-swe-1-1/sha256:5affcd53/tasks")

    [task] = response.json()
    assert (task["name"], task["difficulty"], task["category"]) == (
        "datacurve/abs-module-cache-flags",
        "easy",
        "swe",
    )
    assert task["environment"]["verifier_timeout_sec"] == 720.0
    assert task["environment"]["memory_mb"] == 2048
    assert task["environment"]["artifacts"] is None


def test_a_dataset_name_with_a_slash_is_still_addressable():
    with TestClient(_app()) as client:
        response = client.get("/api/datasets/scale-ai/swe-atlas-qna/sha256:0e26bc03/tasks")

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == ["scale-ai/task-6905333b"]


def test_a_package_dataset_lists_its_tasks_by_org_name():
    with TestClient(_app()) as client:
        response = client.get(
            "/api/datasets/terminal-bench/terminal-bench-2-1/sha256:7d7bdc1c/tasks"
        )

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == [
        "terminal-bench/fix-git",
        "terminal-bench/regex-log",
    ]


def test_deepswe_lists_its_tasks_by_org_name():
    # Filtering by bare names makes harbor stop with no matching task.
    with TestClient(_app()) as client:
        response = client.get("/api/datasets/datacurve/deep-swe-1-1/sha256:5affcd53/tasks")

    assert response.status_code == 200
    assert [task["name"] for task in response.json()] == ["datacurve/abs-module-cache-flags"]


def test_an_unknown_dataset_version_is_404():
    with TestClient(_app()) as client:
        response = client.get("/api/datasets/terminal-bench/9.9/tasks")

    assert response.status_code == 404
    assert response.json()["code"] == "dataset_version_not_found"


def test_a_registry_failure_is_a_bad_gateway():
    with TestClient(_app(registry=_fails)) as client:
        assert client.get("/api/datasets").status_code == 502
        assert client.get("/api/datasets/terminal-bench/2.0/tasks").status_code == 502


def test_the_catalog_requires_sign_in_outside_the_demo_fallback(monkeypatch):
    """The server calls upstream on the user's behalf, so this stays closed without login, as with
    github/branches."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        assert client.get("/api/models", params={"provider": "openrouter"}).status_code == 401
        assert client.get("/api/datasets").status_code == 401
        assert client.get("/api/studio-models").status_code == 401
        assert client.get("/api/runtime-models").status_code == 401


def test_models_release_the_connection_before_reaching_the_provider():
    """Holding the connection while waiting on the provider after reading the stored key would let
    one slow provider block the pod's other DB requests."""
    checked_out = []
    pool = {}

    def handler(request: httpx.Request) -> httpx.Response:
        checked_out.append(pool["engine"].checkedout())
        return httpx.Response(200, json={"data": [{"id": "gpt-5.6-terra"}]})

    app = _app(provider_models=handler)
    with TestClient(app) as client:
        pool["engine"] = app.state.engine.pool
        store_api_key(app, "openai")

        assert client.get("/api/models", params={"provider": "openai"}).status_code == 200

    assert checked_out and set(checked_out) == {0}


def test_mean_scored_datasets_carry_their_score_config():
    """The screen picks the Score view by metric and draws bars and text from range and unit."""
    upstream = [
        {"name": "algotune", "version": "1.0", "tasks": [_task("fft_convolution")]},
        {"name": "sldbench", "version": "1.0", "tasks": [_task("moe_scaling_law")]},
    ]

    def registry(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(PACKAGE_REGISTRY_URL):
            return _registries(request)
        return httpx.Response(200, json=upstream)

    with TestClient(_app(registry=registry)) as client:
        listed = {item["name"]: item for item in client.get("/api/datasets", params=ALL).json()}

    assert {
        name: (item["scoring"], item["scoring_method"])
        for name, item in listed.items()
        if name in ("algotune", "sldbench", "reviewbench")
    } == {
        "algotune": (
            {
                "metric": "mean",
                "reward_min": 0,
                "reward_max": None,
                "pass_threshold": None,
                "bar_max": 4,
                "unit": "x",
            },
            "Speedup over baseline. 1× if wrong or slower, 0 if the solver fails to load",
        ),
        "sldbench": (
            {
                "metric": "mean",
                "reward_min": -1,
                "reward_max": 1,
                "pass_threshold": 1,
                "bar_max": 1,
                "unit": "raw",
            },
            "R² of the discovered scaling law, clipped to -1 to 1",
        ),
        "reviewbench": tuple(REVIEWBENCH_SCORE.values()),
    }


def test_bests_come_in_one_request_and_hide_unpublished_versions_from_a_user(monkeypatch):
    """List cards get Best for all versions in one call instead of one aggregate per version.
    Users get only published versions."""
    with TestClient(_app()) as client:
        everything = client.get("/api/datasets/best")
        stats = client.get("/api/datasets/terminal-bench/2.0/stats").json()
        client.put("/api/datasets/terminal-bench/2.0/publication", json={"published": False})
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets/best")

    bests = {(item["name"], item["version"]): item["best"] for item in everything.json()}
    assert stats["best"] is not None
    assert bests[("terminal-bench", "2.0")] == stats["best"]
    assert ("terminal-bench", "2.0") not in {
        (item["name"], item["version"]) for item in listed.json()
    }


def _harbor_environment(monkeypatch, environment: str) -> None:
    configured = get_settings().model_copy(update={"harbor_environment": environment})
    monkeypatch.setattr(catalog_api, "get_settings", lambda: configured)


TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT = "laude-institute/terminal-bench-2", "69671fb"
WITH_IMAGE = '[environment]\ndocker_image = "ghcr.io/example/fix-git:1"\n'
WITHOUT_IMAGE = "[environment]\ncpus = 1\n"


def test_without_a_task_image_builder_a_dataset_counts_the_tasks_it_cannot_run(monkeypatch):
    """The kubernetes environment runs only a declared image, so a task without one fails. Every
    task is read: a dataset where only some declare one stays listed with how many cannot run, one
    where none do cannot run, and a task not stored yet is not counted."""
    _harbor_environment(monkeypatch, "kubernetes")
    app = _app()
    with TestClient(app) as client:
        _stored(
            app,
            client,
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "fix-git", WITHOUT_IMAGE),
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "regex-log", WITH_IMAGE),
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "bix-1-q1", WITHOUT_IMAGE),
            AUTOMATION_ROW,
        )
        _publish(client, "terminal-bench", "2.0")
        _publish(client, "bixbench", "1.5")
        everything = client.get("/api/datasets", params=ALL).json()
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets").json()

    reasons = {
        item["name"]: (
            item["runnable"],
            item["unrunnable_code"],
            item["unrunnable_reason"],
            item["unrunnable_task_count"],
        )
        for item in everything
    }
    assert reasons["terminal-bench"] == (True, None, None, 1)
    assert reasons["bixbench"] == (False, "image_missing", IMAGE_MISSING_UNRUNNABLE, 0)
    # One of its two tasks is stored, without an image; the other is not known yet.
    assert reasons["automationbench"] == (True, None, None, 1)
    assert reasons["reviewbench"] == (True, None, None, 0)
    # A user sees what can run, in part or whole.
    assert [(item["name"], item["unrunnable_task_count"]) for item in listed] == [
        ("terminal-bench", 1)
    ]


def test_on_gke_a_dataset_without_an_image_declaration_stays_runnable(monkeypatch):
    """GKE builds the image from the task's Dockerfile, so the declaration is not needed."""
    _harbor_environment(monkeypatch, "gke")
    app = _app()
    with TestClient(app) as client:
        _stored(app, client, (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "fix-git", WITHOUT_IMAGE))
        everything = client.get("/api/datasets", params=ALL).json()

    [terminal_bench] = [item for item in everything if item["name"] == "terminal-bench"]
    assert (
        terminal_bench["runnable"],
        terminal_bench["unrunnable_code"],
        terminal_bench["unrunnable_task_count"],
    ) == (True, None, 0)


def test_on_kubernetes_a_hub_digest_is_read_once_for_its_image_declaration(monkeypatch):
    """A digest names fixed content, so later lists do not ask the package registry again."""
    _harbor_environment(monkeypatch, "kubernetes")
    asked: list[str] = []

    def registries(request: httpx.Request) -> httpx.Response:
        if "environment_config" in request.url.params.get("select", ""):
            asked.append(request.url.params["dataset_version_id"])
            environment = (
                {"cpus": 1}
                if request.url.params["dataset_version_id"] == "eq.dv-2"
                else {"docker_image": "ghcr.io/example/fix-git:1"}
            )
            version = {
                "metadata": {},
                "agent_config": {},
                "verifier_config": {},
                "environment_config": environment,
                "package": {"name": "first", "org": {"name": "org"}},
            }
            return httpx.Response(200, json=[{"task_version": version}])
        if str(request.url).startswith(f"{PACKAGE_REGISTRY_URL}/dataset_version?"):
            ids = {"eq.7d7bdc1c": "dv-1", "eq.5affcd53": "dv-2", "eq.0e26bc03": "dv-3"}
            return httpx.Response(200, json=[{"id": ids[request.url.params["content_hash"]]}])
        return _registries(request)

    with TestClient(_app(registry=registries)) as client:
        first = client.get("/api/datasets", params=ALL).json()
        second = client.get("/api/datasets", params=ALL).json()

    hub = {item["name"]: item["unrunnable_code"] for item in first if item["source"] == "hub"}
    assert hub == {
        "terminal-bench/terminal-bench-2-1": None,
        "datacurve/deep-swe-1-1": "image_missing",
        "scale-ai/swe-atlas-qna": None,
    }
    assert first == second
    assert sorted(asked) == ["eq.dv-1", "eq.dv-2", "eq.dv-3"]


HUGGING_FACE_URL = "https://huggingface.co/datasets/harborframework/harbor-datasets"
# registry.json entries next to `REGISTRY`: ds-1000 declares an image that cannot be pulled, the
# Hugging Face one declares none, and lawbench is on GitHub but not stored yet.
UNREADABLE_REGISTRY = [
    *REGISTRY,
    {"name": "ds-1000", "version": "head", "tasks": [_task("ds-0")]},
    {
        "name": "spider2-dbt",
        "version": "1.0",
        "tasks": [{**_task("dbt-1"), "git_url": HUGGING_FACE_URL}],
    },
    {"name": "lawbench", "version": "1.0", "tasks": [_task("law-1")]},
]


def _unreadable_registries(request: httpx.Request) -> httpx.Response:
    if str(request.url).startswith(PACKAGE_REGISTRY_URL):
        return _registries(request)
    return httpx.Response(200, json=UNREADABLE_REGISTRY)


BUILDERS = {
    "kubernetes": {"harbor_environment": "kubernetes"},
    "kubernetes-buildkit": {
        "harbor_environment": "kubernetes",
        "harbor_task_buildkit_address": "tcp://buildkitd:1234",
        "harbor_task_build_registry": "registry:5000",
    },
    "gke": {"harbor_environment": "gke"},
}


@pytest.mark.parametrize("builder", BUILDERS.keys())
def test_known_unpullable_datasets_cannot_run_and_hugging_face_ones_run_with_a_builder(
    monkeypatch, builder
):
    """ds-1000 cannot run although it declares an image, whether or not the deployment builds task
    images. A Hugging Face task is judged by its stored declaration like a GitHub one: without an
    image it runs only where images are built. A GitHub task not stored yet is still not counted,
    and a dataset whose tasks declare an image stays runnable."""
    configured = get_settings().model_copy(update=BUILDERS[builder])
    monkeypatch.setattr(catalog_api, "get_settings", lambda: configured)
    app = _app(registry=_unreadable_registries)
    with TestClient(app) as client:
        _stored(
            app,
            client,
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "fix-git", WITH_IMAGE),
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "regex-log", WITH_IMAGE),
            (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "ds-0", WITH_IMAGE),
            # The sync keys a Hugging Face task by its git URL (`task_key`).
            (HUGGING_FACE_URL, TERMINAL_BENCH_COMMIT, "dbt-1", WITHOUT_IMAGE),
        )
        for name, version in (
            ("terminal-bench", "2.0"),
            ("ds-1000", "head"),
            ("spider2-dbt", "1.0"),
            ("lawbench", "1.0"),
        ):
            _publish(client, name, version)
        everything = client.get("/api/datasets", params=ALL).json()
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets").json()

    reasons = {
        item["name"]: (item["unrunnable_code"], item["unrunnable_task_count"])
        for item in everything
    }
    builds = builder != "kubernetes"
    assert reasons["ds-1000"] == ("image_missing", 0)
    assert reasons["spider2-dbt"] == (None if builds else "image_missing", 0)
    assert reasons["lawbench"] == (None, 0)
    assert reasons["terminal-bench"] == (None, 0)
    users = {item["name"] for item in listed}
    assert {"lawbench", "terminal-bench"} <= users
    assert "ds-1000" not in users
    assert ("spider2-dbt" in users) == builds


# registry.json entries next to `REGISTRY` whose tasks start from Compose without an image
# (`COMPOSE_WITHOUT_IMAGE`): every kumo 1.0 task does, and seta-env 1.0 task "890" does while "1"
# does not.
COMPOSE_REGISTRY = [
    *REGISTRY,
    {"name": "kumo", "version": "1.0", "tasks": [_task("kumo-0"), _task("kumo-1")]},
    {"name": "seta-env", "version": "1.0", "tasks": [_task("890"), _task("1")]},
]


def _compose_registries(request: httpx.Request) -> httpx.Response:
    if str(request.url).startswith(PACKAGE_REGISTRY_URL):
        return _registries(request)
    return httpx.Response(200, json=COMPOSE_REGISTRY)


@pytest.mark.parametrize("deployment", BUILDERS.keys())
def test_known_compose_tasks_cannot_run_where_the_kubernetes_environment_runs_them(
    monkeypatch, deployment
):
    """The kubernetes environment refuses a task that starts from Compose without an image, builder
    or not, so such a dataset cannot run there and one with some such tasks counts them. gke runs
    them, so there nothing changes. Nothing is read: the Compose tasks are not stored."""
    configured = get_settings().model_copy(update=BUILDERS[deployment])
    monkeypatch.setattr(catalog_api, "get_settings", lambda: configured)
    app = _app(registry=_compose_registries)
    with TestClient(app) as client:
        _stored(app, client, (TERMINAL_BENCH_REPO, TERMINAL_BENCH_COMMIT, "1", WITH_IMAGE))
        for name, version in (("kumo", "1.0"), ("seta-env", "1.0")):
            _publish(client, name, version)
        everything = client.get("/api/datasets", params=ALL).json()
        monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER)
        listed = client.get("/api/datasets").json()

    reasons = {
        item["name"]: (item["unrunnable_code"], item["unrunnable_task_count"])
        for item in everything
    }
    runs_compose = deployment == "gke"
    assert reasons["kumo"] == (None if runs_compose else "image_missing", 0)
    assert reasons["seta-env"] == (None, 0 if runs_compose else 1)
    users = {item["name"] for item in listed}
    assert "seta-env" in users
    assert ("kumo" in users) == runs_compose
