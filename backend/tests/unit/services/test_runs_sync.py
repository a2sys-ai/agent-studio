import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import select

from run_variants import fresh_variant
from studio.core.config import get_settings
from studio.database.base import build_session_factory, naive_utcnow
from studio.database.tables import (
    Run,
    RunStatus,
)
from studio.models.run import (
    ProblemResult,
    ProgressUsage,
    RunProgress,
    TraceUsage,
    TrialProgress,
)
from studio.providers.gcp.gcs import GCSNotFound
from studio.services import bench, runs
from studio.services.runs import sync_status, sync_unfinished_once
from studio.services.scoring import score_metric


def _run(status: RunStatus, **overrides) -> Run:
    fields = {
        "run_id": f"run-{uuid.uuid4().hex[:8]}",
        "agent": "my-agent",
        "agent_ref": "main",
        "model": "openrouter/google/gemini-2.5-flash",
        "benchmark": "swebench-verified",
        "subset": "lite",
        "status": status,
        "resolved": 0,
        "done": 0,
        "cost_usd": 0,
        "n_concurrent_trials": 4,
    }
    return Run(**(fields | overrides), variant=fresh_variant())


async def _add(engine, *rows: Run) -> None:
    async with build_session_factory(engine)() as session:
        session.add_all(rows)
        await session.commit()


async def _statuses(engine) -> dict[str, RunStatus]:
    async with build_session_factory(engine)() as session:
        return dict((await session.execute(select(Run.run_name, Run.status))).all())


def _finish_everything(monkeypatch, *, broken: str | None = None) -> list[str]:
    """The api tests check what is recovered."""
    seen: list[str] = []

    async def fake(run: Run, *, gcs, usage_reader) -> Run:
        seen.append(run.run_name)
        if run.run_name == broken:
            raise ValueError("boom")
        run.status = RunStatus.FAILED
        return run

    monkeypatch.setattr(runs, "sync_status", fake)
    return seen


async def test_only_unfinished_runs_are_synced_and_the_result_is_saved(sqlite_schema, monkeypatch):
    """Finished runs must move their status so concurrent trial slots are freed."""
    seen = _finish_everything(monkeypatch)
    await _add(
        sqlite_schema,
        _run(RunStatus.QUEUED, run_name="queued"),
        _run(RunStatus.RUNNING, run_name="running"),
        _run(RunStatus.COMPLETED, run_name="completed"),
    )

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=None, usage_reader=None)

    assert sorted(seen) == ["queued", "running"]
    assert await _statuses(sqlite_schema) == {
        "queued": RunStatus.FAILED,
        "running": RunStatus.FAILED,
        "completed": RunStatus.COMPLETED,
    }


async def test_one_broken_run_does_not_stop_the_rest(sqlite_schema, monkeypatch, caplog):
    _finish_everything(monkeypatch, broken="broken")
    await _add(
        sqlite_schema,
        _run(RunStatus.RUNNING, run_name="broken"),
        _run(RunStatus.RUNNING, run_name="fine"),
    )

    with caplog.at_level(logging.ERROR, logger="studio.services.runs"):
        await sync_unfinished_once(
            build_session_factory(sqlite_schema), gcs=None, usage_reader=None
        )

    statuses = await _statuses(sqlite_schema)
    assert statuses["broken"] is RunStatus.RUNNING
    assert statuses["fine"] is RunStatus.FAILED
    assert "status sync failed for run" in caplog.text


async def test_a_cluster_query_failure_is_logged_and_the_run_is_left_as_it_was(monkeypatch, caplog):
    """The periodic update is the path always taken; without a log, a cluster outage would quietly
    freeze the status."""

    async def unreachable(run_id: str, cluster: str):
        raise RuntimeError("cluster unreachable")

    monkeypatch.setattr(bench, "get", unreachable)
    run = _run(RunStatus.RUNNING, run_name="stuck")

    with caplog.at_level(logging.WARNING, logger="studio.services.runs"):
        await sync_status(run, gcs=None, usage_reader=None)

    assert run.status is RunStatus.RUNNING
    assert f"could not query the cluster for run {run.run_id}" in caplog.text
    assert "cluster unreachable" in caplog.text


