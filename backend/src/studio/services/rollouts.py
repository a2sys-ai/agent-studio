"""Connect benchmark trials to the rollout layer (`services/rollout_records.py`), which knows
nothing about benchmarks.

- Registration: the first fork request on a trial records it as a rollout labeled with the run and
  trial.
- Executor (`StudioForkExecutor`): submits a single-task run (`kind=fork`) with the original run's
  Agent, version, run options and check settings; the fork agent continues that trial.
- Results: when the fork run ends, its record and score fill the rollout (`sync_forks_once`).
"""

import asyncio
import json
import logging
import math
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.config import get_settings
from studio.core.errors import NotFound
from studio.database.tables import Rollout, RolloutStatus, Run, RunKind, RunStatus
from studio.fork import ForkSpec
from studio.fork.spec import EDIT_TOOL_CALL, EDIT_TOOL_RESULT
from studio.models.access import Action
from studio.models.auth import SignedInUser
from studio.models.run import DEFAULT_TIMEOUT_MULTIPLIER, ProblemDetail, RunStart
from studio.providers.gcp.gcs import GCSNotFound
from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import HarborRegistryClient
from studio.providers.harbor.results import (
    HarborResultError,
    parse_trial_result,
    task_filter_name,
    trial_names,
)
from studio.providers.llm.openai_compatible import LlmClient
from studio.providers.llm.openrouter import OpenRouterClient
from studio.providers.storage import ObjectStore
from studio.services import access, execution_clusters, rollout_records, run_access
from studio.services.rollout_records import (
    ForkRejected,
    RecordUnreadable,
    RolloutNotFound,
    RunFailure,
    TemplateDifference,
)
from studio.services.runs import (
    JOBS_DIR,
    RESULT_FILE,
    RUNTIMES,
    SYNC_SECONDS,
    TERMINAL,
    _launch,
    _prepare,
    _read_artifact,
    _resolve_target,
    get_run,
)

logger = logging.getLogger(__name__)

# The adapter a fork run passes to harbor: one fork agent, independent of the harness.
FORK_AGENT = "agents.fork_agent:ForkAgent"
# Keys in rollout labels. The rollout layer does not interpret them; only this file reads them.
LABEL_RUN = "studio.run"
LABEL_TRIAL = "studio.trial"
LABEL_TASK = "studio.task"
# Files in the trial directory: what harbor writes and what the fork agent writes.
TRAJECTORY = "agent/trajectory.json"
FORK_RECORD = "fork.json"
# The trial's start environment record (`harbor/start_environment.py`), with the task image
# digest per environment and the harness version.
START_ENVIRONMENT = "start-environment.json"
# Tail harbor adds to a verifier environment key it truncates and hashes (harbor 0.25.0
# `Trial._separate_verifier_session_id`); the hash includes the trial name, so forks never share it.
_HASHED_KEY = re.compile(r"__[0-9a-f]{8}$")
# Failure reason for a rollout whose fork run row was deleted before the run ended.
RUN_DELETED = "The fork run was deleted before it ended"
NOT_REGISTERED = "This trial has no recorded agent trajectory to fork from."
# Verifier phase exception names (harbor 0.25.0 `verifier/verifier.py` and `trial/errors.py`),
# stored under these names in the trial result's `exception_info.exception_type`.
VERIFIER_ERRORS = frozenset(
    {
        "VerifierTimeoutError",
        "VerifierOutputParseError",
        "AddTestsDirError",
        "DownloadVerifierDirError",
        "RewardFileNotFoundError",
        "RewardFileEmptyError",
    }
)


def trial_uri(run: Run, trial: str) -> str:
    """The trial directory's `gs://` location: the rollout's record location and the fork agent's
    `original`."""
    return f"{run.source_uri}{JOBS_DIR}/{run.run_id}/{trial}/"


NOT_YET_REGISTERED = "This trial has no rollout yet."


ROLLOUT_NOT_FOUND = "The rollout could not be found. Reload the page and open it again."


