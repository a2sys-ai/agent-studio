"""Rollout registration, fork, result recording and lineage lookup."""

from __future__ import annotations

import pytest

from studio.database.tables import Rollout, RolloutStatus
from studio.services import rollout_records as service
from studio.services.rollout_records import ForkRejected


async def _registered(db, fixture="mini-swe-agent-failure", harness="mini-swe-agent") -> Rollout:
    return await service.register(
        db,
        harness=harness,
        model="recorded/model",
        record_uri=fixture,
        labels={"caller.trial": "t"},
        created_by="a@example.com",
        reward=0.0,
    )


def _request(step_id=5, **extra):
    return {"forked_from": {"part": 0, "step_id": step_id}, **extra}


async def test_a_fork_is_a_queued_rollout_with_its_lineage_and_starts_once(db, executor):
    parent = await _registered(db)

    child, created = await service.fork(
        db,
        parent.id,
        _request(
            edits=[{"type": "append_user_message", "content": "read the test first"}],
            overrides={"model": "other/model"},
        ),
        created_by="b@example.com",
        idempotency_key=None,
        executor=executor,
    )

    assert created is True
    assert (child.forked_from_id, child.forked_from_part, child.forked_from_step_id) == (
        parent.id,
        0,
        5,
    )
    assert child.status is RolloutStatus.QUEUED
    assert (child.harness, child.model) == ("mini-swe-agent", "other/model")
    assert child.edit_kind == "append_user_message+override_model"
    assert child.spec["forked_from"]["rollout_id"] == str(parent.id)
    assert [(c.id, p.id) for c, _, p in executor.started] == [(child.id, parent.id)]


async def test_the_same_idempotency_key_returns_the_first_fork(db, executor):
    parent = await _registered(db)

    first, created = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key="k1", executor=executor
    )
    again, created_again = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key="k1", executor=executor
    )

    assert (created, created_again) == (True, False)
    assert again.id == first.id
    assert len(executor.started) == 1


async def test_another_caller_may_reuse_a_key(db, executor):
    parent = await _registered(db)

    a, _ = await service.fork(
        db, parent.id, _request(), created_by="a", idempotency_key="k", executor=executor
    )
    b, _ = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key="k", executor=executor
    )

    assert a.id != b.id


@pytest.mark.parametrize("other", ["another step", "another rollout"])
async def test_a_key_reused_for_a_different_fork_is_rejected(db, executor, other):
    parent = await _registered(db)
    target = await _registered(db) if other == "another rollout" else parent
    await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key="k", executor=executor
    )

    with pytest.raises(ForkRejected) as rejected:
        await service.fork(
            db,
            target.id,
            _request(step_id=7 if other == "another step" else 5),
            created_by="b",
            idempotency_key="k",
            executor=executor,
        )

    assert rejected.value.code == "idempotency_key_reused"
    assert len(executor.started) == 1


async def test_a_race_on_the_same_key_starts_one_fork(sessions, executor, monkeypatch):
    """Requests racing on one key split on the unique constraint; the loser gets the winner back."""
    async with sessions() as db:
        parent = await _registered(db)
        await db.commit()
    async with sessions() as db:
        first, _ = await service.fork(
            db, parent.id, _request(), created_by="b", idempotency_key="k", executor=executor
        )
        await db.commit()
    # The loser looked up the key before the winner wrote it and found nothing.
    lookup = service._by_key
    calls = []

    async def missed_first(db, created_by, key):
        calls.append(key)
        return None if len(calls) == 1 else await lookup(db, created_by, key)

    monkeypatch.setattr(service, "_by_key", missed_first)
    async with sessions() as db:
        second, created = await service.fork(
            db, parent.id, _request(), created_by="b", idempotency_key="k", executor=executor
        )

    assert (second.id, created) == (first.id, False)
    assert len(calls) == 2
    assert len(executor.started) == 1


