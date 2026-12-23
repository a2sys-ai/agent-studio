import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    Strict,
    computed_field,
    field_validator,
    model_validator,
)

from studio.database.tables import (
    KeySource,
    RunKind,
    RunStatus,
)
from studio.models.agent import COMMIT_SHA_PATTERN
from studio.models.rollout import EditToolCall, EditToolResult
from studio.models.scoring import SCORING_METHODS, ScoreConfig, score_config

# Tags one Run can carry and the length of one tag.
MAX_TAGS = 10
MAX_TAG_LENGTH = 40

# Upper bound on the Runs one batch submission creates.
MAX_REPEATS = 10

# Concurrent trial limit of one Run. Separate from the service-wide slot limit (`run_capacity` in
# `services/runs.py`), so one run cannot take all the slots.
MAX_CONCURRENT_TRIALS = 16

# Version shape for runtimes without a repo, shared by single submissions and Agent-axis batch
# items. Why it is narrow is noted on `RunStart.agent_version`.
AGENT_VERSION_PATTERN = r"^\w[\w.+-]*$"
# Same as the default `timeout_multiplier` of harbor's JobConfig (harbor 0.25.0
# models/job/config.py).
DEFAULT_TIMEOUT_MULTIPLIER = 1.0

# One mini-swe-agent `-c` item: the name of a config file in the installed package (`swebench`) or
# `dotted.path=value` (`agent.step_limit=100`), as in `get_config_from_spec` of mini-swe-agent 2.4.6
# `config/__init__.py`. Paths are not accepted: they are files inside the task container, so the
# run record alone could not tell what was loaded. No newlines, since the screen takes one item per
# line.
#
# The list rides in the agent command, which goes into the exec request URL as a query, and an
# overlong URL is rejected with 413 (`harbor/agents/detached_exec.py`). The command is quoted twice
# (the adapter's `shlex.quote` and exec's env quoting) and then percent-encoded, which grows one `'`
# to 51 bytes and any non-ASCII character to 9 bytes or more. So values take printable ASCII
# without `'`, at most 3 bytes per character, and the two limits below add at most 6,756 bytes to
# the URL. The task instruction rides in the same URL, so no limit removes the 413 entirely; these
# bound the list's share.
CONFIG_SPEC_PATTERN = r"^([A-Za-z0-9_]+|[A-Za-z0-9_]+(\.[A-Za-z0-9_-]+)*=[ -&(-~]*)$"
MAX_CONFIG_SPECS = 20
MAX_CONFIG_SPEC_LENGTH = 100
ConfigSpec = Annotated[
    str,
    Field(min_length=1, max_length=MAX_CONFIG_SPEC_LENGTH, pattern=CONFIG_SPEC_PATTERN),
]


# One runtime option. The name is the field name in the harbor adapter's `options_model`; the
# submission service checks against the runtime table whether the runtime takes that name and the
# value's type and choices (`_check_agent_options` in `services/runs.py`).
#
# Values keep their types rather than arriving as text, because harbor validates them again against
# the field types (`BaseAgent.parse_options` in harbor 0.25.0 `agents/base.py`). Empty strings are
# refused, since they would override harbor's default with an empty value. The string length limit
# exists for the same reason as `config_specs`: values passed on the CLI ride in the agent command
# and the exec request URL.
AGENT_OPTION_NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
MAX_AGENT_OPTION_LENGTH = 1000
AgentOptionName = Annotated[str, Field(max_length=64, pattern=AGENT_OPTION_NAME_PATTERN)]
AgentOptionValue = (
    Annotated[str, Strict(), Field(min_length=1, max_length=MAX_AGENT_OPTION_LENGTH)]
    | Annotated[int, Strict()]
    | Annotated[float, Strict(), Field(allow_inf_nan=False)]
)
# The agent SDK takes the same nested shape as the `AGENT_OPTIONS` env:
# `{"run": {"<name>": value}, "extensions": {"<extension id>": {"<name>": value}}}`.
# Extension ids may contain dots, so they are not joined into flat keys.
# The submission service checks which shape belongs to the runtime.
AgentOptionGroup = dict[str, AgentOptionValue | dict[str, AgentOptionValue]]
AgentOptions = dict[AgentOptionName, AgentOptionValue | AgentOptionGroup]
AGENT_OPTIONS_DESCRIPTION = (
    "Runtime options passed to the agent's harbor adapter, keyed by the option name. Which "
    "names a runtime takes, their types and allowed values come from GET /api/runtimes "
    "(`options`). Options left out run with the adapter's default. Rejected with 422 when the "
    "agent's runtime does not take a name or a value does not fit it."
)


def normalize_tags(values: list[str]) -> list[str]:
    """Normalize tags for storage: trim, lowercase, and join inner whitespace with `-`.

    Keeps the given order, drops duplicates, and drops values that normalize to an empty string.
    """
    tags: list[str] = []
    for value in values:
        tag = "-".join(value.strip().lower().split())
        if tag == "" or tag in tags:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise ValueError(f"a tag takes at most {MAX_TAG_LENGTH} characters: {tag}")
        tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise ValueError(f"a run takes at most {MAX_TAGS} tags")
    return tags


# Every incoming tag goes through this shape, so stored values and filter values cannot diverge.
RunTags = Annotated[list[str], AfterValidator(normalize_tags)]