async def require_rollout(
    session: AsyncSession, viewer: SignedInUser, rollout_id: UUID, action: Action
) -> None:
    """A rollout is checked against the Experiment of the run it points at. A fork whose run was
    deleted is checked against the original rollout. A missing rollout is left to the route."""
    rollout = await session.get(Rollout, rollout_id)
    if rollout is None or access.is_admin(viewer):
        return
    while True:
        run_id = rollout.labels.get(LABEL_RUN)
        if run_id is not None and await session.get(Run, UUID(run_id)) is not None:
            return await run_access.require_run(session, viewer, UUID(run_id), action)
        parent = rollout.forked_from_id and await session.get(Rollout, rollout.forked_from_id)
        if not parent:
            raise NotFound(ROLLOUT_NOT_FOUND, code="rollout_not_found")
        rollout = parent


def _known_rollout(run: Run, trial: str) -> str | None:
    """The id of the rollout already pointing at that trial.

    A fork run's own `rollout_id` answers first: `trial_rollouts` fills only after its result is
    copied, and `sync_forks_once` relies on that to pick the run again.
    """
    if run.kind is RunKind.FORK and run.rollout_id is not None:
        return str(run.rollout_id)
    return (run.trial_rollouts or {}).get(trial)


async def registered_rollout(session: AsyncSession, run: Run, trial: str) -> Rollout:
    """The rollout pointing at that trial, without registering. Read when drawing the fork list."""
    known = _known_rollout(run, trial)
    if known is None:
        raise NotFound(NOT_YET_REGISTERED, code="no_rollout_yet")
    return await rollout_records.get(session, UUID(known))


@dataclass(frozen=True)
class Inherited:
    """One prefix a fork trial inherited: that trial's spans up to `until` (ATIF part, step id)."""

    run: Run
    trial: str
    until: tuple[int, int]
    # When the fork branched from this trial edited the branch step, the point and the edit (an
    # element of `edits` in `ForkSpec.to_dict`); the screen shows the edit over the original span.
    edited_at: tuple[int, int] | None = None
    edits: tuple[dict[str, Any], ...] = ()
    # If this trial is itself a fork, the kinds of edits it made at its branch point, so the screen
    # shows the fork's values there (`services.runs.fork_point_spans`).
    point_edits: frozenset[str] = frozenset()


async def inherited_parts(session: AsyncSession, run: Run, trial: str) -> list[Inherited]:
    """What a fork trial inherited along its lineage, starting from the original trial.

    A fork inherits every step at or before its branch `(part, step id)`. Going up through forks of
    forks, the cut is the earlier of the two points; ancestors whose run was deleted are skipped.
    """
    known = _known_rollout(run, trial)
    if known is None:
        return []
    rollout = await rollout_records.get(session, UUID(known))
    parts: list[Inherited] = []
    until: tuple[int, int] | None = None
    while rollout.forked_from_id is not None:
        assert rollout.forked_from_part is not None and rollout.forked_from_step_id is not None
        point = (rollout.forked_from_part, rollout.forked_from_step_id)
        until = point if until is None else min(until, point)
        edits = tuple(
            edit
            for edit in (rollout.spec or {}).get("edits", [])
            if edit.get("type") in (EDIT_TOOL_CALL, EDIT_TOOL_RESULT)
        )
        rollout = await rollout_records.get(session, rollout.forked_from_id)
        # The parent's two markers were already read when the fork started
        # (`StudioForkExecutor.start`).
        try:
            origin = await get_run(session, UUID(rollout.labels[LABEL_RUN]))
        except NotFound:
            continue
        parts.append(
            Inherited(
                origin,
                rollout.labels[LABEL_TRIAL],
                until,
                edited_at=point if edits else None,
                edits=edits,
                point_edits=_edit_kinds(rollout),
            )
        )
    return parts[::-1]


async def fork_point_edits(session: AsyncSession, run: Run, trial: str) -> frozenset[str]:
    """Kinds of edits a fork trial made at its branch point (`type` of the elements of `edits` in
    `ForkSpec.to_dict`). Empty for trials that are not forks.

    `/trace` shows the branch step from the fork's side only when there are edits; otherwise the
    inherited branch span is already correct.
    """
    if run.kind is not RunKind.FORK:
        return frozenset()
    known = _known_rollout(run, trial)
    if known is None:
        return frozenset()
    return _edit_kinds(await rollout_records.get(session, UUID(known)))