async def test_a_run_on_a_cluster_the_deployment_no_longer_offers_is_not_failed(
    sqlite_schema, monkeypatch
):
    """It did not confirm the Job is gone. Marking it failed would leave a run going on another
    cluster as failed."""

    async def no_k8s(*_args, **_kwargs):
        raise AssertionError("asked a cluster the deployment does not offer")

    monkeypatch.setattr(bench.k8s, "get_job_status", no_k8s)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, run_name="elsewhere", cluster="removed"))

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=None, usage_reader=None)

    assert await _statuses(sqlite_schema) == {"elsewhere": RunStatus.RUNNING}


class EmptyResults:
    async def read_text(self, source, path):
        raise GCSNotFound(path)


def _harbor_environment(monkeypatch, environment: str) -> None:
    configured = get_settings().model_copy(
        update={"harbor_environment": environment, "execution_clusters": []}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)


async def _kept_logs(engine) -> dict[str, str | None]:
    async with build_session_factory(engine)() as session:
        return dict((await session.execute(select(Run.run_name, Run.runner_pod_log))).all())


async def test_a_runner_pod_that_does_not_answer_holds_back_no_other_run_of_the_cycle(
    sqlite_schema, monkeypatch
):
    _harbor_environment(monkeypatch, "kubernetes")
    _finish_everything(monkeypatch)
    release = asyncio.Event()
    hanging: list[str] = []

    async def read_logs(run_id: str, *, limit=None) -> list[str]:
        # Whichever pod is read first does not answer, so the order rows come in does not matter.
        if not hanging:
            hanging.append(run_id)
            await release.wait()
        return ["GCS_SPAN_PREFIX: cannot write to file:///runs/spans, not starting harbor"]

    async def pod_exit_reason(run_id: str) -> str:
        return "Error (exit code 1)"

    one_kept = asyncio.Event()
    keep = runs._keep_runner_failure_of

    async def keep_and_signal(session_factory, gcs, run: Run) -> None:
        await keep(session_factory, gcs, run)
        one_kept.set()

    monkeypatch.setattr(bench, "read_logs", read_logs)
    monkeypatch.setattr(bench, "pod_exit_reason", pod_exit_reason)
    monkeypatch.setattr(runs, "_keep_runner_failure_of", keep_and_signal)
    await _add(
        sqlite_schema,
        _run(RunStatus.RUNNING, run_id="first", run_name="first", source_uri="gs://runs/first/"),
        _run(RunStatus.RUNNING, run_id="second", run_name="second", source_uri="gs://runs/second/"),
    )

    cycle = asyncio.create_task(
        sync_unfinished_once(
            build_session_factory(sqlite_schema), gcs=EmptyResults(), usage_reader=None
        )
    )
    try:
        # Bounded below `RUNNER_POD_READ_TIMEOUT_SECONDS`: reads awaited in turn would get to the
        # answering pod only after the silent one is given up.
        await asyncio.wait_for(one_kept.wait(), timeout=5)
        kept = {name for name, log in (await _kept_logs(sqlite_schema)).items() if log}
        statuses = await _statuses(sqlite_schema)
    finally:
        release.set()
        await cycle

    assert kept == {"first", "second"} - set(hanging)
    assert statuses == {"first": RunStatus.FAILED, "second": RunStatus.FAILED}


