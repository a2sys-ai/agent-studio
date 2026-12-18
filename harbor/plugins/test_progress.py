#!/usr/bin/env python3
"""Offline regression tests for the job plugin that publishes progress during a run.

harbor awaits hooks unwrapped inside an `asyncio.TaskGroup`, so one escaping exception cancels
every running trial. Events are built from the real harbor classes so a renamed field fails here.

Run: python3 harbor/plugins/test_progress.py
"""

import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import threading
from contextlib import nullcontext, redirect_stdout, suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import agent_messages  # noqa: E402
import span_sources  # noqa: E402
import spans  # noqa: E402
import start_environment  # noqa: E402
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.job.config import RetryConfig
from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import AgentInfo, ExceptionInfo, TrialResult
from harbor.models.verifier.result import VerifierResult
from harbor.trial.hooks import TrialEvent, TrialHookEvent
from trace_id import session_id  # noqa: E402

from plugins.progress import (  # noqa: E402
    _NO_USAGE,
    PRICING_ENV,
    RESULT_PREFIX_ENV,
    SERVED_MODELS_ENV,
    SPAN_PREFIX_ENV,
    ProgressPlugin,
)
from studio.models.run import RunProgress  # noqa: E402

RUN_ID = "run-20260817-041233-9a75a8"
TASK = "terminal-bench/fix-git"

# Not planted in the env at module level, since `test_session_agreement.py` imports this file.
SPAN_PREFIX = "gs://example-agent-traces/spans"

# In the shape `bench._result_prefix` builds; an empty one would skip `_results_target`'s assembly.
RESULT_PREFIX = f"gs://example-agent-studio-runs-dev/runs/{RUN_ID}"


class _Job:
    """A stand-in with only what the plugin reads from harbor's `Job`, which cannot be built
    offline."""

    def __init__(self, job_dir: Path, total: int, n_concurrent_trials: int = 1) -> None:
        self.job_dir = job_dir
        self._total = total
        self.hooks: dict[TrialEvent, list] = {}
        self.config = SimpleNamespace(n_concurrent_trials=n_concurrent_trials, retry=RetryConfig())

    def __len__(self) -> int:
        return self._total

    def add_hook(self, event: TrialEvent, callback) -> "_Job":
        self.hooks.setdefault(event, []).append(callback)
        return self

    async def emit(self, event: TrialEvent, hook_event: TrialHookEvent) -> None:
        """Called the same way as harbor's `Trial._emit`: awaited directly without wrapping."""
        for hook in self.hooks.get(event, []):
            await hook(hook_event)


def _event(
    event: TrialEvent,
    trial_name: str,
    *,
    reward: float | None = None,
    exception: str | None = None,
) -> TrialHookEvent:
    # `TrialHookEvent.trial_name` is computed from `TrialConfig`, which would otherwise get a random
    # name.
    config = TrialConfig(task={"name": TASK}, trial_name=trial_name)
    result = TrialResult(
        task_name=TASK,
        trial_name=trial_name,
        trial_uri="file:///workspace/jobs/x",
        task_id=config.task.get_task_id(),
        task_checksum="deadbeef",
        config=config,
        agent_info=AgentInfo(name="example", version="1"),
    )
    if reward is not None:
        result.verifier_result = VerifierResult(rewards={"reward": reward})
    if exception is not None:
        result.exception_info = ExceptionInfo(
            exception_type=exception,
            exception_message="Command failed (exit 100): apt-get update",
            exception_traceback="",
            occurred_at=datetime.now(UTC),
        )
    # `model_construct` skips `lock`, which the plugin does not read.
    return TrialHookEvent.model_construct(
        event=event,
        task_name=TASK,
        config=config,
        result=result,
        lock=None,
        timestamp=datetime.now(UTC),
    )


def _published(uploads: list[Path]) -> dict:
    """The last uploaded body. An empty dict if nothing was uploaded.

    Validated against the backend model, the only place the writer's keys meet the reader's.
    """
    if not uploads:
        return {}
    text = uploads[-1].read_text()
    RunProgress.model_validate_json(text)
    return json.loads(text)