# This model goes out in the OpenAPI schema, and make gen-types builds the frontend types from it.
class RunCreate(BaseModel):
    """Record of one finished run. Nothing reaches it over HTTP.

    It takes no status; the writer decides it. Tokens, tools and compactions may be empty because
    none is guaranteed per run: tokens come from the job totals, tools and compactions from trial
    artifacts (`TrialCounters`).
    """

    # max_length is the column width in tables/run.py. Past it, sqlite stores the value and
    # Postgres raises DataError (500), so it is cut off here with 422.
    run_id: str = Field(min_length=1, max_length=200)
    run_name: str | None = Field(default=None, max_length=300)
    # Set only on runs that picked a registered Agent; the harbor manifest has no such value.
    agent_id: uuid.UUID | None = None
    agent: str = Field(min_length=1, max_length=200)
    agent_ref: str = Field(min_length=1, max_length=200)
    agent_git_sha: str | None = Field(default=None, max_length=64)
    config: str | None = Field(default=None, max_length=200)
    config_sha: str | None = Field(default=None, max_length=64)
    provider: str | None = Field(default=None, max_length=200)
    model: str = Field(min_length=1, max_length=200)
    benchmark: str = Field(min_length=1, max_length=200)
    subset: str = Field(min_length=1, max_length=200)
    resolved: int = Field(ge=0)
    done: int = Field(ge=0)
    cost_usd: float = Field(ge=0)
    tokens_input: int | None = None
    tokens_output: int | None = None
    tokens_reasoning: int | None = None
    tokens_cached: int | None = None
    tool_calls: int | None = None
    compactions: int | None = None
    run_by: str | None = Field(default=None, max_length=320)
    started_at: datetime
    finished_at: datetime
    # Only gs:// with a bucket and a path below it. Readers take the bucket from this value, so
    # arbitrary strings must be filtered here rather than at read time.
    source_uri: str | None = Field(default=None, max_length=500, pattern=r"^gs://[^/]+/")
    # Batch grouping repeats of the same condition, and its name; the compare screen takes it as a
    # group.
    batch_id: uuid.UUID | None = None
    group_name: str | None = Field(default=None, max_length=200)
    # Tasks the run meant to run, from the job's config.json. Without it, compare holds the Run
    # back.
    task_names: list[str] | None = None
    # Trial name to token and call counts, read by the compare screen's trial metrics.
    trial_metrics: dict[str, dict[str, int]] | None = None

    @field_validator("started_at", "finished_at")
    @classmethod
    def _to_utc_naive(cls, value: datetime) -> datetime:
        """The DB is UTC naive. Passing offset input through would make sqlite store the offset
        string while the Postgres driver refuses it, so one request would end differently per
        environment."""
        if value.tzinfo is None:
            return value
        return value.astimezone(UTC).replace(tzinfo=None)


class RunSelection(BaseModel):
    """Names to turn on for this run, exactly as the agent takes them in `AGENT_SELECTION` (agent
    SDK).

    The five kinds match the fields of the agent's list file.

    `None` and an empty array differ: a missing key turns the whole kind on, an empty array turns
    it all off. Folding them together would make an all-off run look like one that picked nothing.

    Unknown keys are refused to stop typos here. Let through, the name would reach the agent, the
    SDK would stop before the first turn, and the cause would show only in the Job log.
    """

    model_config = ConfigDict(extra="forbid")

    prompts: list[str] | None = None
    skills: list[str] | None = None
    tools: list[str] | None = None
    mcp: list[str] | None = None
    extensions: list[str] | None = None


