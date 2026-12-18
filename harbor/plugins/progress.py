"""Harbor job plugin that publishes run progress to the results bucket while a run is going.

Attached with `harbor run --plugin plugins.progress:ProgressPlugin`. harbor's `result.json` only
counts running trials and is uploaded at the end, so the screen reads `progress.json` instead.
The final `result.json` stays authoritative for completion and scores.

Hooks must never raise: harbor awaits them unguarded inside a TaskGroup, so one error cancels
every running trial. They must not block the event loop either, since all trials share it.

Finished trials upload inside the END hook, because by `on_job_end` harbor has removed the
`job.log` handler. The upload holds the trial's queue slot until it finishes, with no timeout.

This module also installs the GKE patches in `agents/` and sizes the default executor, because
it is the only code harbor loads for every run, including runs of its built-in agents.
"""

import asyncio
import base64
import json
import logging
import os
import random
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import agent_messages
import span_sources
import spans
import start_environment
from agents.agent_setup_error import install as _install_agent_setup_error
from agents.bullseye_apt_snapshot import install as _install_bullseye_apt_snapshot
from agents.detached_exec import install as _install_detached_exec
from agents.egress_policy import install as _install_egress_policy
from agents.installed_version import install as _install_installed_version
from agents.pod_exit_record import install as _install_pod_exit_record
from agents.pod_ready_timeout import install as _install_pod_ready_timeout
from agents.prebuilt_image import install as _install_prebuilt_image
from agents.task_image_record import install as _install_task_image_record
from agents.task_pod_owner import install as _install_task_pod_owner
from harbor.models.job.plugin import BaseJobPlugin
from harbor.trial.hooks import TrialEvent, TrialHookEvent
from timing import measure, record
from trace_id import session_id

from plugins.gcs_upload import GcsUploader

# Most of these import `harbor.environments.gke` unguarded; `test_progress.py` checks that this
# module still imports without the harbor gke extra.
_install_prebuilt_image()
_install_task_pod_owner()
_install_pod_ready_timeout()
_install_bullseye_apt_snapshot()
# Must come after `bullseye_apt_snapshot`: both wrap `GKEEnvironment.start`.
_install_task_image_record()
_install_installed_version()
_install_egress_policy()
_install_detached_exec()
_install_pod_exit_record()
_install_agent_setup_error()


class _SpanCancelled(asyncio.CancelledError):
    """Span conversion was cancelled, with whether its upload had started."""

    def __init__(self, *, upload_started: bool) -> None:
        super().__init__()
        self.upload_started = upload_started


# A child of harbor's job logger lands in `job.log`, which the Log panel shows. Looked up by name
# because `harbor.utils.logger` is internal and importing it could break this module.
logger = logging.getLogger("harbor.utils.logger").getChild("progress")

# Must match the backend's `read_artifact(gcs, run, PROGRESS_FILE)`.
PROGRESS_FILE = "progress.json"

# `ProgressUsage` in `models/run.py` requires all four fields, so a missing one rejects the object.
_NO_USAGE = {
    "tokens_input": None,
    "tokens_output": None,
    "tokens_cached": None,
    "cost_usd": None,
}

# END also flushes right away; `_record` must set dirty before its END branch for that to write.
PUBLISH_INTERVAL_SEC = 10.0

# Each read of a running trial's SDK span file is one exec into the task container.
SPAN_PULL_INTERVAL_SEC = 10.0

# Python's default executor cap, kept on top of one thread per trial.
_EXECUTOR_HEADROOM = 32

# Set by `bench._build_job_request`; when empty, nothing is published.
RESULT_PREFIX_ENV = "GCS_RESULT_PREFIX"

# Separate from the results prefix because the Trace screen reads spans under `AGENT_TRACE_URI`.
SPAN_PREFIX_ENV = "GCS_SPAN_PREFIX"

# Gateway token prices (JSON); when empty, span costs stay as the agent reported them.
PRICING_ENV = "HARBOR_MODEL_PRICING"

