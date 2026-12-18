"""Register rollouts, fork them, record finished results and look them up by lineage.

Running a fork is left to the executor (`ForkExecutor`), which `services/rollouts.py` implements
with fork runs. This layer does not know which runs or trials an executor uses.

All writes go to the caller's DB session, without committing.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import AppError
from studio.database.tables import Rollout, RolloutStatus
from studio.fork import (
    ForkPlanError,
    ForkSpec,
    ForkSpecError,
    Step,
    StepRef,
    TrajectoryError,
    load_trajectory,
    plan_fork,
)
from studio.fork.harnesses import HarnessRejected, harness_entry


class RolloutError(AppError):
    """Error raised by this layer for a known reason."""

    status_code = 500
    code = "rollout_error"


class RolloutNotFound(RolloutError):
    status_code = 404
    code = "not_found"


class RecordUnreadable(RolloutError):
    """The rollout's record could not be read as steps; rereading gives the same answer, so 4xx."""

    status_code = 422
    code = "record_unreadable"


class ForkRejected(RolloutError):
    """This fork cannot be accepted; executors raise it too, for their own reasons (no capacity,
    no key)."""

    def __init__(self, message: str, *, code: str = "fork_rejected", status_code: int = 422):
        super().__init__(message, code=code)
        self.status_code = status_code


@dataclass(frozen=True)
class RunFailure:
    """A run failure the executor saw outside the fork record. `kind` is `timeout` (harness
    timeout), `verifier` (verification failed) or `run` (any other exception or interruption)."""

    kind: str
    message: str


@dataclass(frozen=True)
class TemplateDifference:
    """One place where the start conditions (template) of the original rollout and the fork differ.

    `item` is `image:<environment role>` or `harness`; None means that side has no record.
    """

    item: str
    original: str | None
    fork: str | None


class ForkExecutor(Protocol):
    async def trajectory(self, db: AsyncSession, rollout: Rollout) -> list[dict[str, Any]]:
        """The rollout's ATIF parts, in the order summarization split them."""
        ...

    async def start(
        self, db: AsyncSession, rollout: Rollout, spec: ForkSpec, parent: Rollout
    ) -> None:
        """Start running the forked rollout; raise `ForkRejected` if it cannot be accepted."""
        ...


async def register(
    db: AsyncSession,
    *,
    harness: str,
    model: str,
    record_uri: str,
    labels: dict[str, str],
    created_by: str,
    reward: float | None,
) -> Rollout:
    """Record a finished run as a rollout, so it can be forked."""
    rollout = Rollout(
        harness=harness,
        model=model,
        record_uri=record_uri,
        status=RolloutStatus.COMPLETED,
        labels=labels,
        created_by=created_by,
        reward=reward,
    )
    db.add(rollout)
    await db.flush()
    return rollout


async def get(db: AsyncSession, rollout_id: uuid.UUID) -> Rollout:
    rollout = await db.get(Rollout, rollout_id)
    if rollout is None:
        raise RolloutNotFound(f"rollout {rollout_id} 가 없다")
    return rollout


async def fork(
    db: AsyncSession,
    parent_id: uuid.UUID,
    request: dict[str, Any],
    *,
    created_by: str,
    idempotency_key: str | None,
    executor: ForkExecutor,
) -> tuple[Rollout, bool]:
    """Create a rollout forked from `parent_id` and start it; also return whether it is new.

    `request` is a fork spec (shaped like `ForkSpec.to_dict`) without the original rollout id.
    A resend by the same caller with the same idempotency key returns the first fork; a different
    fork with that key is rejected.
    """
    point = {**(request.get("forked_from") or {}), "rollout_id": str(parent_id)}
    try:
        spec = ForkSpec.from_dict({**request, "forked_from": point})
    except ForkSpecError as exc:
        raise ForkRejected(str(exc), code="invalid_fork_spec") from exc
    if idempotency_key is not None:
        existing = await _by_key(db, created_by, idempotency_key)
        if existing is not None:
            return _replayed(existing, spec), False

    parent = await get(db, parent_id)
    try:
        entry = harness_entry(parent.harness)
    except HarnessRejected as exc:
        raise ForkRejected(str(exc), code="harness_unsupported") from exc
    if spec.strict and not entry.compares_results:
        raise ForkRejected(
            f"하네스 {parent.harness!r} 는 다시 실행한 결과를 기록과 견줄 수 없어 strict 로 "
            "replay 하지 못한다",
            code="strict_unsupported",
        )
    try:
        plan_fork(await _steps(db, parent, executor), spec)
    except ForkPlanError as exc:
        raise ForkRejected(str(exc), code="invalid_fork_point") from exc

    child = Rollout(
        forked_from_id=parent.id,
        forked_from_part=spec.forked_from.part,
        forked_from_step_id=spec.forked_from.step_id,
        harness=parent.harness,
        model=spec.overrides.model or parent.model,
        status=RolloutStatus.QUEUED,
        spec=spec.to_dict(),
        edit_kind=spec.edit_kind,
        labels={},
        created_by=created_by,
        idempotency_key=idempotency_key,
    )
    db.add(child)
    try:
        # The unique constraint settles concurrent same-key requests before any run starts. No
        # savepoint: in pysqlite a read-only session's RELEASE would commit.
        await db.flush()
    except IntegrityError:
        await db.rollback()
        existing = None
        if idempotency_key is not None:
            existing = await _by_key(db, created_by, idempotency_key)
        if existing is None:
            raise
        return _replayed(existing, spec), False
    await executor.start(db, child, spec, parent)
    return child, True