class RunStart(BaseModel):
    """One run submission from the experiment definition screen.

    No `run_id`: it is the Job name and a label, so it must satisfy DNS-1123, a rule the server
    knows. No `agent` (adapter) or `model_env` (model key) either: the first comes from deployment
    settings, and the server builds the second by decrypting the stored key.

    No separate provider: the model name passed to harbor carries a provider prefix, as in
    `openrouter/google/gemini-…`, and that prefix decides which key to use.

    What to run comes in one of two shapes: a locked task set (`task_set_id`), or a dataset and
    tasks given directly. Both are not taken and cross-checked, because how to settle a mismatched
    pair would differ per request.
    """

    run_name: str | None = Field(default=None, max_length=300)
    # Where to find the model key: the submitter's own key.
    key_source: Literal["user"] = "user"
    # Tags for this run; the compare screen finds Runs and builds groups by them.
    tags: RunTags = Field(default_factory=list)
    # Experiment to put this run in. The chosen Agent must be linked to it and not archived. Several
    # Experiments use one Agent, so the Agent cannot decide this.
    experiment_id: uuid.UUID
    # Which Agent and which version to run; this pair goes into agents[].kwargs of job.yaml.
    agent_id: uuid.UUID
    # The adapter passes this to `git checkout --detach`. git reads a string starting with '-' as an
    # option, and a short sha can match several commits in a repo, so the screen sends the 40
    # characters the GitHub API returned (list_commits in providers/github/repos.py).
    #
    # Runtimes that do not fetch from a repo have no commit axis and do not send this. The table
    # decides which runtimes require it (`RUNTIMES` in `services/runs.py`), so the submission
    # service, which owns the table, checks required and forbidden.
    commit_sha: str | None = Field(default=None, pattern=COMMIT_SHA_PATTERN)
    # Version for runtimes without a repo, passed as `agents[].kwargs.version` to that runtime's
    # install step (`BaseInstalledAgent._version` in harbor 0.25.0 agents/installed/base.py).
    #
    # The pattern is narrow because the string lands in a shell command: harbor appends it as
    # `mini-swe-agent=={version}` to `uv tool install` without quoting (`MiniSweAgent.install` in
    # the same version), so spaces, quotes and semicolons are shut out here.
    agent_version: str | None = Field(default=None, pattern=AGENT_VERSION_PATTERN, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    # Submission pointing at a locked task set. When set, the three below must be empty and the
    # server reads them from the set.
    task_set_id: uuid.UUID | None = None
    dataset: str | None = Field(default=None, min_length=1, max_length=200)
    # Nullable for package-style names that contain a slash; harbor resolves their version
    # differently.
    dataset_version: str | None = Field(default=None, max_length=200)
    # When empty, harbor runs the whole dataset; swebench-verified has 500 tasks.
    task_names: list[str] | None = Field(default=None, min_length=1)
    # The per-run limit is checked here; what is left service-wide depends on other runs, so the
    # service decides that (`run_capacity` in `services/runs.py`).
    n_concurrent_trials: int = Field(ge=1, le=MAX_CONCURRENT_TRIALS)
    # Agent log verbosity, the two values the agent SDK takes. Null means none was chosen and the
    # log env is left out of job.yaml. There is no off value; the service refuses runtimes without
    # this axis.
    agent_log_level: Literal["info", "debug"] | None = None
    # Prompts, skills, tools, MCP servers and extensions to turn on. Null means none was chosen: the
    # selection env is left out of job.yaml and the agent runs with everything in its commit on. As
    # with log verbosity, the service refuses runtimes without this axis.
    harness_selection: RunSelection | None = None
    # Config list each runtime reads its own way. For mini-swe-agent, a `-c` list layered in order
    # on top of `mini.yaml`; a name is looked up in the working directory first, then in the package
    # of the installed version (`get_config_path` in the same version), so `swebench` loads that
    # version's `benchmarks/swebench.yaml`. browsecomp-plus-parity-agent turns `name=value` lines
    # into arguments of the official `main` (`OFFICIAL_OPTIONS` in
    # `harbor/agents/browsecomp_plus_agent.py`). Null means none was chosen and each runs its
    # defaults; the service refuses runtimes without this axis.
    config_specs: list[ConfigSpec] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_CONFIG_SPECS,
        description=(
            "mini-swe-agent and browsecomp-plus-parity-agent runtimes only. For mini-swe-agent, "
            "config specs layered in order on top of the packaged mini.yaml, in mini-swe-agent's "
            "own -c syntax: a packaged config name such as `swebench`, resolved from the installed "
            "version, or `dotted.key=value` such as `agent.step_limit=100`. Needs mini-swe-agent "
            "2.x. Null runs mini.yaml as is. For browsecomp-plus-parity-agent, `name=value` "
            "arguments of the official agent: max_tokens (output token budget for the whole "
            "conversation), max_iterations, k, snippet_max_tokens, temperature, top_p, such as "
            "`max_tokens=60000`. Null runs the official defaults."
        ),
    )
    # Run options passed to the runtime. Null means none was chosen: nothing is added to kwargs, and
    # the agent runs with the harbor adapter's defaults.
    agent_options: AgentOptions | None = Field(
        default=None, min_length=1, description=AGENT_OPTIONS_DESCRIPTION
    )
    # harbor JobConfig's `timeout_multiplier`, applied to the agent, verifier, agent setup and
    # environment build timeouts each task declares (`_resolve_timeout_sec` in harbor 0.25.0
    # trial/trial.py). 0 is refused since it makes the timeout 0 seconds. Infinity is refused too: a
    # stored infinity becomes null in response JSON, reads as an unrecorded run, and cloning would
    # bring it back as 1.0.
    timeout_multiplier: float = Field(
        default=DEFAULT_TIMEOUT_MULTIPLIER,
        gt=0,
        allow_inf_nan=False,
        description=(
            "Multiplier on every timeout each task declares (agent, verifier, agent setup, "
            "environment build). Defaults to 1.0, harbor's own default."
        ),
    )
    # Grading model for datasets whose grading step calls a model
    # (`catalog.VERIFIER_MODEL_DATASETS`). A gateway id called with the studio key; when empty the
    # configured grading model is used (`_verifier_model` in `services/runs.py`). Refused for other
    # datasets.
    verifier_model: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "Model the verifier calls, for datasets whose verifier grades with a model, as an id "
            "from GET /api/studio-models. Null uses the studio's verifier model. Rejected for "
            "datasets that do not grade with a model. Unrelated to the reward-hacking judge."
        ),
    )

    @model_validator(mode="after")
    def _one_shape(self) -> "RunStart":
        """Exactly one of the two shapes; mixed, the requester could not know which one runs."""
        if self.task_set_id is not None:
            if any(
                value is not None for value in (self.dataset, self.dataset_version, self.task_names)
            ):
                raise ValueError(
                    "task_set_id cannot come with dataset, dataset_version, or task_names"
                )
            return self
        if self.dataset is None or self.task_names is None:
            raise ValueError("either task_set_id or both dataset and task_names are required")
        return self


class RunCapacity(BaseModel):
    limit: int
    in_use: int
    available: int


class ModelUsage(BaseModel):
    """Share of one model that actually served the calls. `_apply_model_usage` in
    `services/runs.py` sets the shape and how the totals must agree."""

    # Gateway model name. Null is the share whose serving model is unknown (spans with no model,
    # calls missing from the trace); the screen leaves it out of the model count.
    model: str | None
    tokens_input: int | None
    tokens_output: int | None
    tokens_cached: int | None
    cost_usd: float | None
    # `llm` spans this model served. Null for runs finalized before this field and for shares
    # missing from the trace.
    llm_calls: int | None = None


class ModelSegment(BaseModel):
    """Run of consecutive `llm` calls one model served within a trial. `_trial_model_order` in
    `services/runs.py` sets the shape."""

    # Gateway model name. Null for calls with no serving model recorded.
    model: str | None
    llm_calls: int


