"""Compare Epic: Compare two finished Runs, inspect task deltas, save and reopen report, export
the Summary table and the By task sheets."""

import io

import pytest
from openpyxl import load_workbook

from .helpers import artifacts, expect, finished_run, object_store, require_routes

pytestmark = pytest.mark.scenario


COMPARE_ROUTES = (
    "/api/insights/compare",
    "/api/insights/compare/stats",
    "/api/insights/compare/conditions",
    "/api/insights/compare-reports",
    "/api/insights/compare-reports/{}",
    "/api/insights/compare/summary.xlsx",
)
EXPORT = "/api/insights/compare/summary.xlsx"


# The By task metric picker's labels and the field each one reads; None is success.
TASK_SHEETS = {
    "Success \u2215 attempts": None,
    "Avg cost per task": "cost_usd",
    "Input tokens": "tokens_input",
    "Output tokens": "tokens_output",
    "Cache hit rate": "cache_hit_rate",
    "Tool calls": "tool_calls",
    "LLM calls": "llm_calls",
}


def export_sheets(response):
    """The exported sheets by title, each one's rows header first."""
    assert response.status_code == 200, response.text
    book = load_workbook(io.BytesIO(response.content))
    assert book.sheetnames == ["Summary", *TASK_SHEETS]
    return {
        sheet.title: [[cell.value for cell in row] for row in sheet.iter_rows()]
        for sheet in book.worksheets
    }


def summary_rows(response):
    """The rows of the exported Summary sheet, header first."""
    return export_sheets(response)["Summary"]


def screen_value(cell, metric):
    """The number a By task cell shows: solved attempts for success, else the metric's mean."""
    if cell is None:
        return None
    if metric is None:
        return cell["success_rate"] * cell["planned"]
    value = (cell["metrics"].get(metric) or {}).get("value")
    return "Not recorded" if value is None and metric == "llm_calls" else value


def test_compare(scenario_client, monkeypatch):
    client = scenario_client
    require_routes(client, "Compare", COMPARE_ROUTES)
    baseline, base_runner, experiment_id = finished_run(client, reward=0.0)
    candidate, new_runner, _ = finished_run(
        client, experiment_id=experiment_id, model="openrouter/test/candidate"
    )
    objects = object_store(client, monkeypatch)
    artifacts(objects, base_runner, reward=0.0)
    artifacts(objects, new_runner)
    groups = [
        {"name": "baseline", "run_ids": [baseline]},
        {"name": "candidate", "run_ids": [candidate]},
    ]
    comparison = expect(client.post("/api/insights/compare", json={"groups": groups}))
    assert [group["success_rate"]["value"] for group in comparison["groups"]] == [0.0, 1.0]
    assert comparison["tasks"]
    stats = expect(client.post("/api/insights/compare/stats", json={"groups": groups}))
    assert stats[1]["success_rate"]["observed"] == 1
    conditions = expect(
        client.post(
            "/api/insights/compare/conditions",
            json={"groups": [[baseline], [candidate]], "baseline": 0},
        )
    )
    fields = {field["name"]: field["values"] for field in conditions["conditions"]}
    assert fields.get("model") == [["openrouter/test/model"], ["openrouter/test/candidate"]]
    baseline_axes, candidate_axes = conditions["axes"]
    assert baseline_axes is None and candidate_axes is not None
    assert (candidate_axes["model"], candidate_axes["harness"]) == ("differs", "match")

    # The Summary table as the Export button gets it, then with a personal API token.
    token = expect(
        client.post("/api/me/api-tokens", json={"name": "export", "expires_in_days": 30}), 201
    )
    bearer = {"Authorization": f"Bearer {token['token']}"}
    request = {"groups": groups, "baseline": 0}
    sheets = export_sheets(client.post(EXPORT, json=request))
    summary = sheets["Summary"]
    assert summary[0][:3] == ["Run", "Success", "Success Δ"]
    assert [row[:3] for row in summary[1:]] == [["baseline", 0, None], ["candidate", 1, 1]]
    assert export_sheets(client.post(EXPORT, json=request, headers=bearer)) == sheets
    # Every By task sheet holds every in-scope task with the values the screen shows.
    in_scope = [row for row in comparison["tasks"] if row["in_scope"]]
    assert len(in_scope) == comparison["tasks_in_scope"]
    for title, metric in TASK_SHEETS.items():
        header, *rows = sheets[title]
        assert header == ["Task", "baseline", "baseline Δ", "candidate", "candidate Δ"]
        assert [[row[0], *row[1::2]] for row in rows] == [
            [task["task"], *(screen_value(cell, metric) for cell in task["cells"])]
            for task in in_scope
        ]
    success = sheets["Success \u2215 attempts"][1:]
    assert [row[4] for row in success] == [1] * len(in_scope)
    root = "/api/insights/compare-reports"
    assert expect(client.get(root, params={"experiment_id": str(experiment_id)})) == []
    report = expect(
        client.post(
            root,
            json={
                "experiment_id": str(experiment_id),
                "title": "Scenario report",
                "question": "Did the candidate improve?",
                "primary_metric": "success_rate",
                "groups": groups,
                "base_group": 1,
            },
        ),
        201,
    )
    assert expect(client.get(f"{root}/{report['id']}")) == report
    # A reopened report exports with its own groups and baseline, here the candidate.
    saved = summary_rows(
        client.post(
            EXPORT,
            json={"groups": report["groups"], "baseline": report["base_group"]},
            headers=bearer,
        )
    )
    assert [row[0] for row in saved[1:]] == [group["name"] for group in report["groups"]]
    assert [row[2] for row in saved[1:]] == [-1, None]
    listed = expect(client.get(root, params={"experiment_id": str(experiment_id)}))
    assert [row["id"] for row in listed] == [report["id"]]
    expect(client.delete(f"{root}/{report['id']}"), 204)
    expect(client.get(f"{root}/{report['id']}"), 404)
