"""Fork Epic: Register rollout, inspect a step, create idempotent Fork and inspect lineage."""

import json

import pytest

from .helpers import TRIAL, artifacts, expect, finished_run, object_store

pytestmark = pytest.mark.scenario


def test_fork(scenario_client, monkeypatch):
    client = scenario_client
    expect(client.get("/api/rollouts"))

    from studio.api.rollouts import _executor

    trajectory = [
        {
            "schema_version": "ATIF-v1.4",
            "session_id": "scenario",
            "agent": {"name": "mini-swe-agent", "version": "1"},
            "steps": [
                {"step_id": 1, "source": "user", "message": "solve hello"},
                {
                    "step_id": 2,
                    "source": "agent",
                    "message": "inspect",
                    "tool_calls": [
                        {
                            "tool_call_id": "call-1",
                            "function_name": "bash",
                            "arguments": {"command": "ls"},
                        }
                    ],
                },
                {
                    "step_id": 3,
                    "source": "agent",
                    "observation": {"results": [{"source_call_id": "call-1", "content": "hello"}]},
                },
            ],
        }
    ]
    started = []

    class Executor:
        async def trajectory(self, db, rollout):
            return trajectory

        async def start(self, db, rollout, spec, parent):
            started.append(spec)

    client.app.dependency_overrides[_executor] = lambda: Executor()

    run_id, runner_id, _ = finished_run(client, reward=0.0)
    objects = object_store(client, monkeypatch)
    prefix = artifacts(objects, runner_id, reward=0.0)
    objects[prefix + f"{TRIAL}/agent/trajectory.json"] = json.dumps(trajectory[0])
    registered = expect(client.post(f"/api/runs/{run_id}/rollout", params={"trial": TRIAL}))
    parent_id = registered["id"]
    assert (
        expect(client.post(f"/api/runs/{run_id}/rollout", params={"trial": TRIAL}))["id"]
        == parent_id
    )
    parent = expect(client.get(f"/api/rollouts/{parent_id}"))
    assert parent["harness"] == "mini-swe-agent"
    step = expect(client.get(f"/api/rollouts/{parent_id}/steps/0/2"))
    assert step["tool_calls"][0]["function_name"] == "bash"
    payload = {
        "forked_from": {"part": 0, "step_id": 2},
        "edits": [{"type": "append_user_message", "content": "check the test first"}],
    }
    url = f"/api/rollouts/{parent_id}/forks"
    fork = expect(client.post(url, json=payload, headers={"Idempotency-Key": "scenario-fork"}), 201)
    again = expect(client.post(url, json=payload, headers={"Idempotency-Key": "scenario-fork"}))
    assert again["id"] == fork["id"] and len(started) == 1
    assert fork["forked_from"]["rollout_id"] == parent_id
    assert fork["spec"]["edits"] == payload["edits"]
    assert [row["id"] for row in expect(client.get(url))] == [fork["id"]]
    assert expect(client.get(f"/api/rollouts/{fork['id']}"))["status"] == "queued"