class RunSummary(BaseModel):
    """One row of the bench history screen, built directly from the SQLAlchemy Run."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: str
    run_name: str | None
    # benchmark or fork. Leaderboard ranks benchmark runs only, and lists filter by this value.
    kind: RunKind
    # Rollout a fork run runs (`/api/rollouts/{id}`); set only on fork runs.
    rollout_id: uuid.UUID | None
    # Tags on this run; an empty list for untagged runs and runs submitted before this column.
    tags: list[str]
    # Group of repeated Runs launched together; set only on runs submitted as a batch.
    batch_id: uuid.UUID | None
    # Name given to the batch. Every run with a batch_id has one.
    group_name: str | None
    # Run variant holding this run as one repeat, and its Experiment. A fork has its original run's.
    variant_id: uuid.UUID
    experiment_id: uuid.UUID
    agent_id: uuid.UUID | None
    # Name of the registered Agent. Null for unlinked runs, and the screen falls back to agent.
    agent_name: str | None
    # Runtime this run ran on; null for unlinked runs. Screens pick runtime-specific guidance from
    # it, such as the empty trace state.
    agent_runtime: str | None
    agent: str
    agent_ref: str
    agent_git_sha: str | None
    config: str | None
    config_sha: str | None
    provider: str | None
    model: str
    benchmark: str
    subset: str
    # Set only on runs submitted with a locked task set.
    task_set_id: uuid.UUID | None
    # Name of the task set at submission. Deleting the set empties only `task_set_id`; the name
    # stays.
    task_set_name: str | None
    # Trials run side by side at once. Null for manifest history and runs submitted before this
    # column.
    n_concurrent_trials: int | None
    # Sum of per-task rewards at finalization. Set only on runs scored by mean (`mean_scored`),
    # whose Score uses it as the numerator instead of `resolved`; null for other runs and running
    # ones.
    reward_sum: float | None = Field(
        validation_alias=AliasChoices("judged_reward_sum", "reward_sum")
    )
    # Number of tasks the run meant to run, the Score denominator. The names are not in list
    # responses (`RunDetail`), so only the count is here. Null when unknown; the screen falls back
    # to the graded count.
    task_count: int | None
    # Fingerprint of the planned task list, used by the compare screen to pick batches that ran the
    # same tasks. Null when unknown.
    task_digest: str | None
    status: RunStatus
    # Trials that ended in an exception without grading. Above 0, those trials made the run failed,
    # and Compare counts its graded trials. Null for runs not finalized from artifacts.
    ungraded_trials: int | None = None
    resolved: int = Field(validation_alias=AliasChoices("judged_resolved", "resolved"))
    done: int
    cost_usd: float
    tokens_input: int | None
    tokens_output: int | None
    tokens_reasoning: int | None
    tokens_cached: int | None
    tool_calls: int | None
    compactions: int | None
    # Share per serving model; the token sums of the rows equal `tokens_input` and `tokens_output`
    # above. Null for runs finalized before this field and for running runs.
    model_usage: list[ModelUsage] | None = None
    # Whether any trial recorded its LLM call count. Same rule as Compare's Not recorded, so Add
    # group candidates treat the Run as Summary does. False before finalization and for runs
    # finalized before that was recorded.
    llm_calls_recorded: bool = False
    run_by: str | None
    # Cluster the Job ran on; `in-cluster` when it is the cluster the server runs on.
    cluster: str
    # Whether the model key was the submitter's own or a global key registered by an admin.
    key_source: KeySource = KeySource.USER
    started_at: datetime | None
    finished_at: datetime | None
    source_uri: str | None
    created_at: datetime

    # Whether the run is scored by mean reward (`scoring.metric` is mean). For a running run
    # `reward_sum` is still empty, so it cannot tell.
    @computed_field
    @property
    def mean_scored(self) -> bool:
        return self.scoring.metric == "mean"

    # Score settings of this run's dataset. The screen picks the Success rate or Score view by
    # `metric`, and draws bars and labels by range and unit.
    @computed_field
    @property
    def scoring(self) -> ScoreConfig:
        return score_config(self.benchmark)

    # One-line grading method (same value as `DatasetRead.scoring_method`). Carried by the run even
    # when the dataset is not public.
    @computed_field
    @property
    def scoring_method(self) -> str | None:
        return SCORING_METHODS.get(self.benchmark)


class RunDetail(RunSummary):
    """Response for one run: the summary plus values too heavy for the list.

    `task_names` is here because of size: one version reaches 9,644 tasks, and the history list does
    not cap its rows. Its only reader is the rerun prefill, which fetches one run.
    """

    # Tasks this run ran. Null for manifest history and runs submitted before this column.
    task_names: list[str] | None
    # Log verbosity chosen for this run. Left out of the list because only run detail and the clone
    # prefill read it, and both fetch one run.
    agent_log_level: str | None
    # Names this run turned on, left out of the list for the same reason as log verbosity. Null for
    # runs that chose none and runs submitted before this column.
    harness_selection: RunSelection | None
    # Configs passed to the agent (the same field of `RunStart`), left out of the list for the same
    # reason as log verbosity. Null for runs that chose none and runs submitted before this column.
    config_specs: list[str] | None
    # Run options passed to the runtime (the same field of `RunStart`), left out of the list for the
    # same reason as log verbosity. Null for runs that chose none and runs submitted before this
    # column.
    agent_options: dict[str, Any] | None
    # Harbor version that defined option names and types (`HARBOR_VERSION` in `services/runs.py`).
    # Null for runs submitted before this column.
    harbor_version: str | None
    # Timeout multiplier (the same field of `RunStart`). Null for runs submitted before this column
    # and for manifest history.
    timeout_multiplier: float | None
    # Grading model (the same field of `RunStart`). Null for datasets whose grading step calls no
    # model.
    verifier_model: str | None
    # Why the runner pod ended, kept when the run failed before Harbor finished
    # (`keep_runner_failure`), such as `Evicted: <message>`. Null otherwise and on `gke`.
    runner_exit_reason: str | None


class RunBatchAgent(BaseModel):
    """One item of an Agent-axis batch: an Agent and its version.

    The two version fields mean the same as the fields of the same name in `RunStart`. The runtime
    decides which is required, so, as for single runs, the submission service checks each item
    (`_check_agent_version_axis` in `services/runs.py`).
    """

    agent_id: uuid.UUID
    commit_sha: str | None = Field(default=None, pattern=COMMIT_SHA_PATTERN)
    agent_version: str | None = Field(default=None, pattern=AGENT_VERSION_PATTERN, max_length=100)
    # Run options for this Agent (the same field of `RunStart`). Agents differ in runtime and thus
    # in the options they take, so they come per item, like the version.
    agent_options: AgentOptions | None = Field(
        default=None, min_length=1, description=AGENT_OPTIONS_DESCRIPTION
    )
    # Log verbosity and Harness selection for this Agent (the same fields of `RunStart`). Chosen per
    # Agent even when several Agents with these axes go together, so they come per item. An item
    # whose runtime lacks these axes is refused, as for single runs.
    agent_log_level: Literal["info", "debug"] | None = None
    harness_selection: RunSelection | None = None


class RunUpdate(BaseModel):
    """Tag edit from the run detail screen. Replaces the whole list, so an empty list removes every
    tag.

    Tags cannot be omitted, because an empty body would do nothing and still return 200.
    """

    tags: RunTags


class RunBatchStart(RunStart):
    """Submission that creates several Runs with the same settings.

    Validation finishes before any Job starts, then the same settings start `repeats` times. With
    `models`, once per model; with `agents`, once per Agent; with both, once per Agent and model
    pair. Each pair is one Run variant holding the repeats (`RunVariant` in `tables/experiment.py`).
    """

    # Agent of a single-Agent submission. Exactly one of this and `agents` is sent.
    agent_id: uuid.UUID | None = None
    # Agents and versions to vary. A single one goes in `agent_id`, so there are two or more.
    agents: list[RunBatchAgent] | None = Field(default=None, min_length=2)
    # Model of a single-model submission. Exactly one of this and `models` is sent.
    model: str | None = Field(default=None, min_length=1, max_length=200)
    # Models to vary. A single model goes in `model`, so there are two or more.
    # Repeats of the same model are what `repeats` is for.
    models: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None, min_length=2
    )
    repeats: int = Field(ge=1, le=MAX_REPEATS)
    # Name of the batch this submission creates, shown instead of batch_id.
    group_name: str | None = Field(default=None, max_length=200)

    @field_validator("group_name")
    @classmethod
    def _blank_name_is_none(cls, value: str | None) -> str | None:
        """A name of only whitespace counts as no name; kept, it would create a batch with an empty
        name."""
        if value is None:
            return None
        return value.strip() or None

    @property
    def run_models(self) -> list[str]:
        """Models this submission runs; never empty after the check below."""
        return self.models or [self.model or ""]

    @property
    def variants(self) -> int:
        """Runs started per repeat."""
        return len(self.agents or [None]) * len(self.run_models)

    @model_validator(mode="after")
    def _one_model_axis(self) -> "RunBatchStart":
        """Models come in one of two shapes; mixed, the requester could not know which one runs."""
        if (self.model is None) == (self.models is None):
            raise ValueError("exactly one of model and models is required")
        if self.models is not None and len(set(self.models)) != len(self.models):
            # The same model twice would split one compare column into two groups; use repeats.
            raise ValueError("models must not repeat a model; use repeats instead")
        return self

    @model_validator(mode="after")
    def _one_agent_axis(self) -> "RunBatchStart":
        """Agents come in one of two shapes too, and the version comes with its Agent."""
        if (self.agent_id is None) == (self.agents is None):
            raise ValueError("exactly one of agent_id and agents is required")
        if self.agents is None:
            return self
        if (
            self.commit_sha is not None
            or self.agent_version is not None
            or self.agent_options is not None
            or self.agent_log_level is not None
            or self.harness_selection is not None
        ):
            # Version, run options, log verbosity and Harness selection differ per Agent. Taken in
            # one place only, so the outer fields and item fields are never read together.
            raise ValueError(
                "with agents, give commit_sha, agent_version, agent_options, agent_log_level "
                "and harness_selection per agent"
            )
        # The same Agent and version may go together with only options or Harness changed. Harness
        # is a Compare axis, so a different one is a different condition; overlap means both match
        # too.
        picks = [
            (
                agent.agent_id,
                agent.commit_sha,
                agent.agent_version,
                json.dumps(agent.agent_options, sort_keys=True),
                agent.harness_selection and agent.harness_selection.model_dump_json(),
            )
            for agent in self.agents
        ]
        if len(set(picks)) != len(picks):
            # The same version of the same Agent twice would split one compare column into two
            # groups.
            raise ValueError(
                "agents must not repeat an agent, version, options and harness; use repeats instead"
            )
        return self

    @model_validator(mode="after")
    def _within_run_cap(self) -> "RunBatchStart":
        """The Runs one batch creates (items × repeats) stay within the limit.

        The limit applies to this product, not to repeats; checking repeats alone would let more
        items exceed it.
        """
        runs = self.variants * self.repeats
        if runs > MAX_REPEATS:
            raise ValueError(
                f"a batch makes at most {MAX_REPEATS} runs: variants x repeats = {runs}"
            )
        return self

    @model_validator(mode="after")
    def _named_group(self) -> "RunBatchStart":
        """Several Runs require a name; without one the screen has nothing to call the batch."""
        runs = self.variants * self.repeats
        if runs > 1 and self.group_name is None:
            raise ValueError("group_name is required when a batch makes more than one run")
        return self


class RunBatchFailure(BaseModel):
    """Where a batch stopped. Runs after this point were not started."""

    # Repeat it stopped at, counted from 1. With repeats of 2 or more, the same number as `· #k` in
    # the Run name; with repeats of 1, names carry no number (`_repeat_name` in `services/runs.py`).
    index: int
    # Model of that repeat it stopped at; with several models, index alone cannot tell the place.
    model: str
    # Agent and version of that repeat it stopped at. With several Agents the model cannot tell the
    # place, and a batch with two versions of one Agent needs the version too.
    agent_id: uuid.UUID
    commit_sha: str | None
    agent_version: str | None
    # A batch with the same Agent and version under different options or Harness needs these two
    # too.
    agent_options: AgentOptions | None
    harness_selection: RunSelection | None
    code: str
    message: str


class RunBatchResult(BaseModel):
    """Response to one batch submission: the Runs created and where it stopped."""

    # Null for a submission started once, since there is nothing to group.
    batch_id: uuid.UUID | None
    runs: list[RunSummary]
    # Null when everything started; otherwise nothing after `runs` was started.
    failed: RunBatchFailure | None


class RewardHackingCheck(BaseModel):
    outcome: Literal["pass", "fail", "error", "timeout", "not_applicable", "unconfirmed"]
    reason: str
    judge_agent: str = ""
    judge_model: str = ""
    harbor_version: str = ""
    judge_cost_usd: float | None = None


class ProblemResult(BaseModel):
    """Grading result of one task.

    One row comes from three sources: grading from the harbor job totals at source_uri, trials
    missing from the totals from the progress uploaded while running, and cost from the value
    written to the row at finalization, since none of them covers everything (`problem_results` in
    `services/runs.py`).
    """

    # Rows from the totals use names rebuilt from trial names, so tasks whose last segment is over
    # 32 characters are truncated. If `Run.trial_tasks` recorded at finalization has the trial, the
    # full name replaces it (`_with_full_task` in `services/runs.py`).
    task: str
    # Traces are per trial, so opening one from the list needs this name. The totals already hold
    # it, so no more artifacts are read.
    trial_name: str
    raw_reward: float | None = None
    reward_hacking: RewardHackingCheck | None = None
    # Null for ungraded trials. Rows from the job totals always have a value; only rows rebuilt from
    # progress can be empty, for runs without totals or trials a stopped run left out of them
    # (`_as_problem` in `services/runs.py`). Folding to 0 would make a graded 0 and a trial cut off
    # before grading look the same on screen.
    reward: float | None
    resolved: bool
    # Whether it ended in an exception. Null for trials without that record, drawn differently from
    # no exception; folding to False would turn unknown into "ended without exception".
    exception: bool | None
    # Exception type; the job totals' exception block groups trials under this name.
    # Empty for rows from progress.
    exception_type: str | None = None
    # Cost summed over the trial's `llm` spans. The job totals have no per-task value, and the trial
    # `result.json` `agent_result.cost_usd` is null for harnesses that send no `usage_update`. Empty
    # for trials missing from the recorded map, since 0 would read as a free run.
    cost: float | None
    # The trial's share per serving model, from `Run.trial_model_usage` recorded at finalization.
    # Null for runs without that map and trials missing from it.
    model_usage: list[ModelUsage] | None = None
    # The trial's calls in order, grouped where the serving model changed, from
    # `Run.trial_model_order` recorded at finalization. Null for runs without that map and trials
    # missing from it.
    model_order: list[ModelSegment] | None = None
    # The trial's LLM and tool call counts, from `Run.trial_metrics` recorded at finalization. Null
    # for runs without that map and trials where the field is unknown.
    llm_calls: int | None = None
    tool_calls: int | None = None
    # Seconds the trial took from start to end, recorded in `Run.trial_metrics` at finalization from
    # the two timestamps in the trial `result.json`, as is the problem detail's Duration. Null for
    # runs finalized before this field and trials with unknown timestamps.
    duration_seconds: int | None = None


class TrialProgress(BaseModel):
    """One trial of a running run, as published by the progress plugin while the run goes.

    Looks like `ProblemResult` but differs in source and authority: that one is the settled value
    rebuilt from the job totals after the run, this one is display data from harbor hooks while it
    runs, and may be stale.
    """

    task: str
    trial: str
    # `env` | `agent` | `verify` | `done` | `cancelled`. Not narrowed to an enum: if the publisher
    # adds a phase, a narrowed type would turn the whole response into a 502.
    phase: str
    # Key to open this trial's trace; this field exists because it is set even while running. Null
    # for runs the injection did not reach (paths run outside a Job), which means no trace link, not
    # an error.
    trace_id: str | None = None
    # Only finished trials have it; running trials are not graded yet and are null.
    reward: float | None = None
    exception: bool | None = None


class ProgressUsage(BaseModel):
    """Tokens and cost a running run has used so far.

    The sum of two parts: totals of finished trials that harbor added to the job totals, and the
    share of running trials summed from their traces' `llm` spans. They count the same quantity at
    different times and are not split: harbor folds the `usage` the agent reports per call into
    trial totals, while traces keep it per call.

    While running this is a lower bound: calls in flight are not recorded yet, and spans not yet
    uploaded are not visible.

    Null is not folded to 0; a field the adapter left empty differs from 0.
    """

    tokens_input: int | None
    tokens_output: int | None
    tokens_cached: int | None
    cost_usd: float | None


class RunProgress(BaseModel):
    """Progress of one running run: `progress.json` as is, with usage added by the server.

    This response does not settle the run's end or score. The final artifacts hold that authority,
    and `sync_status` in `services/runs.py` writes it.
    """

    updated_at: datetime
    benchmark_started_at: datetime | None = None
    benchmark_finished_at: datetime | None = None
    judge_started_at: datetime | None = None
    judge_finished_at: datetime | None = None
    # Trials this run will run. Those not started are absent from `trials`, so the difference is the
    # waiting count.
    total: int
    trials: list[TrialProgress]
    usage: ProgressUsage
    # Whether the Job pod's plugin rewrote span costs at gateway prices (`priced` in
    # `harbor/spans.py`). For such runs, span sums win over reported values in per-task cost
    # (`_trial_cost` in `services/runs.py`). Progress files older than this field read as false.
    priced_spans: bool = False


class TrialTest(BaseModel):
    """One test the grader ran, from the trial's `verifier/ctrf.json`."""

    name: str
    # Copied from ctrf as is; skipped and pending come too, besides passed and failed.
    status: str
    # Null when the grader left no duration.
    duration_ms: float | None