def _edit_kinds(rollout: Rollout) -> frozenset[str]:
    """Kinds of edits a rollout made at its branch point. Empty for non-fork rollouts."""
    edits = (rollout.spec or {}).get("edits", [])
    return frozenset(edit.get("type") for edit in edits if isinstance(edit, dict))


async def rollout_of_trial(
    session: AsyncSession, run: Run, trial: str, *, created_by: str, gcs: ObjectStore
) -> Rollout:
    """The rollout pointing at that trial, registered from the trial record if missing.

    Registration holds the harness name (ATIF `agent.name`), task and score. Trials without a
    trajectory (stopped before the agent started) have nothing to fork and are refused.
    """
    known = _known_rollout(run, trial)
    if known is not None:
        return await rollout_records.get(session, UUID(known))
    try:
        result = parse_trial_result(
            await _read_trial(gcs, run, trial, RESULT_FILE), benchmark=run.benchmark
        )
        trajectory = json.loads(await _read_trial(gcs, run, trial, TRAJECTORY))
    except (GCSNotFound, HarborResultError, json.JSONDecodeError) as exc:
        raise NotFound(NOT_REGISTERED, code="no_trajectory_to_fork") from exc
    # Lock the run row and reread the map, so concurrent registrations neither drop a pair nor
    # create two rollouts for one trial. Taken after reading GCS so it is held briefly.
    await session.refresh(run, ["trial_rollouts"], with_for_update=True)
    known = (run.trial_rollouts or {}).get(trial)
    if known is not None:
        return await rollout_records.get(session, UUID(known))
    rollout = await rollout_records.register(
        session,
        harness=trajectory["agent"]["name"],
        model=run.model,
        record_uri=trial_uri(run, trial),
        labels={LABEL_RUN: str(run.id), LABEL_TRIAL: trial, LABEL_TASK: result.task},
        created_by=created_by,
        reward=result.reward,
    )
    run.trial_rollouts = {**(run.trial_rollouts or {}), trial: str(rollout.id)}
    return rollout


def fork_run_start(source: Run, *, model: str, task: str) -> RunStart:
    """Build a fork run's submission from the original run.

    Experiment, Agent, version, dataset, run options and verifier model are inherited; the fork sets
    name, model, task and concurrency. `tags`, `task_set_id` and `key_source` keep defaults, so a
    fork joins no tag group or task set and runs on the forking user's key. A field added to
    `RunStart` must be classified here, or `test_every_run_start_field_is_classified_for_the_fork`
    fails.
    """
    runtime = RUNTIMES.get(source.registered.runtime) if source.registered else None
    return RunStart(
        # Fits the `RunStart.run_name` length cap (300); a long original name is cut at the end.
        run_name=f"fork of {source.run_name or source.run_id}"[:300],
        experiment_id=source.experiment_id,
        agent_id=source.agent_id,
        commit_sha=source.agent_git_sha if runtime and runtime.requires_repo else None,
        agent_version=source.agent_ref if runtime and runtime.takes_version else None,
        model=model,
        dataset=source.benchmark,
        dataset_version=source.subset or None,
        task_names=[task],
        n_concurrent_trials=1,
        agent_log_level=source.agent_log_level,
        harness_selection=source.harness_selection,
        config_specs=source.config_specs,
        agent_options=source.agent_options,
        # Original runs submitted before this column have no multiplier and use the default.
        timeout_multiplier=(
            DEFAULT_TIMEOUT_MULTIPLIER
            if source.timeout_multiplier is None
            else source.timeout_multiplier
        ),
        # The same verifier model keeps the fork's reward comparable with the original trial.
        verifier_model=source.verifier_model,
    )


