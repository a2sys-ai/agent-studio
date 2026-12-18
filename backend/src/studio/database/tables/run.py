import enum
import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from studio.core.config import IN_CLUSTER
from studio.database.base import Base
from studio.database.tables.agent import Agent
from studio.database.tables.experiment import RunVariant
from studio.database.tables.task_set import TaskSet


class RunStatus(enum.Enum):
    """Run status. A submission starts as queued; `sync_status` in `services/runs.py` writes
    running, completed and failed, and the stop API writes stopped.

    completed means the run went to the end, not that the benchmark passed. The score is in the
    `resolved` and `done` columns.
    """

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


class RunKind(enum.Enum):
    """Run kind. benchmark runs a set of tasks; fork forks one rollout and runs it as a single task.
    Leaderboard and dashboard totals count benchmark runs only."""

    BENCHMARK = "benchmark"
    FORK = "fork"


def _now() -> datetime:
    # Built in Python instead of server_default=func.now(), because sqlite has no now().
    return datetime.now(UTC).replace(tzinfo=None)


class KeySource(enum.Enum):
    USER = "user"
    GLOBAL = "global"


class Run(Base):
    """One benchmark run per row. Holds summary values for lists and filters; the source is in GCS
    at source_uri."""

    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Harbor's `time__agent__model__bench-subset__hash`, the identifier the outside world sees.
    run_id: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    # Title given by whoever ran it (the manifest's run_name); most runs have none.
    run_name: Mapped[str | None] = mapped_column(String(300), default=None)
    # Free-form tags; the compare screen finds Runs and builds groups by them (`normalize_tags` in
    # `models/run.py`). server_default matches the migration, or autogenerate would drop it.
    tags: Mapped[list[str]] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=list, server_default=text("'[]'")
    )
    # server_default matches the migration.
    kind: Mapped[RunKind] = mapped_column(
        Enum(
            RunKind,
            name="run_kind",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=RunKind.BENCHMARK,
        server_default=RunKind.BENCHMARK.value,
    )
    # The rollout a fork run runs (a row of `rollouts`); set only on fork runs.
    rollout_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None)
    # Group of repeated Runs launched together; set only on runs submitted as a batch.
    # Not a tag, because users can delete tags and the group would vanish with it.
    batch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True, default=None)
    # The Run variant that holds this run as one repeat; it decides the Experiment. Not lazy, for
    # the same reason as `registered`: lists and details return the Experiment too.
    variant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("run_variants.id"), index=True)
    # Always set, so an inner join; with an outer join FOR UPDATE could not lock that side.
    variant: Mapped[RunVariant] = relationship(lazy="joined", innerjoin=True)
    # Name given to the batch, shown instead of batch_id. Every run with a batch has one, since only
    # submissions with repeats of 2 or more record both.
    group_name: Mapped[str | None] = mapped_column(String(200), default=None)
    # Key to the registered Agent; agent and agent_ref cannot reach it, as several Agents may share
    # a repo and branch. Manifest runs are matched by (agent, agent_ref), else left empty.
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("agents.id"), index=True, default=None
    )
    # Screens show the registered name instead of the manifest string. Every run list and detail
    # needs it, so it is not lazy; that would be N+1 per request.
    registered: Mapped[Agent | None] = relationship(lazy="joined")
    agent: Mapped[str] = mapped_column(String(200))
    agent_ref: Mapped[str] = mapped_column(String(200))
    # Version axis of the experiment: the commit, from the manifest's agent_git_sha; may be empty.
    agent_git_sha: Mapped[str | None] = mapped_column(String(64), default=None)
    # Config axis of the experiment: config is the name and config_sha identifies the content,
    # telling apart configs whose content changed under the same name.
    config: Mapped[str | None] = mapped_column(String(200), default=None)
    config_sha: Mapped[str | None] = mapped_column(String(64), default=None)
    # Provider axis of the experiment. The harbor manifest has no such field, so the run runtime
    # fills it.
    provider: Mapped[str | None] = mapped_column(String(200), default=None)
    model: Mapped[str] = mapped_column(String(200))
    benchmark: Mapped[str] = mapped_column(String(200))
    subset: Mapped[str] = mapped_column(String(200))
    # Set only on runs submitted with a locked task set, so the record keeps saying what the run
    # ran. Null for manifest runs and hand-picked tasks.
    task_set_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("task_sets.id"), index=True, default=None
    )
    # Name of the task set at submission. Deleting the set empties only `task_set_id` and keeps the
    # name; the task set filter on the dashboards filters by it.
    task_set_name: Mapped[str | None] = mapped_column(String(200), default=None)
    # Tasks this run ran, expanded even when submitted as a set so they survive later changes to the
    # set. JSON for the same reason as in tables/task_set.py.
    task_names: Mapped[list[str] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trials run side by side at once. Null when not recorded, as in manifest history; 0 would read
    # as a run that ran nothing.
    n_concurrent_trials: Mapped[int | None] = mapped_column(Integer, default=None)
    # Log verbosity chosen for this run. Null means none was chosen and the agent ran with its own
    # setting. `RunStart` in `models/run.py` defines the values.
    agent_log_level: Mapped[str | None] = mapped_column(String(10), default=None)
    # Prompts, skills, tools, MCP servers and extensions this run turned on; null means everything
    # in the commit. `RunSelection` in `models/run.py` defines the shape.
    harness_selection: Mapped[dict[str, list[str]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Configs passed to the agent (such as mini-swe-agent's `-c` list), defined by `RunStart` in
    # `models/run.py`. Null means the runtime's defaults.
    config_specs: Mapped[list[str] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Run options passed to the runtime, keyed by harbor adapter option name; `RunStart` in
    # `models/run.py` defines them. Null means the adapter's defaults.
    agent_options: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Harbor version that defined option names and types (`HARBOR_VERSION` in `services/runs.py`).
    # Adapters may carry an option differently across versions, so Compare shows this too.
    harbor_version: Mapped[str | None] = mapped_column(String(32))
    # Timeout multiplier, defined by `RunStart` in `models/run.py`. Null when not recorded.
    timeout_multiplier: Mapped[float | None] = mapped_column(Float, default=None)
    # Grading model, defined by `RunStart` in `models/run.py`. Null for datasets whose grading step
    # calls no model.
    verifier_model: Mapped[str | None] = mapped_column(String(200), default=None)
    # See the role comment in tables/user.py for the three enum arguments.
    status: Mapped[RunStatus] = mapped_column(
        Enum(
            RunStatus,
            name="run_status",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        ),
    )

    # Counted when the run is finalized.
    resolved: Mapped[int] = mapped_column(Integer)
    done: Mapped[int] = mapped_column(Integer)
    # Sum of per-task rewards, recorded only for datasets whose metric is mean (`SCORE_CONFIGS` in
    # `models/scoring.py`); Score divides it by `done`. A task's highest trial reward counts.
    reward_sum: Mapped[float | None] = mapped_column(Float, default=None)
    cost_usd: Mapped[float] = mapped_column(Float)
    # Not in current harbor output; filled once a run path records them. Tokens are summed over all
    # trials, so bigint: one 830-trial run summed 4,032,468,663 input tokens, past Integer.
    tokens_input: Mapped[int | None] = mapped_column(BigInteger, default=None)
    tokens_output: Mapped[int | None] = mapped_column(BigInteger, default=None)
    tokens_reasoning: Mapped[int | None] = mapped_column(BigInteger, default=None)
    tokens_cached: Mapped[int | None] = mapped_column(BigInteger, default=None)
    tool_calls: Mapped[int | None] = mapped_column(Integer, default=None)
    compactions: Mapped[int | None] = mapped_column(Integer, default=None)
    # Trial name to cost, written at finalization; if empty then, `/results` rebuilds it from spans
    # within a day of the end (`_trial_cost` in `services/runs.py`). Unknown costs get no key.
    trial_costs: Mapped[dict[str, float] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to token and call counts and seconds, written with `trial_costs`. `_trial_metrics`
    # in `services/runs.py` names the fields; unknown fields get no key.
    trial_metrics: Mapped[dict[str, dict[str, int]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trials that ended in an exception without grading, written only when finalizing from
    # artifacts. Null when the Job failed or the run was finalized without artifacts.
    ungraded_trials: Mapped[int | None] = mapped_column(Integer, default=None)
    # Trial name to the reward the grader gave, written with `trial_metrics`. Ungraded trials get no
    # key.
    trial_rewards: Mapped[dict[str, float] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to tool name to call count. Trials without a trace get no key; trials that called
    # no tool get an empty map.
    trial_tool_calls: Mapped[dict[str, dict[str, int]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Tokens and cost per serving model, per trial and for the whole run, written with
    # `trial_costs`. `_apply_model_usage` in `services/runs.py` sets the shape and the totals rule.
    trial_model_usage: Mapped[dict[str, list[dict[str, Any]]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    model_usage: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to the spans where the serving model changed, in call order, written with
    # `trial_tool_calls`. `_trial_model_order` in `services/runs.py` sets the shape.
    trial_model_order: Mapped[dict[str, list[dict[str, Any]]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to its full task name, only for trials whose name cut it short (`_trial_tasks` in
    # `services/runs.py`). Callers fall back to the task derived from the trial name.
    trial_tasks: Mapped[dict[str, str] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to its failure cause, written as each failed trial ends. `_judge_failures` in
    # `services/runs.py` names the fields; trials with a full score get no key.
    trial_causes: Mapped[dict[str, dict[str, str | None]] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Trial name to the rollout id for that trial, registered on the first fork request from it; a
    # fork run writes its own rollout when it ends. Trials never registered have no key.
    trial_rollouts: Mapped[dict[str, str] | None] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=None
    )
    # Normalized to email form. Nullable because some runs lack it in the source manifest.
    run_by: Mapped[str | None] = mapped_column(String(320), default=None)
    # Cluster this row's Job runs on. Set at submission and kept even if account settings change.
    cluster: Mapped[str] = mapped_column(String(200), default=IN_CLUSTER, server_default=IN_CLUSTER)
    # Whether the provider key was the submitter's own or a global key registered by an admin.
    key_source: Mapped[KeySource] = mapped_column(
        Enum(
            KeySource,
            name="run_key_source",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=KeySource.USER,
        server_default=KeySource.USER.value,
    )
    # UTC naive throughout: sqlite drops the tz, so aware values would go silently wrong.
    # Runs submitted but not started have neither; runs still going have no finished_at.
    started_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # When the end-of-run alert was picked up (services/notifications.py). Failures are stamped too,
    # so one outage is not retried every cycle.
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # When the serving side's records were matched to this run's model calls. The matching loop
    # picks rows by this value; stamped even when nothing matched.
    serving_joined_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # `gs://…/runs/<run_id>/`, where run detail reads the original artifacts.
    source_uri: Mapped[str | None] = mapped_column(String(500), default=None)
    # Kept from the runner pod when a `kubernetes` run failed without `job.log` or runner output,
    # before the Job's TTL removes the pod. Both null until something is kept.
    runner_pod_log: Mapped[str | None] = mapped_column(Text, default=None)
    runner_exit_reason: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    @property
    def experiment_id(self) -> uuid.UUID:
        """Experiment this run belongs to, decided by its Run variant."""
        return self.variant.experiment_id

    @property
    def agent_name(self) -> str | None:
        """Display name of the registered Agent. People can edit it, so it differs from the
        manifest's agent."""
        return self.registered.name if self.registered else None

    @property
    def agent_runtime(self) -> str | None:
        """Runtime this run ran on, read from the registered Agent: runtime is part of an Agent's
        identity, so a copied column could only drift. Null without a registered Agent."""
        return self.registered.runtime if self.registered else None

    @property
    def task_count(self) -> int | None:
        """Number of tasks the run meant to run, the Score denominator. Null when that was not
        recorded."""
        return None if self.task_names is None else len(self.task_names)

    @property
    def task_digest(self) -> str | None:
        """Fingerprint of the planned task list, to find runs on the same tasks without loading
        the list."""
        if self.task_names is None:
            return None
        return hashlib.sha256("\n".join(sorted(self.task_names)).encode()).hexdigest()[:16]

    @property
    def llm_calls_recorded(self) -> bool:
        """Whether any trial recorded its LLM call count. False before finalization."""
        return any("llm_calls" in metrics for metrics in (self.trial_metrics or {}).values())


# "Runs with this set" in the task set list. Kept here because only this module knows both tables;
# not a relationship, which would load every run of the set on each read.
TaskSet.run_count = column_property(
    select(func.count(Run.id))
    .where(Run.task_set_id == TaskSet.id)
    .correlate_except(Run)
    .scalar_subquery()
)
