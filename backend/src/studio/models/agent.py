from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

# owner/name. Only characters GitHub allows.
REPO_PATTERN = r"^[\w.-]+/[\w.-]+$"

# Also accepts empty: runtimes that need no repo register without one, and `register` in
# `services/agents.py` checks which runtimes need it.
OPTIONAL_REPO_PATTERN = r"^([\w.-]+/[\w.-]+)?$"

# The 40-char sha the GitHub API returns. A short sha can match several commits in a repo.
COMMIT_SHA_PATTERN = r"^[0-9a-f]{40}$"

# Agent name: lowercase letters, digits and `-`, not starting or ending with `-`. Unique across
# all agents (`Agent.name` in `tables/agent.py`).
AGENT_NAME_PATTERN = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
AGENT_NAME_MAX = 50

PARENT_SEGMENT = ".."
PACKAGE_DIR_ESCAPES = "package_dir must stay inside the repository."


def _inside_the_repo(value: str) -> str:
    """Reject `..` segments and a leading `/`, which would point the GitHub contents request and
    the Job's install path outside the repo."""
    if value.startswith("/") or any(part == PARENT_SEGMENT for part in value.split("/")):
        raise ValueError(PACKAGE_DIR_ESCAPES)
    return value


# Runtime for registrations that send none, so forms that do not know this field still work.
# `RUNTIMES` in `services/runs.py` must have a row with this name.
DEFAULT_RUNTIME = "terminus-2"


# These models go into the openapi schema, and make gen-types builds frontend types from it.
class AgentCreate(BaseModel):
    """What the registration form sends. The agent is linked to the Experiment in the path."""

    name: str = Field(pattern=AGENT_NAME_PATTERN, max_length=AGENT_NAME_MAX)
    # What runs this Agent. `RUNTIMES` in `services/runs.py` defines the values, and the
    # registration service, which owns that table, rejects unknown names.
    runtime: str = Field(default=DEFAULT_RUNTIME, min_length=1, max_length=50)
    # Runtimes that need no repo leave these two empty. The table decides which runtimes need
    # one, so empty alone is not rejected.
    repo: str = Field(default="", pattern=OPTIONAL_REPO_PATTERN, max_length=200)
    branch: str = Field(default="", max_length=200)
    # Where the agent package sits in the repo. Empty means the repo root.
    package_dir: str = Field(default="", max_length=200)
    # Entry file to run, relative to `package_dir`; empty means the adapter default. The form
    # fills in that default, but clearing it means the same, so the empty string is accepted.
    entry_file: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    # Free-form labels set by the registrant, shown as chips on the list cards.
    labels: list[Annotated[str, Field(min_length=1, max_length=50)]] = Field(
        default_factory=list, max_length=20
    )

    _package_dir_inside_the_repo = field_validator("package_dir")(_inside_the_repo)


class AgentUpdate(BaseModel):
    """Edits from the Agent info screen. None means unchanged.

    The identity (runtime, repo, branch) is not here; changing it means registering a new Agent.
    """

    name: str | None = Field(default=None, pattern=AGENT_NAME_PATTERN, max_length=AGENT_NAME_MAX)
    # The empty string is the repo root, not "unchanged".
    package_dir: str | None = Field(default=None, max_length=200)
    # Same rule: the empty string resets to the adapter's default entry file.
    entry_file: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    labels: list[Annotated[str, Field(min_length=1, max_length=50)]] | None = Field(
        default=None, max_length=20
    )

    # `None` (unchanged) passes through; only given values go through the registration rule.
    @field_validator("package_dir")
    @classmethod
    def _package_dir_inside_the_repo(cls, value: str | None) -> str | None:
        return None if value is None else _inside_the_repo(value)


class AgentRead(BaseModel):
    """One Agent as drawn in an Experiment's list and detail.

    `experiment_id`, `run_count` and `archived_at` come from the link to that Experiment;
    run_count includes runs that were only submitted.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    experiment_id: UUID
    name: str
    # The run adapter for this Agent. Runtimes that need no repo have the two fields below empty,
    # so the screen tells the kinds apart by this value.
    runtime: str
    repo: str
    branch: str
    package_dir: str
    entry_file: str
    description: str
    labels: list[str]
    # Display name of the registering session user. Filled by the server, so not in AgentCreate.
    creator: str
    # Null for agents created before this field.
    creator_email: str | None = None
    run_count: int
    created_at: datetime
    # Set when the link was archived from this Experiment's list. The screen picks the badge and
    # Restore by it.
    archived_at: datetime | None = None


class AgentLinksCreate(BaseModel):
    agent_ids: list[UUID] = Field(min_length=1)


AgentLinkRefusalReason = Literal["already_added", "archived", "not_found"]


class AgentLinkRefusal(BaseModel):
    agent_id: UUID
    reason: AgentLinkRefusalReason


class AgentLinksRefused(BaseModel):
    """Refusal body for linking several agents: 404 if every refused agent is missing, otherwise
    409 (some are already linked or archived). `detail` has one line per refused agent; refusals
    that cannot point at an agent, such as the 404 for a missing Experiment, have none."""

    code: str
    message: str
    request_id: str | None
    detail: list[AgentLinkRefusal] | None = None


class ExperimentLinkRead(BaseModel):
    """`run_count` counts only that Experiment's benchmark runs, not fork runs."""

    experiment_id: UUID
    experiment_name: str
    run_count: int
    archived_at: datetime | None


