from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from studio.models.scoring import ScoreConfig


@dataclass(frozen=True)
class VerifierJudge:
    """Env names a verifier script reads its judge model from.

    harbor overrides a task's `[verifier.env]` with the job config's `verifier.env`, so Studio sets
    the studio key, address and judge model per name without changing the task.
    """

    # Names that take the studio key. The value points at the Job pod's `JUDGE_API_KEY`
    # (`bench._job_config`).
    key_vars: tuple[str, ...]
    # Names that take the studio address (`verifier_base_url`). The openai SDK reads
    # `OPENAI_BASE_URL`, and litellm's openai route reads `OPENAI_API_BASE`.
    base_url_vars: tuple[str, ...]
    # Name that takes the judge model id.
    model_var: str
    # True when litellm makes the call. The model needs an `openai/` prefix for litellm to call the
    # address above as an OpenAI-compatible one.
    litellm: bool = False


_OPENAI_SDK = VerifierJudge(("OPENAI_API_KEY",), ("OPENAI_BASE_URL",), "MODEL_NAME")
_LITELLM_BASE = ("OPENAI_API_BASE", "OPENAI_BASE_URL")
_SWE_ATLAS = VerifierJudge(("EVAL_API_KEY",), ("EVAL_BASE_URL",), "EVAL_MODEL")

# Datasets whose verifier step calls a model, and the env names their verifier scripts read.
# ineqmath hard-codes its judge model as `gpt-4o-mini`, so env cannot change it and it is left out.
VERIFIER_JUDGES: dict[str, VerifierJudge] = {
    # The verifier script reads `JUDGE_*`.
    "reviewbench": VerifierJudge(("JUDGE_API_KEY",), ("JUDGE_BASE_URL",), "JUDGE_MODEL"),
    # `tests/llm_judge.py`: `OpenAI(api_key=OPENAI_API_KEY)`, `MODEL_NAME`.
    "bixbench": _OPENAI_SDK,
    "bixbench-cli": _OPENAI_SDK,
    "simpleqa": _OPENAI_SDK,
    # `tests/grader.py`: `OpenAI(api_key=OPENAI_API_KEY)` and `MODEL_NAME`.
    "browsecomp": _OPENAI_SDK,
    # `tests/grader.py`: `OpenAI()` and `MODEL_NAME`, sent to an OpenAI-compatible address.
    "browsecomp-plus": _OPENAI_SDK,
    # `tests/test_outputs.py`: litellm `completion`, `JUDGE_MODEL`.
    "strongreject": VerifierJudge(("OPENAI_API_KEY",), _LITELLM_BASE, "JUDGE_MODEL", litellm=True),
    # `tests/run_test.py`: `litellm.completion(api_key=OPENAI_API_KEY)`, `MODEL_NAME`.
    "financeagent": VerifierJudge(("OPENAI_API_KEY",), _LITELLM_BASE, "MODEL_NAME", litellm=True),
    # Hub packages. `tests/evaluate_answer.py`: `OpenAI(api_key=EVAL_API_KEY,
    # base_url=EVAL_BASE_URL)` and `EVAL_MODEL`.
    "scale-ai/swe-atlas-qna": _SWE_ATLAS,
    "scale-ai/swe-atlas-tw": _SWE_ATLAS,
}

# The registry list and taskset responses both judge by these names, so screen and server agree.
VERIFIER_MODEL_DATASETS = frozenset(VERIFIER_JUDGES)

REWARD_CHECK_DATASET_VERSIONS = frozenset({("terminal-bench", "2.0")})
REWARD_CHECK_PACKAGES = frozenset({"terminal-bench/terminal-bench-2-1"})


def takes_reward_check(dataset: str, version: str | None) -> bool:
    return dataset in REWARD_CHECK_PACKAGES or (dataset, version) in REWARD_CHECK_DATASET_VERSIONS


class ModelRead(BaseModel):
    """One row in the Model combobox, relayed as the provider's own API returns it."""

    # Without the provider prefix; the screen adds it, and that value becomes harbor's -m.
    id: str
    # Nullable because some models have no price. 0 means free, which differs from missing.
    prompt_usd_per_million: float | None
    completion_usd_per_million: float | None
    # Window size (tokens) from the gateway's model info. None when unknown.
    max_input_tokens: int | None = None


# Where the list comes from: registry is the upstream registry.json, hub the package registry,
# inhouse custom repositories.
DatasetSource = Literal["registry", "hub", "inhouse"]
# Why an entry cannot run. `image_missing`: a deployment that cannot build task images
# (`Settings.task_image_build_configured`), and an entry none of whose tasks declares one.
UnrunnableCode = Literal["image_missing"]


class DatasetProfileUpdate(BaseModel):
    """Dataset description edited by admins. None means unchanged."""

    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    recommended_use: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)