class EnvironmentImage(BaseModel):
    """Image one trial environment actually pulled. The agent environment and a separate verifier
    environment come separately."""

    # session_id harbor gave the environment; the agent environment's ends in `<trial>__env`.
    session: str
    # Reference the pod started from: the tag the task declared, or the AR reference harbor built.
    image: str | None
    # Pullable manifest digest (`sha256:...`). Null when it could not be read, with the reason in
    # `reason`.
    digest: str | None
    reason: str | None


class AgentRef(BaseModel):
    """Harness version. Forking with a newer harness changes only this and keeps the environment
    layer."""

    # `commit` (repo runtimes), `package` (runtimes that pick a release number), `runner_image`
    # (terminus-2). `Runtime.agent_ref_kind` in `services/runs.py` decides which runtime is which.
    kind: str
    ref: str | None
    reason: str | None


class StartEnvironment(BaseModel):
    """Environment the trial started, used when a fork reopens the same environment.

    From `start-environment.json` the runner leaves in the trial directory
    (`harbor/start_environment.py`). Two layers: `images` are the task images each environment
    pulled, and `agent` is the harness version.

    For trials from before that record, only the harness version is filled from the run record and
    trial result, with `estimated` true. Image digests cannot be known and stay empty, with the
    reason in `reason`.
    """

    estimated: bool
    reason: str | None
    images: list[EnvironmentImage]
    # Null when the version kind is unknown: runs whose Job gave no kind (runs not started through
    # studio), and trials from before the record whose runtime is unknown (Agent deleted, or
    # manifest history).
    agent: AgentRef | None