class SharedAgentRead(BaseModel):
    """`links` is never empty. Removing a link with runs leaves it archived; removing the last link
    without runs deletes the agent too (`drop_unused_agents`).
    """

    id: UUID
    name: str
    runtime: str
    repo: str
    branch: str
    creator: str
    links: list[ExperimentLinkRead]


class RuntimeOptionRead(BaseModel):
    """One per-run option of a runtime. In the table it is `RuntimeOption` in `services/runs.py`."""

    # The harbor adapter's option name, used as the key in the submission's `agent_options`.
    name: str
    # JSON shape of the value. The form shows a text field or picker for `string`, a number field
    # otherwise.
    type: Literal["string", "integer", "number"]
    # Allowed values. Empty means any value of that type.
    choices: list[str]
    # Range of harness versions that take this option; null means that end is open.
    # The screen filters fields by the picked version.
    since: str | None
    until: str | None
    # Version each choice is first accepted in. Missing values start at `since`.
    value_since: dict[str, str]
    # Taken as a string but only numbers are meaningful. Screen and server check the shape.
    numeric: bool
    # Options that reach the model through LiteLLM in the runner. The screen checks per model
    # with `option-drops` whether they are dropped.
    via_litellm: bool
    # How the version range was checked: `test` is a CLI `--help` test, `source` is upstream source.
    checked_by: Literal["test", "source"]
    # Default set by the harbor adapter. Null means the CLI picks by version and model, so the
    # screen does not know it.
    default: str | None


class RuntimeRead(BaseModel):
    """One selectable runtime and what its value switches on the screen.

    The server sends `RUNTIMES` from `services/runs.py`, so the screen holds no copy that could
    drift. Run wiring is left out because the screen does not branch on it.
    """

    # Key in `RUNTIMES`. Registration sends this string as-is.
    name: str
    # When true, the registration form takes repo and branch and the submit form picks a commit.
    requires_repo: bool
    # When true, the registration form shows the entry file field. Otherwise the repo decides.
    takes_entry_file: bool
    # When true, the submit form shows a version input, the counterpart of the commit picker.
    takes_version: bool
    # When true, runs of this runtime are promised to leave spans, and the empty trace state can
    # suggest collection. `Runtime.collects_trace` documents why some dump transfers stay false.
    collects_trace: bool
    # When true, the submit form shows the log level field and run detail shows that row. In the
    # table it is `Runtime.agent_sdk_env`, the same rule `_check_log_level_axis` rejects by.
    takes_log_level: bool
    # When true, this runtime takes the submission's `config_specs`. In the table it is
    # `Runtime.takes_config_specs`, the same rule `_check_config_specs_axis` rejects by.
    takes_config_specs: bool
    # Options a submission can pick per run. The submit form draws fields from this list, and
    # `_check_agent_options` rejects names outside it. Empty means the runtime takes no options.
    options: list[RuntimeOptionRead]
    # Last version whose option ranges were checked. The screen marks it `(latest)` in the version
    # list and warns that newer versions are unchecked. Null for runtimes without version ranges.
    options_checked_version: str | None
    # When true, an empty version is accepted and the latest at that time is recorded; otherwise
    # `takes_version` makes it required (`SOURCES` in `services/latest_versions.py`).
    resolves_latest_version: bool


class CommitRead(BaseModel):
    """One line of version history. A commit is a version."""

    sha: str
    message: str
    committed_at: datetime


class OptionDropsRequest(BaseModel):
    """Asks which run options LiteLLM drops for the picked models. A screen warning only."""

    # Model names to submit (`provider/model`), resolved as job.yaml would from the user's key.
    models: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        min_length=1, max_length=20
    )
    # Picked run options (the flat shape of `RunStart.agent_options`).
    agent_options: dict[str, Any]


class OptionDropsRead(BaseModel):
    """Option names LiteLLM drops from calls, per model. Empty when nothing is dropped."""

    drops: dict[str, list[str]]