async def test_a_cycle_reads_only_a_few_runner_pods_at_once(sqlite_schema, monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")
    _finish_everything(monkeypatch)
    live = peak = 0

    async def read_logs(run_id: str, *, limit=None) -> list[str]:
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0)
        live -= 1
        return ["GCS_SPAN_PREFIX: cannot write to file:///runs/spans, not starting harbor"]

    async def pod_exit_reason(run_id: str) -> str:
        return "Error (exit code 1)"

    monkeypatch.setattr(bench, "read_logs", read_logs)
    monkeypatch.setattr(bench, "pod_exit_reason", pod_exit_reason)
    names = [f"run-{index}" for index in range(runs.RUNNER_FAILURE_READS * 2)]
    await _add(
        sqlite_schema,
        *(
            _run(RunStatus.RUNNING, run_name=name, source_uri=f"gs://runs/{name}/")
            for name in names
        ),
    )

    await sync_unfinished_once(
        build_session_factory(sqlite_schema), gcs=EmptyResults(), usage_reader=None
    )

    assert peak == runs.RUNNER_FAILURE_READS
    assert all((await _kept_logs(sqlite_schema)).values())


async def test_a_runner_pod_that_never_answers_is_given_up_so_the_cycle_ends(
    sqlite_schema, monkeypatch
):
    _harbor_environment(monkeypatch, "kubernetes")
    _finish_everything(monkeypatch)
    monkeypatch.setattr(runs, "RUNNER_POD_READ_TIMEOUT_SECONDS", 0.05)

    async def read_logs(run_id: str, *, limit=None) -> list[str]:
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(bench, "read_logs", read_logs)
    await _add(
        sqlite_schema, _run(RunStatus.RUNNING, run_name="silent", source_uri="gs://runs/silent/")
    )

    await asyncio.wait_for(
        sync_unfinished_once(
            build_session_factory(sqlite_schema), gcs=EmptyResults(), usage_reader=None
        ),
        timeout=5,
    )

    assert await _statuses(sqlite_schema) == {"silent": RunStatus.FAILED}
    assert await _kept_logs(sqlite_schema) == {"silent": None}


async def test_a_runner_pod_read_that_failed_is_tried_again_by_the_next_cycle(
    sqlite_schema, monkeypatch
):
    _harbor_environment(monkeypatch, "kubernetes")

    async def fail(run: Run, *, gcs, usage_reader) -> Run:
        if run.status not in runs.TERMINAL:
            run.status = RunStatus.FAILED
            run.finished_at = naive_utcnow()
        return run

    answers: list[Exception | list[str]] = [
        RuntimeError("api server down"),
        ["GCS_SPAN_PREFIX: cannot write to file:///runs/spans, not starting harbor"],
    ]
    reads: list[str] = []

    async def read_logs(run_id: str, *, limit=None) -> list[str]:
        reads.append(run_id)
        answer = answers[min(len(reads), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def pod_exit_reason(run_id: str) -> str:
        return "Error (exit code 1)"

    monkeypatch.setattr(runs, "sync_status", fail)
    monkeypatch.setattr(bench, "read_logs", read_logs)
    monkeypatch.setattr(bench, "pod_exit_reason", pod_exit_reason)
    await _add(
        sqlite_schema, _run(RunStatus.RUNNING, run_name="flaky", source_uri="gs://runs/flaky/")
    )
    factory = build_session_factory(sqlite_schema)

    await sync_unfinished_once(factory, gcs=EmptyResults(), usage_reader=None)
    after_first = await _kept_logs(sqlite_schema)
    await sync_unfinished_once(factory, gcs=EmptyResults(), usage_reader=None)
    await sync_unfinished_once(factory, gcs=EmptyResults(), usage_reader=None)

    assert after_first == {"flaky": None}
    assert await _kept_logs(sqlite_schema) == {
        "flaky": "GCS_SPAN_PREFIX: cannot write to file:///runs/spans, not starting harbor\n"
    }
    # Once kept, the pod is not read again.
    assert len(reads) == 2


async def test_a_gke_run_the_cycle_fails_does_not_read_its_runner_log(sqlite_schema, monkeypatch):
    _harbor_environment(monkeypatch, "gke")
    _finish_everything(monkeypatch)
    read: list[str] = []

    async def record(run_id: str, **kwargs) -> None:
        read.append(run_id)

    monkeypatch.setattr(bench, "read_logs", record)
    monkeypatch.setattr(bench, "pod_exit_reason", record)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, run_name="gke", source_uri="gs://runs/gke/"))

    await sync_unfinished_once(
        build_session_factory(sqlite_schema), gcs=EmptyResults(), usage_reader=None
    )

    assert read == []
    assert await _statuses(sqlite_schema) == {"gke": RunStatus.FAILED}