class PodExit(BaseModel):
    """State of the trial's agent environment pod before it was deleted.

    From `pod-exit.json` the runner leaves in the trial directory
    (`harbor/agents/pod_exit_record.py`). Tells whether a failed agent run was an OOM kill and
    whether exit 137 was an eviction.
    """

    # The pod's `status.phase`; stays `Running` if the node killed only one process.
    phase: str | None
    # The pod's `status.reason`; `Evicted` on eviction.
    reason: str | None
    # Termination reason of the main container; `OOMKilled` if the whole container died of OOM.
    container_reason: str | None
    # The pod's `status.message`. On eviction it holds the reason and limit values, telling its own
    # disk limit apart from node resource pressure. Null for records from before this field.
    message: str | None
    # Processes OOM-killed in the main container's cgroup while the pod was Running; tells whether a
    # Running pod's failure was OOM. Null when unreadable and for records from before this field.
    oom_kills: int | None
    # Why the pod could not be read; the five fields above are empty then.
    error: str | None


class ProblemDetail(BaseModel):
    """Result of one task, from the trial artifacts.

    Looks like `ProblemResult` but has a different source: that one rebuilds every task from the
    one job totals file, this one opens the task's trial directory. Tokens, cost and timestamps are
    not in the totals and exist only here.
    """

    task: str
    trial_name: str
    raw_reward: float | None = None
    reward_hacking: RewardHackingCheck | None = None
    reward: float | None
    resolved: bool
    exception: bool | None
    # Exception type and first line of a trial cut off by an exception. The screen picks the file to
    # show first from these and the reward, so a true/false `exception` is not enough. Both null
    # without an exception.
    exception_type: str | None
    exception_message: str | None
    # Pod exit state of a trial whose agent run failed; the failure cause rules tell OOM from it.
    # Null for other trials and trials without the record.
    pod_exit: PodExit | None
    source: str | None
    model: str | None
    provider: str | None
    # Empty when the adapter does not report it; 0 would read as a free run.
    cost_usd: float | None
    tokens_input: int | None
    tokens_output: int | None
    # Share read from cache; the screen draws the hit rate with `tokens_input` as the denominator.
    tokens_cached: int | None
    started_at: datetime | None
    finished_at: datetime | None
    # Null for trials whose grader left no ctrf: a state, not an error. No default, since an
    # optional schema field would split the client type into null and undefined.
    tests: list[TrialTest] | None