# Models that actually served requests (JSON); when empty, every span uses the price above.
SERVED_MODELS_ENV = "HARBOR_SERVED_MODELS"

# `AGENT_END` has no phase: logs download after it, which is closer to the agent phase.
_PHASE_BY_EVENT = {
    TrialEvent.START: "env",
    TrialEvent.ENVIRONMENT_START: "env",
    TrialEvent.AGENT_START: "agent",
    TrialEvent.VERIFICATION_START: "verify",
    TrialEvent.END: "done",
    TrialEvent.CANCEL: "cancelled",
}


class ProgressPlugin(BaseJobPlugin):
    """Publish the trial lifecycle as one object.

    `upload` lets tests run without a real bucket; by default a reused GCS client uploads.
    """

    def __init__(
        self,
        *,
        upload: Any = None,
        interval_sec: float = PUBLISH_INTERVAL_SEC,
        span_interval_sec: float = SPAN_PULL_INTERVAL_SEC,
    ) -> None:
        self._upload = upload or GcsUploader(create_only_prefix=os.environ.get(SPAN_PREFIX_ENV, ""))
        self._interval_sec = interval_sec
        self._span_interval_sec = span_interval_sec
        self._run_id = ""
        self._path: Path | None = None
        self._benchmark_started_at: str | None = None
        self._benchmark_finished_at: str | None = None
        self._total = 0
        self._trials: dict[str, dict[str, Any]] = {}
        self._dirty = False
        # Finished trials whose upload has not succeeded yet.
        self._settled: list[str] = []
        self._attempts: dict[str, int] = {}
        self._retry: Any = None
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._span_offsets: dict[str, int] = {}
        self._span_pullers: dict[str, asyncio.Task] = {}

    async def on_job_start(self, job: Any) -> None:
        # harbor's GKE exec holds a default-executor thread until the command ends, and the agent
        # runs as one exec, so the default size starves concurrent trials.
        asyncio.get_running_loop().set_default_executor(
            ThreadPoolExecutor(max_workers=job.config.n_concurrent_trials + _EXECUTOR_HEADROOM)
        )
        # `bench._job_config` sets `job_name` to the run_id.
        self._benchmark_started_at = datetime.now(UTC).isoformat()
        self._dirty = True
        self._run_id = job.job_dir.name
        self._path = job.job_dir / PROGRESS_FILE
        self._total = len(job)
        self._retry = job.config.retry
        for event in (*_PHASE_BY_EVENT, TrialEvent.AGENT_END):
            job.add_hook(event, self._record)
        self._task = asyncio.create_task(self._publish_forever())
        # Without a prefix nothing is published silently, so the mode is logged.
        mode = (
            "발행" if os.environ.get(RESULT_PREFIX_ENV) else f"발행 생략({RESULT_PREFIX_ENV} 없음)"
        )
        span_mode = (
            "span 발행"
            if os.environ.get(SPAN_PREFIX_ENV)
            else f"span 발행 생략({SPAN_PREFIX_ENV} 없음)"
        )
        logger.info(f"[progress] {self._run_id}: trial {self._total}개, {mode}, {span_mode}")

    async def on_job_end(self, job_result: Any) -> None:
        self._benchmark_finished_at = datetime.now(UTC).isoformat()
        self._dirty = True
        with measure("final_flush"):
            if self._task is not None:
                self._task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._task
                self._task = None
            await self.flush()

    async def _record(self, event: TrialHookEvent) -> None:
        """Hook for every trial event. Raising here would kill the run."""
        try:
            trial = event.trial_name
            record("trial_event", event.event.value, trial=trial)
            if event.event is TrialEvent.AGENT_END:
                await self._stop_pulling_spans(trial)
                await self._move_messages(event)
                return
            entry = self._trials.setdefault(trial, {"task": event.task_name, "trial": trial})
            if event.event is TrialEvent.START:
                self._attempts[trial] = self._attempts.get(trial, 0) + 1
                self._span_offsets[trial] = 0
            if event.event is TrialEvent.END and self._will_retry(trial, event.result):
                # Publishing done would make the backend settle this attempt as failed, and
                # uploading would leave an `exception.txt` the rerun does not overwrite.
                entry["phase"] = _PHASE_BY_EVENT[TrialEvent.START]
                self._dirty = True
                return
            entry["phase"] = _PHASE_BY_EVENT[event.event]
            entry["trace_id"] = session_id(self._run_id, trial)
            self._dirty = True
            if event.event is TrialEvent.AGENT_START:
                self._record_agent(event)
                # Only setup exceptions are retried (`bench.SETUP_RETRY`), so a retried attempt
                # never reaches here and leaves no spans.
                if _span_target() and trial not in self._span_pullers:
                    self._span_pullers[trial] = asyncio.create_task(self._pull_spans_forever(trial))
            if event.event is TrialEvent.END:
                entry["reward"] = _reward_of(event.result)
                entry["exception"] = event.result.exception_info is not None
                self._settled.append(trial)
                await self.flush()
        except Exception as exc:  # observation must never stop the run
            logger.warning(f"[progress] 훅 실패 ({event.event}): {type(exc).__name__}: {exc}")

    def _will_retry(self, trial: str, result: Any) -> bool:
        """Whether harbor will rerun this attempt, mirroring harbor 0.25.0 `trial/queue.py`."""
        if result.exception_info is None:
            return False
        name = result.exception_info.exception_type
        retry = self._retry
        if retry.exclude_exceptions and name in retry.exclude_exceptions:
            return False
        if retry.include_exceptions and name not in retry.include_exceptions:
            return False
        return self._attempts.get(trial, 0) <= retry.max_retries

    def _record_agent(self, event: TrialHookEvent) -> None:
        """Record the harness version harbor checked after install in the start environment."""
        if self._path is None:
            return
        trial_dir = self._path.parent / event.trial_name
        failure = start_environment.record_agent(trial_dir, event.result.agent_info.version)
        if failure:
            logger.warning(f"[progress] {event.trial_name} 하네스 판 기록 실패: {failure}")

    async def _move_messages(self, event: TrialHookEvent) -> None:
        """Move the harness's raw messages out of `result.json` before harbor writes it."""
        agent_result = event.result.agent_result
        if self._path is None or agent_result is None:
            return
        trial_dir = self._path.parent / event.trial_name
        failure = await asyncio.to_thread(agent_messages.move_out, trial_dir, agent_result.metadata)
        if failure:
            logger.warning(f"[progress] {event.trial_name} 대화 원문 옮기기 실패: {failure}")

    async def flush(self) -> None:
        """Upload progress.json if anything changed, then any settled trial directories.

        `_push_settled` runs regardless of dirty, since requeued directories must not wait on it.
        """
        async with self._lock:
            if self._path is None:
                return
            if self._dirty:
                try:
                    # Swapped in so the termination upload never sees a half-written file.
                    staged = self._path.with_name(f".{self._path.name}.tmp")
                    staged.write_text(
                        json.dumps(self._snapshot(), ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    os.replace(staged, self._path)
                    # Cleared before the await so an event during the upload (`_record` does not
                    # take this lock) keeps dirty set.
                    self._dirty = False
                    await self._upload(self._path, _results_target(self._path))
                except asyncio.CancelledError:
                    self._dirty = True
                    raise
                except Exception as exc:
                    self._dirty = True
                    logger.warning(f"[progress] 발행 실패: {type(exc).__name__}: {exc}")
            await self._push_settled()

    async def _push_settled(self) -> None:
        """Upload the artifact directories of finished trials; failures are requeued.

        `entrypoint.sh` uploads again at the end, but an OOM kill or eviction never reaches it.
        """
        if self._path is None or not self._settled:
            return
        job_dir = self._path.parent
        pending, self._settled = self._settled, []
        for index, trial in enumerate(pending):
            directory = job_dir / trial
            if not directory.is_dir():
                continue
            try:
                with measure("trial_upload", trial=trial):
                    await self._upload(directory, _results_target(directory))
            except asyncio.CancelledError:
                self._settled[0:0] = pending[index:]
                raise
            except Exception as exc:
                self._settled.append(trial)
                reason = f"{type(exc).__name__}: {exc}"
                logger.warning(f"[progress] {trial} 산출물 업로드 실패: {reason}")
                continue
            try:
                await self._push_spans(directory, trial)
            except _SpanCancelled as exc:
                # Once an upload started the object may exist, so this trial is not requeued.
                first = index + 1 if exc.upload_started else index
                self._settled[0:0] = pending[first:]
                raise

    async def _push_spans(self, directory: Path, trial: str) -> None:
        """Convert this trial's agent dump to span lines and upload them, once per trial.

        Failures are only logged: the span bucket may allow create only, so a retry after a lost
        response would fail with 403. An SDK span file, when present, replaces the dump.
        """
        target = _span_target()
        if not target:
            return
        try:
            # Dumps can be several MB, so this runs in a thread.
            objects = await asyncio.to_thread(
                spans.sdk_objects,
                directory,
                session_id(self._run_id, trial),
                skip=self._span_offsets.get(trial, 0),
            )
            # With a span file, never rebuild from ATIF: the same calls would appear twice.
            if objects is None:
                built = await asyncio.to_thread(
                    spans.build,
                    directory,
                    session_id(self._run_id, trial),
                    pricing=_pricing(),
                    served=_json_env(SERVED_MODELS_ENV),
                )
                if built is None:
                    logger.info(f"[progress] {trial}: 옮길 에이전트 덤프가 없다")
                    return
                objects = [built]
            await self._upload_spans(objects, target)
        except _SpanCancelled:
            raise
        except asyncio.CancelledError as exc:
            raise _SpanCancelled(upload_started=False) from exc
        except Exception as exc:
            logger.warning(f"[progress] {trial} span 발행 실패: {type(exc).__name__}: {exc}")

    async def _upload_spans(self, objects: list[tuple[str, str]], target: str) -> None:
        """Upload span objects; on cancellation `_SpanCancelled` tells whether an upload started."""
        upload_started = False
        try:
            # Outside the job directory, which `entrypoint.sh` uploads to the results bucket.
            with TemporaryDirectory() as staging:
                for name, body in objects:
                    path = Path(staging) / name
                    # The locale default encoding can fail on non-ASCII prompts and tool output.
                    await asyncio.to_thread(path.write_text, body, encoding="utf-8")
                    upload_started = True
                    await self._upload(path, target)
        except asyncio.CancelledError as exc:
            raise _SpanCancelled(upload_started=upload_started) from exc

    async def _pull_spans_forever(self, trial: str) -> None:
        """While the agent runs, periodically read the SDK span file and upload new lines."""
        # Jittered so trials that started together do not hit the API server at once.
        await asyncio.sleep(random.uniform(0, self._span_interval_sec))
        while True:
            environment = span_sources.environment_of(trial)
            if environment is not None:
                try:
                    await self._pull_spans(trial, environment)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    reason = f"{type(exc).__name__}: {exc}"
                    logger.warning(f"[progress] {trial} 실행 중 span 발행 실패: {reason}")
            await asyncio.sleep(self._span_interval_sec)

    async def _pull_spans(self, trial: str, environment: Any) -> None:
        """Fetch only the complete lines added since the last read and upload them."""
        offset = self._span_offsets.get(trial, 0)
        # Exec output is text, and byte offsets need the original bytes.
        command = f"tail -c +{offset + 1} {span_sources.SDK_SPANS_PATH} 2>/dev/null | base64"
        # cwd `/` works even when the model deleted the task directory.
        result = await environment.exec(
            command, cwd="/", user="root", timeout_sec=int(self._span_interval_sec)
        )
        if result.return_code != 0:
            raise RuntimeError(f"exit {result.return_code}: {result.stderr}")
        data = base64.b64decode(result.stdout or "")
        end = data.rfind(b"\n") + 1
        if not end:
            return
        trace = session_id(self._run_id, trial)
        objects = await asyncio.to_thread(spans.sdk_chunk_objects, data[:end], trace)
        self._span_offsets[trial] = offset + end
        # Even when AGENT_END stops reading, finish uploading these lines, then re-raise.
        upload = asyncio.ensure_future(self._upload_spans(objects, _span_target()))
        try:
            await asyncio.shield(upload)
        except asyncio.CancelledError:
            try:
                await upload
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                logger.warning(f"[progress] {trial} 실행 중 span 발행 실패: {reason}")
            raise

    async def _stop_pulling_spans(self, trial: str) -> None:
        """Stop reading the span file and wait for it; `_push_spans` uploads what remains."""
        task = self._span_pullers.pop(trial, None)
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    def _snapshot(self) -> dict[str, Any]:
        return {
            "updated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "benchmark_started_at": self._benchmark_started_at,
            "benchmark_finished_at": self._benchmark_finished_at,
            "total": self._total,
            "trials": list(self._trials.values()),
            "usage": self._usage(),
            # Tells `_trial_cost` in `services/runs.py` whether span costs use gateway prices.
            "priced_spans": bool(os.environ.get(SPAN_PREFIX_ENV)) and _pricing() is not None,
        }

    def _usage(self) -> dict[str, Any]:
        """Token and cost totals of finished trials from harbor's job `result.json`.

        null is not folded into 0, which would make the run look free.
        """
        if self._path is None:
            return dict(_NO_USAGE)
        try:
            path = self._path.parent / "result.json"
            stats = json.loads(path.read_text(encoding="utf-8"))["stats"]
        except (OSError, ValueError, KeyError, TypeError):
            return dict(_NO_USAGE)
        return {
            "tokens_input": stats.get("n_input_tokens"),
            "tokens_output": stats.get("n_output_tokens"),
            "tokens_cached": stats.get("n_cache_tokens"),
            "cost_usd": stats.get("cost_usd"),
        }

    async def _publish_forever(self) -> None:
        while True:
            await asyncio.sleep(self._interval_sec)
            await self.flush()


def _reward_of(result: Any) -> float | None:
    """The verifier's reward, or None for trials that never reached verification.

    harbor runs the verifier after agent timeouts too, so a trial can have both an exception and
    a reward.
    """
    verifier = getattr(result, "verifier_result", None)
    rewards = getattr(verifier, "rewards", None) or {}
    value = rewards.get("reward")
    return float(value) if isinstance(value, int | float) else None


def _results_target(path: Path) -> str:
    """`{prefix}/jobs/{job dir}/`, where the backend's `read_artifact` reads, or "" without one."""
    prefix = os.environ.get(RESULT_PREFIX_ENV, "")
    return f"{prefix}/jobs/{path.parent.name}/" if prefix else ""


def _span_target() -> str:
    """Directly under the prefix, where readers match span objects."""
    prefix = os.environ.get(SPAN_PREFIX_ENV, "")
    return f"{prefix}/" if prefix else ""


def _pricing() -> dict[str, float] | None:
    """Token prices from the Job env, or None (span costs unchanged) when missing or unreadable."""
    return _json_env(PRICING_ENV)


def _json_env(name: str) -> dict[str, Any] | None:
    """One JSON object from the Job env, or None when missing or unreadable."""
    raw = os.environ.get(name, "")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        logger.warning(f"[progress] {name} 를 읽지 못해 그 값 없이 span 을 만든다")
        return None
    return parsed if isinstance(parsed, dict) else None
