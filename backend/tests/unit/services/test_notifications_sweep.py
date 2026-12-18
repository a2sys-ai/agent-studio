import json
import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from run_variants import fresh_variant
from studio.core.errors import NotFound
from studio.database.base import build_session_factory, naive_utcnow
from studio.database.tables import (
    AlertReason,
    Run,
    RunAlert,
    RunStatus,
)
from studio.providers.gcp.gcs import GCSNotFound
from studio.services import bench, notifications
from studio.services.notifications import (
    sweep_once,
)

OWNER = "user@example.com"


def _run(**overrides) -> Run:
    """One finished run, filling only the fields the notification decision uses.

    Times are relative to now; a fixed date would quietly turn this whole file red once
    STALE_AFTER passes it.
    """
    finished = naive_utcnow()
    fields = {
        "run_id": f"run-{uuid.uuid4().hex[:8]}",
        "agent": "my-agent",
        "agent_ref": "main",
        "agent_git_sha": "a1b2c3d4e5f6",
        "model": "openrouter/google/gemini-2.5-flash",
        "benchmark": "swebench-verified",
        "subset": "lite",
        "status": RunStatus.COMPLETED,
        "resolved": 8,
        "done": 10,
        "cost_usd": 1.235,
        "run_by": OWNER,
        "started_at": finished - timedelta(minutes=12),
        "finished_at": finished,
    }
    variant = overrides.pop("variant", None) or fresh_variant()
    return Run(**(fields | overrides), variant=variant)


async def _sweep(engine, gcs=None):
    return await sweep_once(build_session_factory(engine), gcs=gcs, usage_reader=None)


@pytest.fixture
async def seeded(sqlite_schema):
    return sqlite_schema


async def _add(engine, run: Run) -> uuid.UUID:
    async with build_session_factory(engine)() as session:
        session.add(run)
        await session.commit()
        return run.id


async def _notified_at(engine, run_id: uuid.UUID):
    async with build_session_factory(engine)() as session:
        return await session.scalar(select(Run.notified_at).where(Run.id == run_id))


async def test_a_finished_run_reaches_the_person_who_submitted_it(seeded):
    run_id = await _add(seeded, _run())

    assert await _sweep(seeded) == 1

    assert await _notified_at(seeded, run_id) is not None


async def test_a_running_run_is_left_alone(seeded):
    """A run still going is neither sent nor claimed; the next cycle looks again."""
    run_id = await _add(seeded, _run(status=RunStatus.QUEUED, finished_at=None))

    assert await _sweep(seeded) == 0

    assert await _notified_at(seeded, run_id) is None


async def test_the_second_sweep_sends_nothing(seeded):
    await _add(seeded, _run())

    assert await _sweep(seeded) == 1
    assert await _sweep(seeded) == 0


async def test_a_run_another_pod_already_claimed_is_not_sent_again(seeded):
    """The conditional UPDATE is the only guard against duplicate sends.

    This sets up another pod claiming the same row between the select and that UPDATE, a race
    that really happens with three replicas; without the guard three notifications go out.
    """
    run_id = await _add(seeded, _run())
    factory = build_session_factory(seeded)

    async with factory() as mine:
        run = await mine.get(Run, run_id)

        async with factory() as theirs:
            await theirs.execute(
                update(Run).where(Run.id == run_id).values(notified_at=naive_utcnow())
            )
            await theirs.commit()

        assert await notifications._notify_if_finished(mine, run) == 0


async def test_a_run_that_finished_long_ago_is_claimed_but_not_sent(seeded):
    """After a long stall, everything queued in the meantime would go out at once on recovery."""
    stale = naive_utcnow() - timedelta(hours=30)
    run_id = await _add(seeded, _run(started_at=stale, finished_at=stale))

    assert await _sweep(seeded) == 0

    assert await _notified_at(seeded, run_id) is not None


async def test_a_run_that_never_gets_confirmed_is_eventually_dropped(seeded):
    """A row left unfinalized would be picked again every cycle."""
    old = naive_utcnow() - timedelta(hours=30)
    run_id = await _add(
        seeded, _run(status=RunStatus.QUEUED, started_at=None, finished_at=None, created_at=old)
    )

    assert await _sweep(seeded) == 0

    assert await _notified_at(seeded, run_id) is not None