class TrialCounters(BaseModel):
    """Tool call and compaction counts one trial reported, from the trial artifacts.

    Parallel to `JobUsage` but from a different source: that one is what harbor sums into the job
    totals, this one harbor does not sum, so the trial files must be opened. Only tokens and cost
    are summed because `AgentContext` has room for nothing else.

    Empty when the agent does not report it; 0 would make a run that never used a tool.
    """

    tool_calls: int | None
    compactions: int | None


class JobUsage(BaseModel):
    """Tokens and cost one run used, rebuilt from `stats` in the harbor job totals.

    harbor sums the `agent_result` each adapter filled per trial. Fields the adapter left empty are
    skipped in the sum too and stay null, so missing and 0 are kept apart; 0 would read as a free
    run.

    Only the three token fields keep that distinction through storage. `Run.cost_usd` is NOT NULL,
    so writers must fold null to 0, and "used none" becomes the same as "did not say".

    Reasoning tokens and tool call counts are not here: harbor's `AgentContext` has no room for
    them, so they never reach the totals. `TraceUsage` fills the first and `TrialCounters` the
    second.
    """

    tokens_input: int | None
    tokens_output: int | None
    tokens_cached: int | None
    cost_usd: float | None


def add_reported[T: (int, float)](left: T | None, right: T | None) -> T | None:
    """Merge one usage axis: add only reported values, and leave it empty when both sides are empty.

    Folding to 0 would make calls to providers that send no value read as free. Two places build the
    same response (`providers/gcp/span_usage.py` builds the trace totals and `api/runs.py` adds them
    to the progress totals), so the rule is kept in one copy; diverging, a fix to one side would
    leave the sums inconsistent within one response.
    """
    if left is None:
        return right
    if right is None:
        return left
    return left + right


class TraceUsage(BaseModel):
    """Tokens and cost summed from trace spans.

    The same axes as `JobUsage` plus reasoning tokens, because the source differs: that one is the
    totals harbor folded from adapter reports, this one is the spans each provider response left
    per call. For harnesses whose adapter sends no ACP `usage_update`, all four total axes are null,
    and this is the only source for such runs.

    Unreported axes are null; 0 would make unused and unreported the same.
    """

    tokens_input: int | None
    tokens_output: int | None
    tokens_cached: int | None
    tokens_reasoning: int | None
    cost_usd: float | None


class RunLog(BaseModel):
    """One raw text the run left. Stored text is returned whole.

    The job-level `job.log` and a trial's raw artifacts share this shape, so they share this model.

    `source` and `waiting_reason` are set only by a run's log. `source` says where `content` came
    from: `stored` is the `job.log` the runner uploads when Harbor ends, `pod` is the last lines of
    the runner pod's log, read while that file is missing. `waiting_reason` is why the runner pod
    has not started its container yet, such as `ErrImagePull: <message>`; `content` is then empty.
    `runner_output` is what the runner itself printed to stdout and stderr until it began its final
    upload, which `job.log` does not hold. Only a `kubernetes` deployment's runner stores it. A run
    with only that, with neither `job.log` nor a runner Job, has an empty `content` and no `source`.
    `kept` is the last lines of the runner pod's log, which the server kept when the run failed
    with neither file, so they outlast the Job. `exit_reason` comes with them: why the runner's
    container ended, such as `StartError (exit code 128): <message>` for one that never started.
    """

    content: str
    source: Literal["stored", "pod", "kept"] | None = None
    waiting_reason: str | None = None
    runner_output: str | None = None
    exit_reason: str | None = None