class DatasetProfileRead(BaseModel):
    """Saved dataset description and pinned version. `pinned_version` is empty if never pinned."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    title: str
    description: str
    recommended_use: str
    note: str
    pinned_version: str | None


class DatasetPinUpdate(BaseModel):
    """Version of a Hub or custom dataset to show in the list: a digest for Hub, a commit sha for
    custom."""

    version: str = Field(min_length=1, max_length=200)


class DatasetPublicationUpdate(BaseModel):
    published: bool


class DatasetPublicationRead(BaseModel):
    """Publication of one (name, version). Unpublishing clears who published it and when."""

    name: str
    version: str
    published: bool
    published_by: str | None
    published_at: datetime | None


class DatasetRead(BaseModel):
    """One row of the Dataset and Version selects. Task names come separately, since some versions
    have 89 or 500."""

    name: str
    version: str
    task_count: int
    source: DatasetSource
    # False for entries whose submission would die inside the Job pod. Listed only in the admins'
    # full list.
    runnable: bool
    unrunnable_reason: str | None
    # The same reason as a code, for the screen's language files.
    unrunnable_code: UnrunnableCode | None
    # Tasks of a runnable entry this deployment cannot run, for the same reason as `image_missing`:
    # above 0, only the other tasks can run. Counts only declarations already stored. 0 for an entry
    # that cannot run at all.
    unrunnable_task_count: int
    # Latest version under the same name: the registry version, Hub digest or custom main head.
    # Differing from `version` means the pinned version is not the latest.
    latest_version: str
    # The registry.json entry's description. Empty for package registry entries.
    registry_description: str
    # Field of the per-name `DatasetProfileRead`. Empty when never written.
    title: str
    description: str
    recommended_use: str
    note: str
    # Field of this (name, version)'s `DatasetPublicationRead`.
    published: bool
    published_by: str | None
    published_at: datetime | None
    # Whether the verifier step calls a model (`VERIFIER_MODEL_DATASETS`). When a submission omits
    # the verifier model, the server fills in the `verifier_model` setting.
    takes_verifier_model: bool
    # This dataset's score settings, same as a run's `RunSummary.scoring`. Named for how scores are
    # given rather than `score`, which is the dashboard's score value.
    scoring: ScoreConfig
    # One-line scoring method. Set only for datasets that have one.
    scoring_method: str | None


class TaskEnvironment(BaseModel):
    """Execution conditions from task.toml. Unset fields are None, and the network mode follows
    harbor's rules. Package tasks carry values the registry filled with harbor defaults, and no
    artifacts."""

    verifier_network_mode: str
    agent_timeout_sec: float | None
    verifier_timeout_sec: float | None
    build_timeout_sec: float | None
    cpus: int | None
    memory_mb: int | None
    storage_mb: int | None
    # shared verifies in the agent container, separate in its own container.
    verifier_environment_mode: Literal["shared", "separate"] | None
    # Paths (`source`) to collect.
    artifacts: list[str] | None


class DatasetTask(BaseModel):
    """One task in a version. Tasks whose task.toml could not be read have None in every field but
    the name."""

    name: str
    difficulty: str | None
    category: str | None
    # Network mode of the agent step. public when undeclared.
    network_mode: str | None
    environment: TaskEnvironment | None


class CategoryCount(BaseModel):
    name: str
    count: int


class DatasetTaskSummary(BaseModel):
    """Summary of task declarations in one published version, so the Datasets cards do not call
    tasks per version. Difficulty counts only tasks declaring that `metadata.difficulty`.
    """

    name: str
    version: str
    easy: int
    medium: int
    hard: int
    # Task count per `metadata.category`, most first, ties by name.
    categories: list[CategoryCount]


class SolveStat(BaseModel):
    """Mean, minimum and maximum of one value (seconds or dollars) over resolved trials, with the
    count of trials having it."""

    avg: float
    min: float
    max: float
    count: int


class TrialRef(BaseModel):
    """The run a trial belongs to. The Problem detail finds the task in that run's results by
    `trial_name`."""

    id: UUID
    experiment_id: UUID
    variant_id: UUID
    run_name: str | None
    trial_name: str


class TaskStats(BaseModel):
    """Scored and resolved trial counts for one task. Solve columns count resolved trials only."""

    # Same name as the tasks lookup. Hub tasks are `org/name`.
    task: str
    attempts: int
    solved: int
    solve_time: SolveStat | None
    solve_cost: SolveStat | None
    fastest: TrialRef | None
    cheapest: TrialRef | None


TaskRunResult = Literal["resolved", "failed", "stopped", "running", "not_graded"]


class TaskRun(BaseModel):
    """One run that includes the task, with its result there. Running runs have no trials yet."""

    id: UUID
    experiment_id: UUID
    variant_id: UUID
    run_id: str
    run_name: str | None
    started_at: datetime | None
    trial_name: str | None
    result: TaskRunResult


class BestRun(BaseModel):
    """The finished run with the highest score. The denominator is the larger of the planned task
    count and the scored count."""

    id: UUID
    experiment_id: UUID
    variant_id: UUID
    run_name: str | None
    model: str
    started_at: datetime | None
    score: float
    task_count: int | None
    done: int
    task_set_id: UUID | None
    task_set_name: str | None


class DatasetBest(BaseModel):
    """Best of one version, so list cards get it in one call instead of a tally per version."""

    name: str
    version: str
    best: BestRun


class DatasetStats(BaseModel):
    """Per-task tallies of runs on one version and the About tab summary."""

    tasks: list[TaskStats]
    best: BestRun | None
    # Mean cost of trials that reported one, their count, and the number of models in those runs.
    avg_cost_per_task: float | None
    cost_trials: int
    cost_models: int
    # Mean of (finished - started) / done per run, the run count, and those runs' concurrency.
    avg_seconds_per_task: float | None
    duration_runs: int
    concurrency: list[int]