async def _run() -> list[str]:
    failures: list[str] = []
    os.environ[SPAN_PREFIX_ENV] = SPAN_PREFIX
    os.environ[RESULT_PREFIX_ENV] = RESULT_PREFIX

    with TemporaryDirectory() as tmp:
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir(parents=True)

        uploads: list[Path] = []
        targets: list[str] = []
        fail_upload = False
        fail_dir_upload = False
        # Stalls uploads, to see whether a hook enters them or to add events during one.
        hold_upload = False
        upload_entered = asyncio.Event()
        upload_released = asyncio.Event()
        # Read at upload time, since the plugin removes the temporary files afterwards.
        span_bodies: dict[str, str] = {}

        async def upload(path: Path, target: str) -> None:
            if fail_upload or (fail_dir_upload and path.is_dir()):
                raise RuntimeError("gcloud 가 실패했다")
            if hold_upload:
                upload_entered.set()
                await upload_released.wait()
            if target == f"{SPAN_PREFIX}/" and path.is_file():
                span_bodies[path.name] = path.read_text(encoding="utf-8")
            uploads.append(Path(str(path)))
            targets.append(target)

        async def settle(awaitable, note: str) -> None:
            """Waits for completion within the timeout, and on overrun records a failure and moves
            on, so later checks still run."""
            try:
                await asyncio.wait_for(awaitable, timeout=1.0)
            except TimeoutError:
                failures.append(note)

        plugin = ProgressPlugin(upload=upload)
        job = _Job(job_dir, total=6)
        await plugin.on_job_start(job)

        await plugin.flush()
        initial = _published(uploads)
        if not initial.get("benchmark_started_at") or initial.get("benchmark_finished_at"):
            failures.append("benchmark 시작 시각이 발행되지 않음")
        uploads.clear()
        targets.clear()
        trial = "fix-git__aBcDeFg"

        # When a trial starts it appears in the list.
        await job.emit(TrialEvent.START, _event(TrialEvent.START, trial))
        if uploads:
            failures.append("훅이 직접 업로드했음 — 병합이 안 된다")
        await plugin.flush()
        body = _published(uploads)
        if targets[:1] != [f"{RESULT_PREFIX}/jobs/{job_dir.name}/"]:
            failures.append(f"progress.json 이 결과 접두어로 가지 않음: {targets[:1]}")
        if len(uploads) != 1:
            failures.append(f"flush 한 번에 업로드 {len(uploads)}회")
        if body.get("total") != 6:
            failures.append(f"total 이 6 이 아님: {body.get('total')}")
        names = [item["trial"] for item in body.get("trials", [])]
        if names != [trial]:
            failures.append(f"trial 이 목록에 없음: {names}")
        # The reader requires all four usage fields; null before the first trial ends, not 0.
        usage = body.get("usage")
        if not isinstance(usage, dict) or set(usage) != set(_NO_USAGE):
            failures.append(f"집계 전 사용량이 네 축을 갖지 않음: {usage}")
        elif any(value is not None for value in usage.values()):
            failures.append(f"집계 전 사용량이 null 이 아님: {usage}")

        # trace_id is filled when the environment is prepared and equals what the adapter plants.
        await job.emit(TrialEvent.ENVIRONMENT_START, _event(TrialEvent.ENVIRONMENT_START, trial))
        await plugin.flush()
        entry = _published(uploads)["trials"][0]
        if entry.get("trace_id") != session_id(RUN_ID, trial):
            failures.append(f"trace_id 가 도출값과 다름: {entry.get('trace_id')}")
        if entry.get("phase") != "env":
            failures.append(f"환경 준비 단계가 env 가 아님: {entry.get('phase')}")

        for event, phase in (
            (TrialEvent.AGENT_START, "agent"),
            (TrialEvent.VERIFICATION_START, "verify"),
        ):
            await job.emit(event, _event(event, trial))
            await plugin.flush()
            got = _published(uploads)["trials"][0]["phase"]
            if got != phase:
                failures.append(f"{event.value} 뒤 단계가 {phase} 가 아님: {got}")

        # Several events fold into one upload.
        before = len(uploads)
        for name in ("a__1111111", "b__2222222", "c__3333333"):
            await job.emit(TrialEvent.START, _event(TrialEvent.START, name))
        if len(uploads) != before:
            failures.append("훅이 이벤트마다 올렸음")
        await plugin.flush()
        if len(uploads) != before + 1:
            failures.append(f"이벤트 3개에 업로드 {len(uploads) - before}회")

        await job.emit(TrialEvent.END, _event(TrialEvent.END, trial, reward=1.0))
        await plugin.flush()
        # Not `next()` on the generator, whose StopIteration would hide which check failed.
        matched = [item for item in _published(uploads)["trials"] if item["trial"] == trial]
        if not matched:
            failures.append("종료한 trial 이 목록에서 사라졌음")
        else:
            done = matched[0]
            if done.get("phase") != "done":
                failures.append(f"종료 단계가 done 이 아님: {done.get('phase')}")
            if done.get("reward") != 1.0:
                failures.append(f"reward 가 실리지 않음: {done.get('reward')}")

        # A finished trial's artifact directory is uploaded during the run, or problem details stay
        # blank until the end.
        trial_dir = job_dir / trial
        trial_dir.mkdir(parents=True, exist_ok=True)
        (trial_dir / "result.json").write_text("{}")
        before = len(uploads)
        await job.emit(TrialEvent.END, _event(TrialEvent.END, trial, reward=1.0))
        # The END hook already uploaded; this flush shows nothing is left.
        await plugin.flush()
        if not any(path == trial_dir for path in uploads[before:]):
            failures.append(f"끝난 trial 의 디렉터리가 올라가지 않음: {uploads[before:]}")

        # Cost and token totals are carried; missing values stay missing, not 0.
        (job_dir / "result.json").write_text(
            json.dumps(
                {
                    "stats": {
                        "n_input_tokens": 318000,
                        "n_output_tokens": 24000,
                        "n_cache_tokens": None,
                        "cost_usd": 0.42,
                    }
                }
            )
        )
        await job.emit(TrialEvent.END, _event(TrialEvent.END, "a__1111111", reward=0.0))
        await plugin.flush()
        usage = _published(uploads).get("usage") or {}
        if usage.get("cost_usd") != 0.42:
            failures.append(f"비용이 실리지 않음: {usage.get('cost_usd')}")
        if usage.get("tokens_input") != 318000:
            failures.append(f"입력 토큰이 실리지 않음: {usage.get('tokens_input')}")
        if "tokens_cached" not in usage or usage["tokens_cached"] is not None:
            cached = usage.get("tokens_cached")
            failures.append(f"보고되지 않은 캐시 토큰이 0 으로 접혔음: {cached}")

        # Even if uploads fail, hooks and flush raise no exception.
        fail_upload = True
        try:
            await job.emit(TrialEvent.START, _event(TrialEvent.START, "d__4444444"))
            await plugin.flush()
        except Exception as exc:
            failures.append(f"업로드 실패가 밖으로 새어 나옴: {type(exc).__name__}: {exc}")
        fail_upload = False

        # The next flush re-uploads a failed artifact directory without new events. Only the
        # directory fails, so a still-dirty progress.json cannot mask the requeue.
        retried = "f__6666666"
        retried_dir = job_dir / retried
        retried_dir.mkdir(parents=True, exist_ok=True)
        (retried_dir / "result.json").write_text("{}")
        fail_dir_upload = True
        await job.emit(TrialEvent.END, _event(TrialEvent.END, retried, reward=1.0))
        await plugin.flush()
        if any(path == retried_dir for path in uploads):
            failures.append("실패시킨 디렉터리가 올라갔음 — 이 검사의 전제가 깨졌다")
        fail_dir_upload = False
        before = len(uploads)
        await plugin.flush()
        if not any(path == retried_dir for path in uploads[before:]):
            failures.append(f"실패한 디렉터리를 다시 올리지 않음: {uploads[before:]}")

        # The ATIF trajectory goes to the span prefix, after artifacts: a requeued trial would
        # otherwise rewrite a span object, which objectCreator refuses forever.
        traced = "h__8888888"
        traced_dir = job_dir / traced
        (traced_dir / "agent").mkdir(parents=True, exist_ok=True)
        (traced_dir / "result.json").write_text(json.dumps({"started_at": "2026-09-01T04:12:33Z"}))
        (traced_dir / "agent" / "trajectory.json").write_text(
            json.dumps(
                {
                    "schema_version": "ATIF-v1.5",
                    "agent": {"name": "mini-swe-agent", "version": "unknown"},
                    "steps": [{"step_id": 1, "source": "agent", "message": "돌았다"}],
                }
            )
        )
        before = len(uploads)
        await job.emit(TrialEvent.END, _event(TrialEvent.END, traced, reward=1.0))
        await plugin.flush()
        landed = list(zip(uploads[before:], targets[before:], strict=True))
        # A drifted `_results_target` would only show as a 404 on the detail screen.
        artifacts = f"{RESULT_PREFIX}/jobs/{job_dir.name}/"
        wrong = [(path.name, target) for path, target in landed if path == traced_dir]
        if wrong != [(traced, artifacts)]:
            failures.append(f"trial 산출물이 결과 접두어로 가지 않음: {wrong}")
        spans_sent = [(path, target) for path, target in landed if target == f"{SPAN_PREFIX}/"]
        if len(spans_sent) != 1:
            failures.append(f"span 이 자기 접두어로 한 번 올라가지 않음: {landed}")
        else:
            name = spans_sent[0][0].name
            if not name.startswith(session_id(RUN_ID, traced)):
                failures.append(f"span 오브젝트 이름이 trace 식별자로 시작하지 않음: {name}")
            order = [path for path, _ in landed]
            if traced_dir not in order or order.index(spans_sent[0][0]) < order.index(traced_dir):
                failures.append(f"span 을 산출물보다 먼저 올렸음: {landed}")

        # Without a prefix, conversion does not even start.
        skipped = "j__1010101"
        skipped_dir = job_dir / skipped
        (skipped_dir / "agent").mkdir(parents=True, exist_ok=True)
        (skipped_dir / "result.json").write_text(json.dumps({"started_at": "2026-09-01T04:12:33Z"}))
        (skipped_dir / "agent" / "trajectory.json").write_text(
            json.dumps(
                {
                    "schema_version": "ATIF-v1.5",
                    "agent": {"name": "mini-swe-agent", "version": "unknown"},
                    "steps": [{"step_id": 1, "source": "agent", "message": "돌았다"}],
                }
            )
        )
        built: list[str] = []
        original_build = spans.build
        spans.build = lambda *args, **kwargs: built.append("불렸다")
        del os.environ[SPAN_PREFIX_ENV]
        try:
            await job.emit(TrialEvent.END, _event(TrialEvent.END, skipped, reward=1.0))
            await plugin.flush()
        finally:
            os.environ[SPAN_PREFIX_ENV] = SPAN_PREFIX
            spans.build = original_build
        if built:
            failures.append("접두어가 없는데 변환기를 불렀다")

        # The gateway prices in the Job env are passed to the converter.
        priced = "j__2020202"
        priced_dir = job_dir / priced
        (priced_dir / "agent").mkdir(parents=True, exist_ok=True)
        (priced_dir / "result.json").write_text(json.dumps({"started_at": "2026-09-01T04:12:33Z"}))
        pricing = {"input": 0.0000014, "output": 0.0000044, "cache_read": 1.5e-7}
        served = {"slimwise-p50": {"model": "lab/slimwise-p50", "pricing": pricing}}
        passed: list[object] = []
        spans.build = lambda *args, **kwargs: passed.append(
            (kwargs.get("pricing"), kwargs.get("served"))
        )
        os.environ[PRICING_ENV] = json.dumps(pricing)
        os.environ[SERVED_MODELS_ENV] = json.dumps(served)
        try:
            await job.emit(TrialEvent.END, _event(TrialEvent.END, priced, reward=1.0))
            await plugin.flush()
            # `_trial_cost` in `services/runs.py` ranks cost sources by this marker.
            published = [
                path for path in uploads if path.is_file() and path.name == "progress.json"
            ]
            priced_flag = _published(published).get("priced_spans")
        finally:
            del os.environ[PRICING_ENV]
            del os.environ[SERVED_MODELS_ENV]
            spans.build = original_build
        if passed != [(pricing, served)]:
            failures.append(f"Job env 의 단가와 처리 모델 표를 변환기에 넘기지 않는다: {passed}")
        if priced_flag is not True:
            failures.append(
                f"단가를 받은 실행의 현황에 priced_spans 가 참이 아니다: {priced_flag!r}"
            )

        # SDK span files go up unmodified, since rebuilding from ATIF changes span ids. A
        # half-written last line and other trials' trace ids are dropped; U+2028 stays in one line.
        sdk = "k__3030303"
        sdk_trace = session_id(RUN_ID, sdk)
        sdk_dir = job_dir / sdk
        (sdk_dir / "agent").mkdir(parents=True, exist_ok=True)
        (sdk_dir / "result.json").write_text(json.dumps({"started_at": "2026-09-01T04:12:33Z"}))
        (sdk_dir / "agent" / "trajectory.json").write_text(
            json.dumps(
                {
                    "schema_version": "ATIF-v1.5",
                    "steps": [{"step_id": 1, "source": "agent", "message": "돌았다"}],
                }
            )
        )
        lines = [
            json.dumps(
                {"trace_id": sdk_trace, "span_id": "s1", "type": "llm", "output": "줄 나눔\x85끝"},
                ensure_ascii=False,
            ),
            json.dumps({"trace_id": session_id(RUN_ID, "other"), "span_id": "s2", "type": "llm"}),
            json.dumps({"trace_id": sdk_trace, "span_id": "s3", "type": "turn", "name": "턴"}),
        ]
        # A non-UTF-8 line drops only that line.
        (sdk_dir / "agent" / spans.SDK_SPANS_FILE).write_bytes(
            (lines[0] + "\n").encode()
            + b"\xff\xfe\n"
            + ("\n".join(lines[1:]) + f'\n{{"trace_id": "{sdk_trace}", "span_').encode()
        )
        rebuilt: list[str] = []
        spans.build = lambda *args, **kwargs: rebuilt.append("불렸다")
        span_bodies.clear()
        try:
            await job.emit(TrialEvent.END, _event(TrialEvent.END, sdk, reward=1.0))
            await plugin.flush()
        finally:
            spans.build = original_build
        want = {f"{sdk_trace}-s3.jsonl": f"{lines[0]}\n{lines[2]}\n"}
        if rebuilt:
            failures.append("SDK span 파일이 있는 trial 의 ATIF 로 span 을 다시 지었다")
        if span_bodies != want:
            failures.append(
                f"SDK span 파일을 그대로, 그 trial 의 줄만 올리지 않았다: {span_bodies}"
            )

        # A converter exception does not escape, and does not requeue the trial, which would
        # re-upload it every cycle forever.
        broken = "i__9999999"
        broken_dir = job_dir / broken
        broken_dir.mkdir(parents=True, exist_ok=True)
        (broken_dir / "result.json").write_text("{}")
        exploding_build = spans.build

        def _explode(*args, **kwargs):
            raise RuntimeError("변환기가 터졌다")

        spans.build = _explode
        before = len(uploads)
        try:
            await job.emit(TrialEvent.END, _event(TrialEvent.END, broken, reward=1.0))
            await plugin.flush()
        except Exception as exc:
            failures.append(f"변환기 실패가 밖으로 새어 나옴: {type(exc).__name__}: {exc}")
        finally:
            spans.build = exploding_build
        if not any(path == broken_dir for path in uploads[before:]):
            failures.append(f"변환기가 실패했다고 산출물까지 올리지 않음: {uploads[before:]}")
        after = len(uploads)
        await plugin.flush()
        if any(path == broken_dir for path in uploads[after:]):
            failures.append(f"변환기 실패가 trial 을 재큐했음: {uploads[after:]}")

        # The START hook neither waits for nor starts publishing.
        hold_upload = True
        starting = asyncio.create_task(
            job.emit(TrialEvent.START, _event(TrialEvent.START, "e__5555555"))
        )
        # `shield` keeps the hook alive past the timeout so it can be reaped below.
        try:
            await asyncio.wait_for(asyncio.shield(starting), timeout=1.0)
        except TimeoutError:
            failures.append("START 훅이 발행을 기다렸음 — 단계 표시가 업로드만큼 늦는다")
        if upload_entered.is_set():
            failures.append("START 훅이 발행을 시작했음 — 발행은 주기 루프와 END 훅이 한다")
        hold_upload = False
        upload_released.set()
        await settle(starting, "START 훅이 업로드를 풀어 준 뒤에도 끝나지 않음")
        upload_entered.clear()
        upload_released.clear()

        # The END hook waits: by `on_job_end` harbor has detached the `job.log` handler, so a
        # publishing failure would be logged nowhere.
        waited = "k__1212121"
        waited_dir = job_dir / waited
        waited_dir.mkdir(parents=True, exist_ok=True)
        (waited_dir / "result.json").write_text("{}")
        hold_upload = True
        ending = asyncio.create_task(
            job.emit(TrialEvent.END, _event(TrialEvent.END, waited, reward=1.0))
        )
        # Records the wait as a failure and moves on, so later checks still run.
        try:
            await asyncio.wait_for(upload_entered.wait(), timeout=1.0)
        except TimeoutError:
            failures.append("END 훅이 발행을 시작하지 않음 — 실패 사유가 job.log 를 못 탄다")
        else:
            if ending.done():
                failures.append("END 훅이 업로드를 기다리지 않음 — 실패 사유가 job.log 를 못 탄다")
        upload_released.set()
        await settle(ending, "END 훅이 업로드를 풀어 준 뒤에도 끝나지 않음")
        hold_upload = False
        # The next check reuses the same handle. Unless lowered, its uploads would not stall.
        upload_entered.clear()
        upload_released.clear()
        if not any(path == waited_dir for path in uploads):
            failures.append("END 훅이 산출물을 올리지 않음")

        # AGENT_END only adds instrumentation and does not change the agent stage on screen.
        observed = "timing__8888888"
        output = io.StringIO()
        with redirect_stdout(output):
            await job.emit(TrialEvent.AGENT_START, _event(TrialEvent.AGENT_START, observed))
            await job.emit(TrialEvent.AGENT_END, _event(TrialEvent.AGENT_END, observed))
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        if [entry["state"] for entry in events] != ["agent-start", "agent-end"]:
            failures.append(f"agent 경계 측정이 다름: {events}")
        if plugin._trials[observed]["phase"] != "agent":
            failures.append("AGENT_END 계측이 화면 단계를 바꿈")

        # The next flush publishes the last END that arrived during an upload. `_record` takes no
        # lock, so clearing dirty after the await would lose that END for good.
        last = "g__7777777"
        await job.emit(TrialEvent.START, _event(TrialEvent.START, last))
        hold_upload = True
        flushing = asyncio.create_task(plugin.flush())
        # Records the wait as a failure and moves on.
        try:
            await asyncio.wait_for(upload_entered.wait(), timeout=1.0)
        except TimeoutError:
            failures.append("겹침을 만들 flush 가 업로드에 들어가지 않음 — 이 검사의 전제가 깨졌다")
        # A task, since the END hook waits on the lock; `sleep(0)` lets it set dirty mid-upload.
        ending = asyncio.create_task(
            job.emit(TrialEvent.END, _event(TrialEvent.END, last, reward=1.0))
        )
        await asyncio.sleep(0)
        upload_released.set()
        await settle(flushing, "겹쳐 둔 flush 가 업로드를 풀어 준 뒤에도 끝나지 않음")
        await settle(ending, "END 훅이 겹침 뒤에 락을 잡지 못함")
        hold_upload = False
        # The END hook's own flush must have published; this one shows nothing is left.
        await plugin.flush()
        settled = [item for item in _published(uploads)["trials"] if item["trial"] == last]
        if not settled or settled[0].get("phase") != "done":
            failures.append(f"업로드 중에 온 마지막 END 가 발행되지 않음: {settled}")

        output = io.StringIO()
        with redirect_stdout(output):
            await plugin.on_job_end(None)
        completed = _published(uploads)
        if completed.get("benchmark_started_at") != initial[
            "benchmark_started_at"
        ] or not completed.get("benchmark_finished_at"):
            failures.append("benchmark 종료 시각 또는 시작 시각 보존 실패")
        measured = [json.loads(line) for line in output.getvalue().splitlines()]
        flush = [entry for entry in measured if entry["stage"] == "final_flush"]
        if [entry["state"] for entry in flush] != ["started", "succeeded"]:
            failures.append(f"마지막 flush 측정이 없음: {measured}")

    return failures


