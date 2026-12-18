"""Run Epic: Dataset/Task set, Agent/Experiment, submit/list/stop Run."""

import httpx
import pytest

from .helpers import expect, require_routes

pytestmark = [
    pytest.mark.scenario,
]


def test_run_lifecycle(scenario_client, monkeypatch):
    client = scenario_client
    require_routes(
        client,
        "Run",
        ["/api/datasets", "/api/task-sets", "/api/runs/batch", "/api/runs/{}", "/api/runs/{}/stop"],
    )
    experiment = expect(client.post("/api/experiments", json={"name": "Scenario"}), 201)

    from studio.api.api_keys import get_llm_client
    from studio.api.catalog import get_openrouter_client, get_registry_client
    from studio.providers.harbor.registry import HarborRegistryClient
    from studio.providers.llm.openai_compatible import LlmClient
    from studio.providers.llm.openrouter import OpenRouterClient
    from studio.services import bench

    async def registry():
        async with HarborRegistryClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json=[
                        {
                            "name": "terminal-bench",
                            "version": "2.0",
                            "tasks": [
                                {
                                    "name": "hello",
                                    "path": "hello",
                                    "git_url": "https://github.com/example/tasks.git",
                                    "git_commit_id": "a" * 40,
                                }
                            ],
                        }
                    ],
                )
            )
        ) as provider:
            yield provider

    async def no_packages(self):
        return []

    monkeypatch.setattr(HarborRegistryClient, "list_package_datasets", no_packages)

    async def models():
        async with OpenRouterClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "test/model",
                                "context_length": 8192,
                                "pricing": {"prompt": "0.001", "completion": "0.002"},
                            }
                        ]
                    },
                )
            )
        ) as provider:
            yield provider

    async def llm():
        async with LlmClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": []}))
        ) as provider:
            yield provider

    client.app.dependency_overrides[get_registry_client] = registry
    client.app.dependency_overrides[get_openrouter_client] = models
    client.app.dependency_overrides[get_llm_client] = llm
    starts, stops = [], []

    async def start(**kwargs):
        starts.append(kwargs)
        return bench.BenchRun(run_id=kwargs["run_id"], phase=bench.BenchPhase.PENDING)

    async def stop(run_id, cluster):
        stops.append(run_id)

    monkeypatch.setattr(bench, "start", start)
    monkeypatch.setattr(bench, "stop", stop)

    # Reading state must not consult a live cluster after submission.
    async def status(*args, **kwargs):
        return bench.BenchRun(run_id=starts[0]["run_id"], phase=bench.BenchPhase.PENDING)

    monkeypatch.setattr(bench, "get", status)

    expect(client.put("/api/datasets/terminal-bench/2.0/publication", json={"published": True}))
    datasets = expect(client.get("/api/datasets"))
    assert any(row["name"] == "terminal-bench" for row in datasets)
    task_set = expect(
        client.post(
            "/api/task-sets",
            json={
                "name": "scenario-set",
                "dataset": "terminal-bench",
                "dataset_version": "2.0",
                "task_names": ["hello"],
            },
        ),
        201,
    )
    assert expect(client.patch(f"/api/task-sets/{task_set['id']}", json={"locked": True}))["locked"]
    duplicate = expect(
        client.post(
            "/api/task-sets",
            json={
                "name": "scenario-copy",
                "dataset": task_set["dataset"],
                "dataset_version": task_set["dataset_version"],
                "task_names": task_set["task_names"],
            },
        ),
        201,
    )
    assert duplicate["task_names"] == ["hello"]
    agent = expect(
        client.post(
            f"/api/experiments/{experiment['id']}/agents",
            json={"name": "scenario-agent", "runtime": "terminus-2"},
        ),
        201,
    )
    expect(client.put("/api/me/api-keys/openrouter", json={"api_key": "scenario-provider-key"}))
    submitted = expect(
        client.post(
            "/api/runs",
            json={
                "experiment_id": experiment["id"],
                "agent_id": agent["id"],
                "run_name": "scenario-run",
                "model": "openrouter/test/model",
                "task_set_id": task_set["id"],
                "n_concurrent_trials": 1,
            },
        ),
        201,
    )
    assert len(starts) == 1
    assert submitted["status"] == "queued"
    run_id = submitted["id"]
    assert expect(client.get(f"/api/runs/{run_id}"))["id"] == run_id
    listed = expect(client.get("/api/runs"))
    assert run_id in [row["id"] for row in listed]
    expect(client.post(f"/api/runs/{run_id}/stop"))
    assert stops == [submitted["run_id"]]
    assert expect(client.get(f"/api/runs/{run_id}"))["status"] == "stopped"
