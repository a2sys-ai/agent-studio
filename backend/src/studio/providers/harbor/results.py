"""Turn harbor job artifacts into per-problem results.

GCS receives harbor's jobs directory as-is. There are no per-problem rows, only the job's
aggregate (`result.json`), so they are rebuilt here.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from studio.models.run import (
    AgentRef,
    EnvironmentImage,
    JobUsage,
    PodExit,
    ProblemDetail,
    ProblemResult,
    StartEnvironment,
    TrialCounters,
    TrialTest,
)
from studio.models.scoring import score_config

# harbor names trial directories `<task>__<7 random chars>`. The aggregate keeps only that name,
# so the task is recovered here. Task names can contain __ as in swebench
# (django__django-15098), so it splits once from the end.
TRIAL_SUFFIX_SEPARATOR = "__"
# Length of the task name kept in a trial name. harbor cuts the task name's last segment to this
# length and strips trailing `_` and `-` (`TrialConfig.generate_trial_name` in harbor 0.25.0
# `models/trial/config.py`). Longer tasks cannot be recovered from the aggregate alone.
TRIAL_NAME_TASK_CHARS = 32

# The eval key is `<agent>__<model>__<org>/<dataset-version>`. The task_name in a trial's
# result.json has the form `<org>/<task>`, so the org is recovered here and prefixed. Only the
# aggregate is read, not trials, so this key is the only source.
EVAL_KEY_SEPARATOR = "__"
SUITE_SEPARATOR = "/"

# Times the agent shrank its context by summarizing. harbor writes it for terminus-2; our pi and
# prime-agent adapters write it too (`SUMMARIZATION_COUNT` in `harbor/agents/pi_package_agent.py`).
SUMMARIZATION_COUNT = "summarization_count"


class HarborResultError(Exception):
    """The job artifacts are not in the expected shape."""


def parse_job_result(content: str, *, benchmark: str) -> list[ProblemResult]:
    """Job `result.json` to per-problem results, one row per trial.

    Grading and exceptions live in separate blocks, so reading only one leaves rows missing. How
    the two blocks relate is described in `_trials_of`.
    """
    return [
        ProblemResult(
            task=trial.task,
            trial_name=trial.name,
            reward=trial.reward,
            raw_reward=trial.reward if trial.graded else None,
            # harbor does not record pass or fail; the dataset's pass rule decides. Exceptions are
            # a separate fact, and harbor also counts rewards of errored trials in the mean.
            resolved=score_config(benchmark).passes(trial.reward),
            exception=trial.exception,
            exception_type=trial.exception_type,
            # Per-problem cost lives on the trial side, not in the aggregate.
            cost=None,
        )
        for trial in _job_trials(content)
    ]


def ungraded_errored_trials(content: str) -> int:
    """Number of trials in job `result.json` that ended in an exception without being graded.

    harbor exits 0 even when trials error, so this count is what marks a run failed. Exceptions are
    not simply counted: a trial whose agent timed out can still be graded and count in the mean.
    Graded means named in the grading block's `reward` field, which `_trials_of` reads scores from.
    """
    return sum(1 for trial in _job_trials(content) if trial.exception and not trial.graded)


def parse_job_usage(content: str) -> JobUsage:
    """Job `result.json` to one run's token and cost totals, translating harbor's names
    (`n_input_tokens`) to ours (`tokens_input`)."""
    try:
        stats = json.loads(content)["stats"]
        return JobUsage(
            tokens_input=stats.get("n_input_tokens"),
            tokens_output=stats.get("n_output_tokens"),
            tokens_cached=stats.get("n_cache_tokens"),
            cost_usd=stats.get("cost_usd"),
        )
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected job result payload: {exc}") from exc


def find_trial_name(content: str, task: str) -> str | None:
    """The trial directory name for that task in job `result.json`, or None.

    Artifact paths are `<task>__<7 random chars>`, so they cannot be built from the task name
    alone. The aggregate holds the name, so it is recovered here without a GCS listing.
    """
    return next((trial.name for trial in _job_trials(content) if trial.task == task), None)


def trial_names(content: str) -> list[str]:
    """Every trial directory name in job `result.json`, deduplicated, in the aggregate's order. A
    trial can be in both the reward and exception blocks."""
    return list(dict.fromkeys(trial.name for trial in _job_trials(content)))


def find_session_id(content: str) -> str | None:
    """The session id in a trial's `agent/acp-summary.json`, which is the spans' `trace_id`. None
    for runs cut off before the session opened."""
    try:
        session_id = (json.loads(content).get("session") or {}).get("sessionId")
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise HarborResultError(f"unexpected acp summary payload: {exc}") from exc
    # Passing a non-string would make response validation return 500; upstream shape problems
    # become 502.
    if session_id is not None and not isinstance(session_id, str):
        raise HarborResultError(f"session id is not a string: {type(session_id).__name__}")
    return session_id


def find_events_file(content: str) -> str | None:
    """The raw trajectory file name a trial's `agent/acp-summary.json` points to. The adapter
    writes it there, so the name is not hardcoded. None if absent."""
    try:
        events_file = json.loads(content).get("events_file")
    except (json.JSONDecodeError, AttributeError) as exc:
        raise HarborResultError(f"unexpected acp summary payload: {exc}") from exc
    # A non-string cannot be joined into a GCS path; folded for the same reason as the session id.
    if events_file is not None and not isinstance(events_file, str):
        raise HarborResultError(f"events file is not a string: {type(events_file).__name__}")
    return events_file


def parse_trial_counters(content: str) -> TrialCounters:
    """Trial `result.json` to the compaction count that trial reported.

    Reads `agent_result.metadata.summarization_count`, which harbor's terminus-2 and our pi and
    prime-agent adapters write. A missing value is not an error. `tool_calls` is always None; the
    caller fills it from `tool` spans.
    """
    try:
        payload = json.loads(content)
        agent = payload.get("agent_result") or {}
        metadata = agent.get("metadata") or {}
        compactions = metadata.get(SUMMARIZATION_COUNT)
        return TrialCounters(tool_calls=None, compactions=compactions)
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc


def parse_trial_cost(content: str) -> float | None:
    """Trial `result.json` to the cost harbor recorded for that trial (`agent_result.cost_usd`),
    or None.

    0.0 is a value: the agent reported spending nothing, so it is not folded into missing.
    """
    try:
        cost = (json.loads(content).get("agent_result") or {}).get("cost_usd")
        return None if cost is None else float(cost)
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc


def parse_trial_seconds(content: str) -> int | None:
    """Trial `result.json` to elapsed seconds.

    Reads only the two times the problem detail Duration uses (`started_at` and `finished_at` in
    `parse_trial_result`), so trials with unrelated broken fields still keep their time.
    """
    try:
        payload = json.loads(content)
        started = _stamp(payload.get("started_at"))
        finished = _stamp(payload.get("finished_at"))
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc
    if started is None or finished is None:
        return None
    return round((finished - started).total_seconds())


_TRIAL_TOKEN_KEYS = (
    ("tokens_input", "n_input_tokens"),
    ("tokens_output", "n_output_tokens"),
    ("tokens_cached", "n_cache_tokens"),
)


def parse_trial_tokens(content: str) -> dict[str, int | None]:
    """Trial `result.json` to the three token fields of `agent_result`, ignoring other fields.
    Names follow `ProblemDetail`. Missing fields are None."""
    try:
        agent = json.loads(content).get("agent_result") or {}
        return {
            axis: None if (value := agent.get(key)) is None else int(value)
            for axis, key in _TRIAL_TOKEN_KEYS
        }
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc


def parse_mini_swe_agent_cost(content: str) -> float | None:
    """Trial `agent/mini-swe-agent.trajectory.json` to the sum of amounts the gateway gave per
    response.

    mini-swe-agent's own total comes from litellm's price table, which does not know gateway model
    names. None if no response has an amount, so the trial does not look free.
    """
    try:
        messages = json.loads(content).get("messages") or []
        costs = [
            float(cost)
            for message in messages
            if (
                cost := (
                    ((message.get("extra") or {}).get("response") or {}).get("usage") or {}
                ).get("cost")
            )
            is not None
        ]
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected mini-swe-agent trajectory payload: {exc}") from exc
    return sum(costs) if costs else None


def parse_trial_result(content: str, *, benchmark: str) -> ProblemDetail:
    """Trial `result.json` to the result of that one problem.

    harbor still runs the verifier after agent timeouts and nonzero exits, so a trial can have both
    `exception_info` and `verifier_result`. Grading and usage are read from their own fields
    regardless of exceptions.
    """
    try:
        payload = json.loads(content)
        rewards = (payload.get("verifier_result") or {}).get("rewards") or {}
        reward = float(rewards.get("reward", 0.0))
        agent = payload.get("agent_result") or {}
        model_info = (payload.get("agent_info") or {}).get("model_info") or {}
        info = payload.get("exception_info") or {}
        return ProblemDetail(
            task=payload["task_name"],
            trial_name=payload["trial_name"],
            reward=reward,
            # Same rule as the job aggregate; harbor does not record pass or fail.
            resolved=score_config(benchmark).passes(reward),
            exception=bool(info),
            exception_type=info.get("exception_type"),
            # Only the first line. Some runs append the whole instruction after it, which would
            # fill the response with that document.
            exception_message=_first_line(info.get("exception_message")),
            # Pod exit state comes from another file; the caller reads and fills it.
            pod_exit=None,
            source=payload.get("source", ""),
            model=model_info.get("name"),
            provider=model_info.get("provider"),
            cost_usd=agent.get("cost_usd"),
            tokens_input=agent.get("n_input_tokens"),
            tokens_output=agent.get("n_output_tokens"),
            tokens_cached=agent.get("n_cache_tokens"),
            started_at=_stamp(payload.get("started_at")),
            finished_at=_stamp(payload.get("finished_at")),
            # Tests come from another file; the caller reads and fills them.
            tests=None,
        )
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc


def task_filter_name(content: str) -> str:
    """Trial `result.json` to the name harbor compares when filtering that task by `task_names`.

    Package tasks use `org/name`; repository and local tasks use the path's last segment, which can
    differ from task.toml's `[task] name` (harbor 0.25.0 `get_name`).
    """
    try:
        task_id = json.loads(content)["task_id"]
        if "org" in task_id:
            return f"{task_id['org']}/{task_id['name']}"
        return PurePosixPath(task_id["path"]).name
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise HarborResultError(f"unexpected trial result task id: {exc}") from exc


# Reason for trials without a start environment record, which older runners did not write.
UNRECORDED_START_ENVIRONMENT = (
    "This trial ran before start environment records existed. The harness version was filled in "
    "from the run record and trial result, and the image digest is unknown."
)


def parse_start_environment(content: str) -> StartEnvironment:
    """Trial `start-environment.json` to that trial's start environment.

    Written by `harbor/start_environment.py`.
    """
    try:
        payload = json.loads(content)
        agent = payload.get("agent")
        return StartEnvironment(
            estimated=False,
            reason=None,
            images=[
                EnvironmentImage(
                    session=session,
                    image=entry.get("image"),
                    digest=entry.get("digest"),
                    reason=entry.get("reason"),
                )
                for session, entry in (payload.get("environments") or {}).items()
            ],
            agent=AgentRef(**agent) if agent else None,
        )
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected start environment payload: {exc}") from exc


def parse_pod_exit(content: str, *, trial: str) -> PodExit | None:
    """Trial `pod-exit.json` to the exit state of that trial's agent environment pod. None if
    there is no record.

    Written by `harbor/agents/pod_exit_record.py`. The file has one line per environment
    (session_id), and harbor names the agent environment's session_id `<trial>__env` (harbor
    0.25.0 `trial/trial.py`). Verifier environment lines are ignored.
    """
    try:
        entry = json.loads(content).get(f"{trial}__env")
        if entry is None:
            return None
        # Older records lack `oom_kills` and `message`; treated the same as unreadable.
        return PodExit.model_validate({"oom_kills": None, "message": None, **entry})
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected pod exit payload: {exc}") from exc


def estimated_start_environment(agent: AgentRef | None) -> StartEnvironment:
    """A trial from before start environment records. Holds only the harness version the caller
    inferred from the run record."""
    return StartEnvironment(
        estimated=True, reason=UNRECORDED_START_ENVIRONMENT, images=[], agent=agent
    )


def parse_agent_version(content: str) -> str | None:
    """Trial `result.json` to the agent version harbor confirmed after install
    (`agent_info.version`)."""
    try:
        return (json.loads(content).get("agent_info") or {}).get("version")
    except (json.JSONDecodeError, AttributeError) as exc:
        raise HarborResultError(f"unexpected trial result payload: {exc}") from exc


def parse_trial_tests(content: str) -> list[TrialTest]:
    """Trial `verifier/ctrf.json` to per-test results.

    duration arrives as float seconds; the screen reads ms, so it is converted here. Some graders
    leave duration out; those entries stay empty, since 0 would draw as a measured 0ms.
    """
    try:
        tests = json.loads(content)["results"]["tests"]
        return [
            TrialTest(
                name=test["name"],
                status=test["status"],
                duration_ms=(
                    None if test.get("duration") is None else float(test["duration"]) * 1000
                ),
            )
            for test in tests
        ]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected ctrf payload: {exc}") from exc


def _stamp(value: str | None) -> datetime | None:
    """harbor writes `…Z`. Normalized to naive UTC like other DB times."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def _first_line(value: str | None) -> str | None:
    """The first line of an exception message, where the cause usually is."""
    if not value:
        return None
    return value.split("\n", 1)[0]