def _keep_running(monkeypatch) -> None:
    async def fake(run: Run, *, gcs, usage_reader) -> Run:
        run.status = RunStatus.RUNNING
        return run

    monkeypatch.setattr(runs, "sync_status", fake)


def _trial_result(
    task: str,
    trial: str,
    reward: float,
    exception: tuple[str, str] | None,
    finished_at: datetime | None = None,
) -> str:
    info = (
        {"exception_type": exception[0], "exception_message": exception[1]} if exception else None
    )
    finished_at = finished_at or naive_utcnow()
    return json.dumps(
        {
            "task_name": task,
            "trial_name": trial,
            "finished_at": f"{finished_at.isoformat()}Z",
            "verifier_result": {"rewards": {"reward": reward}},
            "exception_info": info,
        }
    )


class Bucket:
    """One run's `progress.json` and its trial `result.json` files, recording paths read."""

    def __init__(
        self, trials: list[dict], results: dict[str, str], pod_exits: dict[str, str] | None = None
    ):
        self.progress = json.dumps(
            {
                "updated_at": "2026-10-15T05:55:00Z",
                "total": len(trials),
                "trials": trials,
                "usage": {
                    "tokens_input": None,
                    "tokens_output": None,
                    "tokens_cached": None,
                    "cost_usd": None,
                },
            }
        )
        self.results = results
        self.pod_exits = pod_exits or {}
        self.reads: list[str] = []

    async def read_text(self, source, path):
        self.reads.append(path)
        if path.endswith("/progress.json"):
            return self.progress
        for trial, content in self.results.items():
            if path.endswith(f"/{trial}/result.json"):
                return content
        for trial, content in self.pod_exits.items():
            if path.endswith(f"/{trial}/pod-exit.json"):
                return content
        raise GCSNotFound(path)


BUDGET = "litellm.RateLimitError: Litellm_proxyException - Budget has been exceeded! Key=<key>"


def _bucket() -> Bucket:
    return Bucket(
        trials=[
            {
                "task": "regex-chess",
                "trial": "regex-chess__a",
                "phase": "done",
                "reward": 0.0,
                "exception": True,
            },
            {
                "task": "log-summary",
                "trial": "log-summary__b",
                "phase": "done",
                "reward": 1.0,
                "exception": False,
            },
            {"task": "gpt2-codegolf", "trial": "gpt2-codegolf__c", "phase": "agent"},
        ],
        results={
            "regex-chess__a": _trial_result(
                "regex-chess", "regex-chess__a", 0.0, ("RateLimitError", BUDGET)
            ),
        },
    )


async def _causes(engine) -> dict | None:
    async with build_session_factory(engine)() as session:
        return await session.scalar(select(Run.trial_causes))


async def test_a_failed_trial_is_judged_while_the_run_is_still_going(sqlite_schema, monkeypatch):
    """This verdict is read while the run is still going."""
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))

    await sync_unfinished_once(
        build_session_factory(sqlite_schema), gcs=_bucket(), usage_reader=None
    )

    assert await _causes(sqlite_schema) == {
        "regex-chess__a": {
            "task": "regex-chess",
            "cause": "provider_error",
            "key_problem": "key_budget",
            "auto_analysis": None,
            "exception": "RateLimitError",
        }
    }


