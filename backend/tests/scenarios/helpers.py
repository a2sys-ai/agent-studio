"""Small fixture builders. API assertions live in the individual Epic files."""

import json
import re
from uuid import uuid4

ADMIN = "admin@example.com"
MEMBER = "member@example.com"
TRIAL = "hello__scenario"
TRACE = "0123456789abcdef0123456789abcdef"


def expect(response, status=200):
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def finished_run(client, *, reward=1.0, experiment_id=None, model="openrouter/test/model"):
    """Completed runner output is a fixture; execution and scoring belong to installation tests."""

    async def insert():
        from studio.database.tables import Experiment, Run, RunStatus, RunVariant

        async with client.app.state.session_factory() as session:
            experiment = (
                await session.get(Experiment, experiment_id)
                if experiment_id
                else Experiment(name="Scenario", owner=ADMIN)
            )
            variant = RunVariant(experiment=experiment)
            run = Run(
                variant=variant,
                run_id=f"scenario-{uuid4().hex[:10]}",
                agent="terminus-2",
                agent_ref="main",
                provider="openrouter",
                model=model,
                benchmark="terminal-bench",
                subset="2.0",
                status=RunStatus.COMPLETED,
                resolved=int(reward),
                done=1,
                cost_usd=0.1,
                run_by=ADMIN,
                task_names=["hello"],
                source_uri="gs://scenario-results/runs/",
            )
            session.add(run)
            await session.commit()
            return str(run.id), run.run_id, experiment.id

    return client.portal.call(insert)


def require_routes(client, epic, paths):
    """Fail with AssertionError before an Epic's own imports while its routes are absent."""
    registered = {re.sub(r"\{[^}]*\}", "{}", path) for path in client.app.openapi()["paths"]}
    missing = [path for path in paths if path not in registered]
    assert not missing, f"{epic} routes are not registered: {missing}"


def object_store(client, monkeypatch, *, traces=False):
    """Replace object storage I/O, leaving trace parsing, aggregation and ZIP assembly real."""
    from studio.api.runs import get_gcs_client
    from studio.providers.gcp.gcs import GCSNotFound, GCSObject

    objects = {}

    class Store:
        async def read_text(self, source_uri, name):
            key = source_uri.rstrip("/") + "/" + name
            if key not in objects:
                raise GCSNotFound(key)
            return objects[key]

        async def list_objects(self, source_uri, name=""):
            prefix = source_uri.rstrip("/") + "/"
            return [
                GCSObject(name=key[len(prefix) :], size=len(body.encode()))
                for key, body in objects.items()
                if key.startswith(prefix + name)
            ]

        async def read_chunks(self, source_uri, name):
            yield (await self.read_text(source_uri, name)).encode()

    store = Store()
    client.app.dependency_overrides[get_gcs_client] = lambda: store
    if traces:
        # Trace-only names; scenarios of other Epics must not need them.
        from studio.api.runs import get_trace_gcs_client, get_trace_source_uri

        client.app.dependency_overrides[get_trace_gcs_client] = lambda: store
        client.app.dependency_overrides[get_trace_source_uri] = lambda: "gs://scenario-traces/spans"
    return objects


def artifacts(objects, run_id, *, reward=1.0):
    prefix = f"gs://scenario-results/runs/jobs/{run_id}/"
    result = {
        "task_name": "terminal-bench/hello",
        "trial_name": TRIAL,
        "verifier_result": {"rewards": {"reward": reward}},
        "exception_info": None,
    }
    objects[prefix + "result.json"] = json.dumps(
        {
            "stats": {
                "evals": {
                    "scenario": {
                        "reward_stats": {"reward": {str(reward): [TRIAL]}},
                        "exception_stats": {},
                    }
                }
            }
        }
    )
    objects[prefix + f"{TRIAL}/result.json"] = json.dumps(result)
    objects[prefix + f"{TRIAL}/trial.log"] = "scenario artifact\n"
    objects[prefix + f"{TRIAL}/agent/acp-summary.json"] = json.dumps(
        {"session": {"sessionId": TRACE}}
    )
    return prefix