class StudioForkExecutor:
    """The rollout layer's fork executor. Starts a fork as a single-task harbor run."""

    def __init__(
        self,
        *,
        gcs: ObjectStore,
        openrouter: OpenRouterClient,
        llm: LlmClient,
        github: GitHubClient,
        registry: HarborRegistryClient,
    ) -> None:
        self._gcs = gcs
        self._openrouter = openrouter
        self._llm = llm
        self._github = github
        self._registry = registry

    async def trajectory(self, db: AsyncSession, rollout: Rollout) -> list[dict[str, Any]]:
        """Read `trajectory.json` and the `trajectory.cont-N.json` files split off by summaries,
        in part order.

        Missing or broken records are returned as 4xx; on a 500 the screen would retry the read.
        """
        base = rollout.record_uri or ""
        names = [obj.name for obj in await self._gcs.list_objects(base, "agent/trajectory.cont-")]
        names.sort(key=lambda name: int(name.removeprefix("agent/trajectory.cont-").split(".")[0]))
        parts = [TRAJECTORY, *names]
        try:
            return [json.loads(await self._gcs.read_text(base, name)) for name in parts]
        except GCSNotFound as exc:
            raise RolloutNotFound(f"rollout {rollout.id} has no record") from exc
        except json.JSONDecodeError as exc:
            raise RecordUnreadable(f"The record of rollout {rollout.id} is not JSON") from exc

    async def start(
        self, db: AsyncSession, rollout: Rollout, spec: ForkSpec, parent: Rollout
    ) -> None:
        try:
            source = await get_run(db, UUID(parent.labels[LABEL_RUN]))
            trial, task = parent.labels[LABEL_TRIAL], parent.labels[LABEL_TASK]
            original = parent.record_uri or trial_uri(source, trial)
            # harbor matches `task_names` against the task id's name, not `studio.task`, and the two
            # differ for repository datasets, so the name is read from the record.
            filter_name = task_filter_name(await self._gcs.read_text(original, RESULT_FILE))
        except (KeyError, ValueError, NotFound, GCSNotFound, HarborResultError) as exc:
            raise ForkRejected(
                "the original rollout does not point at a benchmark trial",
                code="unknown_origin",
            ) from exc
        # Manifest runs with no matching Agent have an empty agent_id and nothing to run. A deleted
        # Agent is refused with a reason by `_resolve_target` below.
        if source.agent_id is None:
            raise ForkRejected(
                "the original run has no registered Agent to run the fork with",
                code="agent_missing",
            )
        payload = fork_run_start(source, model=rollout.model, task=filter_name)
        target = await _resolve_target(db, payload, github=self._github, registry=self._registry)
        prepared = await _prepare(
            db,
            payload,
            target,
            run_by=rollout.created_by,
            openrouter=self._openrouter,
            llm=self._llm,
        )
        # harbor starts the fork agent. Only forks that change the model put the model name harbor
        # calls into the spec; otherwise the fork agent reads it from the original harness config.
        agent_spec = spec.to_dict()
        if spec.overrides.model is not None:
            agent_spec["overrides"]["model"] = prepared.job["model"]
        agent_kwargs = {
            "fork_spec": json.dumps(agent_spec, ensure_ascii=False),
            "original": original,
        }
        # The original harness config carries the original model's limits, so a fork that changes
        # the model replaces them; unknown fields are None and the fork agent removes them.
        if spec.overrides.model is not None and prepared.limits.kwargs:
            agent_kwargs["model_kwargs"] = json.dumps(prepared.limits.kwargs)
        prepared.job.update(
            agent=FORK_AGENT,
            agent_source=None,
            agent_ref=None,
            agent_kwargs=agent_kwargs,
        )
        run = await _launch(
            db,
            payload,
            prepared,
            run_by=rollout.created_by,
            run_name=payload.run_name,
            batch_id=None,
            group_name=None,
            # A fork follows the original run's Run group, and a fork of a fork inherits it the
            # same way. Scores are split by kind and left out of the original Run's stats.
            variant=source.variant,
            # The cluster of the account requesting the fork, not the original run's cluster.
            cluster=await execution_clusters.for_account(db, rollout.created_by, get_settings()),
        )
        run.kind = RunKind.FORK
        run.rollout_id = rollout.id
        rollout.labels = {LABEL_RUN: str(run.id), LABEL_TASK: task}


