"""Trace Epic: Finished Run, model/tool timeline with usage, artifact file, ZIP and table export."""

import io
import json
import zipfile

import pytest
from openpyxl import load_workbook

from .helpers import (
    TRACE,
    TRIAL,
    artifacts,
    expect,
    finished_run,
    object_store,
    require_routes,
)

pytestmark = [
    pytest.mark.scenario,
]


TRACE_ROUTES = (
    "/api/runs/{}/trace",
    "/api/runs/{}/problems/files",
    "/api/runs/{}/problems/raw",
    "/api/runs/{}/bundle",
    "/api/run-variants/{}/problems.xlsx",
)


def workbook_rows(response):
    """Each sheet's title and rows, in sheet order."""
    assert response.status_code == 200, response.text
    book = load_workbook(io.BytesIO(response.content))
    return [
        (sheet.title, [[cell.value for cell in row] for row in sheet.iter_rows()])
        for sheet in book.worksheets
    ]


def test_trace(scenario_client, monkeypatch):
    client = scenario_client
    require_routes(client, "Trace", TRACE_ROUTES)
    run_id, runner_id, _ = finished_run(client)
    objects = object_store(client, monkeypatch, traces=True)
    artifacts(objects, runner_id)
    nodes = []
    for span_id, kind in (("llm1", "llm"), ("tool1", "tool")):
        nodes.append(
            json.dumps(
                {
                    "trace_id": TRACE,
                    "span_id": span_id,
                    "parent_span_id": None,
                    "type": kind,
                    "name": "scenario",
                    "start": 100.0,
                    "end": 101.0,
                    "input": json.dumps("prompt"),
                    "output": json.dumps("answer"),
                    "ok": True,
                    "error": None,
                    "attrs": json.dumps(
                        {
                            "usage": {
                                "input": 11,
                                "output": 7,
                                "cache_read": 2,
                                "cost": 0.25,
                            },
                            "usage_raw": {"completion_tokens_details": {"reasoning_tokens": 3}},
                        }
                    )
                    if kind == "llm"
                    else "{}",
                }
            )
        )
    objects[f"gs://scenario-traces/spans/{TRACE}-0000000000000001.jsonl"] = "\n".join(nodes)
    trace = expect(client.get(f"/api/runs/{run_id}/trace", params={"trial": TRIAL}))
    assert trace["trace_id"] == TRACE
    assert {node["kind"] for node in trace["nodes"]} == {"llm", "tool"}
    llm = next(node for node in trace["nodes"] if node["kind"] == "llm")
    assert llm["start"] < llm["end"]
    assert llm["usage"]["input_tokens"] == 11
    assert llm["usage"]["output_tokens"] == 7
    assert llm["usage"]["cached_tokens"] == 2
    assert llm["usage"]["reasoning_tokens"] == 3
    assert llm["usage"]["cost_usd"] == 0.25
    files = expect(client.get(f"/api/runs/{run_id}/problems/files", params={"task": "hello"}))
    assert any(row["path"] == "trial.log" for row in files)
    raw = client.get(
        f"/api/runs/{run_id}/problems/raw", params={"task": "hello", "path": "trial.log"}
    )
    assert raw.status_code == 200 and "scenario artifact" in raw.text
    bundle = client.get(f"/api/runs/{run_id}/bundle")
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        assert "manifest.json" in archive.namelist()
        assert archive.read(f"{TRIAL}/trial.log") == b"scenario artifact\n"

    # The Run's All tab as one file, once as the Export button gets it and once with a personal
    # API token: the Problems × repeats sheet, then the Repeats sheet.
    variant = expect(client.get(f"/api/runs/{run_id}"))["variant_id"]
    token = expect(
        client.post("/api/me/api-tokens", json={"name": "export", "expires_in_days": 30}), 201
    )
    bearer = {"Authorization": f"Bearer {token['token']}"}
    url = f"/api/run-variants/{variant}/problems.xlsx"
    params = {"task_filter": "solved", "tz": "UTC"}
    (problems_title, problems), (repeats_title, repeats) = workbook_rows(
        client.get(url, params=params)
    )
    assert problems_title == "Problems × repeats"
    assert problems == [["Task", "#1", "Solved", "Failure causes"], ["hello", "resolved", 1, None]]
    assert repeats_title == "Repeats"
    assert repeats[0] == ["#", "Status", "Score", "Success", "Cost", "Duration", "Started"]
    assert repeats[1][:5] == [1, "completed", 1, 1, 0.1]
    assert workbook_rows(client.get(url, params=params, headers=bearer)) == [
        (problems_title, problems),
        (repeats_title, repeats),
    ]