async def step(
    db: AsyncSession, rollout_id: uuid.UUID, ref: StepRef, *, executor: ForkExecutor
) -> Step:
    """One step of the rollout's record, for the fork screen to show and take edits on."""
    rollout = await get(db, rollout_id)
    found = next((s for s in await _steps(db, rollout, executor) if s.ref == ref), None)
    if found is None:
        raise RolloutNotFound(f"rollout {rollout_id} 에 스텝 {ref.part}:{ref.step_id} 가 없다")
    return found


async def started(db: AsyncSession, rollout_id: uuid.UUID) -> None:
    await get(db, rollout_id)
    # Checked in the UPDATE, so a result another session committed meanwhile is not overwritten.
    await db.execute(
        update(Rollout)
        .where(Rollout.id == rollout_id, Rollout.status == RolloutStatus.QUEUED)
        .values(status=RolloutStatus.RUNNING)
        .execution_options(synchronize_session="fetch")
    )


async def finished(
    db: AsyncSession,
    rollout_id: uuid.UUID,
    *,
    record_uri: str | None,
    record: dict[str, Any] | None,
    reward: float | None,
    labels: dict[str, str],
    failure: RunFailure | None = None,
    template_differences: list[TemplateDifference] | None = None,
) -> Rollout:
    """Record the result of a fork the executor finished; `record` is the fork record
    (`ForkRecord.to_dict`).

    It is failed with no record or with a failure reason. Later failures come from the executor in
    `failure`; the fork record's wins when both exist.
    """
    rollout = await get(db, rollout_id)
    replay = (record or {}).get("replay") or {}
    error = (record or {}).get("error")
    if error is None and failure is not None:
        error = {"kind": failure.kind, "message": failure.message}
    mismatches = replay.get("mismatches")
    rollout.record_uri = record_uri
    rollout.replay_status = replay.get("status")
    rollout.mismatches = mismatches
    rollout.mismatch_count = None if mismatches is None else len(mismatches)
    rollout.failure_kind = error["kind"] if error else None
    rollout.failure_message = error["message"] if error else None
    rollout.reward = reward
    rollout.template_differences = (
        None if template_differences is None else [asdict(d) for d in template_differences]
    )
    rollout.labels = {**rollout.labels, **labels}
    rollout.status = (
        RolloutStatus.FAILED if record is None or error is not None else RolloutStatus.COMPLETED
    )
    rollout.finished_at = datetime.now(UTC).replace(tzinfo=None)
    return rollout


async def forks_of(db: AsyncSession, rollout_id: uuid.UUID) -> list[Rollout]:
    await get(db, rollout_id)
    return await find(db, forked_from=rollout_id)


async def find(
    db: AsyncSession, *, forked_from: uuid.UUID | None = None, edit_kind: str | None = None
) -> list[Rollout]:
    """Rollouts matching the filters, newest first; all of them with no filter."""
    query = select(Rollout).order_by(Rollout.created_at.desc())
    if forked_from is not None:
        query = query.where(Rollout.forked_from_id == forked_from)
    if edit_kind is not None:
        query = query.where(Rollout.edit_kind == edit_kind)
    return list(await db.scalars(query))


async def _steps(db: AsyncSession, rollout: Rollout, executor: ForkExecutor) -> tuple[Step, ...]:
    """Steps of the rollout's record; "no steps" for a fork without a record location."""
    if not rollout.record_uri:
        raise RolloutNotFound(f"rollout {rollout.id} 에 아직 기록이 없다")
    try:
        return load_trajectory(await executor.trajectory(db, rollout))
    except TrajectoryError as exc:
        message = f"rollout {rollout.id} 의 기록을 스텝으로 읽지 못했다: {exc}"
        raise RecordUnreadable(message) from exc


def _replayed(existing: Rollout, spec: ForkSpec) -> Rollout:
    """The fork created earlier with the same key; reject if this request differs from it."""
    if existing.spec is None or ForkSpec.from_dict(existing.spec) != spec:
        raise ForkRejected(
            "이 Idempotency-Key 는 다른 fork 를 내는 데 이미 썼다",
            code="idempotency_key_reused",
        )
    return existing


async def _by_key(db: AsyncSession, created_by: str, key: str) -> Rollout | None:
    return await db.scalar(
        select(Rollout).where(Rollout.created_by == created_by, Rollout.idempotency_key == key)
    )