async def sync_forks_once(
    session_factory: async_sessionmaker[AsyncSession], *, gcs: ObjectStore
) -> None:
    """Copy fork run state into its rollout: running while the run runs, then the fork record and
    score. `trial_rollouts` marks a finished run as fully copied."""
    async with session_factory() as session:
        targets = list(
            await session.scalars(
                select(Run.id).where(
                    Run.kind == RunKind.FORK,
                    Run.rollout_id.is_not(None),
                    (Run.status == RunStatus.RUNNING) | Run.trial_rollouts.is_(None),
                )
            )
        )
    for run_id in targets:
        try:
            async with session_factory() as session:
                # Every replica runs this loop; runs another pod is copying are skipped. The lock
                # matches `sync_unfinished_once`.
                run = await session.get(
                    Run, run_id, with_for_update={"of": Run, "skip_locked": True}
                )
                if run is None or run.rollout_id is None:
                    continue
                if run.status is RunStatus.RUNNING:
                    await rollout_records.started(session, run.rollout_id)
                elif run.status in TERMINAL:
                    await _settle(session, run, gcs)
                await session.commit()
        except Exception:
            logger.exception("fork sync failed for run %s", run_id)
    try:
        async with session_factory() as session:
            await _fail_orphaned_forks(session)
            await session.commit()
    except Exception:
        logger.exception("fork sync failed for orphaned rollouts")


async def _fail_orphaned_forks(session: AsyncSession) -> None:
    """Fail unfinished rollouts whose fork run row is gone.

    Paths that delete runs do not know about rollouts, so orphans are collected here. Fork creation
    writes the rollout and run in one transaction, so forks being created never show up.
    """
    orphans = await session.scalars(
        select(Rollout)
        .where(
            Rollout.forked_from_id.is_not(None),
            Rollout.status.in_((RolloutStatus.QUEUED, RolloutStatus.RUNNING)),
            ~exists().where(Run.rollout_id == Rollout.id),
        )
        .with_for_update(skip_locked=True)
    )
    for rollout in orphans:
        await rollout_records.finished(
            session,
            rollout.id,
            record_uri=None,
            record=None,
            reward=None,
            labels={},
            failure=RunFailure("run", RUN_DELETED),
        )


async def sync_forks_forever(
    session_factory: async_sessionmaker[AsyncSession], *, gcs: ObjectStore
) -> None:
    """If this dies with an exception, the finished fork stays queued in the rollout."""
    while True:
        try:
            await sync_forks_once(session_factory, gcs=gcs)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("fork sync failed")
        await asyncio.sleep(SYNC_SECONDS)


async def _settle(session: AsyncSession, run: Run, gcs: ObjectStore) -> None:
    rollout_id = run.rollout_id
    assert rollout_id is not None
    # A broken file stays broken, so it is finalized as failed rather than picked every cycle.
    # Blocked reads (GCSDenied and so on) are retried next cycle.
    try:
        names = trial_names(await _read_artifact(gcs, run, RESULT_FILE))
    except (GCSNotFound, HarborResultError):
        names = []
    if not names:
        # The run stopped before running its task. With no record, it stays failed.
        await rollout_records.finished(
            session,
            rollout_id,
            record_uri=None,
            record=None,
            reward=None,
            labels={},
            failure=_run_failure(run, None) or RunFailure("run", "The run left no trial"),
        )
        run.trial_rollouts = {}
        return
    trial = names[0]
    try:
        record = _fork_record(await _read_trial(gcs, run, trial, FORK_RECORD))
    except GCSNotFound:
        record = None
    try:
        result = parse_trial_result(
            await _read_trial(gcs, run, trial, RESULT_FILE), benchmark=run.benchmark
        )
    except (GCSNotFound, HarborResultError):
        result = None
    await rollout_records.finished(
        session,
        rollout_id,
        record_uri=trial_uri(run, trial),
        record=record,
        reward=None if result is None else result.reward,
        labels={LABEL_TRIAL: trial},
        failure=_run_failure(run, result),
        template_differences=await _template_differences(
            session, gcs, rollout_id, run, trial, record
        ),
    )
    run.trial_rollouts = {trial: str(rollout_id)}