async def _cancelled_flush() -> list[str]:
    failures = []
    with (
        TemporaryDirectory() as tmp,
        patch.dict(os.environ, {SPAN_PREFIX_ENV: SPAN_PREFIX, RESULT_PREFIX_ENV: RESULT_PREFIX}),
    ):
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        entered = asyncio.Event()
        release = asyncio.Event()
        blocked_path = None
        uploaded = []

        async def upload(path, target):
            if path.name == blocked_path:
                # The span reached the server, but the caller has not returned yet.
                uploaded.append(path.name)
                entered.set()
                await release.wait()
                return
            if path == blocked_path:
                entered.set()
                await release.wait()
            uploaded.append(path.name)

        plugin = ProgressPlugin(upload=upload)
        job = _Job(job_dir, 2)
        await plugin.on_job_start(job)
        try:
            for trial in ("one", "two"):
                (job_dir / trial).mkdir()
            # Set up directly, since END events would publish before the cancellation point.
            plugin._settled = ["one", "two"]
            plugin._dirty = True
            # Even if cancelled during the progress await, the last flush must publish again.
            blocked_path = job_dir / "progress.json"
            flushing = asyncio.create_task(plugin.flush())
            await asyncio.wait_for(entered.wait(), 2)
            flushing.cancel()
            with suppress(asyncio.CancelledError):
                await flushing
            if not plugin._dirty:
                failures.append("취소된 progress가 재시도 대상으로 남지 않음")

            # Even if cancelled while sending the first trial, later trials must not vanish from the
            # queue.
            entered.clear()
            blocked_path = job_dir / "one"
            flushing = asyncio.create_task(plugin.flush())
            await asyncio.wait_for(entered.wait(), 2)
            flushing.cancel()
            with suppress(asyncio.CancelledError):
                await flushing
            if plugin._settled != ["one", "two"]:
                failures.append(f"취소된 trial 큐가 유실됨: {plugin._settled}")
            # If cancelled at spans after the artifacts were sent, the current trial is not resent.
            entered.clear()
            blocked_path = "one.jsonl"
            with patch.object(
                spans,
                "build",
                side_effect=lambda directory, *_, **__: (f"{directory.name}.jsonl", "{}\n"),
            ):
                flushing = asyncio.create_task(plugin.flush())
                await asyncio.wait_for(entered.wait(), 2)
                flushing.cancel()
                with suppress(asyncio.CancelledError):
                    await flushing
                if plugin._settled != ["two"]:
                    failures.append(f"span 취소 뒤 trial 큐가 다름: {plugin._settled}")
                blocked_path = None
                await plugin.on_job_end(None)
            if uploaded.count("one") != 1 or uploaded.count("one.jsonl") != 1:
                failures.append(f"span 취소 뒤 완료된 trial/span을 다시 전송함: {uploaded}")
            if "two.jsonl" not in uploaded:
                failures.append(f"span 취소 뒤 다음 trial의 span이 빠짐: {uploaded}")
            if not {"progress.json", "one", "two"}.issubset(uploaded):
                failures.append(f"최종 flush에서 결과가 빠짐: {uploaded}")
        finally:
            release.set()
            if plugin._task is not None:
                await plugin.on_job_end(None)
    return failures


