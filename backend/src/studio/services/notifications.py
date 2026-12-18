import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.errors import Conflict
from studio.database.base import naive_utcnow
from studio.database.tables import (
    AlertReason,
    Experiment,
    Run,
    RunAlert,
    RunKind,
    RunStatus,
)
from studio.models.analysis import AnalysisCause
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.storage import ObjectStore
from studio.services import inbox
from studio.services.runs import TERMINAL, stop_run

logger = logging.getLogger(__name__)

# Runs take tens of minutes. The status loop in `services/runs.py` updates completion on the same
# interval.
SWEEP_SECONDS = 60

# Alert once this many trials have ended in infrastructure failures. The run keeps going.
INFRA_FAILURES_TO_ALERT = 3
# A run not started this long after submission is alerted as an infrastructure failure.
PENDING_ALERT_AFTER = timedelta(minutes=15)

# Runs that finished longer ago than this are claimed but not sent.
# After a long worker outage, everything piled up would otherwise go out at once on recovery.
STALE_AFTER = timedelta(hours=24)


async def sweep_once(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> int:
    """One cycle: scan runs not yet notified and send those finished or stuck. Returns the number
    sent.

    Each run gets a fresh session, so one run's rollback cannot expire the others' objects and
    block the rest of the cycle.
    """
    async with session_factory() as session:
        targets = list(
            await session.execute(
                select(Run.id, Run.run_id).where(Run.notified_at.is_(None), Run.run_by.is_not(None))
            )
        )

    sent = 0
    for run_id, name in targets:
        try:
            async with session_factory() as session:
                # Lock, then read, so this cycle skips rows another replica is handling; the
                # conditional UPDATE below prevents double sends. `of` targets runs, since FOR
                # UPDATE cannot apply to the nullable side of the eager outer joins.
                run = await session.get(
                    Run, run_id, with_for_update={"of": Run, "skip_locked": True}
                )
                if run is None:
                    continue
                sent += await _notify_if_finished(session, run)
                sent += await _alert_if_stuck(
                    session,
                    run,
                    gcs=gcs,
                    usage_reader=usage_reader,
                )
                await session.commit()
        except Exception:
            logger.exception("notification sweep failed for run %s", name)
    return sent


async def _notify_if_finished(
    session: AsyncSession,
    run: Run,
) -> int:
    """Completion is judged from the row status only (`sync_unfinished_forever` in
    `services/runs.py`). Old rows never finalized are claimed too, or they would be picked every
    cycle."""
    stale = _too_old(run)
    if run.status not in TERMINAL and not stale:
        return 0

    # Claim first, so another replica cannot send the same run between sending and marking.
    claimed = await session.execute(
        update(Run)
        .where(Run.id == run.id, Run.notified_at.is_(None))
        .values(notified_at=naive_utcnow())
    )
    if claimed.rowcount != 1:
        return 0
    await session.commit()

    if stale:
        logger.info("skipped a stale notification for run %s", run.run_id)
        return 0

    experiment = await session.get_one(Experiment, run.experiment_id)
    await inbox.record(
        session,
        user_email=run.run_by or "",
        status=run.status.value,
        title=experiment.name,
        body=f"Run {run.run_name or run.run_id} finished.",
        link=run_link(run, ""),
    )
    await session.commit()
    return 1


def _too_old(run: Run) -> bool:
    """Whether the run is past `STALE_AFTER`, from finished_at or else created_at. A finished run
    is claimed but not sent; one never finalized is dropped from the targets."""
    return naive_utcnow() - (run.finished_at or run.created_at) > STALE_AFTER


async def _alert_if_stuck(
    session: AsyncSession,
    run: Run,
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> int:
    """Alert on a run that cannot make progress, stopping it first for key problems.

    The reason comes only from the per-trial judgments `_judge_failures` recorded, so the cause
    label and the alert agree. Stopping comes before alerting and applies to old runs too;
    `_too_old` only blocks sending.
    """
    reason = _stuck_reason(run)
    if reason is None:
        return 0
    # Measured before stopping: `stop_run` sets finished_at to now, after which it no longer looks
    # old.
    stale = _too_old(run)
    if reason is not AlertReason.INFRA:
        try:
            await stop_run(session, run.id, gcs=gcs, usage_reader=usage_reader)
        except Conflict:
            # Another pod or a person finished it meanwhile; the finished entry goes separately.
            return 0
    if stale:
        return 0
    if not await _claim_alert(session, run, reason):
        return 0
    experiment = await session.get_one(Experiment, run.experiment_id)
    await inbox.record(
        session,
        user_email=run.run_by or "",
        status="stuck",
        title=experiment.name,
        body=f"Run {run.run_name or run.run_id} is stuck. {_headline(run, reason)}",
        link=run_link(run, ""),
    )
    await session.commit()
    return 1


def _stuck_reason(run: Run) -> AlertReason | None:
    """Why the run cannot make progress, or None. A run long queued after submission means its pod
    stayed Pending, since the status loop moves it to running once the pod starts."""
    if run.status is RunStatus.RUNNING:
        judged = list((run.trial_causes or {}).values())
        key = next((entry["key_problem"] for entry in judged if entry.get("key_problem")), None)
        if key is not None:
            return AlertReason(key)
        if sum(map(_infra_failed, judged)) >= INFRA_FAILURES_TO_ALERT:
            return AlertReason.INFRA
        return None
    if run.status is RunStatus.QUEUED and naive_utcnow() - run.created_at >= PENDING_ALERT_AFTER:
        return AlertReason.INFRA
    return None


def _infra_failed(entry: dict[str, str | None]) -> bool:
    """A trial whose environment broke or whose provider did not answer. Key problems are handled
    separately, since they stop the run."""
    cause = entry.get("cause")
    if cause == AnalysisCause.ENVIRONMENT_ERROR.value:
        return True
    return cause == AnalysisCause.PROVIDER_ERROR.value and not entry.get("key_problem")


async def _claim_alert(session: AsyncSession, run: Run, reason: AlertReason) -> bool:
    """Insert the row before sending. Hitting the unique constraint means another pod claimed it.

    Flushing first keeps the stop outside the savepoint, so a violation's rollback cannot undo it.
    """
    await session.flush()
    try:
        async with session.begin_nested():
            session.add(RunAlert(run_id=run.id, reason=reason, user_email=run.run_by or ""))
            await session.flush()
    except IntegrityError:
        return False
    await session.commit()
    return True


# Per reason, what stopped and what to do next. One shared text would suggest replacing the key
# when the user's budget ran out.
_ALERT_TEXT = {
    AlertReason.KEY_BUDGET: (
        "The API key ran out of budget, so the run was stopped.",
        "Raise that key's budget or run again with another key.",
    ),
    AlertReason.USER_BUDGET: (
        "Your user budget ran out, so the run was stopped.",
        "Ask an admin to raise your user budget. "
        "Switching to another key of the same user is blocked too.",
    ),
    AlertReason.KEY_EXPIRED: (
        "The API key expired, so the run was stopped.",
        "Issue a new key and run again.",
    ),
    # The first sentence for infrastructure failures is an observed fact from `_infra_detail`.
    # Asserting progress stopped would be wrong for long runs with many trials.
    AlertReason.INFRA: (
        "The run was not stopped.",
        "Contact an admin.",
    ),
}


def run_link(run: Run, base_url: str) -> str:
    root = f"{base_url.rstrip('/')}/experiments/{run.variant.experiment_id}"
    if run.kind is RunKind.FORK:
        return f"{root}/forks/{run.id}"
    return f"{root}/runs/{run.variant.id}/repeats/{run.id}"


def _headline(run: Run, reason: AlertReason) -> str:
    """One sentence on what happened. Only infrastructure failures vary per run."""
    return _infra_detail(run) if reason is AlertReason.INFRA else _ALERT_TEXT[reason][0]


def _infra_detail(run: Run) -> str:
    """One line of observed fact. A run that never started and a run whose trials break differ."""
    if run.status is RunStatus.QUEUED:
        minutes = int((naive_utcnow() - run.created_at).total_seconds() // 60)
        return f"The run environment is still not ready {minutes} minutes after submission."
    failed = sum(map(_infra_failed, (run.trial_causes or {}).values()))
    return f"{failed} trials have ended from infrastructure failures."


async def sweep_forever(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> None:
    """Loop the lifespan starts as a task. It does not die on exceptions, which would silently stop
    entries. The first cycle also waits one interval, so it does not compete with startup requests
    for connections."""
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            sent = await sweep_once(
                session_factory,
                gcs=gcs,
                usage_reader=usage_reader,
            )
            if sent:
                logger.info("sent %d run notifications", sent)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("notification sweep failed")