async def _template_differences(
    session: AsyncSession,
    gcs: ObjectStore,
    rollout_id: UUID,
    run: Run,
    trial: str,
    record: dict[str, Any] | None,
) -> list[TemplateDifference] | None:
    """After the trial ends, compare the original and fork trials' start environment records.

    The verifier environment appears only after the agent finishes, so the comparison waits for
    the end. Original trials without a record are not compared.
    """
    fork = await rollout_records.get(session, rollout_id)
    if fork.forked_from_id is None:
        return None
    parent = await rollout_records.get(session, fork.forked_from_id)
    if not parent.record_uri:
        return None
    try:
        original = _start_environment(await gcs.read_text(parent.record_uri, START_ENVIRONMENT))
    except GCSNotFound:
        original = None
    if original is None:
        return None
    try:
        forked = _start_environment(await _read_trial(gcs, run, trial, START_ENVIRONMENT)) or {}
    except GCSNotFound:
        forked = {}
    return template_differences(
        original,
        forked,
        original_trial=parent.record_uri.rstrip("/").rsplit("/", 1)[-1],
        fork_trial=trial,
        original_harness=await _harness_ref(gcs, parent.record_uri, original),
        fork_harness=((record or {}).get("harness") or {}).get("ref"),
    )


async def _harness_ref(
    gcs: ObjectStore, record_uri: str, start_environment: dict[str, Any]
) -> dict[str, Any] | None:
    """The harness version the rollout actually used.

    For rollouts continued by a fork it is `harness.ref` in `fork.json`, since the start environment
    record then holds the fork agent's version; otherwise the start environment's harness layer.
    """
    try:
        record = _json_object(await gcs.read_text(record_uri, FORK_RECORD))
    except GCSNotFound:
        record = None
    # The version is read from `harness` only; a record with other malformed fields still uses it
    # if that field is valid.
    harness = None if record is None else _harness(record)
    if harness is None:
        agent = start_environment.get("agent")
        return agent if _readable_ref(agent) else None
    return harness.get("ref")


def _fork_record(text: str) -> dict[str, Any] | None:
    """The fork record (`ForkRecord.to_dict`), or None if fields the sync reads are malformed.

    A broken record stays broken, so passing it on would fail every cycle. The fields read are
    `replay`, `error` and `harness.ref`.
    """
    record = _json_object(text)
    if record is None or _harness(record) is None:
        return None
    replay, error = record.get("replay"), record.get("error")
    if replay is not None and not (
        isinstance(replay, dict)
        and _fits(replay.get("status"), Rollout.replay_status.type.length)
        and (replay.get("mismatches") is None or _stored_objects(replay["mismatches"]))
    ):
        return None
    if error is not None and not (
        isinstance(error, dict)
        and _fits(error.get("kind"), Rollout.failure_kind.type.length)
        and error.get("kind") is not None
        and "message" in error
        and _optional_text(error["message"])
    ):
        return None
    return record


def _harness(record: dict[str, Any]) -> dict[str, Any] | None:
    """The fork record's `harness` field: empty if absent, None if `_ref_text` cannot read it."""
    harness = record.get("harness")
    if harness is None:
        return {}
    if isinstance(harness, dict) and _readable_ref(harness.get("ref")):
        return harness
    return None


def _start_environment(text: str) -> dict[str, Any] | None:
    """The start environment record, or None if the fields compared (`environments` entries and
    digests) are malformed. Callers treat that like an unreadable record."""
    record = _json_object(text)
    if record is None:
        return None
    environments = record.get("environments")
    readable = environments is None or (
        isinstance(environments, dict)
        and all(
            _text(key) and isinstance(entry, dict) and _optional_text(entry.get("digest"))
            for key, entry in environments.items()
        )
    )
    return record if readable else None


def _json_object(text: str) -> dict[str, Any] | None:
    """A JSON object. None if unreadable or not an object."""
    # Besides `JSONDecodeError`, integers past the digit limit also raise `ValueError`.
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _storable(value: Any) -> bool:
    """Values Postgres text and jsonb can hold. NUL characters, characters that cannot encode as
    UTF-8 (lone surrogates), and non-finite numbers (`NaN`, `1e400`) cannot be stored."""
    if isinstance(value, str):
        return _storable_text(value)
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_storable(key) and _storable(item) for key, item in value.items())
    if isinstance(value, list):
        return all(_storable(item) for item in value)
    return True