@dataclass(frozen=True, slots=True)
class _JobTrial:
    """One trial the aggregate knows. Both the per-problem result and artifact path come from it."""

    task: str
    name: str
    reward: float
    exception: bool
    exception_type: str | None
    # Whether the `reward` field scores are read from has this name; a graded 0.0 and a filled-in
    # 0.0 look the same. Do not widen it to other metric fields (see `_trials_of`).
    graded: bool


def _job_trials(content: str) -> list[_JobTrial]:
    """Every trial in job `result.json`, one entry per trial.

    The only place that reads the aggregate. With several evals, their lists are concatenated.
    """
    try:
        evals = json.loads(content)["stats"]["evals"]
        return [
            trial
            for key, evaluation in evals.items()
            for trial in _trials_of(_suite_of(key), evaluation)
        ]
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise HarborResultError(f"unexpected job result payload: {exc}") from exc


def _trials_of(suite: str, evaluation: dict[str, Any]) -> list[_JobTrial]:
    """Every trial one eval knows. Trials with the same name fold into one entry.

    harbor records grading and exceptions independently, so a trial whose agent timed out but was
    graded is in both `reward_stats` and `exception_stats`. Only the grading block has scores, and
    trials only in the exception block get 0.0. `graded` reads only the `reward` field: a task's own
    `reward.json` may lack it, and a filled-in 0.0 must not count as a score.

    `errored` is a dict, not a set, so the order (the `trial_names` contract) does not change with
    per-process string hashing.
    """
    rewards = {
        trial: float(reward)
        for reward, trials in evaluation.get("reward_stats", {}).get("reward", {}).items()
        for trial in trials
    }
    errored = {
        trial: exception_type
        for exception_type, trials in evaluation.get("exception_stats", {}).items()
        for trial in trials
    }
    return [
        _JobTrial(
            task=_task_of(name, suite),
            name=name,
            reward=rewards.get(name, 0.0),
            exception=name in errored,
            exception_type=errored.get(name),
            graded=name in rewards,
        )
        for name in (*rewards, *(name for name in errored if name not in rewards))
    ]


def _suite_of(eval_key: str) -> str:
    """The org from `<org>/<dataset-version>` at the end of the eval key. Empty if malformed."""
    dataset = eval_key.rsplit(EVAL_KEY_SEPARATOR, 1)[-1]
    org, separator, _version = dataset.partition(SUITE_SEPARATOR)
    return org if separator else ""


def _task_of(trial_name: str, suite: str) -> str:
    task = trial_name.rsplit(TRIAL_SUFFIX_SEPARATOR, 1)[0]
    return f"{suite}{SUITE_SEPARATOR}{task}" if suite else task