class TrialFile(BaseModel):
    """One artifact a trial left.

    `path` is relative to the trial directory. When `text` is false, the file is only listed and
    cannot be opened: the raw read decodes the object as text, so anything else would come out
    broken.
    """

    path: str
    size: int
    text: bool


class ServingTimes(BaseModel):
    """Time the serving side (vLLM) measured for one model call, in seconds.

    `queued` is engine wait, `prefill` and `decode` are those two phases, `first_token` runs from
    request arrival to the first token, and `total` from request arrival to the end. Values missing
    from the serving span are null.
    """

    queued: float | None
    prefill: float | None
    decode: float | None
    first_token: float | None
    total: float | None


class SpanUsage(BaseModel):
    """Tokens and cost of one `llm` span. The two cost parts are spread from
    `usage_raw.cost_details`, and are null, not 0, for providers without that field."""

    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    cache_write_tokens: int | None
    reasoning_tokens: int | None
    cost_usd: float | None
    prompt_cost_usd: float | None
    completion_cost_usd: float | None


class SpanStep(BaseModel):
    """Position of the ATIF step a span came from: the fork point."""

    part: int
    step_id: int


# Edit that changes the point step, in the same shape as the fork spec
# (`studio.models.rollout`).
ForkEdit = Annotated[EditToolResult | EditToolCall, Field(discriminator="type")]


class SpanOrigin(BaseModel):
    """Run and trial where an inherited span was originally recorded."""

    run_id: uuid.UUID
    trial: str


class SpanNode(BaseModel):
    """One span of a trace. Sent as a flat array; the screen builds the tree."""

    span_id: str
    # Each prompt creates a `turn` with no parent, so there are several roots.
    parent_span_id: str | None
    # The stored column is an unconstrained string; as an enum, a fourth kind would fail the whole
    # response with 422.
    kind: str
    name: str
    # Epoch seconds; the screen converts to relative time.
    start: float
    end: float
    ok: bool | None
    error: str | None
    # Shape varies by kind, so not narrowed; narrowing would leave empty fields for whichever kind
    # is drawn.
    input: Any
    output: Any
    # The trace list sends only the start of the raw body, with its full length.
    input_chars: int | None = None
    output_chars: int | None = None
    # A body shorter than the length above was truncated, and the screen offers the full fetch.
    # `error` and `attrs` are truncated without this mark: a truncated `error` keeps a truncation
    # mark in the text, and truncated `attrs` are dropped, emptying `usage` and `tool_call_id`. If
    # the body was truncated too, the full fetch brings them back.
    input_truncated: bool = False
    output_truncated: bool = False
    # Set only for `llm`.
    usage: SpanUsage | None
    tool_call_id: str | None
    # `llm` and `tool` carry the step position. Empty for spans uploaded before this field and for
    # subagent spans, and the screen offers no fork entry from them.
    step: SpanStep | None = None
    # Run and trial of a span the fork trial's trace inherited from the original run and put first.
    # Attached on read, not stored, so it is not in this trace's totals; the full body fetch uses
    # this run and trial.
    inherited_from: SpanOrigin | None = None
    # For an inherited point span, the edit the fork that branched there made to this step. The span
    # is the original record before the edit, so the screen shows the changed call or output with
    # it.
    fork_edits: list[ForkEdit] | None = None
    # Span replaying the fork trial's point step with the values the fork actually used (changed
    # call and its output, changed output, added message). The point step shows as inherited in the
    # fork's record and has no span, so the read builds it from the fork's ATIF. Not stored, so not
    # in this trace's totals.
    fork_point: bool = False
    # Model that actually served the `llm` span's call. Null for spans the plugin did not tag
    # (`parse_served_model` in `providers/gcp/span.py`).
    served_model: str | None = None
    # Provider response id of the call, carried by the `llm` span (agent SDK); the key for finding
    # serving-side records. Null for spans that do not carry it.
    response_id: str | None = None
    # Serving-side timing of the call, attached on read rather than stored. Null for calls without a
    # matched record.
    serving: ServingTimes | None = None
    # Values with no field above, such as llm effort and request origin, tool decisions, skill
    # origin and invocation, MCP server, and subagent kind and result. Null when the trace gives
    # none.
    details: dict[str, Any] | None = None
    # The raw `attrs`, with every key. The fields above pick what the screen always uses; keys a
    # harness adds (such as `finish_reason`, `request_tools`) reach here without changing the API
    # model. Null for spans without it or whose attrs were truncated and unreadable.
    attrs: dict[str, Any] | None = None


class RunlogRecord(BaseModel):
    """One record of the agent run log (`agent/run.jsonl`).

    `span_id` is the record's span id only when that span is in this trace. Empty, or pointing at a
    span outside the trace, it is null and the record is outside any span; records are never
    attached to another span by guessing from time. The original value of a span missing from the
    trace stays in `fields` as `span_id`, as for a `hook.enter` whose process ended inside the hook
    and left no hook span.
    """

    span_id: str | None
    # Epoch seconds.
    ts: float
    level: str
    kind: str
    summary: str
    # Everything except the common fields. Over the limit as JSON, it comes as text keeping only the
    # start and end, with `fields_truncated` true; `fields_chars` is the original length.
    fields: Any
    fields_chars: int
    fields_truncated: bool = False


class TrialRunlog(BaseModel):
    """Run log of one trial, read apart from the trace.

    `records` is null for runtimes that leave no run log or when it could not be read. For runtimes
    that leave one but have no file (runs before logging was on, trials with no artifacts yet), an
    empty list. A trial cut off before opening a session holds only records outside the session.
    `unreadable` means the file could not be read.
    """

    records: list[RunlogRecord] | None
    unreadable: bool = False
    # Records exceeded the limit (`runlog.RECORD_LIMIT`), so only the first ones are included.
    truncated: bool = False


class SpanTrace(BaseModel):
    """Trace one trial left. A `trace_id` of None means the run broke before the session opened;
    not an error, but a value the screen draws as an empty state."""

    trace_id: str | None
    nodes: list[SpanNode]
