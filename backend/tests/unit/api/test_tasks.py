import json
from base64 import b64encode

import httpx
import pytest
from fastapi.testclient import TestClient

from studio.api.agents import get_github_client
from studio.api.catalog import get_registry_client
from studio.main import create_app
from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import HarborRegistryClient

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
    }
]

INSTRUCTION = "I just made some changes to my personal site and checked out master."


def _app(files: dict[str, str], entries: list[dict] | None = None):
    app = create_app()

    def github_handler(request: httpx.Request) -> httpx.Response:
        for suffix, body in files.items():
            if request.url.path.endswith(suffix):
                return httpx.Response(
                    200,
                    json={"encoding": "base64", "content": b64encode(body.encode()).decode()},
                )
        return httpx.Response(404, json={"message": "Not Found"})

    def registry_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=entries if entries is not None else REGISTRY)

    app.dependency_overrides[get_github_client] = lambda: GitHubClient(
        token=None, transport=httpx.MockTransport(github_handler)
    )
    app.dependency_overrides[get_registry_client] = lambda: HarborRegistryClient(
        transport=httpx.MockTransport(registry_handler)
    )
    return app


QUERY = {"dataset": "terminal-bench", "version": "2.0", "task": "fix-git"}


def test_a_task_definition_carries_the_statement_and_its_source():
    with TestClient(_app({"instruction.md": INSTRUCTION})) as client:
        response = client.get("/api/tasks", params=QUERY)

    assert response.status_code == 200
    body = response.json()
    assert body["instruction"] == INSTRUCTION
    # Without the source there is no way to check what the screen showed.
    assert body["git_commit_id"] == "69671fb"
    assert body["version"] == "2.0"


def test_the_version_the_registry_actually_had_comes_back():
    with TestClient(_app({"instruction.md": INSTRUCTION})) as client:
        response = client.get("/api/tasks", params={**QUERY, "version": "terminal-bench-2-1"})

    # Show the definition even if the version the run recorded left the registry. The response's
    # version says what was picked instead, and the screen writes it on the source line.
    assert response.json()["version"] == "2.0"


def test_a_task_the_registry_cannot_place_is_404():
    with TestClient(_app({"instruction.md": INSTRUCTION})) as client:
        response = client.get("/api/tasks", params={**QUERY, "task": "nonesuch"})

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_an_unreachable_registry_is_502():
    def app_with_dead_registry():
        app = _app({"instruction.md": INSTRUCTION})

        def dead(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no route to host", request=request)

        app.dependency_overrides[get_registry_client] = lambda: HarborRegistryClient(
            transport=httpx.MockTransport(dead)
        )
        return app

    with TestClient(app_with_dead_registry()) as client:
        assert client.get("/api/tasks", params=QUERY).status_code == 502


def test_an_unreachable_github_is_502():
    app = _app({"instruction.md": INSTRUCTION})

    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    app.dependency_overrides[get_github_client] = lambda: GitHubClient(
        token=None, transport=httpx.MockTransport(dead)
    )

    with TestClient(app) as client:
        assert client.get("/api/tasks", params=QUERY).status_code == 502


def _limited_github(token: str | None, status: int = 403) -> GitHubClient:
    def limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            headers={"x-ratelimit-remaining": "0"},
            json={"message": "API rate limit exceeded"},
        )

    return GitHubClient(token=token, transport=httpx.MockTransport(limited))


@pytest.mark.parametrize("status", [403, 429])
def test_a_rate_limit_without_a_token_names_the_limit_and_logs_what_to_set(status, capsys):
    app = _app({"instruction.md": INSTRUCTION})
    app.dependency_overrides[get_github_client] = lambda: _limited_github(None, status)

    with TestClient(app) as client:
        response = client.get("/api/tasks", params=QUERY)

    assert response.status_code == 502
    assert response.json()["code"] == "github_rate_limited_without_token"
    # The person at the screen cannot set the token, so only the server log names it.
    assert response.json()["message"] == (
        "The GitHub request limit was exceeded. Try again in a moment, or contact an Admin."
    )
    # Reads stdout: the app replaces the root handler at startup, so caplog sees nothing.
    assert "Set GITHUB_TOKEN" in capsys.readouterr().out