async def test_a_run_still_running_within_the_window_is_left_alone(seeded):
    """Still inside the window, so the next cycle looks again; claiming it here would mean no
    notification when it ends."""
    run_id = await _add(seeded, _run(status=RunStatus.QUEUED, finished_at=None))

    assert await _sweep(seeded) == 0

    assert await _notified_at(seeded, run_id) is None


async def test_a_run_that_just_finished_still_goes_out(seeded):
    fresh = naive_utcnow() - timedelta(minutes=5)
    await _add(seeded, _run(started_at=fresh, finished_at=fresh))

    assert await _sweep(seeded) == 1


async def test_a_run_with_no_finish_time_is_judged_by_when_it_was_created(seeded):
    """A run whose Job vanished has no finished_at, yet its age must still be measurable."""
    old = naive_utcnow() - timedelta(hours=30)
    await _add(seeded, _run(started_at=None, finished_at=None, created_at=old))

    assert await _sweep(seeded) == 0


async def test_a_run_without_an_owner_is_never_swept(seeded):
    """History loaded from a manifest has no submitter, so there is nowhere to send."""
    run_id = await _add(seeded, _run(run_by=None))

    assert await _sweep(seeded) == 0

    assert await _notified_at(seeded, run_id) is None


async def test_one_broken_run_does_not_stop_the_rest(seeded, monkeypatch, caplog):
    """One failure must not stop the rest; otherwise the whole cycle's notifications are lost."""
    await _add(seeded, _run(run_name="broken"))
    await _add(seeded, _run(run_name="fine"))

    real = notifications.run_link

    def explode(run: Run, base_url: str):
        if run.run_name == "broken":
            raise ValueError("boom")
        return real(run, base_url)

    monkeypatch.setattr(notifications, "run_link", explode)

    with caplog.at_level(logging.ERROR, logger="studio.services.notifications"):
        assert await _sweep(seeded) == 1

    # Without the failing run in the log there is no way to find the cause.
    assert "notification sweep failed for run" in caplog.text
    assert "ValueError: boom" in caplog.text


def _judged(cause: str, key_problem: str | None = None) -> dict[str, str | None]:
    return {"task": "t", "cause": cause, "key_problem": key_problem, "auto_analysis": None}


def _running(**overrides) -> Run:
    """A running run. `trial_causes` is the verdict the status loop recorded, as is."""
    return _run(status=RunStatus.RUNNING, finished_at=None, done=0, resolved=0, **overrides)


def _cluster(monkeypatch) -> list[str]:
    """The cluster the Job runs on, recording the run_id of stopped runs.

    `stop_run` calls `bench.get` to recover the status; without this the machine's kubeconfig
    would query a real cluster.
    """
    stopped: list[str] = []

    async def get(run_id: str, cluster: str) -> bench.BenchRun:
        return bench.BenchRun(run_id=run_id, phase=bench.BenchPhase.RUNNING)

    async def stop(run_id: str, cluster: str) -> None:
        stopped.append(run_id)

    monkeypatch.setattr(bench, "get", get)
    monkeypatch.setattr(bench, "stop", stop)
    return stopped


class _Progress:
    """A bucket holding only `progress.json`, to check a stop moves finished trial scores to the
    row."""

    def __init__(self, trials: list[dict]):
        self.progress = json.dumps(
            {
                "updated_at": "2026-10-15T05:55:00Z",
                "total": len(trials),
                "trials": trials,
                "usage": {
                    "tokens_input": None,
                    "tokens_output": None,
                    "tokens_cached": None,
                    "cost_usd": 1.5,
                },
            }
        )

    async def read_text(self, source, path):
        if path.endswith("/progress.json"):
            return self.progress
        raise GCSNotFound(path)


async def _saved(engine, run_id: uuid.UUID) -> Run:
    async with build_session_factory(engine)() as session:
        return await session.get(Run, run_id)


async def _alerts(engine) -> list[tuple[AlertReason, bool]]:
    async with build_session_factory(engine)() as session:
        rows = await session.scalars(select(RunAlert).order_by(RunAlert.created_at))
        return [(row.reason, row.sent_at is not None) for row in rows]


async def test_a_key_problem_stops_the_run_and_sends_one_dm(seeded, monkeypatch):
    """Key problems do not recover until the budget is topped up or the key replaced, so remaining
    trials would only fail."""
    stopped = _cluster(monkeypatch)
    run = _running(trial_causes={"a": _judged("provider_error", "key_budget")})
    run_id = await _add(seeded, run)

    assert await _sweep(seeded) == 1

    saved = await _saved(seeded, run_id)
    assert saved.status is RunStatus.STOPPED
    assert stopped == [saved.run_id]
    assert await _alerts(seeded) == [(AlertReason.KEY_BUDGET, False)]