KILLED = ("NonZeroAgentExitCodeError", "Command failed (exit 137): /installed-agent/acp_runner.py")
AGENT_FAILED = (
    "NonZeroAgentExitCodeError",
    "Command failed (exit 1): /installed-agent/acp_runner.py",
)
TIMED_OUT = ("AgentTimeoutError", "Agent execution timed out after 1800.0 seconds")


def _killed_bucket(pod_exits: dict[str, str]) -> Bucket:
    """Three trials ended with exit 137, one agent run with exit 1, and one timeout."""
    names = ["oom__a", "evicted__b", "exit1__c", "timeout__d", "disk__e"]
    return Bucket(
        trials=[
            {"task": name.split("__")[0], "trial": name, "phase": "done", "reward": 0.0}
            for name in names
        ],
        results={
            "oom__a": _trial_result("oom", "oom__a", 0.0, KILLED),
            "evicted__b": _trial_result("evicted", "evicted__b", 0.0, KILLED),
            "exit1__c": _trial_result("exit1", "exit1__c", 0.0, AGENT_FAILED),
            "timeout__d": _trial_result("timeout", "timeout__d", 0.0, TIMED_OUT),
            "disk__e": _trial_result("disk", "disk__e", 0.0, KILLED),
        },
        pod_exits=pod_exits,
    )


# `status.message` when a pod is evicted for exceeding its own disk limit.
DISK_LIMIT = "Pod ephemeral local storage usage exceeds the total limit of containers 50Mi. "


def _pod_exit(trial: str, **entry) -> str:
    base = {
        "phase": None,
        "reason": None,
        "container_reason": None,
        "message": None,
        "oom_kills": None,
        "error": None,
    }
    return json.dumps({f"{trial}__env": {**base, **entry}})


async def test_an_oom_kill_is_told_from_an_eviction_by_the_pod_record(sqlite_schema, monkeypatch):
    """Agent run failures tell OOM apart by the pod exit record the runner leaves.

    Exit 137 carries the same message for OOM and eviction, and on nodes that kill only one process
    the agent's own OOM is left as exit 1.
    """
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))
    bucket = _killed_bucket(
        {
            "oom__a": _pod_exit("oom__a", phase="Running", oom_kills=1),
            "evicted__b": _pod_exit("evicted__b", phase="Failed", reason="Evicted"),
            "exit1__c": _pod_exit("exit1__c", phase="Running", oom_kills=1),
            "disk__e": _pod_exit("disk__e", phase="Failed", reason="Evicted", message=DISK_LIMIT),
        }
    )

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    causes = {trial: entry["cause"] for trial, entry in (await _causes(sqlite_schema)).items()}
    assert causes == {
        "oom__a": "memory_exhausted",
        "evicted__b": "environment_error",
        "exit1__c": "memory_exhausted",
        "timeout__d": "budget_exhausted",
        "disk__e": "disk_exhausted",
    }
    # Trials that are not agent run failures skip the record file, so runs with many failures do
    # not read more.
    assert not any(path.endswith("/timeout__d/pod-exit.json") for path in bucket.reads)


async def test_an_exit_137_without_a_pod_record_stays_the_environment(sqlite_schema, monkeypatch):
    """Trials from before the pod record have none and must still count as environment errors."""
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))

    await sync_unfinished_once(
        build_session_factory(sqlite_schema), gcs=_killed_bucket({}), usage_reader=None
    )

    causes = await _causes(sqlite_schema)
    assert causes["oom__a"]["cause"] == "environment_error"


def _provider_failures_counted() -> float:
    labels = {"cause": "provider_error"}
    return REGISTRY.get_sample_value("studio_trial_failures_total", labels) or 0


async def test_a_judged_failure_is_counted_once_for_the_ops_dashboard(sqlite_schema, monkeypatch):
    """Ops dashboards chart failure causes over time from this metric."""
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))
    factory = build_session_factory(sqlite_schema)
    before = _provider_failures_counted()

    await sync_unfinished_once(factory, gcs=_bucket(), usage_reader=None)
    await sync_unfinished_once(factory, gcs=_bucket(), usage_reader=None)

    assert _provider_failures_counted() - before == 1