@pytest.mark.parametrize(
    ("harness", "fixture", "request_", "code"),
    [
        (
            "terminus-2",
            "terminus-2-failure",
            _request(replay={"strict": True}),
            "strict_unsupported",
        ),
        ("codex", "mini-swe-agent-failure", _request(), "harness_unsupported"),
        ("mini-swe-agent", "mini-swe-agent-failure", _request(step_id=999), "invalid_fork_point"),
        (
            "mini-swe-agent",
            "mini-swe-agent-failure",
            _request(edits=[{"type": "rename_tool"}]),
            "invalid_fork_spec",
        ),
    ],
    ids=["strict-without-comparison", "no-module", "no-such-step", "unknown-edit"],
)
async def test_a_fork_that_cannot_run_is_rejected_before_it_starts(
    db, executor, harness, fixture, request_, code
):
    parent = await _registered(db, fixture=fixture, harness=harness)

    with pytest.raises(ForkRejected) as caught:
        await service.fork(
            db, parent.id, request_, created_by="b", idempotency_key=None, executor=executor
        )

    assert caught.value.code == code
    assert executor.started == []


async def test_strict_is_accepted_for_a_harness_that_compares_results(db, executor):
    parent = await _registered(db)

    child, _ = await service.fork(
        db,
        parent.id,
        _request(replay={"strict": True}),
        created_by="b",
        idempotency_key=None,
        executor=executor,
    )

    assert child.spec["replay"]["strict"] is True


@pytest.mark.parametrize(
    ("record", "status", "failure"),
    [
        (
            {"replay": {"status": "diverged", "mismatches": [{"step_id": 3}]}, "error": None},
            RolloutStatus.COMPLETED,
            None,
        ),
        (
            {
                "replay": {"status": "failed", "mismatches": []},
                "error": {"kind": "replay", "message": "m"},
            },
            RolloutStatus.FAILED,
            "replay",
        ),
        (None, RolloutStatus.FAILED, None),
    ],
    ids=["finished", "stopped-with-a-reason", "no-record"],
)
async def test_finished_writes_the_fork_record(db, executor, record, status, failure):
    parent = await _registered(db)
    child, _ = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key=None, executor=executor
    )

    done = await service.finished(
        db,
        child.id,
        record_uri="gs://bucket/fork-trial/",
        record=record,
        reward=1.0,
        labels={"caller.trial": "f"},
    )

    assert done.status is status
    assert done.failure_kind == failure
    assert done.reward == 1.0
    assert done.labels == {"caller.trial": "f"}
    assert done.finished_at is not None
    if record is not None:
        assert done.mismatch_count == len(record["replay"]["mismatches"])


@pytest.mark.parametrize(
    ("error", "kind"),
    [(None, "timeout"), ({"kind": "harness", "message": "h"}, "harness")],
    ids=["run failure", "record first"],
)
async def test_a_run_failure_the_record_does_not_know_fails_the_rollout(db, executor, error, kind):
    """A later failure the executor sees also marks the rollout failed; the record's wins when both
    exist."""
    parent = await _registered(db)
    child, _ = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key=None, executor=executor
    )

    done = await service.finished(
        db,
        child.id,
        record_uri="gs://bucket/fork-trial/",
        record={"replay": {"status": "matched", "mismatches": []}, "error": error},
        reward=0.0,
        labels={},
        failure=service.RunFailure("timeout", "AgentTimeoutError: 900s"),
    )

    assert (done.status, done.failure_kind) == (RolloutStatus.FAILED, kind)


async def test_finished_keeps_the_template_differences_the_executor_saw(db, executor):
    parent = await _registered(db)
    child, _ = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key=None, executor=executor
    )
    harness = service.TemplateDifference("harness", "runner_image a", "runner_image b")

    done = await service.finished(
        db,
        child.id,
        record_uri="gs://bucket/fork-trial/",
        record={"replay": {"status": "matched", "mismatches": []}, "error": None},
        reward=1.0,
        labels={},
        template_differences=[harness],
    )

    assert done.status is RolloutStatus.COMPLETED
    assert done.template_differences == [
        {"item": "harness", "original": "runner_image a", "fork": "runner_image b"}
    ]


async def test_forks_are_found_by_parent_and_by_edit_kind(db, executor):
    parent = await _registered(db)
    other = await _registered(db)
    plain, _ = await service.fork(
        db, parent.id, _request(), created_by="b", idempotency_key=None, executor=executor
    )
    modelled, _ = await service.fork(
        db,
        parent.id,
        _request(overrides={"model": "m"}),
        created_by="b",
        idempotency_key=None,
        executor=executor,
    )
    await service.fork(
        db, other.id, _request(), created_by="b", idempotency_key=None, executor=executor
    )

    assert {r.id for r in await service.forks_of(db, parent.id)} == {plain.id, modelled.id}
    assert [r.id for r in await service.find(db, edit_kind="override_model")] == [modelled.id]