async def test_stopping_keeps_the_score_of_the_trials_that_finished(seeded, monkeypatch):
    """Only the `stop_run` path moves scores to the row; stopping another way freezes Score and
    cost at 0."""
    _cluster(monkeypatch)
    run = _running(
        source_uri="gs://runs/run-x", trial_causes={"a": _judged("provider_error", "key_budget")}
    )
    run_id = await _add(seeded, run)
    progress = _Progress(
        [
            {"task": "a", "trial": "a", "phase": "done", "reward": 0.0, "exception": True},
            {"task": "b", "trial": "b", "phase": "done", "reward": 1.0, "exception": False},
            {"task": "c", "trial": "c", "phase": "agent"},
        ]
    )

    await _sweep(seeded, gcs=progress)

    saved = await _saved(seeded, run_id)
    assert (saved.status, saved.done, saved.resolved, saved.cost_usd) == (
        RunStatus.STOPPED,
        2,
        1,
        1.5,
    )


async def test_a_key_problem_stops_the_run_even_without_a_slack_destination(seeded, monkeypatch):
    """Stopping does not depend on the recipient; runs of people who did not opt in also stop
    burning remaining trials."""
    stopped = _cluster(monkeypatch)
    run = _running(
        run_by="other@example.com", trial_causes={"a": _judged("provider_error", "key_expired")}
    )
    run_id = await _add(seeded, run)

    assert await _sweep(seeded) == 1

    assert (await _saved(seeded, run_id)).status is RunStatus.STOPPED
    assert stopped == [run.run_id]
    assert await _alerts(seeded) == [(AlertReason.KEY_EXPIRED, False)]


async def test_the_stopped_run_gets_its_end_dm_on_the_next_sweep(seeded, monkeypatch):
    """The completion notification keeps its conditions; the stop notification does not replace
    it."""
    _cluster(monkeypatch)
    await _add(seeded, _running(trial_causes={"a": _judged("provider_error", "key_budget")}))

    assert await _sweep(seeded) == 1
    assert await _sweep(seeded) == 1
    assert await _sweep(seeded) == 0


async def test_enough_infra_failures_send_a_dm_but_leave_the_run_going(seeded, monkeypatch):
    """An automatic stop would drop remaining trials the submitter never chose to stop."""
    stopped = _cluster(monkeypatch)
    causes = {
        "a": _judged("environment_error"),
        "b": _judged("provider_error"),
        "c": _judged("environment_error"),
    }
    run_id = await _add(seeded, _running(trial_causes=causes))

    assert await _sweep(seeded) == 1
    assert await _sweep(seeded) == 0

    assert (await _saved(seeded, run_id)).status is RunStatus.RUNNING
    assert stopped == []


async def test_fewer_infra_failures_than_the_threshold_are_left_alone(seeded, monkeypatch):
    _cluster(monkeypatch)
    causes = {"a": _judged("environment_error"), "b": _judged("provider_error")}
    await _add(seeded, _running(trial_causes=causes))

    assert await _sweep(seeded) == 0

    assert await _alerts(seeded) == []


async def test_a_run_that_never_started_is_reported_as_an_infra_failure(seeded, monkeypatch):
    """A run whose pod stays Pending never reaches a terminal status, so the completion
    notification would never go out."""
    _cluster(monkeypatch)
    submitted = naive_utcnow() - timedelta(minutes=20)
    run_id = await _add(
        seeded, _run(status=RunStatus.QUEUED, finished_at=None, created_at=submitted)
    )

    assert await _sweep(seeded) == 1

    assert (await _saved(seeded, run_id)).status is RunStatus.QUEUED


async def test_a_run_that_was_just_submitted_is_not_reported(seeded, monkeypatch):
    _cluster(monkeypatch)
    submitted = naive_utcnow() - timedelta(minutes=5)
    await _add(seeded, _run(status=RunStatus.QUEUED, finished_at=None, created_at=submitted))

    assert await _sweep(seeded) == 0


async def test_a_run_pending_for_over_a_day_is_dropped_without_an_alert(seeded, monkeypatch):
    """A run `_too_old` already claimed; notifying now would report a day-old outage as current."""
    _cluster(monkeypatch)
    old = naive_utcnow() - timedelta(hours=30)
    await _add(seeded, _run(status=RunStatus.QUEUED, finished_at=None, created_at=old))

    assert await _sweep(seeded) == 0

    assert await _alerts(seeded) == []