async def test_a_run_scored_by_its_mean_reward_is_not_judged(sqlite_schema, monkeypatch):
    """For datasets with continuous rewards almost every trial is below 1, so nothing marks a
    failure."""
    _keep_running(monkeypatch)
    await _add(
        sqlite_schema,
        _run(RunStatus.RUNNING, benchmark="reviewbench", source_uri="gs://runs/run-x"),
    )
    bucket = _bucket()

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    assert await _causes(sqlite_schema) is None
    assert [path for path in bucket.reads if path.endswith("result.json")] == []


async def test_a_judged_trial_is_not_read_again(sqlite_schema, monkeypatch):
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))
    bucket = _bucket()
    factory = build_session_factory(sqlite_schema)

    await sync_unfinished_once(factory, gcs=bucket, usage_reader=None)
    bucket.reads.clear()
    await sync_unfinished_once(factory, gcs=bucket, usage_reader=None)

    assert [path for path in bucket.reads if path.endswith("result.json")] == []


async def test_a_queued_run_has_nothing_to_judge(sqlite_schema, monkeypatch):
    async def still_queued(run: Run, *, gcs, usage_reader) -> Run:
        return run

    monkeypatch.setattr(runs, "sync_status", still_queued)
    await _add(sqlite_schema, _run(RunStatus.QUEUED, source_uri="gs://runs/run-x"))
    bucket = _bucket()

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    assert bucket.reads == []
    assert await _causes(sqlite_schema) is None


def _leave_as_is(monkeypatch) -> None:
    async def fake(run: Run, *, gcs, usage_reader) -> Run:
        return run

    monkeypatch.setattr(runs, "sync_status", fake)


async def test_a_run_finished_elsewhere_is_still_judged(sqlite_schema, monkeypatch):
    """Even if a run detail read or a stop finalizes the run first, the last trial is still
    judged."""
    _leave_as_is(monkeypatch)
    finished = naive_utcnow() - timedelta(minutes=1)
    await _add(
        sqlite_schema,
        _run(RunStatus.COMPLETED, source_uri="gs://runs/run-x", finished_at=finished),
    )

    await sync_unfinished_once(
        build_session_factory(sqlite_schema), gcs=_bucket(), usage_reader=None
    )

    assert list(await _causes(sqlite_schema)) == ["regex-chess__a"]


async def test_a_run_finished_long_ago_is_left_alone(sqlite_schema, monkeypatch):
    _leave_as_is(monkeypatch)
    finished = naive_utcnow() - runs.JUDGE_AFTER_FINISH - timedelta(minutes=1)
    await _add(
        sqlite_schema,
        _run(RunStatus.COMPLETED, source_uri="gs://runs/run-x", finished_at=finished),
    )
    bucket = _bucket()

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    assert bucket.reads == []


async def test_a_trial_that_raised_is_judged_without_its_tests(sqlite_schema, monkeypatch):
    # For trials ending in an exception the rules set the label before test results; reading them
    # only holds the lock longer.
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))
    bucket = _bucket()

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    assert not [path for path in bucket.reads if path.endswith("ctrf.json")]


async def test_a_trial_that_raised_but_scored_full_marks_is_not_judged(sqlite_schema, monkeypatch):
    # A trial that swallowed an agent step exception and reached grading; treated as passed, like
    # `classify`.
    _keep_running(monkeypatch)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, source_uri="gs://runs/run-x"))
    timeout = ("AgentTimeoutError", "Agent execution timed out")
    bucket = Bucket(
        trials=[
            {
                "task": "fix-ocaml-gc",
                "trial": "fix-ocaml-gc__a",
                "phase": "done",
                "reward": 1.0,
                "exception": True,
            },
        ],
        results={"fix-ocaml-gc__a": _trial_result("fix-ocaml-gc", "fix-ocaml-gc__a", 1.0, timeout)},
    )

    await sync_unfinished_once(build_session_factory(sqlite_schema), gcs=bucket, usage_reader=None)

    assert not [path for path in bucket.reads if path.endswith("result.json")]


