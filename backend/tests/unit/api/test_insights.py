import asyncio
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete

from run_variants import fresh_variant
from studio.core.config import get_settings
from studio.database.tables import (
    Run,
    RunStatus,
)
from studio.main import create_app
from studio.models.run import ProblemResult
from studio.services import compare as compare_service
from studio.services.xlsx import MEDIA_TYPE as XLSX

# Seeded history shares the database, so this file uses its own Agent name to filter to its runs.
BENCH = "dash-bench"
AGENT = "dash-agent"

BASE = {
    "agent": AGENT,
    "agent_ref": "main",
    "model": "openrouter/google/gemini-2.5-flash-lite",
    "benchmark": BENCH,
    "subset": "core",
    "status": RunStatus.COMPLETED,
    "cost_usd": 0,
}


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


SCORED = {"resolved": 1, "done": 1}


def insert_compared(app, rows: list[dict]) -> list[str]:
    """Insert runs to compare and return their ids in insertion order."""

    async def _insert() -> list[str]:
        async with app.state.session_factory() as session:
            runs = [
                Run(
                    run_id=f"cmp-{index}",
                    task_names=["fix-git"],
                    variant=fresh_variant(),
                    **{**BASE, **SCORED, **row},
                )
                for index, row in enumerate(rows)
            ]
            session.add_all(runs)
            await session.commit()
            return [str(run.id) for run in runs]

    return asyncio.run(_insert())


@pytest.fixture
def graded(monkeypatch):
    """Stand in for GCS: every run solved fix-git."""

    async def _results(_gcs, run, _usage_reader):
        return [
            ProblemResult(
                task="fix-git",
                trial_name="fix-git__abc",
                reward=1.0,
                resolved=True,
                exception=False,
                cost=None,
            )
        ]

    monkeypatch.setattr(compare_service, "problem_results", _results)


def test_compare_aggregates_each_group(graded):
    with TestClient(create_app()) as client:
        a, b = insert_compared(client.app, [{}, {}])

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["comparable"] is True
        assert [group["success_rate"]["value"] for group in body["groups"]] == [1.0, 1.0]
        assert body["groups"][1]["contrasts"][0]["success_delta"]["value"] == 0
        assert body["groups"][0]["contrasts"][1]["success_delta"]["value"] == 0


def test_the_summary_export_has_the_groups_in_request_order_against_the_baseline(monkeypatch):
    solved = {"cmp-0": False, "cmp-1": True, "cmp-2": True}

    async def _results(_gcs, run, _usage_reader):
        resolved = solved[run.run_id]
        return [
            ProblemResult(
                task="fix-git",
                trial_name="fix-git__abc",
                reward=float(resolved),
                resolved=resolved,
                exception=False,
                cost=0.5 if resolved else 0.25,
            )
        ]

    monkeypatch.setattr(compare_service, "problem_results", _results)
    with TestClient(create_app()) as client:
        a, b, c = insert_compared(client.app, [{}, {}, {}])
        groups = [
            {"name": "C", "run_ids": [c]},
            {"name": "A", "run_ids": [a]},
            {"name": "B", "run_ids": [b]},
        ]

        response = client.post(
            "/api/insights/compare/summary.xlsx", json={"groups": groups, "baseline": 1}
        )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == XLSX
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''compare%20summary.xlsx"
    )
    book = load_workbook(BytesIO(response.content))
    sheet = book.active
    assert book.sheetnames == [
        "Summary",
        "Success \u2215 attempts",
        "Avg cost per task",
        "Input tokens",
        "Output tokens",
        "Cache hit rate",
        "Tool calls",
        "LLM calls",
    ]
    tasks = [list(row) for row in book["Avg cost per task"].iter_rows(values_only=True)]
    assert tasks == [
        ["Task", "C", "C Δ", "A", "A Δ", "B", "B Δ"],
        ["fix-git", 0.5, 0.25, 0.25, None, 0.5, 0.25],
    ]
    rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
    assert rows[0][:5] == ["Run", "Success", "Success Δ", "Cost / task", "Cost / task Δ"]
    assert [row[:5] for row in rows[1:]] == [
        ["C", 1, 1, 0.5, 0.25],
        ["A", 0, None, 0.25, None],
        ["B", 1, 1, 0.5, 0.25],
    ]
    assert [cell.data_type for cell in sheet[2][1:5]] == ["n"] * 4


def test_the_summary_export_refuses_a_baseline_outside_the_groups(graded):
    with TestClient(create_app()) as client:
        a, b = insert_compared(client.app, [{}, {}])
        groups = [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]

        response = client.post(
            "/api/insights/compare/summary.xlsx", json={"groups": groups, "baseline": 2}
        )

    assert response.status_code == 422