async def test_timeouts_alone_neither_stop_nor_alert(seeded, monkeypatch):
    """A trial that used up its time is not an infrastructure failure; the next trial runs fine."""
    stopped = _cluster(monkeypatch)
    causes = {name: _judged("budget_exhausted") for name in "abcde"}
    run_id = await _add(seeded, _running(trial_causes=causes))

    assert await _sweep(seeded) == 0

    assert (await _saved(seeded, run_id)).status is RunStatus.RUNNING
    assert stopped == []


async def test_two_key_problem_runs_both_stop_but_one_dm_goes(seeded, monkeypatch):
    """Stops happen per run, not batched; batching would let the second run burn its remaining
    trials."""
    stopped = _cluster(monkeypatch)
    causes = {"a": _judged("provider_error", "key_budget")}
    first = await _add(seeded, _running(run_name="first", trial_causes=causes))
    second = await _add(seeded, _running(run_name="second", trial_causes=causes))

    await _sweep(seeded)

    assert len(stopped) == 2
    assert (await _saved(seeded, first)).status is RunStatus.STOPPED
    assert (await _saved(seeded, second)).status is RunStatus.STOPPED


async def test_an_alert_another_pod_already_claimed_is_not_sent_again(seeded, monkeypatch):
    """With several replicas the same run is claimed in the same cycle; one unique constraint
    prevents duplicates."""
    _cluster(monkeypatch)
    causes = {name: _judged("environment_error") for name in "abc"}
    run_id = await _add(seeded, _running(trial_causes=causes))
    factory = build_session_factory(seeded)

    async with factory() as mine:
        run = await mine.get(Run, run_id)

        async with factory() as theirs:
            theirs.add(RunAlert(run_id=run_id, reason=AlertReason.INFRA, user_email=OWNER))
            await theirs.commit()

        assert await notifications._alert_if_stuck(mine, run, gcs=None, usage_reader=None) == 0


async def test_a_claim_lost_to_another_pod_keeps_the_stop(seeded, monkeypatch):
    """If rolling back the constraint violation also undid the stop, the Job would be deleted but
    the row left running."""
    stopped = _cluster(monkeypatch)
    run_id = await _add(
        seeded, _running(trial_causes={"a": _judged("provider_error", "key_budget")})
    )
    factory = build_session_factory(seeded)

    async with factory() as mine:
        run = await mine.get(Run, run_id)

        async with factory() as theirs:
            theirs.add(RunAlert(run_id=run_id, reason=AlertReason.KEY_BUDGET, user_email=OWNER))
            await theirs.commit()

        assert await notifications._alert_if_stuck(mine, run, gcs=None, usage_reader=None) == 0
        await mine.commit()

    assert stopped == [run.run_id]
    assert (await _saved(seeded, run_id)).status is RunStatus.STOPPED


async def test_a_key_problem_in_a_day_old_run_still_stops_it_without_a_dm(seeded, monkeypatch):
    """`_too_old` blocks only sending; blocking the stop too would keep burning trials on a dead
    key."""
    stopped = _cluster(monkeypatch)
    old = naive_utcnow() - timedelta(hours=30)
    run = _running(created_at=old, trial_causes={"a": _judged("provider_error", "key_budget")})
    run_id = await _add(seeded, run)

    assert await _sweep(seeded) == 0

    assert stopped == [run.run_id]
    assert (await _saved(seeded, run_id)).status is RunStatus.STOPPED
    assert await _alerts(seeded) == []


async def test_a_run_that_already_ended_is_not_stopped_and_gets_only_its_end_dm(
    seeded, monkeypatch
):
    """When `stop_run` rejects with Conflict, neither the stop notification nor the row is left; the
    completion notification goes separately."""
    stopped = _cluster(monkeypatch)

    async def gone(run_id: str, cluster: str) -> bench.BenchRun:
        raise NotFound(f"no such run: {run_id}")

    # The Job is gone and there are no artifacts, so `sync_status` finalizes FAILED.
    monkeypatch.setattr(bench, "get", gone)
    run_id = await _add(
        seeded, _running(trial_causes={"a": _judged("provider_error", "key_budget")})
    )

    assert await _sweep(seeded) == 0
    assert await _sweep(seeded) == 1

    assert stopped == []
    assert (await _saved(seeded, run_id)).status is RunStatus.FAILED
    assert await _alerts(seeded) == []