async def _torn_write_keeps_previous() -> list[str]:
    """Even if a progress.json write is cut midway, the previous version remains intact at that
    path, since `entrypoint.sh` uploads the job directory as is on a stop signal."""
    failures = []
    with (
        TemporaryDirectory() as tmp,
        patch.dict(os.environ, {SPAN_PREFIX_ENV: SPAN_PREFIX, RESULT_PREFIX_ENV: RESULT_PREFIX}),
    ):
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()

        async def upload(*_args):
            return None

        plugin = ProgressPlugin(upload=upload)
        plugin._path = job_dir / "progress.json"
        plugin._dirty = True
        await plugin.flush()
        real_write = Path.write_text

        def torn(self, data, *args, **kwargs):
            real_write(self, data[: len(data) // 2], *args, **kwargs)
            raise OSError("no space left on device")

        plugin._dirty = True
        with patch.object(Path, "write_text", torn):
            await plugin.flush()
        try:
            json.loads(plugin._path.read_text(encoding="utf-8"))
        except ValueError as exc:
            failures.append(f"끊긴 쓰기가 progress.json 을 깨뜨렸다: {exc}")
        if not plugin._dirty:
            failures.append("끊긴 쓰기 뒤 progress 가 재시도 대상으로 남지 않음")
    return failures


async def _cancelled_span_conversion() -> list[str]:
    """Checks the current trial's recovery rules when the cancellation point is before or after span
    conversion."""
    failures = []
    with (
        TemporaryDirectory() as tmp,
        patch.dict(os.environ, {SPAN_PREFIX_ENV: SPAN_PREFIX, RESULT_PREFIX_ENV: RESULT_PREFIX}),
    ):
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        for trial in ("one", "two"):
            (job_dir / trial).mkdir()

        async def upload(*_args):
            return None

        plugin = ProgressPlugin(upload=upload)
        plugin._path = job_dir / "progress.json"
        plugin._settled = ["one", "two"]

        for point in ("build", "write"):
            plugin._settled = ["one", "two"]
            if point == "build":
                build = patch.object(spans, "build", side_effect=asyncio.CancelledError())
                thread = None
            else:
                build = patch.object(spans, "build", return_value=("one.jsonl", "{}\n"))
                # In the order sent to threads: look for the SDK span file (absent), move the dump,
                # write.
                thread = patch(
                    "plugins.progress.asyncio.to_thread",
                    side_effect=[None, ("one.jsonl", "{}\n"), asyncio.CancelledError()],
                )
            with build:
                context = thread or nullcontext()
                with context:
                    flushing = asyncio.create_task(plugin.flush())
                    with suppress(asyncio.CancelledError):
                        await flushing
            if plugin._settled != ["one", "two"]:
                failures.append(f"{point} 취소 뒤 현재 trial을 복구하지 않음: {plugin._settled}")
    return failures


async def _executor_fits_trials() -> list[str]:
    """The executor runs a thread per concurrent trial; 40 exceeds the default's cap of 32."""
    trials = 40

    async def upload(_path, _target):
        return None

    with TemporaryDirectory() as tmp:
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        plugin = ProgressPlugin(upload=upload)
        await plugin.on_job_start(_Job(job_dir, 1, n_concurrent_trials=trials))
        barrier = threading.Barrier(trials, timeout=5)
        try:
            await asyncio.gather(*(asyncio.to_thread(barrier.wait) for _ in range(trials)))
        except threading.BrokenBarrierError:
            return [f"동시 trial {trials}개의 스레드가 함께 돌지 못한다"]
        finally:
            await plugin.on_job_end(None)
    return []


def _shipped() -> list[str]:
    """Checks that every module under harbor/ this plugin pulls in is in the Dockerfile's COPY list.

    A missing one ends the run at start. `sys.modules` also catches indirect imports.
    """
    harbor_dir = Path(__file__).resolve().parent.parent
    listed = (harbor_dir / "Dockerfile").read_text(encoding="utf-8")
    missing = []
    for name, module in sorted(sys.modules.items()):
        path = getattr(module, "__file__", None)
        # The test itself and modules only tests use are not meant for the image.
        if not path or name == "__main__" or name.rpartition(".")[2].startswith("test_"):
            continue
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(harbor_dir):
            continue
        relative = resolved.relative_to(harbor_dir).as_posix()
        if relative not in listed:
            missing.append(f"{relative} 가 Dockerfile 의 COPY 목록에 없다")
    return missing


async def _agent_ref_recorded() -> list[str]:
    """Whether the agent start hook records the harness version in the start environment record by
    the kind the Job set.

    The commit is written by the adapter at install time, so it must not be overwritten; without a
    kind (runs outside studio) nothing is written.
    """
    out: list[str] = []
    image = "us-central1-docker.pkg.dev/p/agent-studio/harbor-runner:abc1234"
    commit = start_environment.agent_entry(start_environment.COMMIT, "c0ffee", None)
    cases = [
        # (kind, preexisting agent layer, expected agent layer)
        (start_environment.PACKAGE, None, {"kind": "package", "ref": "1", "reason": None}),
        (
            start_environment.RUNNER_IMAGE,
            None,
            {"kind": "runner_image", "ref": image, "reason": None},
        ),
        (start_environment.COMMIT, commit, commit),
        ("", None, None),
    ]
    for kind, before, want in cases:
        with TemporaryDirectory() as tmp:
            event = _event(TrialEvent.AGENT_START, "agent-ref__1111111")
            # Under the artifact uploader's root, the parent of `progress.json`.
            plugin = ProgressPlugin(upload=lambda *_: None)
            plugin._path = Path(tmp) / "progress.json"
            trial_dir = Path(tmp) / event.trial_name
            if before is not None:
                start_environment.update(trial_dir, {start_environment.AGENT: before})
            env = {
                start_environment.AGENT_REF_KIND_ENV: kind,
                start_environment.RUNNER_IMAGE_ENV: image,
            }
            with patch.dict(os.environ, env):
                await plugin._record(event)
            record = trial_dir / start_environment.FILE_NAME
            got = json.loads(record.read_text()).get("agent") if record.exists() else None
            if got != want:
                out.append(f"종류 {kind!r}: agent 층이 {got!r}, 기대 {want!r}")
    return out


async def _messages_moved_out() -> list[str]:
    """At AGENT_END, moves the raw conversation to `agent/messages.json` and removes it from
    metadata, before harbor writes `result.json`."""
    out: list[str] = []
    messages = [{"role": "user", "content": "지시문"}, {"role": "assistant", "content": "{}"}]
    for metadata, want in (
        ({"n_episodes": 2, "all_messages": messages}, messages),
        ({"n_episodes": 2}, None),
    ):
        with TemporaryDirectory() as tmp:
            event = _event(TrialEvent.AGENT_END, "messages__1111111")
            event.result.agent_result = AgentContext(metadata=dict(metadata))
            plugin = ProgressPlugin(upload=lambda *_: None)
            plugin._path = Path(tmp) / "progress.json"
            await plugin._record(event)
            file = Path(tmp) / event.trial_name / agent_messages.FILE_NAME
            got = json.loads(file.read_text()) if file.exists() else None
            if got != want:
                out.append(f"원문 파일이 {got!r}, 기대 {want!r}")
            if event.result.agent_result.metadata != {"n_episodes": 2}:
                out.append(f"metadata 에 원문이 남음: {event.result.agent_result.metadata!r}")
            if "all_messages" in event.result.model_dump_json():
                out.append("result.json 으로 쓸 값에 원문이 남음")
    return out


def _detached_exec_installed() -> list[str]:
    """Checks that importing the plugin alone replaces `GKEEnvironment.exec` with the exec
    disconnect patch, which `agents/test_detached_exec.py` does not cover."""
    from agents.detached_exec import exec_detached
    from harbor.environments.gke import GKEEnvironment

    if GKEEnvironment.exec is not exec_detached:
        return ["플러그인 import 뒤 GKEEnvironment.exec 가 exec_detached 가 아님"]
    return []


async def _retried_attempts_stay_hidden() -> list[str]:
    """END of an attempt harbor will retry is not published as done and its artifacts are not
    uploaded, or its `exception.txt` would outlive the next attempt.

    Retry settings are exactly what Studio puts in job.yaml.
    """
    from studio.services.bench import SETUP_RETRY

    out: list[str] = []
    uploaded: list[str] = []

    async def upload(path: Path, _target: str) -> None:
        if path.is_dir():
            uploaded.append(path.name)

    with TemporaryDirectory() as tmp:
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        plugin = ProgressPlugin(upload=upload)
        job = _Job(job_dir, 3)
        job.config.retry = RetryConfig.model_validate(SETUP_RETRY)
        await plugin.on_job_start(job)

        async def attempt(trial: str, exception: str | None) -> str:
            """Runs one attempt and returns the published stage.

            Emits END while leaving the directory, as harbor does.
            """
            (job_dir / trial).mkdir(exist_ok=True)
            await job.emit(TrialEvent.START, _event(TrialEvent.START, trial))
            await job.emit(TrialEvent.END, _event(TrialEvent.END, trial, exception=exception))
            phase = {item["trial"]: item["phase"] for item in plugin._snapshot()["trials"]}
            return phase[trial]

        recovered = "dna-assembly__aBcDeFg"
        if (phase := await attempt(recovered, "AgentSetupError")) != "env" or uploaded:
            out.append(f"재시도될 준비 실패가 단계 {phase}, 업로드 {uploaded} 로 남음")
        if (phase := await attempt(recovered, None)) != "done" or uploaded != [recovered]:
            out.append(f"재시도가 성공한 trial 이 단계 {phase}, 업로드 {uploaded} 로 남음")

        uploaded.clear()
        exhausted = "query-optimize__aBcDeFg"
        phases = [await attempt(exhausted, "AgentSetupTimeoutError") for _ in range(3)]
        if phases != ["env", "env", "done"] or uploaded != [exhausted]:
            out.append(f"재시도를 다 쓴 trial 이 단계 {phases}, 업로드 {uploaded} 로 남음")

        uploaded.clear()
        agent_failed = "fix-git__aBcDeFg"
        if (phase := await attempt(agent_failed, "NonZeroAgentExitCodeError")) != "done" or (
            uploaded != [agent_failed]
        ):
            out.append(f"에이전트 실행 실패가 단계 {phase}, 업로드 {uploaded} 로 남음")
        await plugin.on_job_end(None)
    return out


async def _sdk_spans_pulled_while_running() -> list[str]:
    """While the agent runs, uploads only the complete lines appended to the SDK span file since the
    last read, and not again at trial end.

    Container exec runs in local bash, so the `tail` and `base64` commands are tested as is.
    """
    out: list[str] = []
    os.environ[SPAN_PREFIX_ENV] = SPAN_PREFIX
    os.environ[RESULT_PREFIX_ENV] = RESULT_PREFIX
    trial = "live__aBcDeFg"
    trace = session_id(RUN_ID, trial)
    bodies: list[tuple[str, str]] = []

    async def upload(path: Path, target: str) -> None:
        if target == f"{SPAN_PREFIX}/" and path.is_file():
            bodies.append((path.name, path.read_text(encoding="utf-8")))

    def line(span_id: str, owner: str = trace) -> str:
        span = {"trace_id": owner, "span_id": span_id, "type": "llm", "output": "줄 끝"}
        return json.dumps(span, ensure_ascii=False) + "\n"

    async def until(condition, note: str) -> None:
        for _ in range(300):
            if condition():
                return
            await asyncio.sleep(0.01)
        out.append(note)

    with TemporaryDirectory() as tmp:
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        in_container = Path(tmp) / "spans.jsonl"
        in_container.write_bytes(b"")
        execs: list[str] = []
        # Stalls the next read inside. Mimics a read pending when the agent ends.
        hold = False
        held = asyncio.Event()
        released = asyncio.Event()

        class _Container:
            async def exec(self, command: str, **_: Any) -> ExecResult:
                execs.append(command)
                if hold:
                    held.set()
                    await released.wait()
                local = command.replace(span_sources.SDK_SPANS_PATH, str(in_container))
                done = await asyncio.to_thread(
                    subprocess.run, ["bash", "-c", local], capture_output=True, text=True
                )
                return ExecResult(
                    stdout=done.stdout, stderr=done.stderr, return_code=done.returncode
                )

        def append(text: str) -> None:
            with in_container.open("a", encoding="utf-8") as file:
                file.write(text)

        plugin = ProgressPlugin(upload=upload, span_interval_sec=0.01)
        job = _Job(job_dir, total=1)
        await plugin.on_job_start(job)
        await job.emit(TrialEvent.START, _event(TrialEvent.START, trial))
        await job.emit(TrialEvent.AGENT_START, _event(TrialEvent.AGENT_START, trial))
        s2 = line("s2")
        with span_sources.following(trial, _Container()):
            append(line("s1") + s2[:20])
            await until(lambda: len(bodies) == 1, "도는 trial 의 첫 줄을 올리지 않았다")
            append(s2[20:])
            with in_container.open("ab") as file:
                file.write(b"\xff\xfe\n")
            append(line("x9", session_id(RUN_ID, "other")) + line("s3"))
            await until(lambda: len(bodies) == 2, "도는 trial 의 새 줄을 올리지 않았다")
            hold = True
            await until(held.is_set, "읽기를 세우지 못했다")
        # A line appended while the pending read has not finished. It must be uploaded once, from
        # the file downloaded at trial end.
        append(line("s4"))
        await job.emit(TrialEvent.AGENT_END, _event(TrialEvent.AGENT_END, trial))
        pulled = len(execs)
        (job_dir / trial / "agent").mkdir(parents=True)
        (job_dir / trial / "agent" / spans.SDK_SPANS_FILE).write_bytes(in_container.read_bytes())
        await job.emit(TrialEvent.END, _event(TrialEvent.END, trial, reward=1.0))
        # A read stopped by AGENT_END does not run even when released.
        released.set()
        await asyncio.sleep(0.05)
        await plugin.on_job_end(None)

    want = [
        (f"{trace}-s1.jsonl", line("s1")),
        (f"{trace}-s3.jsonl", s2 + line("s3")),
        (f"{trace}-s4.jsonl", line("s4")),
    ]
    if bodies != want:
        out.append(f"실행 중과 끝에 올린 span 이 기대와 다르다: {bodies}")
    if len(execs) != pulled:
        out.append(f"AGENT_END 뒤에도 컨테이너를 읽었다: {execs[pulled:]}")
    return out


async def _span_upload_survives_agent_end() -> list[str]:
    """Even if AGENT_END stops a read mid-upload, that batch is uploaded to the end."""
    out: list[str] = []
    os.environ[SPAN_PREFIX_ENV] = SPAN_PREFIX
    os.environ[RESULT_PREFIX_ENV] = RESULT_PREFIX
    trial = "cut__aBcDeFg"
    trace = session_id(RUN_ID, trial)
    line = json.dumps({"trace_id": trace, "span_id": "s1", "type": "llm"}) + "\n"
    bodies: list[str] = []
    uploading = asyncio.Event()
    released = asyncio.Event()

    async def upload(path: Path, target: str) -> None:
        if target == f"{SPAN_PREFIX}/" and path.is_file():
            uploading.set()
            await released.wait()
            bodies.append(path.name)

    class _Container:
        async def exec(self, command: str, **_: Any) -> ExecResult:
            stdout = base64.b64encode(line.encode()).decode() if "+1 " in command else ""
            return ExecResult(stdout=stdout, stderr="", return_code=0)

    with TemporaryDirectory() as tmp:
        job_dir = Path(tmp) / RUN_ID
        job_dir.mkdir()
        plugin = ProgressPlugin(upload=upload, span_interval_sec=0.01)
        job = _Job(job_dir, total=1)
        await plugin.on_job_start(job)
        await job.emit(TrialEvent.START, _event(TrialEvent.START, trial))
        await job.emit(TrialEvent.AGENT_START, _event(TrialEvent.AGENT_START, trial))
        with span_sources.following(trial, _Container()):
            await asyncio.wait_for(uploading.wait(), 3)
        end = asyncio.create_task(
            job.emit(TrialEvent.AGENT_END, _event(TrialEvent.AGENT_END, trial))
        )
        await asyncio.sleep(0.05)
        released.set()
        await end
        await plugin.on_job_end(None)

    if bodies != [f"{trace}-s1.jsonl"]:
        out.append(f"AGENT_END 가 끊은 업로드의 span 이 빠졌다: {bodies}")
    return out


def main() -> int:
    failures = _shipped()
    failures += _detached_exec_installed()
    failures += asyncio.run(_run())
    failures += asyncio.run(_cancelled_flush())
    failures += asyncio.run(_torn_write_keeps_previous())
    failures += asyncio.run(_cancelled_span_conversion())
    failures += asyncio.run(_agent_ref_recorded())
    failures += asyncio.run(_messages_moved_out())
    failures += asyncio.run(_executor_fits_trials())
    failures += asyncio.run(_retried_attempts_stay_hidden())
    failures += asyncio.run(_sdk_spans_pulled_while_running())
    failures += asyncio.run(_span_upload_survives_agent_end())
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 병합 발행, 단계 전이, trace_id 도출 일치, 채점 반영, "
        "trial 산출물 즉시 업로드, 실패한 업로드 재시도, 마지막 END 발행, "
        "끊긴 쓰기의 직전 판 보존, "
        "END 훅의 발행 대기, "
        "산출물·span 목적지, 산출물 뒤 발행, 접두어 없을 때 변환 생략, SDK span 파일 그대로 발행, "
        "변환기 실패 격리와 재큐 억제, 이미지 적재, 예외 격리, 논블로킹, 하네스 판 기록, "
        "대화 원문 분리, 동시 trial 수만큼의 스레드, exec 끊김 대응 패치 설치, "
        "재시도될 시도의 발행 보류, 실행 중 SDK span 이어 올리기와 끝의 남은 줄만 올리기, "
        "AGENT_END 가 세운 업로드 마무리"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