def test_the_summary_export_survives_its_first_run_deleted_while_results_are_read(monkeypatch):
    deleted = []

    async def _results(_gcs, run, _usage_reader):
        if not deleted:
            deleted.append(first)
            async with app.state.session_factory() as session:
                await session.execute(delete(Run).where(Run.id == UUID(first)))
                await session.commit()
        return [
            ProblemResult(
                task="fix-git",
                trial_name="fix-git__abc",
                reward=1.0,
                resolved=True,
                exception=False,
                cost=None,
            )
        ]

    monkeypatch.setattr(compare_service, "problem_results", _results)
    with TestClient(create_app()) as client:
        app = client.app
        first, second = insert_compared(app, [{}, {}])
        groups = [{"name": "A", "run_ids": [first]}, {"name": "B", "run_ids": [second]}]

        response = client.post("/api/insights/compare/summary.xlsx", json={"groups": groups})

    assert deleted == [first]
    assert response.status_code == 200, response.text
    rows = list(load_workbook(BytesIO(response.content)).active.iter_rows(values_only=True))
    assert [row[:2] for row in rows[1:]] == [("A", 1), ("B", 1)]


def test_the_summary_export_of_an_unknown_run_is_404(graded):
    with TestClient(create_app()) as client:
        (a,) = insert_compared(client.app, [{}])
        groups = [{"name": "X", "run_ids": [str(uuid4())]}, {"name": "A", "run_ids": [a]}]

        response = client.post("/api/insights/compare/summary.xlsx", json={"groups": groups})

    assert response.status_code == 404


def test_compare_stats_take_more_groups_than_a_comparison(graded):
    with TestClient(create_app()) as client:
        ids = insert_compared(client.app, [{}] * 7)

        response = client.post(
            "/api/insights/compare/stats",
            json={"groups": [{"name": f"G{i}", "run_ids": [id_]} for i, id_ in enumerate(ids)]},
        )

        assert response.status_code == 200
        body = response.json()
        assert [group["success_rate"]["value"] for group in body] == [1.0] * 7
        assert "contrasts" not in body[0]


def test_compare_stats_reject_a_run_in_two_groups(graded):
    with TestClient(create_app()) as client:
        (a,) = insert_compared(client.app, [{}])

        response = client.post(
            "/api/insights/compare/stats",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [a]}]},
        )

        assert response.status_code == 422


def test_compare_scores_a_mean_reward_dataset_by_its_rewards(monkeypatch):
    """For continuous rewards the success rate is the mean reward; pass counts would make F1 0.6
    and 0.3 both 0."""
    rewards = {"cmp-0": 0.6, "cmp-1": 0.3}

    async def _results(_gcs, run, _usage_reader):
        return [
            ProblemResult(
                task="fix-git",
                trial_name="fix-git__abc",
                reward=rewards[run.run_id],
                resolved=False,
                exception=False,
                cost=None,
            )
        ]

    monkeypatch.setattr(compare_service, "problem_results", _results)
    with TestClient(create_app()) as client:
        a, b = insert_compared(client.app, [{"benchmark": "reviewbench"}] * 2)

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]},
        )

        assert response.status_code == 200
        groups = response.json()["groups"]
        assert [group["success_rate"]["value"] for group in groups] == pytest.approx([0.6, 0.3])
        assert response.json()["tasks"][0]["cells"][0]["success_rate"] == pytest.approx(0.6)
        # Trial picking and trace compare show the result as a reward value because of this flag.
        assert response.json()["tasks"][0]["cells"][0]["trials"][0]["mean_scored"] is True


def test_compare_rejects_a_group_spanning_two_batches(graded):
    with TestClient(create_app()) as client:
        a, b, c = insert_compared(client.app, [{"batch_id": uuid4()}, {"batch_id": uuid4()}, {}])

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a, b]}, {"name": "B", "run_ids": [c]}]},
        )

        assert response.status_code == 422


def test_compare_rejects_two_models_of_one_batch_in_one_group(graded):
    batch = uuid4()
    with TestClient(create_app()) as client:
        a, b, c = insert_compared(
            client.app,
            [{"batch_id": batch}, {"batch_id": batch, "model": "openrouter/other"}, {}],
        )

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a, b]}, {"name": "B", "run_ids": [c]}]},
        )

        assert response.status_code == 422


def test_compare_takes_each_model_of_one_batch_as_its_own_group(graded):
    batch = uuid4()
    with TestClient(create_app()) as client:
        a, b = insert_compared(
            client.app, [{"batch_id": batch}, {"batch_id": batch, "model": "openrouter/other"}]
        )

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]},
        )

        assert response.status_code == 200


def test_compare_rejects_a_run_in_two_groups(graded):
    with TestClient(create_app()) as client:
        (a,) = insert_compared(client.app, [{}])

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [a]}]},
        )

        assert response.status_code == 422