def test_a_rate_limit_reached_after_the_statement_is_read_is_not_a_partial_definition():
    app = _app({"instruction.md": INSTRUCTION})

    def limited_after_the_statement(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("instruction.md"):
            return httpx.Response(
                200,
                json={"encoding": "base64", "content": b64encode(INSTRUCTION.encode()).decode()},
            )
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={})

    app.dependency_overrides[get_github_client] = lambda: GitHubClient(
        token=None, transport=httpx.MockTransport(limited_after_the_statement)
    )

    with TestClient(app) as client:
        response = client.get("/api/tasks", params=QUERY)

    assert response.status_code == 502
    assert response.json()["code"] == "github_rate_limited_without_token"


def test_a_rate_limit_with_a_token_stays_the_plain_502():
    app = _app({"instruction.md": INSTRUCTION})
    app.dependency_overrides[get_github_client] = lambda: _limited_github("t-1")

    with TestClient(app) as client:
        response = client.get("/api/tasks", params=QUERY)

    assert response.status_code == 502
    assert response.json()["code"] == "task_definition_unavailable"


def test_a_malformed_tests_config_is_502():
    files = {"instruction.md": INSTRUCTION, "tests/config.json": json.dumps({"repo": "x"})}

    with TestClient(_app(files)) as client:
        # A malformed 200 is a dataset repo problem, not our bug.
        assert client.get("/api/tasks", params=QUERY).status_code == 502


def test_an_in_house_task_opens_at_the_commit_the_run_recorded():
    """A dataset missing from the upstream registry is located through registry.json at the run's
    recorded commit, so the definition that run used still opens after HEAD moves."""
    sha = "cbdad5072e9f85a5b378d7f907841bc7c4927284"
    task = "automationbench__sales-multi-hop-lookup"
    registry = [
        {
            "name": "automationbench",
            "version": "1.0.6",
            "description": "",
            "tasks": [{"name": task, "path": f"datasets/automationbench/{task}"}],
        }
    ]
    reads: list[tuple[str, str]] = []
    app = _app({})

    def github_handler(request: httpx.Request) -> httpx.Response:
        reads.append((request.url.path, request.url.params["ref"]))
        if request.url.params["ref"] != sha:
            return httpx.Response(404, json={"message": "No commit found for the ref"})
        body = {
            "registry.json": json.dumps(registry),
            "instruction.md": INSTRUCTION,
        }.get(request.url.path.rsplit("/", 1)[-1])
        if body is None:
            return httpx.Response(404, json={"message": "Not Found"})
        content = b64encode(body.encode()).decode()
        return httpx.Response(200, json={"encoding": "base64", "content": content})

    github = GitHubClient(token=None, transport=httpx.MockTransport(github_handler))
    app.dependency_overrides[get_github_client] = lambda: github
    app.dependency_overrides[get_registry_client] = lambda: HarborRegistryClient(
        github=github, repo_datasets_repo="example-org/harbor-datasets"
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/tasks", params={"dataset": "automationbench", "version": sha, "task": task}
        )
        # A commit missing from the repository is a missing definition, not an upstream outage.
        missing = client.get(
            "/api/tasks", params={"dataset": "automationbench", "version": "1" * 40, "task": task}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["instruction"] == INSTRUCTION
    assert (body["git_url"], body["git_commit_id"], body["path"]) == (
        "https://github.com/example-org/harbor-datasets.git",
        sha,
        f"datasets/automationbench/{task}",
    )
    assert missing.status_code == 404
    contents = "/repos/example-org/harbor-datasets/contents"
    assert reads[:2] == [
        (f"{contents}/registry.json", sha),
        (f"{contents}/datasets/automationbench/{task}/instruction.md", sha),
    ]