def _storable_text(text: str) -> bool:
    if "\x00" in text:
        return False
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def _text(value: Any) -> bool:
    return isinstance(value, str) and _storable(value)


def _optional_text(value: Any) -> bool:
    return value is None or _text(value)


def _fits(value: Any, length: int) -> bool:
    """Absent, or text that fits a text column of that length."""
    return value is None or (_text(value) and len(value) <= length)


def _stored_objects(value: Any) -> bool:
    """A list of objects stored as-is in a jsonb column."""
    if not (isinstance(value, list) and all(isinstance(item, dict) for item in value)):
        return False
    try:
        return _storable(value)
    except RecursionError:
        return False


def _readable_ref(ref: Any) -> bool:
    """Whether it has the shape of a harness version (`AgentRef`) that `_ref_text` reads."""
    return ref is None or (
        isinstance(ref, dict) and _text(ref.get("kind")) and _optional_text(ref.get("ref"))
    )


def template_differences(
    original: dict[str, Any],
    forked: dict[str, Any],
    *,
    original_trial: str,
    fork_trial: str,
    original_harness: dict[str, Any] | None,
    fork_harness: dict[str, Any] | None,
) -> list[TemplateDifference]:
    """Differences between two start environment records. Environments compare by role, harness
    versions by the version each actually used, passed in because a fork-continued record holds
    the fork agent's version (`_harness_ref`)."""
    before = _images(original, original_trial)
    after = _images(forked, fork_trial)
    out = [
        TemplateDifference(f"image:{role}", before.get(role), after.get(role))
        for role in sorted(before.keys() | after.keys())
        if before.get(role) is None or before.get(role) != after.get(role)
    ]
    was, now = _ref_text(original_harness), _ref_text(fork_harness)
    if was is None or was != now:
        out.append(TemplateDifference("harness", was, now))
    return out


def _images(record: dict[str, Any], trial: str) -> dict[str, str | None]:
    """Task image digest per environment role. None for environments whose digest is unreadable."""
    return {
        _environment_role(key, trial): entry.get("digest")
        for key, entry in (record.get("environments") or {}).items()
    }


def _environment_role(session_id: str, trial: str) -> str:
    """The role from a harbor environment key with the trial name removed: agent environment
    `env`, verifier environment `verifier__<key>`.

    Verifier keys are sanitized, truncated and hashed past 63 characters (harbor 0.25.0
    `Trial._separate_verifier_session_id`), so the trial name is transformed the same way first.
    Hashed or cut keys match by kind (`verifier`) only.
    """
    if session_id == f"{trial}__env":
        return "env"
    if _HASHED_KEY.search(session_id):
        return "verifier"
    safe = "".join(c if c.isalnum() or c in "-._" else "_" for c in trial)
    return session_id.removeprefix(f"{safe}__")


def _ref_text(ref: dict[str, Any] | None) -> str | None:
    if not ref or not ref.get("ref"):
        return None
    return f"{ref['kind']} {ref['ref']}"


def _run_failure(run: Run, result: ProblemDetail | None) -> RunFailure | None:
    """A run failure the fork record does not know about: the trial ended in an exception, or the
    run did not finish. harbor moves on to verification after a harness timeout, so the score
    stays but the rollout is marked failed."""
    if result is not None and result.exception:
        kind = result.exception_type or ""
        if kind == "AgentTimeoutError":
            category = "timeout"
        elif kind in VERIFIER_ERRORS:
            category = "verifier"
        else:
            category = "run"
        return RunFailure(category, f"{kind}: {result.exception_message or ''}".strip())
    if run.status is not RunStatus.COMPLETED:
        return RunFailure("run", f"The run ended as {run.status.value}")
    return None


async def _read_trial(gcs: ObjectStore, run: Run, trial: str, name: str) -> str:
    if not run.source_uri:
        # Runs from a manifest may have no record location; treated as missing, like
        # `_read_artifact`.
        raise GCSNotFound(f"run has no source_uri: {run.run_id}")
    return await gcs.read_text(run.source_uri, f"{JOBS_DIR}/{run.run_id}/{trial}/{name}")