def test_conditions_compare_each_column_without_reading_results(monkeypatch):
    """Results are not read, so the running Run (c) is compared too."""

    async def _unread(_gcs, run, _usage_reader):
        raise AssertionError("conditions must not read results")

    monkeypatch.setattr(compare_service, "problem_results", _unread)
    with TestClient(create_app()) as client:
        # All three set a provider, since without one the model axis is unknown.
        known = {"provider": "openrouter"}
        a, b, c = insert_compared(
            client.app,
            [known, known | {"model": "openrouter/other"}, known | {"status": RunStatus.RUNNING}],
        )

        response = client.post(
            "/api/insights/compare/conditions", json={"groups": [[a], [b, c]], "baseline": 0}
        )

        assert response.status_code == 200
        body = response.json()
        model = next(field for field in body["conditions"] if field["name"] == "model")
        assert model["values"] == [
            [BASE["model"]],
            sorted({"openrouter/other", BASE["model"]}),
        ]
        assert body["axes"][0] is None
        assert body["axes"][1]["model"] == "differs"


def test_conditions_without_a_baseline_give_no_axes():
    with TestClient(create_app()) as client:
        a, b = insert_compared(client.app, [{}, {}])

        response = client.post("/api/insights/compare/conditions", json={"groups": [[a], [b]]})

        assert response.status_code == 200
        assert response.json()["axes"] == [None, None]


@pytest.mark.parametrize(
    "extra",
    [
        {"baseline": 1},
        # One column exceeds the repeat limit of a single Run batch.
        {"groups": [[str(uuid4()) for _ in range(11)]]},
    ],
)
def test_conditions_reject_a_request_out_of_bounds(extra):
    with TestClient(create_app()) as client:
        (a,) = insert_compared(client.app, [{}])

        response = client.post("/api/insights/compare/conditions", json={"groups": [[a]]} | extra)

        assert response.status_code == 422


def test_conditions_reject_an_unknown_run():
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/insights/compare/conditions", json={"groups": [[str(uuid4())]]}
        )

        assert response.status_code == 404


def test_compare_withholds_a_group_whose_results_raise_unexpectedly(monkeypatch, caplog):
    async def _broken(_gcs, run, _usage_reader):
        raise ValueError("malformed listing")

    monkeypatch.setattr(compare_service, "problem_results", _broken)
    # The app replaces the root handler at startup, so caplog attaches to the service logger.
    compare_service.logger.addHandler(caplog.handler)
    try:
        with TestClient(create_app()) as client:
            a, b = insert_compared(client.app, [{}, {}])

            response = client.post(
                "/api/insights/compare",
                json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]},
            )
    finally:
        compare_service.logger.removeHandler(caplog.handler)

        assert response.status_code == 200
        assert [group["withheld"] for group in response.json()["groups"]] == [["fetch_failed"]] * 2
        assert "compare failed to read results" in caplog.text


def test_compare_reads_results_of_at_most_result_reads_runs_at_once(monkeypatch):
    reading, peak = 0, 0

    async def _slow(_gcs, run, _usage_reader):
        nonlocal reading, peak
        reading += 1
        peak = max(peak, reading)
        await asyncio.sleep(0.01)
        reading -= 1
        return []

    monkeypatch.setattr(compare_service, "problem_results", _slow)
    first, second = uuid4(), uuid4()
    with TestClient(create_app()) as client:
        ids = insert_compared(client.app, [{"batch_id": first}] * 10 + [{"batch_id": second}] * 10)

        response = client.post(
            "/api/insights/compare",
            json={
                "groups": [{"name": "A", "run_ids": ids[:10]}, {"name": "B", "run_ids": ids[10:]}]
            },
        )

        assert response.status_code == 200
        assert peak == compare_service.RESULT_READS


def test_compare_rejects_more_groups_than_the_screen_allows(graded):
    with TestClient(create_app()) as client:
        ids = insert_compared(client.app, [{} for _ in range(7)])

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": str(i), "run_ids": [run]} for i, run in enumerate(ids)]},
        )

        assert response.status_code == 422


def test_compare_answers_404_for_an_unknown_run(graded):
    with TestClient(create_app()) as client:
        (a,) = insert_compared(client.app, [{}])

        response = client.post(
            "/api/insights/compare",
            json={
                "groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [str(uuid4())]}]
            },
        )

        assert response.status_code == 404


def test_compare_releases_the_connection_before_reading_results(monkeypatch):
    """Holding the connection while waiting on GCS would let one large compare block the pod's
    other DB requests."""
    checked_out = []
    pool = {}

    async def _results(_gcs, _run, _usage_reader):
        checked_out.append(pool["engine"].checkedout())
        return []

    monkeypatch.setattr(compare_service, "problem_results", _results)
    with TestClient(create_app()) as client:
        pool["engine"] = client.app.state.engine.pool
        a, b = insert_compared(client.app, [{}, {}])

        response = client.post(
            "/api/insights/compare",
            json={"groups": [{"name": "A", "run_ids": [a]}, {"name": "B", "run_ids": [b]}]},
        )

    assert response.status_code == 200
    assert checked_out and set(checked_out) == {0}