async def test_a_broken_judgement_keeps_the_status_update(sqlite_schema, monkeypatch, caplog):
    async def finish(run: Run, *, gcs, usage_reader) -> Run:
        run.status = RunStatus.COMPLETED
        run.finished_at = naive_utcnow()
        return run

    async def broken(session, run, *, gcs) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(runs, "sync_status", finish)
    monkeypatch.setattr(runs, "_judge_failures", broken)
    await _add(sqlite_schema, _run(RunStatus.RUNNING, run_name="a", source_uri="gs://runs/run-x"))

    with caplog.at_level(logging.ERROR):
        await sync_unfinished_once(
            build_session_factory(sqlite_schema), gcs=_bucket(), usage_reader=None
        )

    assert await _statuses(sqlite_schema) == {"a": RunStatus.COMPLETED}
    assert "failure judging failed" in caplog.text


def _problem(task: str, trial: str, reward: float | None) -> ProblemResult:
    return ProblemResult(
        task=task,
        trial_name=trial,
        reward=reward,
        resolved=reward is not None and reward >= 1,
        exception=False,
        cost=None,
    )


def test_the_reward_sum_counts_the_best_trial_of_each_task():
    """The same unit as `resolved`, which counts a task when any of its trials passed. The
    denominator `done` is the task count, so summing all trials could push the mean above 1."""
    run = _run(RunStatus.COMPLETED, benchmark="reviewbench")
    problems = [
        _problem("a", "a__1", 0.2),
        _problem("a", "a__2", 0.6),
        _problem("b", "b__1", None),
        _problem("c", "c__1", 0.5),
    ]

    assert score_metric(run.benchmark).reward_sum(problems) == pytest.approx(1.1)


def test_a_run_scored_by_its_pass_rate_has_no_reward_sum():
    run = _run(RunStatus.COMPLETED)

    assert score_metric(run.benchmark).reward_sum([_problem("a", "a__1", 1.0)]) is None


def _progress(*rewards: tuple[str, float | None]) -> RunProgress:
    return RunProgress(
        updated_at=naive_utcnow(),
        total=len(rewards),
        trials=[
            TrialProgress(task=task, trial=f"{task}__x", phase="done", reward=reward)
            for task, reward in rewards
        ],
        usage=ProgressUsage(
            tokens_input=None, tokens_output=None, tokens_cached=None, cost_usd=None
        ),
    )


_NO_SPANS = TraceUsage(
    tokens_input=None, tokens_output=None, tokens_cached=None, tokens_reasoning=None, cost_usd=None
)


def test_an_algotune_run_scores_the_mean_reward_and_passes_no_trial():
    """algotune gives reward 1.0 even to wrong or slow solutions, so counting such a trial as
    passed would raise the pass count.
    """
    run = _run(RunStatus.COMPLETED, benchmark="algotune")

    runs._apply_progress(run, _progress(("a", 1.0), ("b", 2.5), ("c", 1.3)), _NO_SPANS, None)

    assert run.resolved == 0
    assert run.done == 3
    assert run.reward_sum / run.done == pytest.approx(1.6)


def test_an_unscored_trial_counts_as_zero_like_harbor():
    """harbor's mean counts trials without reward as 0 (`metrics/base.py`); the same rule keeps it
    in line with harbor's job result. Negative rewards are not raised to 0."""
    run = _run(RunStatus.COMPLETED, benchmark="sldbench")
    problems = [_problem("a", "a__1", -0.4), _problem("b", "b__1", None)]

    assert score_metric(run.benchmark).reward_sum(problems) == pytest.approx(-0.4)
