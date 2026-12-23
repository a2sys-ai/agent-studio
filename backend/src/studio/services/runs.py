import asyncio
import codecs
import json
import logging
import re
import socket
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Collection, Iterable
from contextlib import aclosing, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import PurePosixPath
from typing import IO, Any, Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.core.config import get_settings
from studio.core.errors import (
    INTERNAL_ERROR_MESSAGE,
    AppError,
    BadGateway,
    Conflict,
    NotFound,
    Unavailable,
    ValidationFailed,
)
from studio.core.metrics import count_trial_failure, start_trial_failures
from studio.database.base import naive_utcnow
from studio.database.tables import (
    Agent,
    ApiKey,
    ExperimentAgent,
    KeySource,
    Run,
    RunKind,
    RunStatus,
    RunVariant,
    TaskSet,
)
from studio.fork.harnesses.mini_swe_agent import EXTRA_NAMESPACE, EXTRA_OK
from studio.fork.spec import APPEND_USER_MESSAGE, EDIT_TOOL_CALL, EDIT_TOOL_RESULT
from studio.models.agent import COMMIT_SHA_PATTERN
from studio.models.analysis import AnalysisCause
from studio.models.auth import SignedInUser
from studio.models.catalog import VERIFIER_JUDGES
from studio.models.run import (
    MAX_REPEATS,
    AgentRef,
    JobUsage,
    ModelSegment,
    ModelUsage,
    ProblemDetail,
    ProblemResult,
    ProgressUsage,
    RunBatchFailure,
    RunBatchResult,
    RunBatchStart,
    RunCapacity,
    RunLog,
    RunlogRecord,
    RunProgress,
    RunStart,
    RunSummary,
    RunUpdate,
    SpanNode,
    StartEnvironment,
    TraceUsage,
    TrialFile,
    TrialProgress,
    TrialRunlog,
    add_reported,
)
from studio.models.scoring import score_config
from studio.providers.gcp.gcs import GCSDenied, GCSError, GCSNotFound, GCSObject
from studio.providers.gcp.jsonl_trim import trim_lines
from studio.providers.gcp.span import (
    INPUT_PREFIX_SPAN_ID,
    PrefixedInputs,
    SpanError,
    parse_jsonl_row,
    parse_spans,
)
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.github import GitHubClient, GitHubError, GitHubNotFound, resolve_head
from studio.providers.harbor.registry import (
    GITHUB_PREFIX,
    Dataset,
    HarborRegistryClient,
    HarborRegistryError,
    PackageVersionNotFound,
    Task,
    github_repo,
)
from studio.providers.harbor.results import (
    TRIAL_NAME_TASK_CHARS,
    TRIAL_SUFFIX_SEPARATOR,
    HarborResultError,
    estimated_start_environment,
    find_session_id,
    find_trial_name,
    parse_agent_version,
    parse_job_result,
    parse_job_usage,
    parse_mini_swe_agent_cost,
    parse_pod_exit,
    parse_start_environment,
    parse_trial_cost,
    parse_trial_counters,
    parse_trial_result,
    parse_trial_seconds,
    parse_trial_tests,
    parse_trial_tokens,
    trial_names,
    ungraded_errored_trials,
)
from studio.providers.llm.openai_compatible import (
    OFFICIAL_API_HOSTS,
    LlmClient,
    LlmProviderError,
    ModelInfo,
    ModelLimits,
    host_ends_with_a_dot,
    model_host,
    points_at_anthropics_own_api,
    points_at_its_official_api,
    points_at_openrouters_own_api,
)
from studio.providers.llm.openrouter import OpenRouterClient, OpenRouterError
from studio.providers.package_index import PackageIndexClient
from studio.providers.storage import ObjectStore
from studio.services import (
    bench,
    execution_clusters,
    failure_rules,
    latest_versions,
    model_limits,
    run_access,
)
from studio.services.api_keys import decrypt_api_key, find_api_key, list_api_keys
from studio.services.model_limits import BoundLimits, LimitBinding
from studio.services.run_bundle import MAX_TRIALS
from studio.services.runlog import RECORD_LIMIT, parse_runlog_line
from studio.services.scoring import score_metric
from studio.services.task_tomls import (
    HEAD,
    network_restricted_in_house,
    package_tasks_without_image,
    tasks_never_run,
    tasks_without_image,
)

logger = logging.getLogger(__name__)

# How many times finalization asks for span usage and progress, so a single failed attempt does not
# freeze the values empty (`_span_usage`, `_published_progress`).
SETTLE_USAGE_ATTEMPTS = 3
# Token fields `_trial_metrics` takes whole from one source; span totals and `ProblemDetail` use the
# same names.
_TRIAL_TOKENS = ("tokens_input", "tokens_output", "tokens_cached")

# Width of the run_name column; Postgres refuses repeat names past it.
RUN_NAME_LIMIT: int = Run.__table__.c.run_name.type.length

# Runs take tens of minutes and each unfinished row costs a round trip to the cluster and GCS, so no
# need to go more often.
SYNC_SECONDS = 60

# How long to keep judging failures of a finished run; a few cycles is enough.
JUDGE_AFTER_FINISH = timedelta(minutes=5)

# Period during which spans of runs with empty cost are read again; older runs use only the map
# written at finalization.
SPAN_RECHECK_WINDOW = timedelta(days=1)
# Cost re-read for a stopped run is not written until all its spans are up.
# The Job termination grace of 120 seconds (`bench._build_job_request`) plus a margin.
LATE_SPANS_SETTLED = timedelta(minutes=5)

# Start the metric at 0 for every cause that can be judged.
start_trial_failures(list(AnalysisCause))

RUN_NOT_FOUND = "The run could not be found. It may have been deleted; open it again from the list."
ALREADY_FINISHED = "This run has already finished. There is nothing to stop."
VARIANT_NOT_FOUND = (
    "The run could not be found. It may have been deleted; open it again from the list."
)
NOTHING_TO_STOP = "No repeat of this run is running or queued. There is nothing to stop."
REPEATS_FULL = (
    f"This run already has the maximum of {MAX_REPEATS} repeats. Create a new run with Add runs."
)
REPEAT_NOT_REPRODUCIBLE = (
    "This run cannot be submitted again with its recorded settings: {reasons}. "
    "Create a new run with Add runs."
)
UNKNOWN_AGENT = "Could not find the registered agent. Reload the page and choose the agent again."
OVER_CAPACITY = (
    "Not enough capacity for concurrent trials. Up to {available} can start now. "
    "Lower Concurrent trials and submit again."
)
ARCHIVED_AGENT = (
    "This agent is archived in this Experiment. Restore the agent, then submit the run."
)
AGENT_NOT_IN_EXPERIMENT = (
    "This agent is not in this Experiment. Add the agent to the Experiment first."
)
NO_API_KEY = (
    "No API key is registered for this model's provider. Register a key in User Settings, then "
    "submit again."
)
UNKNOWN_PACKAGE_VERSION = (
    "The dataset registry has no {dataset} {version}. Check the version and submit again."
)
TASK_NETWORK_UNKNOWN = (
    "Could not check whether these tasks block the network. Try again in a moment."
)
DATASET_IMAGE_MISSING = (
    "Some selected problems cannot run in this environment: {tasks}. Remove them and submit again."
)
# Task names the refusal lists; the rest are counted as `(+N)`.
IMAGE_MISSING_SHOWN = 5
DATASET_SOURCE_UNKNOWN = (
    "This dataset was not found because the dataset registry could not be read. Try again in a "
    "moment."
)
# Network-restricted tasks open only the host the run model's key points at. Without that address
# there is nothing to open, and every trial of the run would fail calling the model.
MODEL_HOST_MISSING = (
    "These tasks block the network while the agent runs, and the key for this provider has "
    "no model address to add to the network allowlist. Register the key again in Settings "
    "with its Base URL."
)
# Official addresses (anthropic, openai, openrouter) are shared CDN IPs; opening them would reach
# other sites behind those IPs too.
MODEL_HOST_OFFICIAL = (
    "These tasks block the network while the agent runs, and the key for this provider "
    "points to its official API. The official address is shared with other sites, so the "
    "address cannot be added to the network allowlist. For these tasks, use a key registered "
    "with a gateway or a self-hosted endpoint."
)
# A name with a trailing dot does not match a dotless `hostAliases` entry in the task container's
# /etc/hosts lookup.
MODEL_HOST_TRAILING_DOT = (
    "These tasks block the network while the agent runs, and the host name in the key's "
    "Base URL ends with a dot (.), so it cannot be found. Remove the final dot in Settings "
    "and register the key again."
)
MODEL_HOST_UNRESOLVED = (
    "Could not find an IPv4 address for the model host {host}. Try again in a moment."
)
NO_ENDPOINT_FOR_KEY = (
    "This runtime reaches the model through an OpenAI-compatible gateway, so it needs an "
    "address, but the key for this provider has no Base URL. In Settings, register the key "
    "again with an OpenAI-compatible endpoint that serves this model as its Base URL."
)
ANTHROPIC_OWN_API = (
    "This runtime reaches the model through an OpenAI-compatible gateway, and Anthropic's "
    "own API is not OpenAI-compatible. Register the key with an OpenAI-compatible gateway "
    "that serves this model, or choose a model from another provider."
)
UNKNOWN_TASK_SET = (
    "The saved taskset could not be found. Reload the page and choose the taskset again."
)
VERIFIER_MODEL_UNUSED = "This dataset does not grade with a model. Leave the verifier model empty."
VERIFIER_MODEL_INVALID = "Choose the verifier model from the list."
NO_STUDIO_VERIFIER_KEY = (
    "This server has no key or address to call the verifier model, so datasets that grade "
    "with a model cannot be run. Ask an Admin to set VERIFIER_API_KEY and "
    "VERIFIER_BASE_URL."
)
NO_STUDIO_VERIFIER_MODEL = (
    "This server has no verifier model set, so datasets that grade with a model cannot be "
    "run. Ask an Admin to set VERIFIER_MODEL."
)
# Two FKs can break the flush (agents, task_sets), so this does not say which one went away;
# blaming one would send people to fix the one that is fine.
SUBMISSION_TARGET_GONE = (
    "The agent or taskset was deleted while the run was being submitted. Reload the page "
    "and submit again."
)
GCS_UNAVAILABLE = "Could not connect to result storage. Try again in a moment."
# The commit lookup returns 502 with the same message (api/agents.py).
GITHUB_UNAVAILABLE = "Could not connect to GitHub. Try again in a moment."
NO_ARTIFACTS = "This run has no source artifacts."
NO_SUCH_PROBLEM = "This run does not have that problem. Open it again from the Problems list."
NO_SUCH_TRIAL_FILE = "This trial has no readable artifact at {path}"
COMMIT_REQUIRED = "This agent runs code from GitHub. Choose a commit."
COMMIT_NOT_APPLICABLE = (
    "A commit cannot be chosen because this agent does not run code from GitHub. Leave the "
    "commit empty."
)
COMMIT_OFF_BRANCH = (
    "This commit is not on {branch}, the branch this agent is locked to. "
    "Choose a commit from that branch."
)
# compare returns 404 whether the sha or the branch is missing, so both are grouped, as in
# registration checks.
COMMIT_OR_BRANCH_NOT_FOUND = (
    "The commit or the agent's branch could not be found. Check the commit and branch."
)
VERSION_NOT_APPLICABLE = (
    "This agent's runtime does not accept a version. The version comes from the job image. "
    "Leave the version empty."
)
VERSION_REQUIRED = "This agent's runtime installs the chosen version. Choose a version."
LOG_LEVEL_NOT_APPLICABLE = (
    "This agent's runtime does not accept a log level. The agent sets its own logging, so "
    "leave the log level empty."
)
SELECTION_NOT_APPLICABLE = (
    "This agent's runtime does not read the Harness selection. Leave the Harness selection empty."
)
CONFIG_SPECS_NOT_APPLICABLE = (
    "This agent's runtime does not accept config specs. Config specs can only be used with "
    "mini-swe-agent and browsecomp-plus-parity-agent."
)
AGENT_OPTIONS_NOT_APPLICABLE = (
    "The chosen version ({version}) does not accept these options or values: {options}. "
    "Remove the options or choose another version."
)
AGENT_OPTION_INVALID = (
    "The runtime does not accept these option values: {options}. Fix the options and submit again."
)
AGENT_OPTIONS_WITH_CONFIG_SPECS = (
    "Specify cost_limit in either Agent options or config specs, not both."
)
AGENT_OPTIONS_TOO_LONG = (
    "The combined options exceed the agent's limit of {max} characters. "
    "Shorten the options and submit again."
)
# Env that passes run options to agents built on the agent SDK: the submission's `agent_options` as
# JSON without spaces (the SDK reads and checks it again before the first turn).
AGENT_OPTIONS_KEY = "AGENT_OPTIONS"
# Character limit of `AGENT_OPTIONS`. The launcher puts env into the run command sent as the exec
# request URL, so the length is bounded. The counted string is exactly what goes in the env
# (`_options_env`), and the screen's `JSON.stringify` builds the same string.
MAX_AGENT_OPTIONS_ENV_LENGTH = 2000
# Harbor version that defined option names and types. Must match the version the runner image
# installs (`harbor/Dockerfile`); `harbor/test_runtime_table.py` checks it against the installed
# one. Submissions record it in `Run.harbor_version`.
HARBOR_VERSION = "0.25.0"


@dataclass(frozen=True)
class RuntimeOption:
    """One option a runtime takes per run; the submission's `agent_options` uses these names.

    `name` and `type` are the field name and type declared by the harbor adapter's
    `options_model`. Names of our own would make harbor's pre-start check refuse the whole job
    (`BaseAgent.parse_options` in harbor 0.25.0 `agents/base.py`). `type` is the JSON value shape:
    `"string"` for `str`, `"integer"` for `int`, `"number"` for `float`.
    `harbor/test_runtime_table.py` checks that the two sides match.

    `choices` are the values that can be picked. For fields harbor declares as `Literal`, they are
    exactly those values. For fields declared as plain `str`, they are our narrowing, where the
    harness takes fixed values that harbor does not declare. Empty means any value of the type.

    Version range:

    - `since` and `until` bound the harness versions that take the option. Checked at submission
      only for runtimes that pick a release number. An option the version does not take fails at
      start if it is a CLI flag and is silently ignored if it is env.
    - `value_since` is the version each choice was first taken from, as `(value, version)` pairs.
    - `checked_by` is how the range was confirmed. `test` means `harbor/test_option_versions.py`
      checks the CLI `--help` of the versions at both ends for the flag; `source` means it cannot be
      tested that way (hidden flags, per-value versions, `-c` configs, env) and rests only on the
      upstream sources reviewed.

    `numeric` marks options harbor declares as `str` but that mean something only as numbers; the
    submission checks they look numeric and passes them to harbor as text. `via_litellm` marks
    options that reach the model through LiteLLM in the runner; LiteLLM may drop them for some
    models, so the screen warns through `option-drops`.
    """

    name: str
    type: Literal["string", "integer", "number"]
    choices: tuple[str, ...] = ()
    since: str | None = None
    until: str | None = None
    value_since: tuple[tuple[str, str], ...] = ()
    numeric: bool = False
    via_litellm: bool = False
    checked_by: Literal["test", "source"] = "test"
    # Default set by the harbor adapter; left empty, this is the value used, shown as `Default
    # (<value>)`. None for options the adapter leaves for the CLI to decide by version and model.
    default: str | None = None


@dataclass(frozen=True)
class Runtime:
    """One runtime value and what it requires of a single run.

    `agent` is job.yaml's `agents[].name`. An empty string leaves it to the deployment setting
    (`Settings.harbor_agent`): that is the import path of our adapter in the image, so it pairs with
    the value that pins the image rather than with this table. harbor reads a non-empty value one of
    three ways (`AgentFactory.create_agent_from_config` in harbor 0.25.0 agents/factory.py): a value
    starting with `acp:` is an ACP registry short name (this table does not use one), `module:Class`
    is an import path, and anything else is an `AgentName` value; either way it must match exactly.
    A row with an import path needs that file in the Job image (the COPY list in
    `harbor/Dockerfile`), or trials die before starting.

    `requires_repo` says whether the runtime fetches the agent from a repo. If true, registration
    needs (repo, branch) and submission needs a commit. If false, what runs is already inside harbor
    and there is nowhere to take those three.

    `takes_entry_file` says whether registration can pick what to call in that repo. Only runtimes
    where it is true take `entry_file` and send it as `agents[].kwargs.entry_file`. Adapters of
    other runtimes have nothing that reads that argument, and what happens if it is sent differs per
    adapter: adapters with an `options_model` (`agents/pi_package_agent.py` and others) make
    harbor's pre-start check refuse the whole job over an unknown name
    (`AgentFactory.run_preflight`), and adapters without one chain `**kwargs` through their
    constructors and silently swallow it. Either way the registered file never runs, so registration
    and editing filter it, and `harbor/test_runtime_table.py` checks the table against harbor. False
    whenever `requires_repo` is false, since there is no repo to call.

    `reads_agent_index` says whether the runtime's install takes dependencies from a private index.
    Only those rows get index credentials in the run Secret. `requires_repo` cannot stand in for it:
    some runtimes fetch from a repo without using that index, and the credentials would sit unused
    in the Job pod. Credentials are passed only to the task container's `uv sync` exec and mapped to
    uv's names (`_index_env`, `_index_credentials`).

    `takes_version` says whether the version can be picked per run. If true, the submitted version
    string is sent as `agents[].kwargs.version`. Runtimes where it is false have nowhere to take
    that kwarg (`Terminus2Options` in harbor 0.25.0 agents/terminus_2/terminus_2.py), and the Job
    image tag decides the version.

    `model_keys_in_agent_env` says whether model key names go into `agents[].env`. If true, harbor
    moves the names into the task container's exec env. Runtimes where it is false run the agent in
    the Job pod, where harbor also finds keys in the process's os.environ
    (`BaseAgent._resolve_model_connection` in harbor 0.25.0 agents/base.py), so there is no need;
    writing them would export the values into the task shell.

    `calls_model_in_task` says whether the agent calls the model inside the task container. If true,
    tasks with a restricted agent-phase network must open the model host (`_model_host_ips`); if
    false, the model is called from the harbor process in the Job pod and there is no reason to
    widen the task pod's allowance. `model_keys_in_agent_env` cannot stand in for it: `hermes` and
    `openclaw` send keys only through the run Secret, so that is false, but call the model inside
    the task container.

    `model_key_env` and `model_base_url_env` are the names this runtime looks up for the key and
    address when running a gateway model. `model_keys_in_agent_env` decides the channel; these two
    only decide the names. An empty string means there is no such name; rows with `agent_sdk_env`
    true leave both empty, and their key and address travel as the `agent_sdk_env` paragraph says.

    Some rows use conventional names (`OPENAI_*` for `mini-swe-agent`). The key then sits under that
    name in the task container's exec env, so any OpenAI client built in that shell picks up the
    value and address without setup. The task repo's code and tests run in the same shell, so
    unintended calls can spend gateway credits.

    It is not narrowed anyway, because the agent finds the key only under that name:
    `mini-swe-agent` does not pass the key to litellm, which reads the name from env, so renaming it
    would mean the model is never called. Turning `model_keys_in_agent_env` false fails for the same
    reason. This is the price of running this runtime.

    The exposure is no wider for it: the key value was in that env before, and what changed is the
    name, which makes accidental use easier, not theft. Narrowing it would need the gateway to issue
    per-run keys with a budget and lifetime, which this table cannot decide.

    Names differ per runtime because we do not choose them. There are three sources: names the agent
    declares itself (`LLM_*` for `openhands` and `openhands-sdk`, `PI_*` for `pi`), names from
    harbor's provider table (`OPENAI_*` for `mini-swe-agent`, `DEEPSEEK_*` for `deepseek-harness`),
    and litellm's own fallback (`LITELLM_PROXY_*` for `terminus-2`). The first two were confirmed by
    whether `resolve_model_connection` in harbor 0.25.0 `agents/agent_auth_resolution.py` actually
    leaves the name in `env`, and `harbor/test_runtime_table.py` keeps checking it.

    `gateway_model_prefix` is the prefix put in place of the submitted slug for runs that go through
    the gateway (`_model_name`). Neither harbor nor litellm knows user-given gateway names, so a
    name the receiver knows is picked per runtime. `None` sends the submission as is, for rows where
    something else handles the prefix first: the `deepseek-harness` adapter strips it, `pi` passes
    the harbor slug as `--provider`, and the agent SDK takes the provider separately as
    `AGENT_PROVIDER`. An empty string strips the slug and adds no prefix. Rows whose model string
    reaches litellm as is use `GATEWAY_MODEL_PREFIX`.

    `limit_binding` is how the model's window size and output limit are turned into settings this
    runtime's harness reads (`services/model_limits.py`). A harness that cannot find a gateway model
    in its own catalog runs with its own defaults: terminus-2 ran at 1,000,000 and repeated context
    errors 283 times on a model with a 90,112 window. `harbor/test_runtime_table.py` checks that the
    adapter declares the kwargs the binding produces.

    Rows with `None` do not even look up limits, for one of two reasons. `mini-swe-agent` and
    `automationbench-parity-agent` stop on a context error without summarizing, or end by step
    count, so nothing reads limits (`LitellmModel.abort_exceptions` in mini-swe-agent).
    `openhands-sdk` and `deepseek-harness` keep the harness code in the registered repo, which
    decides the names that take limits.

    `span_cost_first` says whether span cost rewritten at gateway prices wins over the agent's
    reported value in this runtime's per-task cost (`_trial_cost`). True only for rows where real
    trials confirmed that spans hold every call. Where false, reported values win even with prices.
    For `terminus-2`, the last call cut off by a timeout is missing from spans, so putting spans
    first would settle the cost too low.

    `model_base_url_suffix` is the end of the address sent as `model_base_url_env`
    (`_base_url_env`). Stored addresses have no `/v1`, and clients differ on whether they expect it
    added or add it themselves. Nothing reads it in rows with an empty address name. The agent SDK's
    `AGENT_BASE_URL` does not read it either: the SDK's contract is closed on addresses ending in
    `/v1`.

    `agent_sdk_env` says whether to send the env defined by the agent SDK: `AGENT_PROVIDER`,
    `AGENT_BASE_URL` when that provider needs an address, `AGENT_TRACE`, the run log destination
    `AGENT_LOG`, and `AGENT_LOG_LEVEL` when the submission picks a verbosity. Runtimes where it is
    false have nothing reading those names, and submissions with a log verbosity are refused
    (`_check_log_level_axis`). `AGENT_CONTEXT_SIZE`, defined by the same SDK, is sent by
    `limit_binding` (`model_limits.AGENT_SDK`).

    Rows with `agent_sdk_env` true leave the key and address names empty and `gateway_model_prefix`
    `None`: the SDK's closed table decides the key name, and `AGENT_BASE_URL` and `AGENT_PROVIDER`
    carry the address and provider, so there is nothing to write here.

    `spans_from_dump` says whether the Job pod's plugin reads agent dumps from this runtime's trial
    artifacts and turns them into spans, and who writes the dump (`harbor/spans.py`). `None` means
    no conversion; any other value converts and puts the load location in the Job pod. Rows with
    `agent_sdk_env` true reach the plugin through `sdk_spans_via_job_pod` in `_prepare` instead,
    which uploads the SDK span file as is rather than converting dumps.

    The dump kind is not a field: the plugin reads only ATIF. Agents that leave no ATIF (dsh, pi,
    prime-agent) have their adapter convert their own records to ATIF after the run
    (`harbor/agents/atif_dump.py`).

    Rows where it is not `None` must have `agent_sdk_env` false. Both paths write to the same place
    under the same trace id, so with both on a run's spans would be doubled and its tokens and cost
    counted twice (`sum_usage` adds every llm span of the trace). harbor leaves ATIF for SDK runs
    too, so the overlap is the default, not a hypothetical, and this field is what separates them.

    `"harbor"` and `"repo"` are told apart because whether the screen can promise spans depends on
    it; `collects_trace` below gives the reason. It is not one boolean with `requires_repo` as a
    stand-in, because the two do not mean the same thing: `pi` fetches from a repo while harbor
    writes its dump.

    `fixed_agent_kwargs` are kwargs passed with the same value on every run of this runtime. Only
    terminus-2 fills it now, turning on one recording option of harbor 0.25.0 `Terminus2` so a fork
    can restore the original conversation. It changes only what is recorded, not how the agent
    behaves.

    - `store_all_messages`: keeps the raw message list exchanged with the model when the run ends.
    ATIF does not keep the model's original response JSON, so without this a fork would rebuild the
    conversation from ATIF and could differ from the strings the model saw. harbor puts this raw
    list in the trial `result.json`; it is as large as the context window, so the progress plugin
    first moves it to `agent/messages.json` (`harbor/agent_messages.py`). Finalization reads every
    trial's `result.json`, so without the move that read would grow by trials times the raw size. -
    `trajectory_config.linear_history` stays off. With it on, the record splits into
    `trajectory.cont-N.json` at each summary, unlike harbor's default and official Terminal-Bench
    runs. A fork restores the conversation after a summary from the summary subagent's record.

    Values keep their types: the receiving constructor reads bool as truthiness, so the text "false"
    would be true. Filled only for rows that take them. Other agents refuse unknown kwargs before
    the job starts when they have an `options_model` and silently drop them otherwise
    (`BaseAgent.parse_options` in harbor 0.25.0). Sending them would keep the job from starting, or
    make job.yaml look like a run with that setting.

    `options` are the options a submission can pick per run. The submission's `agent_options` takes
    only names in this list and refuses others (`_check_agent_options`); dropping them silently
    would let the recorded options differ from those that actually ran. Picked values go into
    `agents[].kwargs` for the harbor adapter. Empty rows are of two kinds: rows whose repo decides
    its options in its own code (rows with `agent_sdk_env` true, deepseek-harness, openhands-sdk),
    and rows whose adapter declares no options. Adding an option is one more line in this list; the
    screen reads it from `GET /api/runtimes` and draws the fields.

    `takes_config_specs` says whether the submission's `config_specs` is taken. Two adapters take
    it: mini-swe-agent reads it as a `-c` list (`harbor/agents/mini_swe_agent_agent.py`), and
    browsecomp-plus-parity-agent as arguments of the official `main` (`official_args` in
    `harbor/agents/browsecomp_plus_agent.py`). As with the kwargs above, other rows would drop it
    silently, so the server refuses it (`_check_config_specs_axis`).
    """

    agent: str
    requires_repo: bool
    reads_agent_index: bool
    takes_entry_file: bool
    takes_version: bool
    span_cost_first: bool
    model_keys_in_agent_env: bool
    calls_model_in_task: bool
    model_key_env: str
    model_base_url_env: str
    gateway_model_prefix: str | None
    model_base_url_suffix: str
    agent_sdk_env: bool
    spans_from_dump: Literal["harbor", "repo"] | None
    fixed_agent_kwargs: dict[str, Any]
    takes_config_specs: bool
    limit_binding: LimitBinding | None
    options: tuple[RuntimeOption, ...]

    @property
    def collects_trace(self) -> bool:
        """Whether the screen can promise that this runtime's runs leave spans.

        Derived, not a field; as a separate field, opening a new path without updating it would
        drift.

        Trying to convert is not the same as promising. For runtimes whose registered repo writes
        the dump (`openhands-sdk`, `deepseek-harness`), the contract asks for that shape but the
        repo is what keeps it. Drawing an empty state that waits for spans on a run that did not
        keep it would mislead, so only rows harbor writes itself are promised.

        Conversion happens even without the promise: spans from repos that keep the contract are
        uploaded and drawn, and this value only decides the message shown when there are no spans.
        """
        return self.agent_sdk_env or self.spans_from_dump == "harbor"

    @property
    def agent_ref_kind(self) -> Literal["commit", "package", "runner_image"]:
        """What decides this runtime's harness version; the runner records the version by this kind.

        Derived, not a field: the two fields above already decide the version axis. Repo rows use
        the commit, rows that pick a release number use the installed package version, and other
        rows run harbor code inside the runner image (`terminus-2`), so the image is the version.
        """
        if self.requires_repo:
            return "commit"
        if self.takes_version:
            return "package"
        return "runner_image"

    @property
    def takes_model_pricing(self) -> bool:
        """Whether to put gateway token prices in the Job pod; for rows where something writes cost
        from them.

        Two readers: for rows that convert dumps to spans, the plugin writes cost per span (`priced`
        in `harbor/spans.py`); for rows with `agent_sdk_env` true, the adapter writes trial cost
        from session totals, since the plugin uploads those spans unchanged.
        """
        return self.spans_from_dump is not None or self.agent_sdk_env


# Model prefix for runs that must be told their destination. User-given slugs are not in litellm's
# provider list, so no destination can be found and the call ends with `LLM Provider NOT provided`
# before any HTTP request. This prefix is the one meaning litellm knows there, "send as is to the
# given OpenAI-compatible address", and harbor's provider table reads it as `openai`
# (`_PROVIDER_ALIASES`).
GATEWAY_MODEL_PREFIX = "litellm_proxy"

# End of the address passed to agents. Registration stores values without it: key validation
# appends `/v1/models` to the stored value (`MODELS_PATH` in `providers/llm/openai_compatible.py`),
# so storing it would make registration fail with 404. OpenAI-compatible clients expect it, so it
# is added on the way out. The stored shape stays, since registration, validation and model listing
# all assume it.
API_BASE_SUFFIX = "/v1"


# Runtime values. Names not in this table cannot be registered (`register` in `services/agents.py`).
# Adding a row needs no migration, which is why `agents.runtime` is a string column
# (database/tables/agent.py).
#
# Agents harbor already ships are still wrapped in our adapter when they run in the task container,
# since the upstream classes have nowhere to stop the agent after a timeout
# (`harbor/agents/halt_on_cancel.py`). `terminus-2`, which runs in the Job pod, is wrapped too, in
# an adapter that carries response ids.
RUNTIMES: dict[str, Runtime] = {
    # Our adapter extends harbor's `Pi` and puts the registered repo on as a pi package. Nothing
    # picks what to run: pi reads the assembly from `package.json` and conventional directories.
    #
    # harbor writes the dump: upstream `Pi.run` tees the output of `pi --print --mode json` to
    # `agent/pi.txt`, and our adapter does not override that command.
    #
    # The key and address names are declared by the adapter (`MODEL_CONNECTION` in
    # `pi_package_agent.py`). pi does not take the address from env, so the adapter writes
    # `models.json` with it.
    "pi": Runtime(
        agent="agents.pi_package_agent:PiPackageAgent",
        requires_repo=True,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="PI_API_KEY",
        model_base_url_env="PI_BASE_URL",
        gateway_model_prefix=None,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.MODELS_JSON,
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("off", "minimal", "low", "medium", "high", "xhigh", "max"),
                since="0.9.0",
                value_since=(("xhigh", "0.14.0"), ("max", "0.80.6")),
            ),
            RuntimeOption("max_turns", "integer", since="0.35.0", checked_by="source"),
        ),
    ),
    # Our adapter extends harbor's `OpenHandsSDK` and runs the registered repo instead of its fixed
    # venv and runner. Token reading is as upstream.
    "openhands-sdk": Runtime(
        agent="agents.openhands_sdk_agent:OpenHandsSdkAgent",
        requires_repo=True,
        reads_agent_index=False,
        takes_entry_file=True,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="LLM_API_KEY",
        model_base_url_env="LLM_BASE_URL",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="repo",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=None,
        options=(),
    ),
    # Our adapter installs the registered repo with `uv sync` and passes the instruction to its
    # entry point. The entry point contract matches the agent SDK, so it takes `entry_file` as is.
    #
    # The repo writes the dump: writing `RunResult.events` to the path in `AGENT_EVENTS` is one of
    # the three things that adapter asks of the repo, and runs of repos that do not get zero spans.
    "deepseek-harness": Runtime(
        agent="agents.deepseek_harness_agent:DeepseekHarnessAgent",
        requires_repo=True,
        reads_agent_index=False,
        takes_entry_file=True,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="DEEPSEEK_API_KEY",
        model_base_url_env="DEEPSEEK_BASE_URL",
        gateway_model_prefix=None,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="repo",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=None,
        options=(),
    ),
    # Any ACP (Agent Client Protocol) agent in a registered Python repo. Our adapter extends
    # harbor's `AcpAgent`, uploads the repo, installs it with `uv sync` and launches its entry
    # point as the ACP agent (`harbor/agents/acp_repo_agent.py`). The repo format is in
    # `docs/acp-agent-repo.md`.
    #
    # harbor writes the dump: upstream `AcpAgent` converts the ACP session updates to ATIF, so any
    # agent that reports its messages and tool calls over ACP leaves spans.
    #
    # The key and address names are declared by the adapter (`MODEL_CONNECTION`), and the model id
    # goes as `AGENT_MODEL`, so the prefix is left to the adapter. The repo picks its options and
    # limits in its own code, so none are taken here.
    "acp": Runtime(
        agent="agents.acp_repo_agent:AcpRepoAgent",
        requires_repo=True,
        reads_agent_index=False,
        takes_entry_file=True,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="AGENT_API_KEY",
        model_base_url_env="AGENT_BASE_URL",
        gateway_model_prefix=None,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=None,
        options=(),
    ),
    # harbor 0.25.0's `MiniSweAgent` plus stopping after a timeout
    # (`harbor/agents/mini_swe_agent_agent.py`). Installed in the task container with `uv tool
    # install`, so the version can be picked per run. The adapter declares the model class as
    # litellm-based, so harbor puts the key into the exec env under the provider table's name
    # (`MiniSweAgent.resolve_model_connection_config`).
    #
    # The key name is not `MSWEA_API_KEY`, which that class declares: mini-swe-agent's
    # `LitellmModel._query` does not pass the key, litellm finds it by provider name, and nothing in
    # that package reads `MSWEA_API_KEY`. So it is sent under the name of the provider the prefix
    # points at.
    "mini-swe-agent": Runtime(
        agent="agents.mini_swe_agent_agent:MiniSweAgentAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="OPENAI_API_KEY",
        model_base_url_env="OPENAI_BASE_URL",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=True,
        limit_binding=None,
        options=(
            # Passed as `-c model.model_kwargs`, available since 2.0.0, which added `-c key=value`.
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("low", "medium", "high"),
                since="2.0.0",
                checked_by="source",
            ),
            RuntimeOption("cost_limit", "string", since="1.1.0", numeric=True, default="0"),
        ),
    ),
    # harbor 0.25.0's `OpenHands` plus stopping after a timeout and correcting tool result success
    # (`harbor/agents/openhands_agent.py`). Installed in the task container with `uv pip install
    # openhands-ai`, so the version can be picked per run. Upstream maps the key names
    # (`MODEL_CONNECTION` in `agents/installed/openhands.py`). `RUNTIME=local`, so no Docker is
    # needed.
    "openhands": Runtime(
        agent="agents.openhands_agent:OpenHandsAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="LLM_API_KEY",
        model_base_url_env="LLM_BASE_URL",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.OPENHANDS,
        # Goes as env (`LLM_*`). Up to 1.6.0, since from 1.7.0 there is no `openhands.core.main`,
        # which harbor 0.25.0 calls.
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("none", "low", "medium", "high"),
                since="0.21.0",
                until="1.6.0",
                checked_by="source",
            ),
            RuntimeOption(
                "temperature",
                "string",
                since="0.9.0",
                until="1.6.0",
                numeric=True,
                checked_by="source",
            ),
            RuntimeOption(
                "top_p", "string", since="0.9.0", until="1.6.0", numeric=True, checked_by="source"
            ),
            RuntimeOption(
                "max_iterations", "integer", since="0.9.0", until="1.6.0", checked_by="source"
            ),
            RuntimeOption(
                "max_budget_per_task",
                "string",
                since="0.9.0",
                until="1.6.0",
                numeric=True,
                checked_by="source",
            ),
        ),
    ),
    # harbor 0.25.0's `Terminus2` plus model response ids on agent steps and gateway key names
    # (`harbor/agents/terminus_2_agent.py`, `Terminus2WithResponseIds` as in fork). It has no
    # install step and runs in the harbor process of the Job pod, so both its version and its key
    # path differ from the rows above.
    #
    # The two names are litellm's own fallback (`_get_openai_compatible_provider_info` in
    # `llms/litellm_proxy/chat/transformation.py`). They are in neither upstream
    # `MODEL_CONNECTION`'s candidates nor harbor's provider table, so the adapter adds them in front
    # of the candidates, and harbor picks the values from `agents[].env` and the Job pod process's
    # os.environ for the litellm call (`litellm_credential_kwargs` and `litellm_api_base` in harbor
    # 0.25.0 `Terminus2.__init__`). It runs in the Job pod and finds them in os.environ, so they go
    # only through the run Secret, as `model_keys_in_agent_env` being false also says.
    "terminus-2": Runtime(
        agent="agents.terminus_2_agent:Terminus2Agent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=False,
        calls_model_in_task=False,
        model_key_env="LITELLM_PROXY_API_KEY",
        model_base_url_env="LITELLM_PROXY_API_BASE",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={"store_all_messages": True},
        takes_config_specs=False,
        limit_binding=model_limits.TERMINUS_2,
        # An agent inside harbor, so its version is harbor's. The first two go through LiteLLM in
        # the runner.
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("none", "minimal", "low", "medium", "high", "xhigh", "max", "default"),
                via_litellm=True,
            ),
            RuntimeOption("temperature", "number", via_litellm=True),
            RuntimeOption("max_turns", "integer"),
        ),
    ),
    # Agent porting the tool loop of the official AutomationBench harness (auto-bench). Public
    # scores were measured with this harness, so runs to compare against them use this row. Grading
    # is done by the task's verifier, not this harness. The file is copied byte for byte from
    # upstream harbor's `adapters/automationbench/automationbench_parity_agent.py`
    # (`harbor/agents/automationbench_parity_agent.py`); changes go in its subclass
    # (`harbor/agents/automationbench_agent.py`), which now adds cache creation tokens, the tool
    # names sent per call and the received response id to each step.
    #
    # Like terminus-2, it calls the model with litellm in the Job pod's harbor process and runs only
    # the tools in the task container through `automationbench_cli`, so the key and address paths
    # match the row above. The agent passes the key as an argument only for openai, anthropic and
    # gemini prefixes and leaves the rest to litellm's env lookup (`_credential_kwargs` in that
    # file). It has no `MODEL_CONNECTION` either.
    #
    # The official settings (the `api` tool set, at most 50 steps) are the defaults, so nothing is
    # sent. It runs only on AutomationBench, whose tasks contain that CLI; with another dataset,
    # trials end unable to read the tool list.
    #
    # `span_cost_first` is true. This agent computes cost only from litellm's price table
    # (`_compute_cost_usd` in that file; outside the table only `gpt-5-mini` falls back to a fixed
    # price). Gateway slugs missing from that table come back empty, and with it false the run total
    # would settle at $0.00. A local trial confirmed that spans hold every call: the span token sums
    # matched the reported values. There is one span per step of the ATIF the agent writes.
    #
    # Unlike terminus-2, cost does not settle without the cut-off call's share. This agent writes
    # the trajectory once at the end of `run()` (`_write_run_artifacts`), so a trial cut off by a
    # timeout has no spans at all, and with no reported value it has no cost key. When the reported
    # run cost is 0 (the slug is not in litellm's price table), the run total is the sum of the
    # other trials (`_apply_trial_costs`). When the slug is in the table, the agent reports cost at
    # the table's prices, and a run with cut-off trials keeps that reported value, which differs
    # from the per-task sum.
    "automationbench-parity-agent": Runtime(
        agent="agents.automationbench_agent:AutomationBenchAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=False,
        span_cost_first=True,
        model_keys_in_agent_env=False,
        calls_model_in_task=False,
        model_key_env="LITELLM_PROXY_API_KEY",
        model_base_url_env="LITELLM_PROXY_API_BASE",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=None,
        options=(),
    ),
    # Runs the official BrowseComp-Plus agent (`glm_zai_client.py` of texttron/BrowseComp-Plus) as
    # is in the task container (`harbor/agents/browsecomp_plus_agent.py`), to measure models under
    # the `browsecomp-plus` dataset's official conditions (one `search` tool). The official client
    # is the OpenAI SDK, so key and address go under `OPENAI_*` names. These tasks block the
    # agent-phase network and open only the model host. The version is the one imported official
    # commit, so it is not picked.
    #
    # Whether spans hold every call has not been checked with a real trial yet, so reported values
    # win.
    "browsecomp-plus-parity-agent": Runtime(
        agent="agents.browsecomp_plus_agent:BrowseCompPlusAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=False,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="OPENAI_API_KEY",
        model_base_url_env="OPENAI_BASE_URL",
        gateway_model_prefix=GATEWAY_MODEL_PREFIX,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=True,
        limit_binding=None,
        options=(),
    ),
    # harbor 0.25.0's `ClaudeCode` plus stopping after a timeout
    # (`harbor/agents/claude_code_agent.py`). Installed in the task container with `npm install -g
    # @anthropic-ai/claude-code@<version>`. `MODEL_CONNECTION` declares `ANTHROPIC_API_KEY` and
    # `ANTHROPIC_BASE_URL`.
    #
    # Model strings litellm cannot resolve to a provider go whole into `ANTHROPIC_MODEL`
    # (`_resolved_model_name` in that class), so the slug is stripped. The address gets no `/v1`:
    # the Anthropic SDK appends `/v1/messages` to the base itself.
    "claude-code": Runtime(
        agent="agents.claude_code_agent:ClaudeCodeAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=True,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="ANTHROPIC_API_KEY",
        model_base_url_env="ANTHROPIC_BASE_URL",
        gateway_model_prefix="",
        model_base_url_suffix="",
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.CLAUDE_CODE,
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("low", "medium", "high", "xhigh", "max"),
                since="2.1.38",
                value_since=(("xhigh", "2.1.111"),),
            ),
            # A hidden flag, so not in `--help`.
            RuntimeOption("max_turns", "integer", since="0.2.46", checked_by="source"),
            RuntimeOption("max_budget_usd", "string", since="2.0.30", numeric=True),
            # Goes as the `MAX_THINKING_TOKENS` env.
            RuntimeOption("max_thinking_tokens", "integer", since="0.2.47", checked_by="source"),
            RuntimeOption("fallback_model", "string", since="1.0.28"),
            RuntimeOption("append_system_prompt", "string", since="0.2.117"),
            RuntimeOption("allowed_tools", "string", since="0.2.9"),
            RuntimeOption("disallowed_tools", "string", since="0.2.83"),
        ),
    ),
    # harbor 0.25.0's `Codex`, installed in the task container with `npm install -g
    # @openai/codex@<version>`. `MODEL_CONNECTION` declares `default_provider="openai"` with the key
    # and address as `OPENAI_API_KEY` and `OPENAI_BASE_URL`.
    #
    # The prefix is not changed. Upstream passes model strings litellm cannot resolve whole to
    # `--model`, slug included (`Codex._resolved_model_name`), so our adapter strips just the slug
    # (`harbor/agents/codex_agent.py`). The adapter writes the key and address from the values
    # harbor resolved, so `harbor/test_runtime_table.py` treats this row as `READS_RESOLVED_VALUES`.
    "codex": Runtime(
        agent="agents.codex_agent:CodexAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=True,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="OPENAI_API_KEY",
        model_base_url_env="OPENAI_BASE_URL",
        gateway_model_prefix=None,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.CODEX,
        # Both go as `-c` settings.
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
                since="0.2.0",
                value_since=(
                    ("minimal", "0.23.0"),
                    ("none", "0.58.0"),
                    ("xhigh", "0.59.0"),
                    ("max", "0.143.0"),
                ),
                checked_by="source",
            ),
            RuntimeOption(
                "reasoning_summary",
                "string",
                ("auto", "concise", "detailed", "none"),
                since="0.2.0",
                checked_by="source",
            ),
        ),
    ),
    # harbor 0.25.0's `Hermes`, installed by the install script with `--branch <version>`.
    #
    # harbor picks the key from `agents[].env` and the Job pod process's `os.environ` and moves it
    # into the exec env (`MODEL_CONNECTION`, `run` in that class). Our adapter reads the address
    # from the Job pod's `os.environ`, so, as for `terminus-2`, key and address go only through the
    # run Secret. The model prefix becomes `openai`: that row of `_NATIVE_PROVIDERS` sets the key
    # name to `OPENAI_API_KEY`, and with that prefix the address goes as `OPENAI_BASE_URL`.
    #
    # Upstream as is gets stuck in two places, so our adapter is used
    # (`harbor/agents/hermes_agent.py`): the install script always comes from `main` and cannot
    # install a release tag, and current hermes does not choose its destination by
    # `OPENAI_BASE_URL`.
    "hermes": Runtime(
        agent="agents.hermes_agent:HermesAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=True,
        model_keys_in_agent_env=False,
        calls_model_in_task=True,
        model_key_env="OPENAI_API_KEY",
        model_base_url_env="OPENAI_BASE_URL",
        gateway_model_prefix="openai",
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.HERMES,
        options=(
            RuntimeOption("max_turns", "integer", since="0.7.0"),
            RuntimeOption("toolsets", "string", since="0.2.0"),
        ),
    ),
    # harbor 0.25.0's `OpenClaw`, installed in the task container with `npm install -g
    # openclaw@<version>`.
    #
    # A model prefix outside `_SUPPORTED_PROVIDERS` (`anthropic`, `nvidia`, `openai`, `openrouter`)
    # raises `ValueError` before start, so it becomes `openai`. Key and address are looked up as
    # `OPENAI_API_KEY` and `OPENAI_BASE_URL` (`_provider_env_keys`). harbor looks for both names in
    # `agents[].env` and the Job pod's `os.environ` (`BaseAgent._env_sources`), so they go the same
    # way as for `hermes` (the run Secret).
    #
    # Upstream assumes the config file is visible at the task container's `/logs/agent`; on GKE,
    # which does not mount logs, the file is missing and the run ends before starting. Our adapter
    # uploads that file (`harbor/agents/openclaw_agent.py`).
    "openclaw": Runtime(
        agent="agents.openclaw_agent:OpenClawAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=True,
        model_keys_in_agent_env=False,
        calls_model_in_task=True,
        model_key_env="OPENAI_API_KEY",
        model_base_url_env="OPENAI_BASE_URL",
        gateway_model_prefix="openai",
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.OPENCLAW,
        options=(
            RuntimeOption(
                "reasoning_effort",
                "string",
                ("off", "minimal", "low", "medium", "high", "xhigh", "adaptive", "max", "ultra"),
                since="2026.1.5",
                value_since=(
                    ("xhigh", "2026.1.12"),
                    ("adaptive", "2026.3.1"),
                    ("max", "2026.4.20"),
                    ("ultra", "2026.7.1"),
                ),
            ),
        ),
    ),
    # Starts prime-agent (the TS edition) in ACP mode. harbor has no adapter, so ours picks the
    # release tarball by version (`harbor/agents/prime_agent.py`) and declares the key and address
    # names. ACP mode is the only path that waits for subagents (`rlm.spawn`) to finish.
    #
    # Spans come from prime-agent's session files: the adapter converts them to ATIF
    # (`from_prime_agent` in `harbor/agents/atif_dump.py`), subagent sessions included, and the Job
    # pod's plugin reads that ATIF. The adapter reports per-task cost summed from the same session
    # files as `agent_result.cost_usd`, already at gateway prices, so span sums do not come first.
    "prime-agent": Runtime(
        agent="agents.prime_agent:PrimeAgent",
        requires_repo=False,
        reads_agent_index=False,
        takes_entry_file=False,
        takes_version=True,
        span_cost_first=False,
        model_keys_in_agent_env=True,
        calls_model_in_task=True,
        model_key_env="PRIME_AGENT_API_KEY",
        model_base_url_env="PRIME_AGENT_BASE_URL",
        gateway_model_prefix=None,
        model_base_url_suffix=API_BASE_SUFFIX,
        agent_sdk_env=False,
        spans_from_dump="harbor",
        fixed_agent_kwargs={},
        takes_config_specs=False,
        limit_binding=model_limits.MODELS_JSON,
        options=(),
    ),
}

# Latest version whose option ranges were confirmed, per runtime. Raised when the periodic check
# (`harbor/test_option_versions.py --latest` in `option-versions.yaml`) confirms a new version.
# Newer versions are not refused; the screen uses this for the `(latest)` mark in the version list
# and the notice on unconfirmed versions.
OPTIONS_CHECKED_VERSIONS: dict[str, str] = {
    "claude-code": "2.1.111",
    "codex": "0.171.0",
    "openhands": "1.11.0",
    "mini-swe-agent": "2.4.6",
    "hermes": "0.23.3",
    "openclaw": "2026.11.3",
    "pi": "0.80.6",
}

# When a run ends, the jobs directory bench uploaded sits whole under source_uri. The name is taken
# from the uploader rather than written again here; with a copy, changing one side would show only
# as a 404. The job name is the run_id (bench._job_config), so it is built without listing.
JOBS_DIR = PurePosixPath(bench.JOBS_DIR).name
RESULT_FILE = "result.json"
LOG_FILE = "job.log"
# The runner's own stdout and stderr up to its final upload, beside the job directory rather than
# in it. The writer is `RUNNER_OUTPUT_FILE` in `harbor/entrypoint.sh`, only under `kubernetes`,
# with no import path linking them; a mismatch shows only as a Raw log without the runner's lines.
RUNNER_OUTPUT_FILE = "runner-output.log"
# Object the progress plugin uploads while running. The writer is `PROGRESS_FILE` in
# `harbor/plugins/progress.py`, with no import path linking them; a mismatch shows only as a 404
# here.
PROGRESS_FILE = "progress.json"

# Location under the trial directory.
CTRF_FILE = "verifier/ctrf.json"
# Start environment record the runner leaves. The writer is `FILE_NAME` in
# `harbor/start_environment.py`, with no import path linking them; a mismatch makes every trial
# read as one from before the record.
START_ENVIRONMENT_FILE = "start-environment.json"
# Exit state the runner leaves before deleting the pod. The writer is `FILE_NAME` in
# `harbor/agents/pod_exit_record.py`, with no import path linking them; a mismatch makes every
# failed agent run read as a trial without the record, so OOM never gets `memory_exhausted`.
POD_EXIT_FILE = "pod-exit.json"
AGENT_DIR = "agent"
ACP_SUMMARY_FILE = f"{AGENT_DIR}/acp-summary.json"
TRAJECTORY_FILE = f"{AGENT_DIR}/trajectory.json"
# Agent SDK run log. The agent writes to `bench.AGENT_LOG_PATH`, and harbor collects `/logs/agent/`
# into the trial's `agent/`. The trial log view in Trace reads it here.
RUNLOG_FILE = f"{AGENT_DIR}/run.jsonl"
# Record file mini-swe-agent leaves; `MiniSweAgent` in harbor 0.25.0
# `agents/installed/mini_swe_agent.py` writes it under this name.
MINI_SWE_AGENT_TRAJECTORY_FILE = f"{AGENT_DIR}/mini-swe-agent.trajectory.json"
# Record files opened at once. One file reached 15.7MiB, and unbounded, finalizing 190 trials at
# once went past the pod's memory (512Mi).
TRAJECTORY_READS = 4
# Trial result files opened at once by finalization and failure judgment. Reading an 830-trial run
# all at once made nearly every finalization fail with `GCSError`. Locally, the same 830 took 1.9
# seconds 16 at a time and 7.8 seconds all at once, close to the 10-second client timeout.
TRIAL_RESULT_READS = 16

# Extensions opened as raw text. `GCSClient.read_text` decodes the body as text, so anything else
# comes out broken. Not decided by contentType: `trial.log` and `agent/acp-events.jsonl` were
# observed uploaded as `application/octet-stream`.
TEXT_SUFFIXES = frozenset({".json", ".jsonl", ".log", ".sh", ".txt"})

# Runs in these states have nothing more to recover; neither artifacts nor the Job can reverse them.
TERMINAL = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.STOPPED)
UNFINISHED = (RunStatus.QUEUED, RunStatus.RUNNING)


class EndpointNotOpenAiCompatible(ValidationFailed):
    """A destination this runtime cannot talk to, even with the address filled in.

    Kept apart from `KeyEndpointMissing` because the fix differs: that one says to fill in the Base
    URL, and here following that advice is wrong. The settings screen's Base URL placeholder is the
    provider's official address, so just asking to fill it would lead straight back here.
    """

    code = "endpoint_not_openai_compatible"


class KeyEndpointMissing(ValidationFailed):
    """The registered key has no address, so this runtime cannot submit with it.

    Kept apart from `validation_failed` because the screen drops the server message and picks its
    own by status code and code (`ExperimentFormPage` in `frontend`). Under the same code it would
    share the message for a missing key, and a user who already registered the key would be told to
    check whether the key exists. The fix is that key's Base URL field.
    """

    code = "key_endpoint_missing"


class ModelHostNotOpenable(ValidationFailed):
    """The host the key points at cannot be opened in network-restricted tasks (`_model_host_ips`).

    Kept apart from `validation_failed` for the same reason as `KeyEndpointMissing`: the fix is the
    key's address, not whether a key exists, and the run must use a key for a gateway or a
    self-hosted endpoint.
    """

    code = "model_host_not_openable"


class OverCapacity(ValidationFailed):
    """Service-wide concurrent trial slots fall short of the number requested.

    Kept apart from `validation_failed` for the same reason as `KeyEndpointMissing`: the fix is the
    Concurrent trials value, not the key.
    """

    code = "over_capacity"


# Characters that cannot stay when a provider name becomes an env var name; PROVIDER_PATTERN in
# models/api_key.py allows '.' and '-'.
_NOT_IN_ENV_NAME = re.compile(r"[^A-Z0-9]")

# Providers the agent SDK can reach without an address. Other endpoints must take an address, and
# the SDK knows the address-taking side only by the single name `litellm` (`NEEDS_BASE_URL` in the
# agent SDK's config.py), so user-given names are not sent as is but folded into the two.
#
# The value equals `KEYLESS_LIST_PROVIDER` in `providers/llm/openai_compatible.py` but means
# something else: that one is the provider whose model list opens without auth, this one the
# providers the SDK knows without an address. Sharing one name would make either follow silently
# when the other changes.
AGENT_SDK_DIRECT_PROVIDER = "openrouter"
AGENT_SDK_GATEWAY_PROVIDER = "litellm"

# Key env the agent SDK reads per provider, copied from its closed table (`KEY_ENV_NAMES` in the
# agent SDK's config.py), so it changes when that table does. Not built from the slug: a name
# outside the table is never read by the SDK, so the key would reach the Secret and the agent would
# die without a key.
AGENT_SDK_KEY_ENV_NAMES = {
    AGENT_SDK_DIRECT_PROVIDER: "OPENROUTER_API_KEY",
    AGENT_SDK_GATEWAY_PROVIDER: "LITELLM_API_KEY",
}


@dataclass(frozen=True)
class _Target:
    """Target of a submission that passed the checks not tied to the model: the Agent, its
    version, and the tasks to run.

    In a batch with several models this is the same for every model, so it is built once; per model,
    the GitHub round trips checking the commit and selection list would repeat per model.
    """

    agent: Agent
    runtime: Runtime
    dataset: str
    dataset_version: str | None
    task_names: list[str]
    task_set_name: str | None
    # Whether the dataset is in the deployment's own dataset repo at that commit (`_in_house`).
    in_house: bool
    # Whether any chosen task restricts the agent-phase network. Only considered for runtimes that
    # call the model inside the task container (`_network_restricted`).
    network_restricted: bool


async def _resolve_target(
    session: AsyncSession,
    payload: RunStart,
    *,
    github: GitHubClient,
    registry: HarborRegistryClient,
) -> _Target:
    """Check the Agent, version, run options and tasks; the model is not looked at."""
    agent = await session.get(Agent, payload.agent_id)
    if agent is None:
        raise ValidationFailed(UNKNOWN_AGENT, code="unknown_agent")
    await _lock_link(session, payload.experiment_id, agent.id)
    runtime = RUNTIMES[agent.runtime]
    _check_agent_version_axis(runtime, payload)
    _check_log_level_axis(runtime, payload)
    _check_selection_axis(runtime, payload)
    _check_config_specs_axis(runtime, payload)
    _check_agent_options(runtime, payload)
    await _check_commit_on_branch(github, runtime, agent, payload)
    _check_options_env_length(runtime, payload)

    dataset, dataset_version, task_names, task_set_name = await _target_of(session, payload)
    in_house = await _in_house(registry, dataset, dataset_version)
    await _check_image_declared(
        session, registry, dataset, dataset_version, task_names, in_house=in_house
    )
    return _Target(
        agent=agent,
        runtime=runtime,
        dataset=dataset,
        dataset_version=dataset_version,
        task_names=task_names,
        task_set_name=task_set_name,
        in_house=in_house,
        network_restricted=(
            runtime.calls_model_in_task
            and await _network_restricted(
                session, registry, dataset, dataset_version, task_names, in_house=in_house
            )
        ),
    )


async def _in_house(registry: HarborRegistryClient, dataset: str, version: str | None) -> bool:
    """Whether the deployment's own dataset repo has a dataset of this name at that commit.

    A submission is refused when the version is not a commit sha but the name is at the head of that
    repo (`bench.check_commit_version`). If the head cannot be read, this is false so upstream
    dataset submissions are not blocked.
    """
    if re.fullmatch(COMMIT_SHA_PATTERN, version or ""):
        try:
            return await registry.find_repo_dataset(dataset, version or "") is not None
        except GitHubError as exc:
            raise BadGateway(DATASET_SOURCE_UNKNOWN, code="dataset_source_unknown") from exc
    try:
        head = await registry.list_repo_datasets()
    except GitHubError as exc:
        logger.warning("in-house datasets unreadable, %s is sent upstream: %s", dataset, exc)
        return False
    if any(entry.name == dataset for entry in head):
        bench.check_commit_version(dataset, version or "")
    return False


async def _check_image_declared(
    session: AsyncSession,
    registry: HarborRegistryClient,
    dataset: str,
    version: str | None,
    task_names: list[str],
    *,
    in_house: bool,
) -> None:
    """Refuse, on a deployment that cannot build task images
    (`Settings.task_image_build_configured`), a submission whose chosen tasks include some that
    declare no prebuilt image, naming them, since their trials would fail. Every chosen task is
    checked, by the same rule as the catalog (`tasks_without_image`). With a builder only the tasks
    that run nowhere are refused (`tasks_never_run`), reading nothing.

    Unlike the catalog this resolves `HEAD` tasks' commits and reads tasks not stored yet from
    GitHub. A task whose declaration or head cannot be read is not judged, and a dataset whose
    entry cannot be read is let through, so a registry or GitHub outage does not block submissions
    and the trial itself reports the missing image.
    """
    settings = get_settings()
    builds = settings.task_image_build_configured
    package = "/" in dataset and not in_house
    # Package and custom tasks are never `tasks_never_run`: neither is on the list, and custom
    # tasks are on GitHub.
    if builds and (package or in_house):
        return
    chosen = set(task_names)
    try:
        if package:
            without = await package_tasks_without_image(
                registry, [(dataset, version or "")], among=chosen
            )
        else:
            if in_house:
                found = await registry.find_repo_dataset(dataset, version or "")
                entries = [found] if found is not None else []
            else:
                # Without a version (None or empty, which bench passes on as none) every version of
                # the name is checked, since which one harbor picks is not known here.
                entries = [
                    entry
                    for entry in await registry.list_datasets()
                    if entry.name == dataset and (not version or entry.version == version)
                ]
            narrowed = [
                replace(entry, tasks=tuple(task for task in entry.tasks if task.name in chosen))
                for entry in entries
            ]
            without = (
                tasks_never_run(narrowed, runs_compose=settings.runs_compose_tasks)
                if builds
                else await tasks_without_image(
                    session,
                    registry,
                    await _heads_pinned(narrowed),
                    {},
                    read_unstored=True,
                    runs_compose=settings.runs_compose_tasks,
                )
            )
    except (GitHubError, HarborRegistryError) as exc:
        logger.warning("image declarations of %s %s left unchecked: %s", dataset, version, exc)
        return
    missing = sorted(set().union(*without.values()))
    if missing:
        shown = ", ".join(missing[:IMAGE_MISSING_SHOWN])
        if len(missing) > IMAGE_MISSING_SHOWN:
            shown += f" (+{len(missing) - IMAGE_MISSING_SHOWN})"
        raise ValidationFailed(
            DATASET_IMAGE_MISSING.format(tasks=shown),
            code="dataset_image_missing",
            params={"tasks": shown},
        )


# Time limit for resolving `HEAD` tasks' commits at submission, well under git's own `GIT_SECONDS`.
HEAD_RESOLVE_SECONDS = 10.0


async def _heads_pinned(entries: list[Dataset]) -> list[Dataset]:
    """The entries with their `HEAD` tasks moved to the repo's current head commit, so
    `tasks_without_image` finds them stored or reads them at a fixed commit. Resolving a head uses
    git, not the REST quota. A repo whose head fails or takes longer than `HEAD_RESOLVE_SECONDS`
    (the submission holds the Agent link lock meanwhile) has its `HEAD` tasks dropped, so nothing
    is claimed about them while the other tasks are still checked. A task not on GitHub is kept
    as is, since `tasks_without_image` judges it only from the DB copy or by its git URL."""

    def on_github_head(task: Task) -> bool:
        return task.git_commit_id == HEAD and task.git_url.startswith(GITHUB_PREFIX)

    repos = sorted(
        {
            github_repo(task.git_url)
            for entry in entries
            for task in entry.tasks
            if on_github_head(task)
        }
    )
    token = get_settings().github_token

    async def head(repo: str) -> str | None:
        try:
            async with asyncio.timeout(HEAD_RESOLVE_SECONDS):
                return await resolve_head(repo, token)
        except (TimeoutError, OSError, GitHubError) as exc:
            logger.warning("head of %s unresolved, its tasks left unchecked: %r", repo, exc)
            return None

    commits = await asyncio.gather(*(head(repo) for repo in repos))
    heads = {repo: commit for repo, commit in zip(repos, commits, strict=True) if commit}
    return [
        replace(
            entry,
            tasks=tuple(
                task
                if not on_github_head(task)
                else replace(task, git_commit_id=heads[github_repo(task.git_url)])
                for task in entry.tasks
                if not on_github_head(task) or github_repo(task.git_url) in heads
            ),
        )
        for entry in entries
    ]


async def _lock_link(session: AsyncSession, experiment_id: UUID, agent_id: UUID) -> None:
    """Check that the agent is linked to the Experiment and not archived, and lock the link row.

    The lock lasts until the transaction ends. Unlinking takes an exclusive lock on the same row
    (`remove_agent` in `services/agents.py`), so the link cannot go away between this check and
    saving the Run. It is a shared lock, so submissions do not block one another.
    """
    link = await session.scalar(
        select(ExperimentAgent)
        .where(
            ExperimentAgent.experiment_id == experiment_id,
            ExperimentAgent.agent_id == agent_id,
        )
        .with_for_update(read=True)
    )
    if link is None:
        raise ValidationFailed(AGENT_NOT_IN_EXPERIMENT, code="agent_not_in_experiment")
    if link.archived_at is not None:
        raise ValidationFailed(ARCHIVED_AGENT, code="agent_archived")


async def _network_restricted(
    session: AsyncSession,
    registry: HarborRegistryClient,
    dataset: str,
    version: str | None,
    task_names: list[str],
    *,
    in_house: bool,
) -> bool:
    """Whether any chosen task restricts the agent-phase network.

    For package datasets (names with '/'), the registry gives the network declaration of the task
    version. For the deployment's own datasets, the commit's `task.toml` is read from the DB copy,
    and from GitHub only for those not stored yet. Datasets in upstream registry.json keep task
    definitions in someone else's git, so they are not read at submission and count as tasks with no
    declaration.

    If any is restricted, the whole submission carries the allowance, since job.yaml has one agent
    setting for every chosen task. Public tasks chosen alongside do not get a narrower network:
    harbor only warns about and drops extra allowances when the agent phase is public
    (`merge_extra_allowlists` in harbor 0.25.0 `trial/network_policy.py`).
    """
    if in_house:
        try:
            restricted = await network_restricted_in_house(
                session, registry, dataset, version or "", task_names
            )
        except (GitHubError, HarborRegistryError) as exc:
            raise BadGateway(TASK_NETWORK_UNKNOWN, code="task_network_unknown") from exc
        return bool(restricted)
    if "/" not in dataset:
        return False
    try:
        restricted = await registry.network_restricted_tasks(dataset, version or "")
    except PackageVersionNotFound as exc:
        # The registry answered, so the version is wrong and resubmitting gives the same result.
        raise ValidationFailed(
            UNKNOWN_PACKAGE_VERSION.format(dataset=dataset, version=version or "latest"),
            code="unknown_package_version",
            params={"dataset": dataset, "version": version or "latest"},
        ) from exc
    except HarborRegistryError as exc:
        raise BadGateway(TASK_NETWORK_UNKNOWN, code="task_network_unknown") from exc
    return not restricted.isdisjoint(task_names)


async def _model_host_ips(provider: str, base_url: str | None) -> tuple[str, list[str]]:
    """Model host to open in network-restricted tasks, with its IPv4 addresses.

    Opens the host the run model's key points at, gateway or not: calling a router behind a gateway
    would leave no serving model picked by the router in the response's `model`. Even a cluster
    internal address in the key's Base URL is opened as is: pods of unrestricted tasks already reach
    anywhere, and the backend calls that address directly at registration, so submitters gain no new
    path.

    Names are resolved at submission. Task pods have DNS blocked and cannot resolve names, so these
    IPs go into both the allowlist and the pod's `hostAliases` (`bench._agent_config`,
    `bench._host_aliases`). If the host's IP changes, submissions from then on use the new IP.

    Keys pointing at official address hosts (`OFFICIAL_API_HOSTS`) are refused whatever the provider
    name. `api.openai.com` and `openrouter.ai` resolve to shared CDN IPs, and the CDN picks the site
    by SNI and Host, so opening those IPs would let the agent reach other sites behind them, leaking
    the outside lookups the task means to block. Calls to a pinned old IP could also fail if the IP
    changes mid-run. An address written directly in the Base URL that sits behind a CDN is not
    caught by this check.
    """
    host = model_host(provider, base_url)
    # Registration stores the address validation called (`endpoint_of` in
    # `api_keys.upsert_api_key`). A row without one is still refused here; resolving an empty name
    # would depend on the environment's resolver.
    if not host:
        raise KeyEndpointMissing(MODEL_HOST_MISSING, code="model_host_missing")
    if host in OFFICIAL_API_HOSTS:
        raise ModelHostNotOpenable(MODEL_HOST_OFFICIAL)
    # The trailing-dot name the agent calls does not resolve through a dotless `hostAliases` entry.
    if host_ends_with_a_dot(provider, base_url):
        raise ModelHostNotOpenable(MODEL_HOST_TRAILING_DOT, code="model_host_trailing_dot")
    # Registration stores the address only after actually calling it (`api_keys.upsert_api_key`), so
    # a failure to resolve here is most likely a temporary DNS outage, hence 502; resubmitting may
    # work. The exception is hosts with only IPv6 addresses: registration accepts any address
    # family, but only IPv4 is resolved here, so they always end in 502. The GKE patch takes only
    # IPv4 in the allowlist, so such hosts cannot be opened for these tasks.
    try:
        return host, await _ipv4_addresses(host)
    except OSError as exc:
        raise BadGateway(
            MODEL_HOST_UNRESOLVED.format(host=host),
            code="model_host_unresolved",
            params={"host": host},
        ) from exc


def _verifier_model(
    payload: RunStart, dataset: str
) -> tuple[str | None, dict[str, str], dict[str, str]]:
    """Model the grading step calls: the model id, values for job.yaml's `verifier.env`, and the
    key for the run Secret.

    Set only for datasets that take a grading model (`VERIFIER_JUDGES`); otherwise all three are
    empty. That table decides the env names and model format per dataset. Called with the studio key
    (`verifier_api_key`) and its address, and studio pays for it. If submitters picked the model,
    grading models would differ per run and scores could not be compared, so the default is the
    configured `verifier_model`; a request can change it only to an id from `/api/studio-models`.
    That id goes without a provider prefix into the model env the table names, and the configured
    default goes with its prefix stripped. Datasets called through litellm
    (`VerifierJudge.litellm`) get `openai/` in front.

    The grading script calls the model at an OpenAI-compatible address, so the model name is the
    gateway id. The grading step is a task with no network declaration, so it runs public.
    """
    judge = VERIFIER_JUDGES.get(dataset)
    if judge is None:
        if payload.verifier_model is not None:
            raise ValidationFailed(VERIFIER_MODEL_UNUSED, code="verifier_model_unused")
        return None, {}, {}
    settings = get_settings()
    # The grading script calls the studio gateway only with both key and address; if either is
    # empty, the run would end at grading, so submission stops it.
    if not settings.verifier_api_key or not settings.verifier_base_url:
        raise Unavailable(NO_STUDIO_VERIFIER_KEY, code="no_studio_verifier_key")
    # harbor resolves `${VAR}` in `verifier.env` values from the Job pod's env
    # (`bench._job_config`). A template in the request would turn the pod's studio key into a model
    # name sent to the gateway, so it is refused.
    if payload.verifier_model is not None and "${" in payload.verifier_model:
        raise ValidationFailed(VERIFIER_MODEL_INVALID, code="verifier_model_invalid")
    model = payload.verifier_model or settings.verifier_model.split("/", 1)[-1]
    # Without a model the verifier gets an empty model name and fails only after the run ends.
    if not model:
        raise Unavailable(NO_STUDIO_VERIFIER_MODEL, code="no_studio_verifier_model")
    # The key sits in the Job pod's single `JUDGE_API_KEY`, and the names datasets read point at it.
    # `bench._job_config` already sends that name.
    env = {
        var: f"${{{bench.VERIFIER_API_KEY_KEY}}}"
        for var in judge.key_vars
        if var != bench.VERIFIER_API_KEY_KEY
    }
    env.update(dict.fromkeys(judge.base_url_vars, settings.verifier_base_url))
    env[judge.model_var] = f"openai/{model}" if judge.litellm else model
    return model, env, {bench.VERIFIER_API_KEY_KEY: settings.verifier_api_key}


async def _ipv4_addresses(host: str) -> list[str]:
    """IPv4 addresses of the host; the GKE patch takes only IPv4 in the allowlist."""
    found = await asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET)
    return sorted({address[4][0] for address in found})


@dataclass(frozen=True)
class _Submission:
    """One submission that passed validation, reused to start several Runs with the same
    settings."""

    # Target not tied to the model. In a batch of several models, every submission points at the
    # same value.
    target: _Target
    provider: str
    # Arguments for `bench.start`; only `run_id` changes per run.
    job: dict[str, Any]
    # Harness settings carrying model limits (`model_limits.BoundLimits`). Already in `job`; kept
    # separately so a fork that changes the model can layer them over the original trial's settings
    # (`services/rollouts.py`).
    limits: BoundLimits
    # Limit fields the binding uses but does not know. When non-empty, `_launch` logs a warning with
    # the run_id.
    unknown_limits: tuple[str, ...]
    # Submissions whose run address and gateway both gave no price (`_backend_model_infos`). When
    # true, `_launch` logs a warning with the run_id.
    pricing_unresolved: bool
    # Model the grading step calls (`_verifier_model`), filled from settings when not in the
    # request. Kept in the run record so the grading model actually used is visible.
    verifier_model: str | None


async def _prepare(
    session: AsyncSession,
    payload: RunStart,
    target: _Target,
    *,
    run_by: str,
    openrouter: OpenRouterClient,
    llm: LlmClient,
) -> _Submission:
    """Attach the model to a checked target and assemble the Job arguments. Nothing starts on the
    cluster yet; the model's key and gateway lookups happen here."""
    agent, runtime = target.agent, target.runtime
    dataset, dataset_version, task_names = (
        target.dataset,
        target.dataset_version,
        target.task_names,
    )

    provider = provider_of(payload.model)
    key = await find_api_key(session, run_by, provider)
    if key is None:
        # The fix is the requester's: register that provider's key on the settings screen.
        raise ValidationFailed(NO_API_KEY, code="no_api_key")

    # Provider name and address for the agent. They go together, so they split on the same
    # conditions. Other runtimes read the table's `model_key_env` and `model_base_url_env` instead,
    # whose values ride `model_env` below.
    agent_provider = _agent_sdk_provider(provider, key.base_url) if runtime.agent_sdk_env else ""
    binding = runtime.limit_binding
    # A gateway model's price and limits come from the same response; asked once for rows that use
    # either.
    gateway = (
        await _gateway_model_infos(llm, provider, key)
        if runtime.takes_model_pricing or binding is not None
        else {}
    )
    model_id = payload.model.split("/", 1)[-1]
    model_info = gateway.get(model_id)
    # If the run address gives no price, look for it on a gateway that registered the same backend.
    # When found, the run model's price and the serving model table come from this value.
    backend = (
        await _backend_model_infos(session, llm, run_by, provider, key, gateway)
        if runtime.takes_model_pricing
        else None
    )
    # Not even asked for runs with nowhere to take limits; no reason to slow a submission for values
    # that have nowhere to go.
    if binding is None:
        limits = BoundLimits(kwargs={}, env={})
        unknown_limits: tuple[str, ...] = ()
    else:
        resolved = await _model_limits(openrouter, llm, provider, payload.model, key, model_info)
        limits = binding.apply(resolved)
        unknown_limits = model_limits.unknown(binding, resolved)
    api_base = _api_base(provider, key.base_url, API_BASE_SUFFIX) if runtime.agent_sdk_env else ""
    # Going by the gateway name without an address, the agent dies at setup without ever calling the
    # model, since that name requires an address. Unchecked, the submission would pass with 201 and
    # fail inside the Job pod, and since harbor exits 0 even when trials error, the run record would
    # stay successful.
    #
    # Sending a name with no address is fine only for providers whose address the agent already
    # knows, and then the name is not the gateway one.
    #
    # Registration now stores the address used in validation (`upsert_api_key` in
    # `api/api_keys.py`), so no registration path reaches this check: names in the table store the
    # official address, and other names are refused without an address. It stays for when
    # `api_keys` rows are written another way.
    #
    # One case must not get the "fill in the address" advice first: the official Anthropic API
    # cannot talk to this runtime even with an address, so following that advice would pass the
    # check and return to the same silent failure. That case is split off first.
    if runtime.agent_sdk_env and points_at_anthropics_own_api(provider, key.base_url):
        raise EndpointNotOpenAiCompatible(ANTHROPIC_OWN_API)
    if agent_provider == AGENT_SDK_GATEWAY_PROVIDER and not api_base:
        raise KeyEndpointMissing(NO_ENDPOINT_FOR_KEY)

    # The local name is `host`; `model_host` would shadow the imported function of the same name.
    host, host_ips = (
        await _model_host_ips(provider, key.base_url) if target.network_restricted else ("", None)
    )

    verifier_model, verifier_env, verifier_key = _verifier_model(payload, dataset)

    settings = get_settings()
    agent_kwargs = _agent_kwargs(runtime, agent, payload, limits.kwargs)
    # The agent SDK writes spans to a file in the task container (`bench.AGENT_TRACE_FILE`).
    # The Job pod uploads that file as it grows (`harbor/plugins/progress.py`), so the task pod does
    # not write to the bucket.
    sdk_spans_via_job_pod = runtime.agent_sdk_env and bool(settings.agent_trace_uri)
    job = dict(
        # Only runtimes whose table name is empty take the adapter from deployment settings. That
        # value is an import path inside the image, so it pairs with the setting that pins the
        # image; fixing it in the table would make the code change with the image. Other values are
        # strings harbor reads from its own name table.
        agent=runtime.agent or settings.harbor_agent,
        # Differs from the string kept in history; `_model_name` explains why.
        model=_model_name(runtime, payload.model, provider, key.base_url),
        dataset=dataset,
        dataset_version=dataset_version or "",
        task_names=task_names,
        n_concurrent_trials=payload.n_concurrent_trials,
        # The adapter clones this repo in the Job pod, checks out the given commit, and puts it in
        # the task container. The host comes from bench because credentials apply only when the
        # clone address and insteadOf rule share a host. This works because registration of
        # `requires_repo` runtimes requires the `owner/name` form (`register` in
        # `services/agents.py`); the field's pattern alone lets an empty string through
        # (OPTIONAL_REPO_PATTERN in models/agent.py).
        #
        # Runtimes that do not fetch from a repo send neither, and harbor picks its own agent by the
        # `agent` name.
        agent_source=(
            f"https://{bench.GIT_REWRITE_HOST}/{agent.repo}.git" if runtime.requires_repo else None
        ),
        # A commit, not a branch. The adapter pins it with `checkout --detach`, so a sha works as
        # is, and it is narrower than a branch, which gives runs a basis for comparison.
        agent_ref=payload.commit_sha if runtime.requires_repo else None,
        # Tells the adapter which version to run with which layout; `_agent_kwargs` notes how empty
        # values are handled.
        agent_kwargs=agent_kwargs,
        model_env={
            _key_env_name(runtime, provider, key.base_url): decrypt_api_key(key.key_ciphertext),
            # Address to call with that key. Not secret, but sent the same way as the key, so one
            # `model_keys_in_agent_env` decides for both whether it goes to `agents[].env` or stays
            # in the Job pod, and runtimes that read it in the Job pod get it too.
            **_base_url_env(runtime, provider, key.base_url),
            # Credentials for cloning private repos, used only by runtimes that fetch from a repo
            # and datasets that take tasks from a private dataset repo. They stay in the Job pod:
            # `bench._agent_config` removes the name from `agents[].env`.
            **(
                bench.git_credential(settings.github_token)
                if runtime.requires_repo or target.in_house
                else {}
            ),
            # Credentials uv uses when that repo takes dependencies from a private index. They stay
            # in the Job pod, and the adapter passes them only to the task container's `uv sync`
            # exec. Only runtimes that read them get them.
            **(
                bench.agent_index_credential(
                    settings.agent_index_username, settings.agent_index_password
                )
                if runtime.reads_agent_index
                else {}
            ),
            # Key of the model the grading step calls. Stays in the Job pod, with only its name in
            # job.yaml's `verifier.env` (`bench._job_config`); never in the agent env.
            **verifier_key,
        },
        verifier_env=verifier_env,
        agent_provider=agent_provider,
        api_base=api_base,
        # For harnesses that take limits as env, such as the agent SDK's `AGENT_CONTEXT_SIZE`.
        # The agent SDK's run options go as one `AGENT_OPTIONS`, not as kwargs.
        agent_env=limits.env
        | (
            {AGENT_OPTIONS_KEY: _options_env(payload.agent_options)}
            if runtime.agent_sdk_env and payload.agent_options
            else {}
        ),
        # Goes only to agents that read the agent SDK convention.
        trace_uri=bench.AGENT_TRACE_FILE if sdk_spans_via_job_pod else "",
        # The run log destination is sent regardless of verbosity, since Trace reads the run log
        # from it. Same repo convention, so only runtimes that read it get it.
        agent_log=runtime.agent_sdk_env,
        # Empty string when not chosen: the verbosity env is left out of job.yaml and the agent runs
        # by its own setting. Runtimes without this axis were already filtered by the check above.
        log_level=payload.agent_log_level or "",
        # Empty string when not chosen: the selection env is left out of job.yaml and the agent runs
        # with everything in its commit on. Serialized here because this service knows the value's
        # contract.
        #
        # `exclude_none` is required: with nulls, the SDK reads that kind as an invalid value rather
        # than an empty list and stops before the first turn.
        selection=(
            ""
            if payload.harness_selection is None
            else json.dumps(payload.harness_selection.model_dump(exclude_none=True))
        ),
        # For agent SDK runs the Job pod uploads the spans the SDK wrote to a file; other rows
        # convert the artifacts' ATIF. The two never overlap in one trial
        # (`Runtime.spans_from_dump`).
        spans_from_dump=runtime.spans_from_dump is not None or sdk_spans_via_job_pod,
        agent_ref_kind=runtime.agent_ref_kind,
        # Token prices the gateway knows; the Job pod writes cost with them (`takes_model_pricing`).
        # Agents either do not know gateway model prices or use their own price tables, so left
        # alone per-task cost would be empty or wrong.
        model_pricing=(
            None
            if not runtime.takes_model_pricing
            else (backend.get(model_id) or {}).get("pricing")
            if backend
            else _span_pricing(model_info)
        ),
        # Table to find the price of the model serving each call, for runs like routers where a
        # different model serves each call. Only rows whose spans the Job pod builds use it; agent
        # SDK rows upload SDK spans unchanged and do not.
        served_models=(
            (backend or _served_models(payload.model, gateway))
            if runtime.takes_model_pricing and runtime.spans_from_dump is not None
            else None
        ),
        model_keys_in_agent_env=runtime.model_keys_in_agent_env,
        timeout_multiplier=payload.timeout_multiplier,
        # Sent only for network-restricted tasks; job.yaml and pod specs of tasks without a
        # declaration stay as they are.
        model_host=host,
        model_host_ips=host_ips,
        in_house_dataset=target.in_house,
    )
    return _Submission(
        target=target,
        provider=provider,
        job=job,
        limits=limits,
        unknown_limits=unknown_limits,
        pricing_unresolved=backend == {},
        verifier_model=verifier_model,
    )


async def _launch(
    session: AsyncSession,
    payload: RunStart,
    prepared: _Submission,
    *,
    run_by: str,
    run_name: str | None,
    batch_id: UUID | None,
    group_name: str | None,
    variant: RunVariant,
    cluster: str,
) -> Run:
    """Start one Job from a validated submission and record it as queued.

    `variant` is the Run variant holding this run as one repeat.

    `cluster` names the execution cluster, decided once per submission by the caller through
    `execution_clusters.for_account`; the slot check, Secret, Job and row all use it. Rereading it
    per Run of a batch would split one batch across two clusters if account settings changed in
    between.

    The Job starts before the row is written; in the other order, a refused submission would stay
    in history.
    """
    # The slot check comes right before starting the Job, so `bench.start` and saving the row narrow
    # the window in which submissions arriving during the GitHub and gateway round trips take the
    # same slots.
    #
    # Repeated submissions use slots per Run, so each repeat checks again. If slots run short
    # midway, it stops there and returns the Runs started and where it stopped (`start_run_batch`).
    capacity = await run_capacity(session, cluster)
    # Takes the trial pods plus one runner pod. The number reported is how many concurrent trials
    # can start now.
    if payload.n_concurrent_trials + 1 > capacity.available:
        available = max(0, capacity.available - 1)
        raise OverCapacity(
            OVER_CAPACITY.format(available=available), params={"available": available}
        )

    agent = prepared.target.agent
    # A batch commits per Run, releasing the earlier lock, so lock and check again before the Job.
    await _lock_link(session, payload.experiment_id, agent.id)
    run_id = _new_run_id()
    await bench.start(run_id=run_id, cluster=cluster, **prepared.job)
    # The submission is not blocked: the harness runs without this field, from its own catalog or
    # defaults. A harness might know an official model, but studio cannot tell whether it is in that
    # catalog, so the warning only says studio could not decide. The run_id is created here, so the
    # warning is logged here too, to find the run in the logs.
    if prepared.unknown_limits:
        logger.warning(
            "model limits unknown to studio, the harness uses its own catalog or defaults: "
            "run_id=%s runtime=%s model=%s missing=%s",
            run_id,
            agent.runtime,
            payload.model,
            ",".join(prepared.unknown_limits),
        )
    if prepared.pricing_unresolved:
        logger.warning(
            "no token prices for the model endpoint or the gateway, span costs stay as the agent "
            "wrote them: run_id=%s runtime=%s model=%s",
            run_id,
            agent.runtime,
            payload.model,
        )

    run = Run(
        run_id=run_id,
        run_name=run_name,
        # Already normalized by the request model (`normalize_tags` in `models/run.py`).
        tags=payload.tags,
        verifier_model=prepared.verifier_model,
        batch_id=batch_id,
        group_name=group_name,
        variant=variant,
        agent_id=agent.id,
        # Filled by the same rule as runs from a manifest, which use the repo name.
        # Runtimes without a repo use the runtime name: that is the name harbor calls the agent by,
        # and the string that tells history what ran must be the same.
        agent=agent.repo.split("/")[-1] if agent.repo else agent.runtime,
        # What it was pinned to: the branch for repo runtimes, the version for runtimes that pick
        # one, and an empty string for runtimes with neither, whose version the submission does not
        # decide.
        agent_ref=agent.branch or payload.agent_version or "",
        agent_git_sha=payload.commit_sha,
        provider=prepared.provider,
        model=payload.model,
        benchmark=prepared.target.dataset,
        subset=prepared.target.dataset_version or "",
        task_set_id=payload.task_set_id,
        # Kept too, so the run screen can show the set's name after the set is deleted.
        task_set_name=prepared.target.task_set_name,
        # Submissions pointing at a set also keep the expanded list. A reference alone could not
        # tell what this run ran once the set is unlocked or deleted.
        task_names=prepared.target.task_names,
        n_concurrent_trials=payload.n_concurrent_trials,
        # Kept as sent. Runtimes without this axis have the submission refused, so the recorded
        # value never differs from what was passed.
        agent_log_level=payload.agent_log_level,
        # Kept as sent. Without the record, cloning could not restore the selection, nor could
        # anyone tell whether a score difference between two runs came from it.
        harness_selection=(
            None
            if payload.harness_selection is None
            else payload.harness_selection.model_dump(exclude_none=True)
        ),
        # Kept as sent. With the same version and model, different config lists mean different
        # prompts, step limits and output budgets, and without the record the difference between two
        # runs could not be traced.
        config_specs=payload.config_specs,
        agent_options=payload.agent_options,
        harbor_version=HARBOR_VERSION,
        # Kept as sent. A different timeout changes which trials time out even under the same
        # conditions.
        timeout_multiplier=payload.timeout_multiplier,
        status=RunStatus.QUEUED,
        # Nothing is there yet. When the run ends, the Job pod uploads artifacts under it, and run
        # detail reads from then on.
        source_uri=bench.result_uri(run_id),
        # All three are 0 before grading; status tells whether it ended.
        resolved=0,
        done=0,
        cost_usd=0,
        run_by=run_by,
        cluster=cluster,
        key_source=KeySource(payload.key_source),
    )
    session.add(run)
    try:
        await session.flush()
        # lazy="joined" applies only to queries. A freshly created object has empty relationships,
        # so reading agent_name while building the response would try IO outside async.
        await session.refresh(run, attribute_names=["registered"])
    except IntegrityError as exc:
        # The task set was deleted between checking the submission and starting the Job (`delete`
        # in `services/task_sets.py`). No run row points at the set yet, so nothing stopped the
        # deletion.
        await bench.discard(run_id, cluster)
        raise ValidationFailed(SUBMISSION_TARGET_GONE, code="submission_target_gone") from exc
    except BaseException:
        # Without a row nothing knows this Job, so unless it is cleaned up it burns credits unseen.
        # Whatever the cause, it is cleaned up the same way.
        await bench.discard(run_id, cluster)
        raise
    return run


async def start_run(
    session: AsyncSession,
    payload: RunStart,
    *,
    run_by: str,
    openrouter: OpenRouterClient,
    llm: LlmClient,
    github: GitHubClient,
    registry: HarborRegistryClient,
    packages: PackageIndexClient,
) -> Run:
    """Submit a run and record it as queued.

    `sync_unfinished_forever` recovers its status periodically from then on.
    """
    payload.agent_version = await _with_latest_version(
        session, payload.agent_id, payload.agent_version, packages=packages, github=github
    )
    target = await _resolve_target(session, payload, github=github, registry=registry)
    prepared = await _prepare(
        session, payload, target, run_by=run_by, openrouter=openrouter, llm=llm
    )
    return await _launch(
        session,
        payload,
        prepared,
        run_by=run_by,
        run_name=payload.run_name,
        batch_id=None,
        group_name=None,
        variant=RunVariant(experiment_id=payload.experiment_id),
        cluster=await execution_clusters.for_account(session, run_by, get_settings()),
    )


async def start_run_batch(
    session: AsyncSession,
    payload: RunBatchStart,
    *,
    run_by: str,
    openrouter: OpenRouterClient,
    llm: LlmClient,
    github: GitHubClient,
    registry: HarborRegistryClient,
    packages: PackageIndexClient,
) -> RunBatchResult:
    """Create `repeats` Runs with the same settings per Agent and model pair.

    If one fails, the rest are not started; Runs already started stay and are returned together.
    """
    # One submission per pair. Apart from the Agent, its version and the model, values are the same,
    # so conditions outside the pair match across Runs. Without `agents`, the outer Agent and
    # version are used.
    #
    # Empty versions are filled once per Agent before expanding into pairs. The version check below
    # runs only on an Agent's first pair, so filling later would start the other models' Runs with
    # an empty version.
    agent_updates: list[dict[str, Any]] = [
        {
            "agent_version": await _with_latest_version(
                session, payload.agent_id, payload.agent_version, packages=packages, github=github
            )
        }
    ]
    if payload.agents is not None:
        agent_updates = [
            {
                "agent_id": agent.agent_id,
                "commit_sha": agent.commit_sha,
                "agent_version": await _with_latest_version(
                    session, agent.agent_id, agent.agent_version, packages=packages, github=github
                ),
                "agent_options": agent.agent_options,
                "agent_log_level": agent.agent_log_level,
                "harness_selection": agent.harness_selection,
            }
            for agent in payload.agents
        ]
    submissions = [
        payload.model_copy(update=agent_update | {"model": model})
        for agent_update in agent_updates
        for model in payload.run_models
    ]
    # Version and run option checks differ per runtime, so they run per Agent: once per Agent, on
    # its first pair, since the model does not matter. If any option is not taken, it is refused
    # here and no Job starts.
    per_agent = [
        await _resolve_target(session, submission, github=github, registry=registry)
        for submission in submissions[:: len(payload.run_models)]
    ]
    targets = [target for target in per_agent for _ in payload.run_models]
    # Names carry the axes that change; an axis with one value is the same on every Run and tells
    # nothing apart. Different versions of one Agent can go together, so the Agent axis needs the
    # version too.
    labels: list[str | None] = []
    for submission, target in zip(submissions, targets, strict=True):
        parts = []
        if payload.agents is not None:
            parts.append(_agent_label(target.agent, submission))
        if len(payload.run_models) > 1:
            parts.append(submission.model)
        labels.append(" · ".join(part for part in parts if part) or None)
    # Validate every item before starting any Job. Checking while starting would reveal a later
    # item's missing key after earlier items' Jobs started, leaving a partly run batch.
    #
    # On the Agent axis every model is the same, so key and gateway lookups take the same input, but
    # they still run per Agent, because which lookups happen depends on the runtime's fields
    # (`_prepare`). The Run limit bounds the item count. Items that call a router directly may ask
    # once more per gateway key (`_backend_model_infos`), so one item's round trips can reach 1 +
    # the number of gateway keys.
    prepared = [
        await _prepare(session, submission, target, run_by=run_by, openrouter=openrouter, llm=llm)
        for submission, target in zip(submissions, targets, strict=True)
    ]
    cluster = await execution_clusters.for_account(session, run_by, get_settings())
    # Nothing to group when started once; creating a group anyway would add one unnamed group per
    # ordinary submission.
    batch_id = uuid4() if len(submissions) * payload.repeats > 1 else None
    # Started in repeat order (A1, B1, A2, B2), so if slots run short midway, items differ by at
    # most one Run. Item order would drop the later items entirely.
    order = [
        (index, combo, submission, ready, label)
        for index in range(1, payload.repeats + 1)
        for combo, (submission, ready, label) in enumerate(
            zip(submissions, prepared, labels, strict=True)
        )
    ]
    # One Run variant per pair, created when its first repeat starts. Created up front, a submission
    # stopped midway would leave variants without repeats.
    variants: dict[int, RunVariant] = {}
    runs: list[RunSummary] = []
    failed: RunBatchFailure | None = None
    for index, combo, submission, ready, label in order:
        try:
            run = await _launch(
                session,
                submission,
                ready,
                run_by=run_by,
                run_name=_repeat_name(payload.run_name, index, payload.repeats, variant=label),
                batch_id=batch_id,
                # No name without a batch; it would be a name pointing at no batch.
                group_name=payload.group_name if batch_id is not None else None,
                variant=variants.setdefault(combo, RunVariant(experiment_id=payload.experiment_id)),
                cluster=cluster,
            )
            run_id = run.run_id
            # Commit per row. One transaction would lose the records of already started Jobs on a
            # later failure, leaving Jobs running unseen.
            try:
                await session.commit()
            except BaseException:
                # A row that failed to commit is gone and nothing knows its Job, so clean it up too.
                await bench.discard(run_id, cluster)
                raise
        except Exception as error:
            # Nothing started yet, so this is no partial success; refuse as a single submission
            # would.
            if not runs:
                raise
            # Roll back the failed flush so the commit below goes through.
            await session.rollback()
            model = submission.model or ""
            # Read from the submission: `ready.target.agent` expired with the rollback above, so
            # reading it would try IO.
            agent = {
                "agent_id": submission.agent_id,
                "commit_sha": submission.commit_sha,
                "agent_version": submission.agent_version,
                "agent_options": submission.agent_options,
                "harness_selection": submission.harness_selection,
            }
            if isinstance(error, AppError):
                failed = RunBatchFailure(
                    index=index,
                    model=model,
                    **agent,
                    code=error.code,
                    message=str(error),
                )
            else:
                # This path relies on returning the started Runs; raising would drop that record.
                # Points at the same place as the response. An Agent-axis batch has one model, so it
                # needs the Agent and version to tell places apart.
                logger.exception(
                    "batch submission stopped at %d of %d (%s, agent %s @ %s)",
                    index,
                    payload.repeats,
                    model,
                    submission.agent_id,
                    submission.commit_sha or submission.agent_version,
                )
                failed = RunBatchFailure(
                    index=index,
                    model=model,
                    **agent,
                    code="internal_error",
                    message=INTERNAL_ERROR_MESSAGE,
                )
            break
        # Read now; a later rollback would expire this object and building the response would try
        # IO.
        runs.append(RunSummary.model_validate(run))
    return RunBatchResult(batch_id=batch_id, runs=runs, failed=failed)


def _repeat_name(
    run_name: str | None, index: int, repeats: int, *, variant: str | None
) -> str | None:
    """Name of one batch Run: the varied item when there are several, and a number when there are
    several repeats.

    `variant` is given only in batches with several models or Agents; without it, the same name
    would repeat per item and names could not tell Runs apart. Models use the full name, so the same
    model from different providers is told apart too.
    """
    label = f" · {variant}" if variant else ""
    number = f" · #{index}" if repeats > 1 else ""
    if run_name is None or not (label or number):
        return run_name
    # Cut the name side to fit the column width; cutting the tail would lose which Run it is.
    #
    # An item with an Agent name (200 characters) and a release number (100) can exceed the width on
    # its own. Then the name is emptied and the item's end is cut. The number stays, or repeats
    # would share a name.
    label = label[: RUN_NAME_LIMIT - len(number)]
    return run_name[: RUN_NAME_LIMIT - len(label) - len(number)] + label + number


def variant_name(run_name: str | None) -> str | None:
    """Run name without the repeat number `_repeat_name` added."""
    return re.sub(r" · #\d+$", "", run_name) if run_name else None


def _agent_label(agent: Agent, payload: RunStart) -> str:
    """Agent label in the same shape as the batch result screen: `name @ version` when there is a
    version.

    Commits use the first 7 characters; runtimes without a version axis (`terminus-2`) use the name
    only. Chosen run options are appended as `name=value`, which tells apart the same Agent and
    version submitted together with different options.
    """
    version = payload.commit_sha[:7] if payload.commit_sha else payload.agent_version
    label = f"{agent.name} @ {version}" if version else agent.name
    options = " ".join(f"{name}={value}" for name, value in _flat_options(payload.agent_options))
    return f"{label} {options}" if options else label


def _flat_options(options: dict[str, Any] | None, prefix: str = "") -> list[tuple[str, Any]]:
    """Options as `name=value` lines; the agent SDK's nested shape flattens to `run.max_steps`,
    `retrieval.top_k`."""
    out: list[tuple[str, Any]] = []
    for name, value in (options or {}).items():
        path = name if not prefix or prefix == "extensions." else f"{prefix}{name}"
        if prefix == "" and name == "extensions" and isinstance(value, dict):
            out += _flat_options(value, "extensions.")
        elif isinstance(value, dict):
            out += _flat_options(value, f"{path}.")
        else:
            out.append((path, value))
    return out


def _agent_kwargs(
    runtime: Runtime, agent: Agent, payload: RunStart, limit_kwargs: dict[str, Any]
) -> dict[str, Any] | None:
    """kwargs harbor takes when building the agent; None when all are empty.

    Empty values are not sent as keys. An empty value means the Agent's owner did not pick that
    setting, which is what the adapter's argument-less defaults (repo root, `main.py`) mean.
    Sending an empty string would lead to the same place, but leaving it out keeps in job.yaml what
    was not picked.

    Key names are the receivers' argument names: the two repo layout ones are our adapter's, and
    `version` is what harbor's installed agents take (`BaseInstalledAgent.__init__` in harbor
    0.25.0 agents/installed/base.py). `bench` moves this dict into job.yaml without interpreting it.

    Rows of runtimes that do not take `entry_file` have it empty. Registration and editing refuse
    the value (`ENTRY_FILE_NOT_APPLICABLE` in `services/agents.py`), so it is not filtered again
    here; judging the same thing in two places would leave no single source of truth when one side
    changes.

    The two axes are never sent together. A repo runtime's version is the commit, which goes as
    `agent_ref`, not kwargs; runtimes that pick a version require it (`_check_agent_version_axis`),
    so it is never empty here.
    """
    kwargs = (
        {"agent_subdir": agent.package_dir, "entry_file": agent.entry_file}
        if runtime.requires_repo
        else {"version": payload.agent_version or ""}
    )
    # Arguments of the receiving adapters (`MiniSweAgentAgent` in
    # `harbor/agents/mini_swe_agent_agent.py`, `BrowseCompPlusAgent` in
    # `harbor/agents/browsecomp_plus_agent.py`). `_check_config_specs_axis` already refused
    # submissions for runtimes that do not take them.
    kwargs["config_specs"] = payload.config_specs
    # Arguments carrying model limits (`services/model_limits.py`). Keys from unknown fields have
    # None values and drop out below.
    kwargs |= limit_kwargs
    trimmed: dict[str, Any] = {key: value for key, value in kwargs.items() if value}
    # Chosen run options go in unfiltered; 0 is a chosen value too (`max_turns` 0, `temperature` 0).
    # Unchosen items are never in this dict. `harbor/test_runtime_table.py` checks that names do not
    # clash with table fields.
    if not runtime.agent_sdk_env:
        trimmed |= payload.agent_options or {}
    trimmed |= runtime.fixed_agent_kwargs
    return trimmed or None


async def _with_latest_version(
    session: AsyncSession,
    agent_id: UUID | None,
    version: str | None,
    *,
    packages: PackageIndexClient,
    github: GitHubClient,
) -> str | None:
    """Fill only empty versions with the runtime's current latest version. Filled values are
    checked and recorded like given ones (`_check_agent_version_axis`, `_launch`). Missing Agents
    and runtimes that take no version pass through, and the usual place refuses them.
    """
    if version is not None or agent_id is None:
        return version
    agent = await session.get(Agent, agent_id)
    if agent is None or agent.runtime not in latest_versions.SOURCES:
        return version
    return await latest_versions.latest_version(agent.runtime, packages=packages, github=github)


def _check_agent_version_axis(runtime: Runtime, payload: RunStart) -> None:
    """Check what this runtime takes as its version and whether the submission matches.

    The two axes are kept apart because they differ per runtime: for repo runtimes the commit is the
    version, and the rest have no commit at all. Silently dropping a value fitting neither would let
    the requester believe their version ran while another one did.
    """
    if runtime.requires_repo:
        if payload.commit_sha is None:
            raise ValidationFailed(COMMIT_REQUIRED, code="commit_required")
    elif payload.commit_sha is not None:
        raise ValidationFailed(COMMIT_NOT_APPLICABLE, code="commit_not_applicable")
    if runtime.takes_version:
        # For runtimes that can pick a version, leaving it empty makes harbor install the latest at
        # the time. What was installed is left only in trial artifacts, with an empty field on the
        # run row, so two runs lose their basis for comparison. Required for the same reason as
        # commits.
        if payload.agent_version is None:
            raise ValidationFailed(VERSION_REQUIRED, code="version_required")
    elif payload.agent_version is not None:
        raise ValidationFailed(VERSION_NOT_APPLICABLE, code="version_not_applicable")


def _check_log_level_axis(runtime: Runtime, payload: RunStart) -> None:
    """Log verbosity is taken only by runtimes that read its env.

    Dropping it silently would let the recorded verbosity differ from the one that ran; same rule as
    the version axis.
    """
    if not runtime.agent_sdk_env and payload.agent_log_level is not None:
        raise ValidationFailed(LOG_LEVEL_NOT_APPLICABLE, code="log_level_not_applicable")


def _check_selection_axis(runtime: Runtime, payload: RunStart) -> None:
    """A selection is taken only by runtimes that read its env; same rule as log verbosity.

    Dropping it silently would run with tools on that the screen turned off, while history says off.
    """
    if not runtime.agent_sdk_env and payload.harness_selection is not None:
        raise ValidationFailed(SELECTION_NOT_APPLICABLE, code="selection_not_applicable")


def _check_config_specs_axis(runtime: Runtime, payload: RunStart) -> None:
    """`config_specs` is taken only by runtimes that take it (mini-swe-agent's `-c` list,
    browsecomp-plus-parity-agent's official arguments); same rule as log verbosity.

    Dropping it silently would record the chosen configs while the agent runs its defaults.
    """
    if not runtime.takes_config_specs and payload.config_specs is not None:
        raise ValidationFailed(CONFIG_SPECS_NOT_APPLICABLE, code="config_specs_not_applicable")


def _check_agent_options(runtime: Runtime, payload: RunStart) -> None:
    """Run options take only names and values the runtime and chosen version take; same rule as log
    verbosity.

    Silently dropping unknown names would record the chosen options while the agent runs with
    defaults. Value types and choices are checked here too: harbor checks before the job starts, but
    that refusal comes after the Job is up, so the requester would get a failed run instead of a
    422. Agent SDK runtimes are skipped; the agent checks its own options before the first turn.
    """
    options = payload.agent_options
    if options is None or runtime.agent_sdk_env:
        return
    declared = {option.name: option for option in runtime.options}
    misfit = [
        name
        for name, value in options.items()
        if name not in declared or not _option_fits(declared[name], value)
    ]
    if misfit:
        names = ", ".join(sorted(misfit))
        raise ValidationFailed(
            AGENT_OPTION_INVALID.format(options=names),
            code="agent_option_invalid",
            params={"options": names},
        )
    if "cost_limit" in options and any(
        spec.startswith("agent.cost_limit=") for spec in payload.config_specs or []
    ):
        # If two paths set the same value differently, the harness decides which wins, diverging
        # from the record.
        raise ValidationFailed(
            AGENT_OPTIONS_WITH_CONFIG_SPECS, code="agent_options_with_config_specs"
        )
    # Runtimes whose repo decides the version (pi) cannot know it at submission, so the range is
    # not checked.
    version = payload.agent_version if runtime.takes_version else None
    if version is None:
        return
    outside = [
        name if not _in_range(version, declared[name]) else f"{name}={value}"
        for name, value in options.items()
        if not _in_range(version, declared[name])
        or _version_key(version) < _version_key(dict(declared[name].value_since).get(value, "0"))
    ]
    if outside:
        names = ", ".join(outside)
        raise ValidationFailed(
            AGENT_OPTIONS_NOT_APPLICABLE.format(options=names, version=version),
            code="agent_options_not_applicable",
            params={"options": names, "version": version},
        )


def _option_fits(option: RuntimeOption, value: Any) -> bool:
    """Whether the value fits the option's type, choices and numeric shape."""
    if option.type == "string":
        if not isinstance(value, str):
            return False
        if option.choices:
            return value in option.choices
        return not option.numeric or _NUMERIC.fullmatch(value) is not None
    if option.type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, int | float) and not isinstance(value, bool)


_NUMERIC = re.compile(r"-?\d+(\.\d+)?")


def _version_key(version: str) -> tuple[int, ...]:
    """Release number as a tuple of numbers for comparison, dropping a leading `v` and a tail after
    the numbers (`-beta`)."""
    parts = version.lstrip("v").split(".")
    key = tuple(int(re.match(r"\d*", part).group() or 0) for part in parts)
    # Trailing zeros are dropped so `2.1` and `2.1.0` count as the same version.
    while key and key[-1] == 0:
        key = key[:-1]
    return key


def _in_range(version: str, option: RuntimeOption) -> bool:
    key = _version_key(version)
    return (option.since is None or key >= _version_key(option.since)) and (
        option.until is None or key <= _version_key(option.until)
    )


def _options_env(options: dict[str, Any]) -> str:
    """String for `AGENT_OPTIONS`: no spaces, non-ASCII not escaped.

    So its length counts the same as the screen's `JSON.stringify`.
    """
    return json.dumps(options, separators=(",", ":"), ensure_ascii=False)


def _check_options_env_length(runtime: Runtime, payload: RunStart) -> None:
    """Agent SDK options must fit in `AGENT_OPTIONS`, whose length the launcher bounds."""
    options = payload.agent_options
    if options is None or not runtime.agent_sdk_env:
        return
    if len(_options_env(options)) > MAX_AGENT_OPTIONS_ENV_LENGTH:
        raise ValidationFailed(
            AGENT_OPTIONS_TOO_LONG.format(max=MAX_AGENT_OPTIONS_ENV_LENGTH),
            code="agent_options_too_long",
            params={"max": MAX_AGENT_OPTIONS_ENV_LENGTH},
        )


async def _check_commit_on_branch(
    github: GitHubClient, runtime: Runtime, agent: Agent, payload: RunStart
) -> None:
    """Refuse commits outside the registered branch before the Job starts.

    Same rule as what the form can pick: the commit list calls the same function (`api/agents.py`).
    """
    if not runtime.requires_repo:
        return
    # The axis check above already filtered an empty commit for this runtime.
    try:
        commit = await github.commit_on_branch(agent.repo, agent.branch, payload.commit_sha)
    except GitHubNotFound as exc:
        raise ValidationFailed(
            COMMIT_OR_BRANCH_NOT_FOUND, code="commit_or_branch_not_found"
        ) from exc
    except GitHubError as exc:
        raise BadGateway(GITHUB_UNAVAILABLE, code="github_unavailable") from exc
    if commit is None:
        raise ValidationFailed(
            COMMIT_OFF_BRANCH.format(branch=agent.branch),
            code="commit_off_branch",
            params={"branch": agent.branch},
        )


async def _target_of(
    session: AsyncSession, payload: RunStart
) -> tuple[str, str | None, list[str], str | None]:
    """What to run, and the name of the task set it points at; read from the set when the
    submission points at one.

    Unlocked sets are locked here. A set that any run points at cannot have its name or tasks
    changed.
    """
    if payload.task_set_id is None:
        # The model already enforced that both are present (`_one_shape` in models/run.py). A
        # default is kept anyway because assert disappears under `python -O`. bench refuses an empty
        # list rather than expanding it to the whole dataset (`_build_job_request`).
        return payload.dataset or "", payload.dataset_version, payload.task_names or [], None

    task_set = await session.get(TaskSet, payload.task_set_id)
    if task_set is None:
        raise ValidationFailed(UNKNOWN_TASK_SET, code="unknown_task_set")
    task_set.locked = True
    return task_set.dataset, task_set.dataset_version, list(task_set.task_names), task_set.name


async def _model_limits(
    openrouter: OpenRouterClient,
    llm: LlmClient,
    provider: str,
    model: str,
    key: ApiKey,
    info: ModelInfo | None,
) -> ModelLimits:
    """Window size and output limit of the chosen model; unknown fields are None.

    Values come from the registration's destination, and fields it does not give are unknown. Why
    the repo keeps no per-model values is in the module docs of `services/model_limits.py`.

    Not taken from the screen because the server decides the model; numbers from the request would
    let the request steer even the agent's compaction decisions.

    Submission continues even if they cannot be read; one observation value must not block a run.
    The harness runs on its own defaults without the field, and agent SDK runs leave the three
    fields empty, drawn as '—' on screen.

    Where the values are read depends on the registration's destination: for official endpoints,
    the provider's model list (`_source_limits`); for gateways, `max_input_tokens` and
    `max_output_tokens` from the model info read with the user's registered key
    (`LlmClient.model_infos`). The former is used as the window size as is.

    Even when the name is openrouter, a stored address that is not public openrouter is read
    instead. The run calls that address (`_api_base`), so values from the public list would make the
    agent time summaries by a model it never calls. The model list the screen picks from splits the
    same way (`list_models` in `api/catalog.py`).
    """
    if points_at_its_official_api(provider, key.base_url):
        source = await _source_limits(openrouter, llm, provider, model, key)
    else:
        source = (
            None
            if info is None
            else ModelLimits(
                context_window=info.max_input_tokens, max_output_tokens=info.max_output_tokens
            )
        )
    limits = source or ModelLimits(context_window=None, max_output_tokens=None)
    # An output limit at or above the window size cannot be used as one: harnesses that send it as
    # the requested output budget (OpenHands' `max_completion_tokens`) are refused as soon as the
    # prompt has a single token. Some gateway models report the window as the output limit too.
    if (
        limits.context_window is not None
        and limits.max_output_tokens is not None
        and limits.max_output_tokens >= limits.context_window
    ):
        logger.warning(
            "max output tokens not below the context window, the run carries no output limit: "
            "provider=%s model=%s window=%d output=%d",
            provider,
            model,
            limits.context_window,
            limits.max_output_tokens,
        )
        return ModelLimits(context_window=limits.context_window, max_output_tokens=None)
    return limits


async def _source_limits(
    openrouter: OpenRouterClient,
    llm: LlmClient,
    provider: str,
    model: str,
    key: ApiKey,
) -> ModelLimits | None:
    """Limits given by an official endpoint's model list; None when missing or unreadable."""
    # List ids have no provider prefix: they are the rest after `provider_of` takes it. The id's own
    # first segment (google, openai) is also a provider name and must not be confused with it.
    model_id = model.split("/", 1)[-1]
    if points_at_openrouters_own_api(provider, key.base_url):
        try:
            models = await openrouter.list_models()
        except OpenRouterError:
            return None
        return next(
            (
                ModelLimits(
                    context_window=item.context_tokens, max_output_tokens=item.max_output_tokens
                )
                for item in models
                if item.id == model_id
            ),
            None,
        )
    try:
        return await llm.model_limits(
            provider, decrypt_api_key(key.key_ciphertext), model_id, base_url=key.base_url
        )
    except LlmProviderError as exc:
        # Providers with unknown endpoints, dead keys, unreachable proxies and timeouts land here;
        # none should block a submission.
        #
        # The reason is still logged: any of the four ends the same way, with limits dropped from
        # the harness settings, so without a record there is no telling which without rerunning.
        logger.warning(
            "model limits lookup failed, the run carries no limits from the endpoint: "
            "provider=%s: %s: %s",
            provider,
            type(exc).__name__,
            exc,
        )
        return None


async def _gateway_model_infos(llm: LlmClient, provider: str, key: ApiKey) -> dict[str, ModelInfo]:
    """Price and limits per gateway model visible with this key; an empty dict when unknown.

    Registrations pointing at official endpoints are not asked: the agent already knows that
    provider's models, and litellm's model info path does not exist there.

    Submission continues even if unreadable. Endpoints that are not litellm return 404 on that path,
    and the run goes with the agent's default limits and the cost the agent writes. Only the reason
    is logged, as for official lists (`_source_limits`).
    """
    if points_at_its_official_api(provider, key.base_url):
        return {}
    try:
        return await llm.model_infos(
            provider, decrypt_api_key(key.key_ciphertext), base_url=key.base_url
        )
    except LlmProviderError as exc:
        logger.warning(
            "model info lookup failed, the run keeps agent defaults: provider=%s: %s: %s",
            provider,
            type(exc).__name__,
            exc,
        )
        return {}


async def _backend_model_infos(
    session: AsyncSession,
    llm: LlmClient,
    run_by: str,
    provider: str,
    key: ApiKey,
    infos: dict[str, ModelInfo],
) -> dict[str, dict[str, Any]] | None:
    """Serving model table found on a gateway when the run address gives no price. Same shape as
    `_served_models`.

    Calling a router directly, without a gateway, leaves the serving model's name in the response,
    but the router gives no price. When the router's models are also registered on a gateway, the
    gateway model info gives, per entry, the backend address and model name it actually calls
    (`ModelInfo.backend_host`, `backend_model`). So, with no naming rule, entries whose backend
    address equals the run address are stored under their backend name. Some routers return the
    gateway `model_name` in the response as is, so every entry is stored under that name too; when
    the two names clash, the backend name wins.

    Gateway keys are used in the order the user registered them, stopping at the key that finds the
    backend's entries. Keys see different models, so stopping at one response could miss prices.
    Stopping does not look at prices: if a found entry has no price, that serving model's cost stays
    empty, and since the table is not empty `_launch` logs no warning. Key names are not used for
    lookup, since users choose them.

    None when the run address gives a price, or is a gateway or an official endpoint (OpenRouter
    and others), so that value is used as before; official endpoints never ask for gateway prices
    (`_gateway_model_infos`). An empty dict when no key finds it, and submission continues without
    a price (`_launch` logs a warning).
    """
    if points_at_its_official_api(provider, key.base_url) or any(
        _span_pricing(info) for info in infos.values()
    ):
        return None
    host = model_host(provider, key.base_url)
    gateway = get_settings().model_gateway_host.lower()
    if not host or not gateway or host == gateway:
        return None
    for candidate in await list_api_keys(session, run_by):
        if model_host(candidate.provider, candidate.base_url) != gateway:
            continue
        try:
            found = await llm.model_infos(
                candidate.provider,
                decrypt_api_key(candidate.key_ciphertext),
                base_url=candidate.base_url,
            )
        except LlmProviderError as exc:
            logger.warning(
                "gateway model info lookup failed, trying the next gateway key: "
                "provider=%s: %s: %s",
                candidate.provider,
                type(exc).__name__,
                exc,
            )
            continue
        backend: dict[str, str] = {}
        for name, info in found.items():
            if info.backend_host == host and info.backend_model:
                # With several entries for the same backend model, the first wins (as in
                # `model_infos`).
                backend.setdefault(info.backend_model, name)
        if backend:
            names = {name: name for name in found} | backend
            return {
                served: {"model": name, "pricing": _span_pricing(found[name])}
                for served, name in names.items()
            }
    return {}


def _served_models(model: str, gateway: dict[str, ModelInfo]) -> dict[str, dict[str, Any]]:
    """Table the Job pod uses to find, by an llm span's model name, the model that actually served
    the call and its price.

    Keys are the last segment of gateway model names; values are the model's full name (`model`)
    and price (`pricing`, `_span_pricing`). Only models with the same prefix as the chosen one are
    included. A router puts the model it picked per call in the response's `model` without the
    prefix, and that model is registered on the gateway under the same prefix. Steps of non-router
    models keep the chosen model's name, so the last segment maps back to the chosen model.

    Models without a known price are included too: their calls keep the serving model and tokens,
    with cost left empty (`priced` in `harbor/spans.py`).
    """
    namespace, slash, _ = model.split("/", 1)[-1].rpartition("/")
    prefix = namespace + slash
    return {
        name[len(prefix) :]: {"model": name, "pricing": _span_pricing(info)}
        for name, info in gateway.items()
        if name.startswith(prefix) and "/" not in name[len(prefix) :]
    }


def _span_pricing(info: ModelInfo | None) -> dict[str, float] | None:
    """Token prices for span cost, given only when both input and output prices are known.

    Unknown cache read and write prices count at the input price; litellm also prices cache tokens
    at the input price when those fields are empty. If either input or output price is unknown,
    nothing is given: pricing with one side only would record the run as cheaper than it was.
    """
    if info is None or info.input_cost_per_token is None or info.output_cost_per_token is None:
        return None
    return {
        "input": info.input_cost_per_token,
        "output": info.output_cost_per_token,
        "cache_read": (
            info.cache_read_cost_per_token
            if info.cache_read_cost_per_token is not None
            else info.input_cost_per_token
        ),
        "cache_write": (
            info.cache_write_cost_per_token
            if info.cache_write_cost_per_token is not None
            else info.input_cost_per_token
        ),
    }


async def get_run(session: AsyncSession, id: UUID) -> Run:
    # The path parameter is the UUID PK, not run_id (the harbor identifier).
    run = await session.get(Run, id)
    if run is None:
        raise NotFound(RUN_NOT_FOUND, code="run_not_found")
    return run


async def stop_run(
    session: AsyncSession, id: UUID, *, gcs: ObjectStore, usage_reader: SpanUsageReader | None
) -> Run:
    """Stop a running run and record its row as stopped.

    Does not stop based on the row alone. Lists do not recover status, so runs already finished on
    the cluster stay running; overwriting them with stopped, which is TERMINAL, would settle grading
    and cost at 0. If the recovered result is terminal there is nothing to stop, so it is refused.
    """
    run = await sync_status(
        await get_run(session, id), gcs=gcs, usage_reader=usage_reader, wait_for_lock=True
    )
    if run.status in TERMINAL:
        raise Conflict(ALREADY_FINISHED, code="run_already_finished")
    with suppress(NotFound):
        # A Job that is already gone is the target state too; all that is left is settling the row.
        await bench.stop(run.run_id, run.cluster)
    run.status = RunStatus.STOPPED
    # Keep finished trials' grading on the row. `sync_status` returns terminal states on its first
    # line, so this is the only chance; left empty, the screen would show 0 Score and heatmap while
    # the task list has rows. Even without artifacts, the progress uploaded while running has it.
    await _apply_published(run, gcs=gcs, usage_reader=usage_reader)
    # The stop time is known, so it is filled; left empty, the history Duration would stay blank
    # forever with nothing to recover it from, since the Job is deleted and there are no artifacts.
    # Readers keep this value from skewing average run times.
    run.finished_at = _naive_utc(datetime.now(UTC))
    return run


async def _published_progress(gcs: ObjectStore, run: Run) -> RunProgress | None:
    """Return the progress validated as `RunProgress`. Another reader of the same file
    (`_parsed_progress`) already validates everything, so passing a raw dict would put two contracts
    on one file. Unvalidated values would also fail not here but on column types: a non-numeric
    `cost_usd` would blow up at the DB flush after `bench.stop` already ran, defeating the reason
    this function swallows failures.

    Validation being all or nothing is accepted: the publisher always includes all four keys
    (`_snapshot` and `_usage` in `harbor/plugins/progress.py`) and the sibling reader already
    requires the same, so the two readers are kept aligned.

    Only the reason is logged, not the consequence, since what absence means differs per caller: on
    the finalization path, where progress is the only source, metrics go empty; on a path that
    already filled from the totals and only wants trace keys, nothing is lost. `_apply_published`
    says that.

    On GCS failure, reads up to `SETTLE_USAGE_ATTEMPTS` times, for the same reason as `_span_usage`:
    finalization reads this once, and if it cannot, the metrics settle empty.
    """
    for attempt in range(1, SETTLE_USAGE_ATTEMPTS + 1):
        try:
            content = await _read_artifact(gcs, run, PROGRESS_FILE)
            break
        except GCSNotFound:
            return None
        except GCSError as exc:
            logger.info(
                "progress lookup failed: run_id=%s attempt=%d: %s: %s",
                run.run_id,
                attempt,
                type(exc).__name__,
                exc,
            )
            if attempt == SETTLE_USAGE_ATTEMPTS:
                return None
    try:
        return RunProgress.model_validate_json(content)
    except ValueError as exc:
        # ValidationError subclasses ValueError, so shape mismatches fold here too.
        logger.info(
            "progress lookup failed: run_id=%s: %s: %s", run.run_id, type(exc).__name__, exc
        )
        return None


def _apply_progress(
    run: Run, published: RunProgress | None, spans: TraceUsage, per_trial: TraceUsage | None
) -> None:
    """Copy what progress knows onto a row settled as terminal.

    `sync_status` returns terminal states on its first line, so the moment of settling is the only
    chance to fill these; left empty, ending would mean losing the metrics, with no way to see the
    results graded so far or the money spent. There are two callers because there are two places
    that settle: a stop pressed by a person (`stop_run`), and the poll that settles runs with
    neither Job nor artifacts as failed (`sync_status`).

    The denominator counts only trials that reached grading. Counting every started trial would
    count ungraded ones as failures, against this screen's rule of not recording ungraded as failed
    (`_as_problem` empties such trials' reward). The pass rate holds only with the same basis as the
    numerator, and the path reading the totals also counts only tasks with results, so all three
    places share one rule.

    `cancelled` means the phase ended but the grader never ran, so there is no score. harbor emits
    it only when the trial task is cancelled within the process (`run` in harbor `trial/trial.py`
    emits it on `asyncio.CancelledError`): not on the stop path, where the Job dies, but when a
    sibling trial fails and the TaskGroup collapses. Counting it in the denominator would turn
    ungraded trials back into failures.

    Usage is written by `_apply_usage`. Progress `usage` is what the publisher copied from the
    harbor job totals (`_usage` in `harbor/plugins/progress.py`), so it lacks trials running at the
    moment of settling, and no run has reasoning tokens there; span sums fill those gaps.
    `per_trial` is the value `_apply_usage` takes.
    """
    if published is None:
        return
    graded = [
        trial for trial in published.trials if trial.phase == "done" and trial.reward is not None
    ]
    passed = [trial for trial in graded if score_config(run.benchmark).passes(trial.reward)]
    run.reward_sum = score_metric(run.benchmark).reward_sum(graded)
    # The reward sum takes each task's highest reward (`ScoreMetric.reward_sum`), so runs with that
    # sum count the denominator and passes per task, not per trial: the same unit as `done` and
    # `resolved` in `_apply_published`, which settles from the job totals. Counting only passes per
    # trial would let `resolved` exceed `done` when one task has two full-score trials.
    if run.reward_sum is not None:
        run.done = len({trial.task for trial in graded})
        run.resolved = len({trial.task for trial in passed})
    else:
        run.done = len(graded)
        run.resolved = len(passed)
    _apply_usage(run, published.usage, spans, per_trial)


async def _apply_published(
    run: Run, *, gcs: ObjectStore, usage_reader: SpanUsageReader | None
) -> None:
    """Copy progress and span sums onto a settled row together.

    One function because both values come from the same object: progress holds each trial's
    `trace_id`, read once and used for both grading and the span lookup.
    """
    published = await _published_progress(gcs, run)
    if published is None:
        logger.warning("run metrics stay empty, progress was unreadable: run_id=%s", run.run_id)
    spans, span_costs, trial_spans = await _span_usage(usage_reader, run, published)
    # Open only finished trials. The progress plugin uploads their directories in the END hook
    # (`_record` in `harbor/plugins/progress.py`); running or cancelled trials have no artifacts.
    done = [trial.trial for trial in published.trials if trial.phase == "done"] if published else []
    results = await _read_trials(gcs, run, done, RESULT_FILE)
    # Without progress `_apply_progress` writes no usage, so no values are picked either; doing so
    # would build unused sums and log misleading warnings for unreadable artifacts.
    picked = _picked_trials(run, done, results, trial_spans) if published else None
    _apply_progress(run, published, spans, _per_trial_usage(done, picked, trial_spans))
    if published:
        _apply_model_usage(run, done, picked, trial_spans)
    await _apply_trial_costs(
        gcs, run, done, results, span_costs, trial_spans, priced=_priced(run, published)
    )
    # Span sums of trials running at the stop end there, smaller than finished ones; mixing them in
    # would lower the average.
    done_spans = {name: trial_spans[name] for name in done if name in trial_spans}
    run.trial_metrics = _trial_metrics(done, results, done_spans)
    run.trial_tool_calls = _trial_tool_calls(done_spans)
    run.trial_model_order = _trial_model_order(done_spans)
    run.trial_tasks = _trial_tasks(run, done, results)
    stopped = (
        [_with_full_task(run, _as_problem(run, trial, None)) for trial in published.trials]
        if published
        else []
    )
    run.trial_rewards = _trial_rewards(stopped)


def _apply_usage(
    run: Run,
    reported: JobUsage | ProgressUsage,
    spans: TraceUsage,
    per_trial: TraceUsage | None,
) -> None:
    """Copy tokens and cost onto the row: the sum of values picked per finished trial (`per_trial`)
    when there is one.

    Picked per trial because each source misses calls in different places. Reported values
    (`agent_result`) are entirely empty for trials that ended on a timeout without a final report
    (agent SDK); spans miss cut-off calls (terminus-2, see the comment on
    `Runtime.span_cost_first`). Picking one source for a whole run loses, either way, the trials
    only the other knows. `_per_trial_usage` describes how it picks.

    Without `per_trial`, the older rule applies: if the reported totals have any axis, all four are
    used as is, and span sums are used only when they are entirely empty. Axes are not picked
    separately because the two sources count different ranges: reported values total finished
    trials, span sums cover the run's whole trace, and mixing them would give stopped runs rows with
    `tokens_cached` above `tokens_input`.

    Only reasoning tokens always come from spans: harbor's `AgentContext` has no room for them, so
    they never reach the totals (`JobUsage` in `models/run.py`) and there is nothing reported to
    compare. Runs with `per_trial` take reasoning tokens from that sum too, so stopped runs do not
    mix in trials that were still running.

    Only cost_usd folds to 0: it is NOT NULL and needs a value, and there "did not say" becomes the
    same as "used none".
    """
    axes = per_trial or _reported_axes(reported) or spans
    run.tokens_input = axes.tokens_input
    run.tokens_output = axes.tokens_output
    run.tokens_cached = axes.tokens_cached
    run.tokens_reasoning = (per_trial or spans).tokens_reasoning
    run.cost_usd = axes.cost_usd or 0


def _reported_axes(reported: JobUsage | ProgressUsage) -> JobUsage | ProgressUsage | None:
    """Reported values as is if any is present; None when all four are empty, so the caller
    switches.

    0 is a report: "used none" is a fact the source stated, not an absence.
    """
    axes = (
        reported.tokens_input,
        reported.tokens_output,
        reported.tokens_cached,
        reported.cost_usd,
    )
    return reported if any(axis is not None for axis in axes) else None


# Usage fields of one trial. Same names as span sums (`SpanUsageReader.sum_usage`), so the two
# sources compare and add field by field. Reported values have no reasoning tokens, so they are not
# here (`_apply_usage`).
_TRIAL_USAGE_AXES = ("tokens_input", "tokens_output", "tokens_cached", "cost_usd")


def _per_trial_usage(
    names: list[str],
    picked: list[dict[str, Any]] | None,
    trial_spans: dict[str, dict[str, Any]],
) -> TraceUsage | None:
    """Usage summed from, per finished trial, whichever of the reported values and span sum counted
    more tokens.

    The larger is taken as closer to reality because neither source counts more calls than were
    made; in observed trials where the two sources disagreed, spans were always the smaller (on some
    terminus-2 timeout trials spans held 74 to 98% of the reported value). The larger is chosen by
    input plus output tokens, and on a tie the reported value wins.

    The four fields of one trial come from the one chosen source; picking per field would give
    trials with `tokens_cached` above `tokens_input`. Trials with entirely empty reported values end
    up using spans, and trials without spans the reported values.

    None if any trial's artifacts could not be read, so `_apply_usage` falls back to the older rule:
    harbor's job totals may already include that trial's report, which cannot be seen here, so
    counting spans alone would lose the reported share. Also None when no trial finished.
    """
    if picked is None:
        return None
    return TraceUsage(
        **{axis: _summed(one.get(axis) for one in picked) for axis in _TRIAL_USAGE_AXES},
        tokens_reasoning=_summed(
            (trial_spans.get(name) or {}).get("tokens_reasoning") for name in names
        ),
    )


def _picked_trials(
    run: Run,
    names: list[str],
    results: list[str | BaseException],
    trial_spans: dict[str, dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Usage picked per trial, in `names` order; `_per_trial_usage` explains the picking and when it
    is None. The sum and the per serving model rows (`_apply_model_usage`) use the same values."""
    if not names:
        return None
    picked: list[dict[str, Any]] = []
    for name, result in zip(names, results, strict=True):
        reported = _trial_report(result)
        if reported is None:
            logger.warning(
                "a finished trial's result is unreadable, the run keeps the job totals: "
                "run_id=%s trial=%s",
                run.run_id,
                name,
            )
            return None
        span = trial_spans.get(name) or {}
        picked.append(reported if _counted(reported) >= _counted(span) else span)
    return picked


# Fields kept per serving model. Values picked per trial have no reasoning tokens, so there are
# none. `llm_calls` comes only from spans; picked tokens have no call count, so the remainder of the
# None row is not computed for it.
_MODEL_USAGE_AXES = ("tokens_input", "tokens_output", "tokens_cached", "cost_usd", "llm_calls")
_MODEL_TOKEN_AXES = ("tokens_input", "tokens_output", "tokens_cached")


def _apply_model_usage(
    run: Run,
    names: list[str],
    picked: list[dict[str, Any]] | None,
    trial_spans: dict[str, dict[str, Any]],
) -> None:
    """Write tokens and cost per serving model, per trial (`trial_model_usage`) and for the whole
    run (`model_usage`).

    Per trial, the rows sum to the tokens picked for that trial (`_picked_trials`). The whole run is
    that sum, equal to the run tokens `_apply_usage` writes from `per_trial`. If the two sources
    disagree on one axis, only that axis's sum is off (`_trial_model_usage`). The model is the
    serving model written on the span (`priced` in `harbor/spans.py`); shares of spans with no
    model, and picked tokens missing from spans (calls absent from the trajectory, such as ones cut
    off by a timeout), go into the row whose `model` is None, never into another model, since nobody
    knows which model served them.

    Cost is span cost summed per model. Shares missing from spans have no model to price by, so add
    no cost; the rows' cost sum may differ from per-task cost (`trial_costs`).

    Without per-trial picks (`_picked_trials` is None) both fields stay empty: run tokens come from
    the older rule, leaving nothing for the rows to sum to.
    """
    if picked is None:
        run.trial_model_usage = None
        run.model_usage = None
        return
    trials = {
        name: _trial_model_usage(
            chosen,
            (trial_spans.get(name) or {}).get("models") or {},
            (trial_spans.get(name) or {}).get("model_calls") or {},
        )
        for name, chosen in zip(names, picked, strict=True)
    }
    run.trial_model_usage = {name: rows for name, rows in trials.items() if rows}
    run.model_usage = _merged_model_usage(row for rows in trials.values() for row in rows)


def _trial_model_usage(
    chosen: dict[str, Any],
    models: dict[str | None, dict[str, Any]],
    calls: dict[str | None, int] | None = None,
) -> list[dict[str, Any]]:
    """Rows per serving model for one trial; what is left of the picked tokens after each span
    model's share goes in the None row.

    `calls` is the `llm` call count per span model; a model with only usage-less calls still gets a
    row.

    The picking rule (`_counted`) uses input plus output, so on other axes the chosen source can
    count less than spans, and the remainder is decided per axis. Axes the pick does not know (no
    field in the reported values) mean the trial's tokens are unknown, so no remainder is computed.
    Axes where the pick is below the span sum get a remainder of 0, to avoid negative tokens, and
    their rows then sum to more than the picked tokens.
    """
    rows = {
        model: {axis: axes.get(axis) for axis in _MODEL_USAGE_AXES}
        for model, axes in models.items()
    }
    for model, count in (calls or {}).items():
        rows.setdefault(model, dict.fromkeys(_MODEL_USAGE_AXES))["llm_calls"] = count
    rest = {
        axis: (
            None
            if chosen.get(axis) is None
            else max(chosen[axis] - sum((axes.get(axis) or 0) for axes in models.values()), 0)
        )
        for axis in _MODEL_TOKEN_AXES
    }
    if any(rest.values()):
        unknown = rows.setdefault(None, dict.fromkeys(_MODEL_USAGE_AXES))
        for axis, value in rest.items():
            if value:
                unknown[axis] = (unknown[axis] or 0) + value
    return [{"model": model, **axes} for model, axes in rows.items()]


def _merged_model_usage(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add rows per model, ordered by model name with None last."""
    merged: dict[str | None, dict[str, Any]] = {}
    for row in rows:
        into = merged.setdefault(row["model"], dict.fromkeys(_MODEL_USAGE_AXES))
        for axis in _MODEL_USAGE_AXES:
            into[axis] = add_reported(into[axis], row[axis])
    return [
        {"model": model, **merged[model]}
        for model in sorted(merged, key=lambda model: (model is None, model or ""))
    ]


def _routed(run: Run, span: dict[str, Any] | None) -> bool:
    """Whether this trial's spans have a serving model other than the run model; true for runs that
    chose a router."""
    model = run.model.split("/", 1)[-1]
    return any(
        served is not None and served != model for served in ((span or {}).get("models") or {})
    )


def _trial_report(result: str | BaseException) -> dict[str, Any] | None:
    """Usage reported in the trial `result.json`, as `_TRIAL_USAGE_AXES` fields; None for unreadable
    artifacts."""
    if not isinstance(result, str):
        return None
    try:
        return parse_trial_tokens(result) | {"cost_usd": parse_trial_cost(result)}
    except HarborResultError:
        return None


def _counted(usage: dict[str, Any]) -> int:
    """Token count compared when picking; empty fields count as 0."""
    return (usage.get("tokens_input") or 0) + (usage.get("tokens_output") or 0)


async def _span_usage(
    usage_reader: SpanUsageReader | None, run: Run, published: RunProgress | None
) -> tuple[TraceUsage, dict[str, float], dict[str, dict[str, Any]]]:
    """Tokens and cost summed over this run's trace, plus per-trial cost and span sums; all three
    empty when there is nowhere to ask.

    Per-trial cost comes along because the same response already carries the breakdown per trace;
    summing and discarding it would leave a repeat of the same lookup per request as the only way to
    get per-task cost. Trials without a value get no key, since a null reads the same as a missing
    key.

    Span sums come per trial from the same response, used by `_trial_metrics`. For runtimes that
    send no `_meta`, tool calls exist only in the trace, so `_trial_counts` falls back to them. They
    are counted from the same objects, so there is no reason to ask separately.

    Trial artifacts are not opened one by one: the keys are already in progress
    (`TrialProgress.trace_id`), so there is no reason for one GCS round trip per trial. Runs without
    that object have no keys and get empty values: runs older than this feature and runs outside a
    Job, which are also why `trial_trace_id` falls back to artifacts.

    Called only at the moment of settling, so once per run; `sync_status` returns terminal states
    on its first line, so polling does not repeat it.

    Failures are swallowed: the value is for observation, and one failed read breaking finalization
    would lose status and grading too. Before swallowing, it asks up to `SETTLE_USAGE_ATTEMPTS`
    times. A settled row gets no second chance, since `sync_status` returns it on its first line,
    and the reads are one listing plus one per object, so any single failure would freeze the value
    empty. The reader remembers objects it has read, so asking again reads only the failed ones.

    After summing, the reader's entry for the trace is cleared. The only place that asks about a
    settled run again is the fallback in `_trial_costs`, which runs only for runs with an empty
    stored map. Clearing makes that fallback's first request read objects from the start, but
    keeping it would let every settled run hold an entry for the life of the process.
    """
    empty = TraceUsage(
        tokens_input=None,
        tokens_output=None,
        tokens_cached=None,
        tokens_reasoning=None,
        cost_usd=None,
    )
    trials = published.trials if published else []
    traces = [item.trace_id for item in trials if item.trace_id]
    if usage_reader is None or not traces:
        return empty, {}, {}
    for attempt in range(1, SETTLE_USAGE_ATTEMPTS + 1):
        try:
            sums = await usage_reader.sum_usage(traces)
            break
        except GCSError as exc:
            if attempt < SETTLE_USAGE_ATTEMPTS:
                logger.warning(
                    "span usage lookup failed, retrying: run_id=%s attempt=%d: %s: %s",
                    run.run_id,
                    attempt,
                    type(exc).__name__,
                    exc,
                )
                continue
            logger.error(
                "span usage lookup failed, span sums and trial costs stay empty: run_id=%s: %s: %s",
                run.run_id,
                type(exc).__name__,
                exc,
            )
            return empty, {}, {}
    usage = TraceUsage(
        tokens_input=_summed(one.get("tokens_input") for one in sums.values()),
        tokens_output=_summed(one.get("tokens_output") for one in sums.values()),
        tokens_cached=_summed(one.get("tokens_cached") for one in sums.values()),
        tokens_reasoning=_summed(one.get("tokens_reasoning") for one in sums.values()),
        cost_usd=_summed(one.get("cost_usd") for one in sums.values()),
    )
    costs = {
        item.trial: cost
        for item in trials
        if item.trace_id and (cost := sums.get(item.trace_id, {}).get("cost_usd")) is not None
    }
    by_trial = {item.trial: sums[item.trace_id] for item in trials if item.trace_id in sums}
    usage_reader.forget(traces)
    return usage, costs, by_trial


async def update_run(session: AsyncSession, id: UUID, payload: RunUpdate) -> Run:
    """Change tags. Status is not recovered, since a tags-only request would otherwise ask the
    cluster and GCS."""
    run = await get_run(session, id)
    # Already normalized by the request model (`normalize_tags` in `models/run.py`). A new list is
    # assigned: JSON columns do not see in-place edits as changes, so they would not save.
    run.tags = payload.tags
    await session.flush()
    return run


async def delete_run(session: AsyncSession, id: UUID) -> None:
    """Delete one run from the cluster and history; GCS artifacts stay.

    The cluster is cleaned before the row is deleted; in the other order, a cleanup failure would
    leak without a trace.
    """
    run = await get_run(session, id)
    await bench.purge(run.run_id, run.cluster)
    variant_id = run.variant_id
    await session.delete(run)
    await drop_empty_variants(session, {variant_id})


async def drop_empty_variants(session: AsyncSession, variant_ids: set[UUID]) -> None:
    """Delete Run variants with no repeats left; kept, they would show as empty Runs on the
    experiment screen."""
    await session.flush()
    left = select(Run.variant_id).where(Run.variant_id.in_(variant_ids))
    await session.execute(
        delete(RunVariant).where(RunVariant.id.in_(variant_ids), RunVariant.id.not_in(left))
    )


async def drop_unused_agents(session: AsyncSession, agent_ids: set[UUID]) -> None:
    """Delete agents linked to no Experiment and with no runs; kept, unused agents would keep
    holding globally unique names."""
    await session.flush()
    # Lock the agent rows before looking at remaining links. Unlocked, two Experiments removing at
    # once would miss each other's uncommitted deletes and neither would delete, and overlapping
    # with a concurrent `add_agent` would violate the FK. The later transaction waits for the
    # earlier commit and then runs the DELETE below on a fresh snapshot.
    await session.execute(
        select(Agent.id).where(Agent.id.in_(agent_ids)).order_by(Agent.id).with_for_update()
    )
    linked = select(ExperimentAgent.agent_id).where(ExperimentAgent.agent_id.in_(agent_ids))
    used = select(Run.agent_id).where(Run.agent_id.in_(agent_ids))
    await session.execute(
        delete(Agent).where(
            Agent.id.in_(agent_ids),
            Agent.id.not_in(linked),
            Agent.id.not_in(used),
        )
    )


async def variant_repeats(session: AsyncSession, variant_id: UUID) -> list[Run]:
    if await session.get(RunVariant, variant_id) is None:
        raise NotFound(VARIANT_NOT_FOUND, code="variant_not_found")
    rows = await session.scalars(
        select(Run)
        .where(Run.variant_id == variant_id, Run.kind == RunKind.BENCHMARK)
        .order_by(Run.created_at)
    )
    return list(rows)


async def stop_variant(
    session: AsyncSession,
    variant_id: UUID,
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> list[Run]:
    """Stop every running repeat of a Run; history keeps each repeat as stopped.

    Repeats whose row is running but which already finished on the cluster are skipped, judged from
    the status `stop_run` recovers.
    """
    repeats = await variant_repeats(session, variant_id)
    unfinished = [run for run in repeats if run.status in UNFINISHED]
    if not unfinished:
        raise Conflict(NOTHING_TO_STOP, code="nothing_to_stop")
    for run in unfinished:
        with suppress(Conflict):
            await stop_run(session, run.id, gcs=gcs, usage_reader=usage_reader)
        # Commit per repeat. If a later repeat's bench.stop fails and rolls back, the stopped
        # records of Jobs already stopped would vanish too and the rows would stay running.
        await session.commit()
    return repeats


async def update_variant_tags(
    session: AsyncSession, variant_id: UUID, payload: RunUpdate
) -> list[Run]:
    """Put the same tags on every repeat of a Run; Compare and filters read tags per repeat."""
    repeats = await variant_repeats(session, variant_id)
    for run in repeats:
        run.tags = list(payload.tags)
    await session.flush()
    return repeats


async def delete_variant(session: AsyncSession, variant_id: UUID) -> None:
    """Delete a Run with its repeats and forks; GCS artifacts stay.

    Running Jobs and run-only Secrets are cleaned up before the rows are deleted (same order as
    `delete_run`). Fork rows point at this variant too, so leaving them would block deleting it.
    """
    if await session.get(RunVariant, variant_id) is None:
        raise NotFound(VARIANT_NOT_FOUND, code="variant_not_found")
    runs = list(await session.scalars(select(Run).where(Run.variant_id == variant_id)))
    for run in runs:
        await bench.purge(run.run_id, run.cluster)
    for run in runs:
        await session.delete(run)
    await drop_empty_variants(session, {variant_id})


async def add_repeat(
    session: AsyncSession,
    variant_id: UUID,
    *,
    viewer: SignedInUser,
    openrouter: OpenRouterClient,
    llm: LlmClient,
    github: GitHubClient,
    registry: HarborRegistryClient,
) -> Run:
    """Add one more queued repeat with the same conditions to a Run.

    The conditions are rebuilt from the last repeat's record. Compare requires a group's repeats to
    share one `batch_id`, so for a Run started alone without a batch, a new `batch_id` is put on the
    existing repeat too.
    """
    # Lock the variant row so concurrent requests do not count the same number.
    await session.execute(select(RunVariant).where(RunVariant.id == variant_id).with_for_update())
    repeats = await variant_repeats(session, variant_id)
    if not repeats:
        raise NotFound(VARIANT_NOT_FOUND, code="variant_not_found")
    if len(repeats) >= MAX_REPEATS:
        raise ValidationFailed(REPEATS_FULL, code="repeats_full")
    last = repeats[-1]
    payload = _repeat_payload(last)
    run_by = viewer.email
    target = await _resolve_target(session, payload, github=github, registry=registry)
    prepared = await _prepare(
        session, payload, target, run_by=run_by, openrouter=openrouter, llm=llm
    )
    batch_id = last.batch_id
    if batch_id is None:
        batch_id = uuid4()
        for run in repeats:
            run.batch_id = batch_id
    base = variant_name(last.run_name)
    number = len(repeats) + 1
    return await _launch(
        session,
        payload,
        prepared,
        run_by=run_by,
        run_name=_repeat_name(base, number, number, variant=None),
        batch_id=batch_id,
        group_name=last.group_name,
        variant=last.variant,
        cluster=await execution_clusters.for_account(session, run_by, get_settings()),
    )


def _repeat_payload(run: Run) -> RunStart:
    """Turn one repeat's record back into a submission with the same conditions; 422 if the record
    does not fit submission rules.

    The version is the commit for repo runtimes, otherwise the release number kept in `agent_ref`
    (`_launch`). Runs submitted with a task set point at it again, so Compare's task set key
    matches.
    """
    if run.agent_id is None:
        raise ValidationFailed(
            REPEAT_NOT_REPRODUCIBLE.format(reasons="it has no registered agent"),
            code="repeat_without_agent",
        )
    fields: dict[str, Any] = {
        "run_name": run.run_name,
        "tags": run.tags or [],
        "experiment_id": run.experiment_id,
        "agent_id": run.agent_id,
        "commit_sha": run.agent_git_sha,
        "agent_version": None if run.agent_git_sha else (run.agent_ref or None),
        "model": run.model,
        "n_concurrent_trials": run.n_concurrent_trials,
        "agent_log_level": run.agent_log_level,
        "harness_selection": run.harness_selection,
        "config_specs": run.config_specs,
        "agent_options": run.agent_options,
        "verifier_model": run.verifier_model,
        "key_source": run.key_source.value,
    }
    if run.timeout_multiplier is not None:
        fields["timeout_multiplier"] = run.timeout_multiplier
    if run.task_set_id is not None:
        fields["task_set_id"] = run.task_set_id
    else:
        fields |= {
            "dataset": run.benchmark,
            "dataset_version": run.subset or None,
            "task_names": run.task_names,
        }
    try:
        return RunStart.model_validate(fields)
    except ValidationError as exc:
        reasons = "; ".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()
        )
        raise ValidationFailed(
            REPEAT_NOT_REPRODUCIBLE.format(reasons=reasons),
            code="repeat_not_reproducible",
            params={"reasons": reasons},
        ) from exc


async def run_capacity(session: AsyncSession, cluster: str) -> RunCapacity:
    """Counted from `runs`. Held in the process, slots taken by running runs would vanish right
    after a restart. Finished runs release slots when `sync_unfinished_forever` moves their status.

    One slot is one pod. Each run starts as many trial pods as concurrent trials plus one runner
    pod, and the bench namespace's pods quota counts both. Counting only trials would let studio
    accept more single-trial runs (forks) while pod creation is blocked by the quota.

    Quotas are per cluster, so only that cluster's rows are counted and compared with its limit
    (`Target.max_total_concurrent_trials`).
    """
    limit = execution_clusters.target(get_settings(), cluster).max_total_concurrent_trials
    trials, runs = (
        await session.execute(
            select(func.coalesce(func.sum(Run.n_concurrent_trials), 0), func.count(Run.id)).where(
                Run.status.in_(UNFINISHED), Run.cluster == cluster
            )
        )
    ).one()
    in_use = trials + runs
    return RunCapacity(limit=limit, in_use=in_use, available=max(0, limit - in_use))


async def list_runs(
    session: AsyncSession,
    *,
    benchmark: str | None = None,
    subset: str | None = None,
    viewer: SignedInUser | None = None,
) -> list[Run]:
    """With `viewer`, only runs in Experiments that user can see."""
    # The screen's run date column is started_at, so sorting uses the same axis to match the screen.
    # Runs not started yet have none and use created_at instead; with nulls in a desc sort, Postgres
    # puts them first and sqlite last, so the order would differ per environment.
    ordering = func.coalesce(Run.started_at, Run.created_at).desc()
    query = select(Run).order_by(ordering)
    if benchmark is not None:
        query = query.where(Run.benchmark == benchmark)
    if subset is not None:
        query = query.where(Run.subset == subset)
    return list(await session.scalars(query.where(run_access.seen_by(viewer))))


async def unfinished_runs(
    session: AsyncSession, *, experiment_id: UUID, viewer: SignedInUser | None = None
) -> list[Run]:
    """Unfinished runs of one Experiment, limited by `viewer` like `list_runs`."""
    query = select(Run).where(
        Run.variant_id.in_(select(RunVariant.id).where(RunVariant.experiment_id == experiment_id)),
        Run.status.in_(UNFINISHED),
        run_access.seen_by(viewer),
    )
    return list(await session.scalars(query))


async def sync_status(
    run: Run,
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
    wait_for_lock: bool = False,
) -> Run:
    """Recover an unfinished row's status from the cluster and artifacts.

    Two sources because neither alone can settle history. A Job ends and disappears after
    `ttlSecondsAfterFinished`, after which its phase cannot be asked, and artifacts do not exist
    while the run goes. So the cluster is asked first, and when the Job ended or cannot be asked,
    artifacts take over.

    Settling happens only when absence is confirmed. Failing to reach the cluster differs from a
    missing Job, and failing to read GCS differs from missing artifacts; treating them alike would
    freeze every running run as failed on one outage.

    This function is the only writer and does not commit; the caller does (deps for request
    sessions, `sync_unfinished_once` for the periodic update).
    """
    if run.status in TERMINAL:
        return run
    gone = False  # Job confirmed missing; failed lookups never get here.
    try:
        job = await bench.get(run.run_id, run.cluster)
    except NotFound:
        job, gone = None, True
    except Exception:
        # Cluster outage or missing setup. Update failures must not block reads, so everything is
        # caught. Only failures that reached the API server translate to AppError, so environments
        # without connection settings raise ConfigException as is (`KubernetesError` in
        # providers/k8s/cluster.py). Caught but logged: the periodic update passes here all the
        # time, so without a log a cluster outage would silently hold every unfinished run's status.
        logger.warning("could not query the cluster for run %s", run.run_id, exc_info=True)
        job = None

    if job is not None:
        if job.phase is bench.BenchPhase.PENDING:
            return run
        if job.phase is bench.BenchPhase.RUNNING:
            run.status = RunStatus.RUNNING
            run.started_at = run.started_at or _naive_utc(job.started_at)
            return run
        if job.phase is bench.BenchPhase.FAILED:
            # The cluster ended it as failed. Clean artifacts do not make it a success: the totals
            # of a run cut off midway simply lack the trials that never ran.
            #
            # Returning here keeps that rule; falling through, the totals path below would overwrite
            # the run as COMPLETED. That is why the three settling places cannot merge, and only the
            # call copying progress sits here separately.
            _finish(run, RunStatus.FAILED, job)
            await _apply_published(run, gcs=gcs, usage_reader=usage_reader)
            return run

    if job is None and not gone:
        # The cluster could not be asked. Whether the Job was FAILED is unknown, so artifacts alone
        # do not settle it; doing so would reverse the rule just above, since a cut-off run's totals
        # look clean and terminal states never reopen.
        return run

    try:
        content = await _read_artifact(gcs, run, RESULT_FILE)
        ungraded = ungraded_errored_trials(content)
        problems = parse_job_result(content, benchmark=run.benchmark)
        usage = parse_job_usage(content)
    except GCSNotFound:
        # No artifacts. If the Job is gone too, there is nothing more to recover for this run.
        if gone:
            _finish(run, RunStatus.FAILED, job)
            # Copy progress while settling, for the same reason as stopping: without this line done,
            # resolved and cost_usd settle at 0, and `/results` falls back to progress for that run,
            # showing 0 Score with rows in the task list. Plain polling gets here without anyone
            # pressing Stop.
            await _apply_published(run, gcs=gcs, usage_reader=usage_reader)
        return run
    except (GCSError, HarborResultError):
        # Unreadable is not the same as missing; leave it to the next read.
        return run

    # A run whose exception trials were all graded still ran to the end; its score is measured and
    # included in harbor's mean. If any exception trial was not graded, the 0.0 in its place is a
    # filler, and the run must not enter the totals.
    _finish(run, RunStatus.FAILED if ungraded else RunStatus.COMPLETED, job)
    # The count is recorded too. Above 0, the Job ran to the end and only those trials went
    # ungraded, so Compare can count the graded trials. Settling from a failed Job or without
    # artifacts never reaches this line, so it stays null.
    run.ungraded_trials = ungraded
    names = trial_names(content)
    published = await _published_progress(gcs, run)
    spans, span_costs, trial_spans = await _span_usage(usage_reader, run, published)
    results = await _read_trials(gcs, run, names, RESULT_FILE)
    picked = _picked_trials(run, names, results, trial_spans)
    _apply_usage(run, usage, spans, _per_trial_usage(names, picked, trial_spans))
    _apply_model_usage(run, names, picked, trial_spans)
    await _apply_trial_costs(
        gcs, run, names, results, span_costs, trial_spans, priced=_priced(run, published)
    )
    run.tool_calls, run.compactions = _trial_counts(names, results, trial_spans)
    run.trial_metrics = _trial_metrics(names, results, trial_spans)
    run.trial_rewards = _trial_rewards(problems)
    run.trial_tool_calls = _trial_tool_calls(trial_spans)
    run.trial_model_order = _trial_model_order(trial_spans)
    run.trial_tasks = _trial_tasks(run, names, results)
    # Grading and usage are in the same artifacts; without filling them here, finished runs' Score
    # and cost would stay 0.
    #
    # Some runs list one trial under both reward and exception, so counting rows would make done
    # exceed the real trial count.
    #
    # Counted after writing `trial_tasks`: task names in the totals have their last segment cut to
    # 32 characters, so tasks sharing a prefix merge into one name and are undercounted.
    problems = [_with_full_task(run, problem) for problem in problems]
    run.done = len({problem.task for problem in problems})
    run.resolved = len({problem.task for problem in problems if problem.resolved})
    run.reward_sum = score_metric(run.benchmark).reward_sum(problems)

    return run


async def sync_unfinished_once(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> None:
    """A new session per run. Shared, one run's rollback would expire every object in the session,
    so one failure would block the rest of the cycle.

    The runner pods of failed runs that have nothing kept yet are read after every run is updated,
    outside the row locks, so one pod that does not answer holds back no other run.
    A read that fails is tried again each cycle while the run stays within `JUDGE_AFTER_FINISH`.
    """
    async with session_factory() as session:
        targets = list(
            await session.execute(
                select(Run.id, Run.run_id).where(
                    Run.status.in_(UNFINISHED)
                    | (Run.finished_at >= naive_utcnow() - JUDGE_AFTER_FINISH)
                )
            )
        )

    failed: list[Run] = []
    for run_id, name in targets:
        try:
            async with session_factory() as session:
                # With several replicas, the same row could be picked at once, doubling round trips
                # to the cluster and GCS. skip_locked skips rows another pod is checking this cycle;
                # waiting would hold the lock through those round trips and stall the other
                # replicas' cycles on the same row.
                #
                # of locks only runs. Run loads two relationships with lazy="joined", adding outer
                # joins to this SELECT, and Postgres cannot apply an untargeted FOR UPDATE to the
                # nullable side. sqlite ignores this clause.
                run = await session.get(
                    Run, run_id, with_for_update={"of": Run, "skip_locked": True}
                )
                if run is None:
                    continue
                await sync_status(run, gcs=gcs, usage_reader=usage_reader)
                if _judging(run):
                    try:
                        # A savepoint, so the status update above commits even if judging breaks.
                        async with session.begin_nested():
                            await _judge_failures(session, run, gcs=gcs)
                    except Exception:
                        logger.exception("failure judging failed for run %s", name)
                await session.commit()
                if (
                    run.status is RunStatus.FAILED
                    and run.runner_pod_log is None
                    and run.runner_exit_reason is None
                ):
                    failed.append(run)
        except Exception:
            logger.exception("status sync failed for run %s", name)

    gate = asyncio.Semaphore(RUNNER_FAILURE_READS)

    async def one(run: Run) -> None:
        async with gate:
            await _keep_runner_failure_of(session_factory, gcs, run)

    await asyncio.gather(*(one(run) for run in failed))


async def _keep_runner_failure_of(
    session_factory: async_sessionmaker[AsyncSession], gcs: ObjectStore, run: Run
) -> None:
    """`keep_runner_failure` for a run whose session is closed; the pod is read before a
    connection is taken."""
    kept = await _runner_failure(gcs, run)
    if kept is None:
        return
    try:
        async with session_factory() as session:
            await session.execute(
                update(Run)
                .where(Run.id == run.id)
                .values(runner_pod_log=kept[0], runner_exit_reason=kept[1])
            )
            await session.commit()
    except Exception:
        logger.exception("could not keep the runner failure of run %s", run.run_id)


async def keep_runner_failure(gcs: ObjectStore, run: Run) -> None:
    """Keep on the row what a failed run left only in its runner pod, which goes with the Job
    after its TTL; the results volume is read-only to the server."""
    kept = await _runner_failure(gcs, run)
    if kept is not None:
        run.runner_pod_log, run.runner_exit_reason = kept


# The Kubernetes client sets no timeout of its own. Without this bound a pod read that never
# answers would keep `sync_unfinished_once` from returning, and with it every later cycle.
RUNNER_POD_READ_TIMEOUT_SECONDS = 10.0
# Runner pods read at once per cycle, so a burst of failed runs does not flood the API server.
# Each then takes a DB connection for its update, so this stays inside the pool (`db_pool_size` +
# `db_max_overflow`); more than one, so a pod that does not answer holds back no other run.
RUNNER_FAILURE_READS = 8
# Longest tail kept on the row; a runner can print one line of any length.
KEPT_RUNNER_LOG_CHARS = 64 * 1024


async def _runner_failure(gcs: ObjectStore, run: Run) -> tuple[str | None, str | None] | None:
    """The runner pod's last log lines and exit reason, or None when there is nothing to keep.

    A run that stored either file keeps the exit reason alone (no log lines): those files already
    hold what the pod printed. The runner uploads its job directory on SIGTERM too, so an evicted
    runner may leave both, and the eviction is only on the pod. With `job.log`, Harbor's log says
    why anything else failed, so only an eviction is kept. A read that fails or outlasts
    `RUNNER_POD_READ_TIMEOUT_SECONDS` is only logged, so the run still ends `failed`.
    """
    if not bench.reads_pod_logs():
        return None
    try:
        try:
            await _artifact(gcs, run, LOG_FILE)
            job_log = True
        except NotFound:
            job_log = False
        stored = job_log or await _runner_output(gcs, run) is not None
        async with asyncio.timeout(RUNNER_POD_READ_TIMEOUT_SECONDS):
            lines = []
            if not stored:
                try:
                    lines = await bench.read_logs(run.run_id)
                except NotFound:
                    lines = []
            reason = await bench.pod_exit_reason(run.run_id)
    except Exception:
        logger.warning("could not read the runner pod of run %s", run.run_id, exc_info=True)
        return None
    if job_log and not (reason or "").startswith(failure_rules.EVICTED):
        return None
    if stored:
        return None if reason is None else (None, reason)
    if not lines and reason is None:
        return None
    text = "".join(f"{line}\n" for line in lines)
    return text[-KEPT_RUNNER_LOG_CHARS:], reason


def _judging(run: Run) -> bool:
    """Runs to judge failures for: running or just finished.

    Runs also settle from the run detail read and from stopping; this cycle keeps looking for a few
    more cycles even if it missed that moment.
    """
    # With metrics like mean where reward is continuous, almost every trial falls short of passing,
    # so there is no basis to call them failures.
    if not score_metric(run.benchmark).judges_failures:
        return False
    if run.status is RunStatus.RUNNING:
        return True
    return run.finished_at is not None and run.finished_at >= naive_utcnow() - JUDGE_AFTER_FINISH


async def _judge_failures(session: AsyncSession, run: Run, *, gcs: ObjectStore) -> None:
    """Put causes on newly finished failed trials; trials already judged are not read again.

    Trials are read `TRIAL_RESULT_READS` at a time. One at a time, a run with many failures would
    hold this row's lock that much longer, and stopping (`stop_run`) waits on that lock. All at
    once, an 830-trial run failed to read almost every trial. Unread trials are not recorded and are
    retried next cycle.
    """
    try:
        progress = await run_progress(gcs, run)
    except (NotFound, BadGateway):
        return
    judged = dict(run.trial_causes or {})
    fresh = [
        trial.trial
        for trial in progress.trials
        if trial.phase == "done" and trial.trial not in judged and not _passed(trial)
    ]
    gate = asyncio.Semaphore(TRIAL_RESULT_READS)

    async def one(name: str) -> ProblemDetail:
        async with gate:
            return await finished_trial(gcs, run, name)

    read = await asyncio.gather(*(one(name) for name in fresh), return_exceptions=True)
    counted: list[str | None] = []
    for name, problem in zip(fresh, read, strict=True):
        if isinstance(problem, NotFound | BadGateway):
            continue
        if isinstance(problem, BaseException):
            raise problem
        verdict = failure_rules.classify(problem, None)
        key = failure_rules.key_problem(problem)
        judged[name] = {
            "task": problem.task,
            "cause": verdict.cause.value if verdict else None,
            "key_problem": key.value if key else None,
            "auto_analysis": None,
            "exception": problem.exception_type if problem.exception else None,
        }
        counted.append(judged[name]["cause"])
    # A new dict must be assigned for the JSON column change to flush.
    run.trial_causes = judged
    # Counted after judging everything; if a trial midway blows up, the judging rolls back and is
    # counted again next cycle.
    for cause in counted:
        count_trial_failure(cause)


def _passed(trial: TrialProgress) -> bool:
    """Trials that ended with a full score, leaving no cause to find; counted as passing even with
    an exception, as `classify` does."""
    return trial.reward is not None and trial.reward >= 1


async def finished_trial(gcs: ObjectStore, run: Run, trial: str) -> ProblemDetail:
    """One finished trial's artifacts as is, not overridden by the score and cost written at
    finalization."""
    result = f"{trial}/{RESULT_FILE}"
    detail = _parsed(
        await _artifact(gcs, run, result),
        partial(parse_trial_result, benchmark=run.benchmark),
        result,
    )
    # For trials that ended in an exception, the rules settle the label before test results, so ctrf
    # need not be read.
    if detail.exception:
        return await _with_pod_exit(gcs, run, trial, detail)
    return await _with_tests(gcs, run, trial, detail)


async def _with_pod_exit(
    gcs: ObjectStore, run: Run, trial: str, detail: ProblemDetail
) -> ProblemDetail:
    """Fill pod exit state for trials whose agent run failed, so the rules can tell OOM.

    Not read for other failures, which would add one more file per trial in runs with many failures.
    Which failures are read follows the same condition as the rules
    (`failure_rules.reads_pod_exit`). Trials without the record (from before the patch, or that
    failed to write it) stay null.
    """
    if not failure_rules.reads_pod_exit(detail):
        return detail
    name = f"{trial}/{POD_EXIT_FILE}"
    try:
        found = _parsed(await _artifact(gcs, run, name), partial(parse_pod_exit, trial=trial), name)
    except NotFound:
        return detail
    return detail.model_copy(update={"pod_exit": found})


async def sync_unfinished_forever(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    gcs: ObjectStore,
    usage_reader: SpanUsageReader | None,
) -> None:
    """If it died on an exception, finished runs would stay `running` and keep holding concurrent
    trial slots (`run_capacity`)."""
    while True:
        try:
            await sync_unfinished_once(session_factory, gcs=gcs, usage_reader=usage_reader)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("status sync failed")
        await asyncio.sleep(SYNC_SECONDS)


async def _read_artifact(gcs: ObjectStore, run: Run, name: str) -> str:
    """`jobs/<run_id>/<name>` under source_uri.

    GCS exceptions rise untranslated. Readers fold a missing object (GCSNotFound) and a path outside
    the results bucket (GCSDenied) into 404 together in `_artifact`, but `sync_status` counts only
    the former as proof of absence. Given the folded value, it would read a place it may not read as
    missing artifacts and settle the run as failed.
    """
    if not run.source_uri:
        # Having nowhere to read is absence too; callers have no use for telling "do not know where
        # to look" from "looked and found nothing".
        raise GCSNotFound(f"run has no source_uri: {run.run_id}")
    return await gcs.read_text(run.source_uri, f"{JOBS_DIR}/{run.run_id}/{name}")


async def _read_artifact_streamed(gcs: ObjectStore, run: Run, name: str) -> str:
    """Stream the same place as `_read_artifact`, for reading many large artifacts.

    Read as a stream, the body lives only in this function's buffer and is released on return,
    instead of being cached on the response object as `read_text` does.
    """
    if not run.source_uri:
        raise GCSNotFound(f"run has no source_uri: {run.run_id}")
    path = f"{JOBS_DIR}/{run.run_id}/{name}"
    async with aclosing(gcs.read_chunks(run.source_uri, path)) as chunks:
        return b"".join([chunk async for chunk in chunks]).decode()


async def _list_artifacts(gcs: ObjectStore, run: Run, name: str) -> list[GCSObject]:
    """List the same place as `_read_artifact` by prefix; returned names are relative to name.

    Shares the path rule with `_read_artifact`; written separately, one side would get fixed alone.
    """
    if not run.source_uri:
        raise GCSNotFound(f"run has no source_uri: {run.run_id}")
    base = f"{JOBS_DIR}/{run.run_id}/{name}"
    found = await gcs.list_objects(run.source_uri, base)
    return [replace(item, name=item.name.removeprefix(base)) for item in found]


async def run_log(gcs: ObjectStore, run: Run) -> RunLog:
    """The run's raw log, unprocessed so infrastructure failures and reruns can be audited.

    The stored `job.log` comes first: a finished Job's pod is deleted after the Job's TTL. Until
    the runner uploads that file, a deployment whose runner pod log is readable answers with the
    last lines of it, or with why the pod's container has not started yet or, with an empty log,
    why it ended. That deployment's runner also stores its own output, which `job.log` lacks, and
    it rides along in `runner_output`; a run with only that answers with an empty `content`. A run
    that failed with neither answers with what `keep_runner_failure` kept from its pod, without
    asking the cluster. With none, NotFound.
    """
    try:
        content = await _artifact(gcs, run, LOG_FILE)
    except NotFound as missing:
        if not bench.reads_pod_logs():
            raise
        runner_output = await _runner_output(gcs, run)
        if runner_output is None and run.runner_pod_log is not None:
            return RunLog(
                content=run.runner_pod_log, source="kept", exit_reason=run.runner_exit_reason
            )
        try:
            log = await _pod_log(run, missing)
        except NotFound:
            if runner_output is None:
                raise
            return RunLog(content="", runner_output=runner_output)
        if runner_output is None and not log.content and log.waiting_reason is None:
            # A container that could not start logs nothing; its reason is only in the pod status.
            log = log.model_copy(update={"exit_reason": await bench.pod_exit_reason(run.run_id)})
        return log.model_copy(update={"runner_output": runner_output})
    if not bench.reads_pod_logs():
        return RunLog(content=content, source="stored")
    return RunLog(content=content, source="stored", runner_output=await _runner_output(gcs, run))


async def _runner_output(gcs: ObjectStore, run: Run) -> str | None:
    """The runner's stored output, or None when the run has none or it cannot be read.

    A failed read is only logged: the optional copy must not hide `job.log` or the pod log.
    """
    if not run.source_uri:
        return None
    try:
        return await gcs.read_text(run.source_uri, f"{JOBS_DIR}/{RUNNER_OUTPUT_FILE}")
    except (GCSNotFound, GCSDenied):
        return None
    except GCSError:
        logger.warning("could not read %s of run %s", RUNNER_OUTPUT_FILE, run.run_id, exc_info=True)
        return None


async def _pod_log(run: Run, missing: NotFound) -> RunLog:
    """The runner pod's log, or why its container has not started. `missing` when it has neither.

    An empty log is read for a pod not yet placed on a node too, so it also asks for the reason.
    """
    try:
        lines = await bench.read_logs(run.run_id)
    except NotFound:
        reason = await bench.pod_waiting_reason(run.run_id)
        if reason is None:
            raise missing from None
        return RunLog(content="", source="pod", waiting_reason=reason)
    if not lines:
        return RunLog(
            content="", source="pod", waiting_reason=await bench.pod_waiting_reason(run.run_id)
        )
    return RunLog(content="".join(f"{line}\n" for line in lines), source="pod")


async def run_progress(gcs: ObjectStore, run: Run) -> RunProgress:
    """Trial progress of a running run; NotFound for runs not yet published or older than this
    feature."""
    return _parsed_progress(await _artifact(gcs, run, PROGRESS_FILE))


async def _trial_costs(
    usage_reader: SpanUsageReader | None, trials: list[TrialProgress]
) -> dict[str, float | None]:
    """Trial name to that trial's cost, taken from spans directly; the fallback for `_costs`.

    It reads only that trace's objects but runs per request, so `_costs` keeps the conditions
    narrow.

    The reader's entry is not cleared after reading. Clearing would reread the run's objects from
    the start per request, while keeping it makes later requests read only what arrived late in
    between. Those late spans are why this fallback runs (the stop path of `_costs`), so keeping it
    is both correct and cheaper.

    Failures are swallowed: cost is for observation, and one lookup must not hide the whole task
    list.
    """
    traces = {item.trial: item.trace_id for item in trials if item.trace_id}
    if usage_reader is None or not traces:
        return {}
    try:
        sums = await usage_reader.sum_usage(list(traces.values()))
    except GCSError as exc:
        logger.error("trial cost lookup failed: %s: %s", type(exc).__name__, exc)
        return {}
    return {trial: sums.get(trace, {}).get("cost_usd") for trial, trace in traces.items()}


async def _costs(
    run: Run,
    usage_reader: SpanUsageReader | None,
    published: list[TrialProgress],
    session_factory: async_sessionmaker[AsyncSession] | None,
) -> dict[str, float | None]:
    """Per-task cost: the map written at finalization, asking spans again only when it is empty.

    A missing map (null) and an empty one differ. The former is a run that ended before this column,
    which is not recovered; the latter was settled with no values. Treating them alike would make
    all accumulated history issue this lookup on every request.

    Some runs settle with an empty map. Stopping is one: `bench.stop` returns after deleting the
    Job, while the pod uploads more spans during the grace period, and `sync_status` returns
    terminal states on its first line with no chance to write again. Leaving those empty would
    quietly lower the cost on screen.

    Partly filled maps are not asked again. That is common at a stop, so the Cost of trials that
    ended just before it stays blank. Judging by whether every key is covered was rejected: writers
    leave no key for trials without a value, so one trial without llm spans would trigger the lookup
    on every request.

    Runs that read `llm` spans at finalization but found no cost (`_spans_carried_no_cost`) are not
    asked again either: asking again gives empty values, and since finalization cleared the reader's
    entry (`_span_usage`), the first request per replica would download every span object of the
    run.

    Runs that ended more than `SPAN_RECHECK_WINDOW` ago are not asked again: late spans have arrived
    by then, and runs finalized before per-model usage existed have an empty `model_usage` and do
    not match the check above. A value found within the window is written to the row through
    `session_factory` once `LATE_SPANS_SETTLED` has passed, and later requests use the stored map.
    """
    if run.trial_costs is None:
        return {}
    if run.trial_costs or _spans_carried_no_cost(run) or not _within(run, SPAN_RECHECK_WINDOW):
        return run.trial_costs
    costs = await _trial_costs(usage_reader, published)
    found = {trial: cost for trial, cost in costs.items() if cost is not None}
    if found and session_factory is not None and not _within(run, LATE_SPANS_SETTLED):
        # Answer with the computed value even if it cannot be written; writing only makes the next
        # request lighter.
        try:
            async with session_factory() as session:
                await session.execute(update(Run).where(Run.id == run.id).values(trial_costs=found))
                await session.commit()
        except SQLAlchemyError:
            logger.exception("trial cost write failed: run_id=%s", run.run_id)
    return costs


def _within(run: Run, window: timedelta) -> bool:
    """Whether less than `window` has passed since the end; runs without an end time count as
    past."""
    return run.finished_at is not None and run.finished_at >= naive_utcnow() - window


def _spans_carried_no_cost(run: Run) -> bool:
    """Whether the `llm` spans read at finalization carried no cost at all.

    Call counts come only from spans (`_trial_model_usage`), and row cost sums those spans' cost.
    Prices go into the Job env per serving model per run (`priced` in `harbor/spans.py`), so spans
    of models seen at finalization carry no price even if they arrive late. In router Runs, spans of
    models not seen at finalization are not reread even if priced. No calls means the spans were
    unreadable or not there yet, so it is not true.
    """
    rows = run.model_usage or []
    return any(row.get("llm_calls") for row in rows) and all(
        row.get("cost_usd") is None for row in rows
    )


async def problem_results(
    gcs: ObjectStore,
    run: Run,
    usage_reader: SpanUsageReader | None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[ProblemResult]:
    """Attach the trial's share per serving model (`Run.trial_model_usage`) to the per-task grading
    results. With `session_factory`, cost rebuilt from spans is written to the row."""
    problems = await _graded_problems(gcs, run, usage_reader, session_factory)
    if run.trial_model_usage:
        problems = [
            problem.model_copy(
                update={
                    "model_usage": [
                        ModelUsage.model_validate(row)
                        for row in run.trial_model_usage.get(problem.trial_name) or []
                    ]
                    or None
                }
            )
            for problem in problems
        ]
    if run.trial_model_order:
        problems = [
            problem.model_copy(
                update={
                    "model_order": [
                        ModelSegment.model_validate(row)
                        for row in run.trial_model_order.get(problem.trial_name) or []
                    ]
                    or None
                }
            )
            for problem in problems
        ]
    if run.trial_metrics:
        problems = [
            problem.model_copy(
                update={
                    key: (run.trial_metrics.get(problem.trial_name) or {}).get(key)
                    for key in ("llm_calls", "tool_calls", "duration_seconds")
                }
            )
            for problem in problems
        ]
    return problems


async def _graded_problems(
    gcs: ObjectStore,
    run: Run,
    usage_reader: SpanUsageReader | None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> list[ProblemResult]:
    """Per-task grading results. Finished runs merge the job totals with progress, and `_costs`
    picks the cost.

    Reading the values written at finalization is the default; asking per request would download the
    run's span objects again on every screen visit.
    """
    try:
        summary = await _artifact(gcs, run, RESULT_FILE)
        graded = [
            _with_full_task(run, problem)
            for problem in _parsed(
                summary, partial(parse_job_result, benchmark=run.benchmark), RESULT_FILE
            )
        ]
    except NotFound:
        # Only finished runs fall back to progress; an empty list when neither exists would mean a
        # run with zero tasks.
        published = await _published_trials(gcs, run) if run.status in TERMINAL else []
        if not published:
            raise
        costs = await _costs(run, usage_reader, published, session_factory)
        return [_as_problem(run, trial, costs.get(trial.trial)) for trial in published]
    if run.status not in TERMINAL:
        return graded
    # The totals hold only finished trials; progress fills in trials missing from a stopped run.
    published = await _published_trials(gcs, run)
    costs = await _costs(run, usage_reader, published, session_factory)
    seen = {problem.trial_name for problem in graded}
    priced = [
        problem.model_copy(update={"cost": costs.get(problem.trial_name)}) for problem in graded
    ]
    return priced + [
        _as_problem(run, trial, costs.get(trial.trial))
        for trial in published
        if trial.trial not in seen
    ]


async def _published_trials(gcs: ObjectStore, run: Run) -> list[TrialProgress]:
    """Trials carried by progress. Empty before publishing or for runs older than this feature."""
    with suppress(NotFound):
        return (await run_progress(gcs, run)).trials
    return []


def _as_problem(run: Run, trial: TrialProgress, cost: float | None) -> ProblemResult:
    """Turn one progress line into a per-task result."""
    graded = trial.phase == "done" and trial.reward is not None
    return ProblemResult(
        task=trial.task,
        trial_name=trial.trial,
        # Leave ungraded trials empty; folding them to 0 would mix them with trials that scored 0.
        reward=trial.reward if graded else None,
        raw_reward=trial.reward if graded else None,
        # A full score reads as pass, the same rule the totals use (`providers/harbor/results.py`).
        resolved=graded and score_config(run.benchmark).passes(trial.reward),
        # Trials with no END record stay null; folding either way would assert what is unknown.
        exception=trial.exception,
        cost=cost,
    )


async def trial_name(gcs: ObjectStore, run: Run, task: str) -> str:
    """Trial directory name of this task."""
    # The task name written at finalization comes first. The totals only know names whose last
    # segment is cut to 32 characters, so long tasks are not found there. Runs without the map and
    # trials missing from it fall through below.
    for trial, full in (run.trial_tasks or {}).items():
        if full == task:
            return trial
    # Next come the totals, which are authoritative when there is no map. Stopped runs lack names
    # there, so progress is the last resort.
    with suppress(NotFound):
        summary = await _artifact(gcs, run, RESULT_FILE)
        found = _parsed(summary, lambda content: find_trial_name(content, task), RESULT_FILE)
        if found is not None:
            return found
    for item in await _published_trials(gcs, run):
        if item.task == task:
            return item.trial
    raise NotFound(NO_SUCH_PROBLEM, code="problem_not_found")


async def problem_detail(gcs: ObjectStore, run: Run, task: str) -> ProblemDetail:
    """Result of one task run, taken from the trial artifacts."""
    trial = await trial_name(gcs, run, task)
    result = f"{trial}/{RESULT_FILE}"
    detail = _parsed(
        await _artifact(gcs, run, result),
        partial(parse_trial_result, benchmark=run.benchmark),
        result,
    )
    recorded = run.trial_costs or {}
    if trial in recorded:
        # Same value as the task list. Keeping `agent_result.cost_usd` would split the cost between
        # the two screens for trials that took another source at finalization. Trials missing from
        # the map use the artifact's value: runs finalized without the map, and runs where a stop
        # wrote it from spans alone and left keys out. Following a missing key as empty would blank
        # the detail even when the artifact has a value.
        detail = detail.model_copy(update={"cost_usd": recorded[trial]})
    detail = await _with_pod_exit(gcs, run, trial, detail)
    return await _with_tests(gcs, run, trial, detail)


async def _with_tests(
    gcs: ObjectStore, run: Run, trial: str, detail: ProblemDetail
) -> ProblemDetail:
    """Some trials have no ctrf from the grader; then tests is null and the rest is unchanged."""
    ctrf = f"{trial}/{CTRF_FILE}"
    try:
        content = await _artifact(gcs, run, ctrf)
    except NotFound:
        return detail
    return detail.model_copy(update={"tests": _parsed(content, parse_trial_tests, ctrf)})


async def start_environment(gcs: ObjectStore, run: Run, task: str) -> StartEnvironment:
    """Environment the trial of one task started in; fork uses it to reopen the same environment.

    Trials from before start environments were recorded lack that file, and then only the harness
    version is guessed. A repo runtime gets the submitted commit (`Run.agent_git_sha`); the adapter
    checks that sha out with `checkout --detach`, so it should match, but it is an estimate rather
    than a value the trial left. A versioned runtime gets the version harbor checked after install
    and left in the trial result. The runner image is not recorded anywhere. When no value is found,
    only the kind of version and the reason are kept.

    Runs whose runtime is unknown (the Agent was deleted, or history imported from a manifest;
    `Run.agent_runtime`) cannot even settle the kind of version, so `agent` is left empty.
    """
    trial = await trial_name(gcs, run, task)
    started = f"{trial}/{START_ENVIRONMENT_FILE}"
    try:
        return _parsed(await _artifact(gcs, run, started), parse_start_environment, started)
    except NotFound:
        pass
    runtime = RUNTIMES.get(run.agent_runtime or "")
    if runtime is None:
        return estimated_start_environment(None)
    kind = runtime.agent_ref_kind
    ref = None
    if kind == "commit":
        ref = run.agent_git_sha
    elif kind == "package":
        result = f"{trial}/{RESULT_FILE}"
        with suppress(NotFound):
            ref = _parsed(await _artifact(gcs, run, result), parse_agent_version, result)
    reason = None if ref else "No version is left, since the trial predates the record"
    return estimated_start_environment(AgentRef(kind=kind, ref=ref, reason=reason))


async def trial_files(gcs: ObjectStore, run: Run, trial: str) -> list[TrialFile]:
    """Every object under the trial directory, sorted by path."""
    found = await _artifact_list(gcs, run, f"{trial}/")
    return sorted(
        (
            TrialFile(
                path=item.name,
                size=item.size,
                text=PurePosixPath(item.name).suffix in TEXT_SUFFIXES,
            )
            for item in found
        ),
        key=lambda file: file.path,
    )


async def trial_file(gcs: ObjectStore, run: Run, trial: str, path: str) -> str:
    """Raw content of one trial artifact."""
    # Check against the listing; joining the path as is would read paths outside the trial with
    # the server's credentials.
    if not any(file.path == path and file.text for file in await trial_files(gcs, run, trial)):
        raise NotFound(
            NO_SUCH_TRIAL_FILE.format(path=path),
            code="trial_file_not_found",
            params={"path": path},
        )
    return await _artifact(gcs, run, f"{trial}/{path}")


async def trial_contents(
    gcs: ObjectStore, run: Run, trial: str
) -> tuple[dict[str, AsyncIterator[bytes]], list[str]]:
    """Lazy reads of text objects and the paths that are not text; bundle consumes one file at a
    time."""
    listed = await trial_files(gcs, run, trial)
    return (
        {
            file.path: _artifact_chunks(gcs, run, f"{trial}/{file.path}")
            for file in listed
            if file.text
        },
        [file.path for file in listed if not file.text],
    )


async def _artifact_chunks(gcs: ObjectStore, run: Run, name: str) -> AsyncIterator[bytes]:
    """Raw read for bundle, with the same path and error rules as the artifact lookup. Trace's run
    log read (`read_runlog`) also uses this function and its error mapping (NotFound,
    BadGateway)."""
    if not run.source_uri:
        raise NotFound(NO_ARTIFACTS, code="no_artifacts")
    try:
        async with aclosing(
            gcs.read_chunks(run.source_uri, f"{JOBS_DIR}/{run.run_id}/{name}")
        ) as chunks:
            async for chunk in chunks:
                yield chunk
    except (GCSNotFound, GCSDenied) as exc:
        raise NotFound(NO_ARTIFACTS, code="no_artifacts") from exc
    except GCSError as exc:
        raise BadGateway(GCS_UNAVAILABLE, code="storage_unavailable") from exc


async def run_trials(gcs: ObjectStore, run: Run) -> list[tuple[str, str]]:
    """Every (task, trial) this run ran. Runs above MAX_TRIALS are refused."""
    trials = await _job_trials(gcs, run)
    if len(trials) > MAX_TRIALS:
        raise ValidationFailed(
            f"This run has {len(trials)} trials, more than the {MAX_TRIALS} a single download "
            "allows. Download the data for each task separately.",
            code="too_many_trials_to_download",
            params={"count": len(trials), "max": MAX_TRIALS},
        )
    return trials


async def variant_trials(
    gcs: ObjectStore, repeats: list[Run]
) -> list[list[tuple[str, str]] | None]:
    """Every (task, trial) per repetition. Repetitions without artifacts are None.

    One repetition still running or finished without artifacts must not keep the rest from loading.
    """
    per_repeat: list[list[tuple[str, str]] | None] = []
    for run in repeats:
        try:
            per_repeat.append(await _job_trials(gcs, run))
        except NotFound:
            per_repeat.append(None)
    total = sum(len(trials) for trials in per_repeat if trials is not None)
    if total > MAX_TRIALS:
        raise ValidationFailed(
            f"This run has {total} trials across its repeats, more than the {MAX_TRIALS} a single "
            "download allows. Download each repeat from its own tab.",
            code="too_many_repeat_trials_to_download",
            params={"count": total, "max": MAX_TRIALS},
        )
    return per_repeat


async def _job_trials(gcs: ObjectStore, run: Run) -> list[tuple[str, str]]:
    summary = await _artifact(gcs, run, RESULT_FILE)
    results = [
        _with_full_task(run, result)
        for result in _parsed(
            summary, partial(parse_job_result, benchmark=run.benchmark), RESULT_FILE
        )
    ]
    # A trial can appear under both reward and exception, so fold by name.
    trials = {result.trial_name: result.task for result in results}
    return [(task, trial) for trial, task in trials.items()]


async def trial_trace_id(gcs: ObjectStore, run: Run, trial: str) -> str | None:
    """Key for finding this trial's spans."""
    # Progress comes first: `acp-summary.json` lands only after the trial ends, so running trials
    # cannot be opened from artifacts alone. Old runs without that object fall back to artifacts.
    with suppress(NotFound):
        for item in (await run_progress(gcs, run)).trials:
            if item.trial == trial and item.trace_id:
                return item.trace_id
    summary = await _artifact(gcs, run, f"{trial}/{ACP_SUMMARY_FILE}")
    return _parsed(summary, find_session_id, ACP_SUMMARY_FILE)


# Caps parallel GCS reads so finished responses for every file do not pile up in memory.
TRACE_READ_CONCURRENCY = 8
GCS_TRACE_UNAVAILABLE = "Could not connect to Trace storage. Try again in a moment."
# With this cap `trim_lines` only splits lines, never cuts them; bundle keeps the raw content.
UNTRIMMED = sys.maxsize


class TraceNotConfigured(AppError):
    """The GCS settings for reading raw spans were not injected; a server-side problem, so 500.

    Mirrors `bench.BenchNotConfigured`: with the default `internal_error` the caller could not tell
    a deployment config problem from a code bug.
    """

    code = "not_configured"


async def read_trace_spans(
    trace_gcs: ObjectStore | None,
    source_uri: str,
    trace_id: str,
    body_limit: int,
    *,
    inner: bool = True,
) -> list[SpanNode]:
    """Read the JSONL files under the trace prefix in parallel and cap each line's body.

    `inner` is the one in `jsonl_trim.trim_lines`. An llm span carrying only new messages comes out
    joined with the earlier spans as the whole conversation (`PrefixedInputs`). With `inner` false,
    a segment over the cap becomes text with only its head and tail, and later spans cannot join it.
    Callers reading that way (the run log) do not use the `input` of llm spans.
    """
    nodes = await _read_trace_nodes(trace_gcs, source_uri, trace_id, body_limit, inner)
    joined = PrefixedInputs(body_limit, inner=inner)
    return [joined.join(node) for node in nodes]


async def _read_trace_nodes(
    trace_gcs: ObjectStore | None, source_uri: str, trace_id: str, body_limit: int, inner: bool
) -> list[SpanNode]:
    """The trace's spans as stored in the lines, in start order; llm spans are not joined."""
    if trace_gcs is None or not source_uri:
        raise TraceNotConfigured("trace lookup is not configured.")
    try:
        objects = await trace_gcs.list_objects(source_uri, trace_id)
        semaphore = asyncio.Semaphore(TRACE_READ_CONCURRENCY)

        async def read_one(item: GCSObject) -> list[SpanNode]:
            async with semaphore:
                return await _read_trace_file(
                    trace_gcs, source_uri, item.name, trace_id, body_limit, inner
                )

        tasks = [asyncio.create_task(read_one(item)) for item in objects]
        nodes: list[SpanNode] = []
        try:
            for task in asyncio.as_completed(tasks):
                nodes.extend(await task)
            return sorted(nodes, key=lambda node: node.start)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except GCSError as exc:
        logger.error(
            "trace GCS lookup failed: trace_id=%s: %s: %s",
            trace_id,
            type(exc).__name__,
            exc,
        )
        raise BadGateway(GCS_TRACE_UNAVAILABLE, code="trace_storage_unavailable") from exc
    except SpanError as exc:
        logger.error("trace GCS returned an unexpected span line: trace_id=%s: %s", trace_id, exc)
        raise BadGateway("unexpected span row") from exc


async def find_trace_span(
    trace_gcs: ObjectStore | None,
    source_uri: str,
    trace_id: str,
    span_id: str,
    body_limit: int,
    *,
    search_limit: int,
    inner: bool = True,
) -> SpanNode | None:
    """Find one span and return its body up to `body_limit`.

    The search reads with `search_limit`; if the found span's body was cut, only that object is read
    again with `body_limit`. Reading with the wide cap from the start costs several times the cap
    per long line for every object read at once (the memory section of `jsonl_trim`), and the total
    exceeds the pod limit. Remaining reads are cancelled once found.

    If the found span is an llm span carrying only new messages, the whole trace is read, since the
    earlier spans are needed to form the whole conversation (`_joined_input`).
    """
    if trace_gcs is None or not source_uri:
        raise TraceNotConfigured("trace lookup is not configured.")
    try:
        objects = await trace_gcs.list_objects(source_uri, trace_id)
        semaphore = asyncio.Semaphore(TRACE_READ_CONCURRENCY)

        async def read_one(item: GCSObject) -> tuple[str, SpanNode] | None:
            async with semaphore:
                node = await _find_span(
                    trace_gcs, source_uri, item.name, trace_id, span_id, search_limit, inner
                )
            return None if node is None else (item.name, node)

        tasks = [asyncio.create_task(read_one(item)) for item in objects]
        found: tuple[str, SpanNode] | None = None
        try:
            for task in asyncio.as_completed(tasks):
                found = await task
                if found is not None:
                    break
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if found is None:
            return None
        name, node = found
        # Reading again with the same cap gives the same value.
        if body_limit > search_limit and (node.input_truncated or node.output_truncated):
            wider = await _find_span(
                trace_gcs, source_uri, name, trace_id, span_id, body_limit, inner
            )
            node = node if wider is None else wider
        if INPUT_PREFIX_SPAN_ID in (node.attrs or {}):
            node = await _joined_input(
                trace_gcs, source_uri, trace_id, node, body_limit, search_limit, inner
            )
        return node
    except GCSError as exc:
        logger.error(
            "trace GCS span lookup failed: trace_id=%s span_id=%s: %s: %s",
            trace_id,
            span_id,
            type(exc).__name__,
            exc,
        )
        raise BadGateway(GCS_TRACE_UNAVAILABLE, code="trace_storage_unavailable") from exc


async def _joined_input(
    trace_gcs: ObjectStore,
    source_uri: str,
    trace_id: str,
    node: SpanNode,
    body_limit: int,
    search_limit: int,
    inner: bool,
) -> SpanNode:
    """Replace the `input` of `node`, an llm span carrying only new messages, with the whole
    conversation joined from the earlier spans.

    Only llm span segments become nodes. Objects are first read at once with `search_limit`, then
    only objects holding a segment cut by that cap are read again one by one with `body_limit`.
    Reading at once with the wide cap from the start would cost several times the cap per long tool
    output line and bring back the memory problem.

    Segments are read with the inner JSON shrunk (`inner=True`); text with only its head and tail
    does not parse as a message list and cannot be joined. The joined value is shrunk with the
    caller's `inner`, and fields outside `input` keep `node`'s. If earlier spans are not found,
    `node` is returned as is.
    """
    semaphore = asyncio.Semaphore(TRACE_READ_CONCURRENCY)

    async def read(item: GCSObject) -> tuple[GCSObject, list[SpanNode]]:
        async with semaphore:
            return item, await _read_trace_file(
                trace_gcs, source_uri, item.name, trace_id, search_limit, True, kind="llm"
            )

    # One failure stops the remaining reads (same shape as `read_trace_spans`). GCS errors propagate
    # and `find_trace_span` folds them into 502.
    tasks = [
        asyncio.create_task(read(item))
        for item in await trace_gcs.list_objects(source_uri, trace_id)
    ]
    try:
        first = [await task for task in tasks]
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    pieces: list[SpanNode] = []
    for item, found in first:
        if body_limit > search_limit and any(piece.input_truncated for piece in found):
            found = await _read_trace_file(
                trace_gcs, source_uri, item.name, trace_id, body_limit, True, kind="llm"
            )
        pieces.extend(found)
    joined = PrefixedInputs(body_limit, inner=inner)
    for one in sorted(pieces, key=lambda piece: piece.start):
        one = joined.join(one)
        if one.span_id == node.span_id:
            if INPUT_PREFIX_SPAN_ID in (one.attrs or {}):  # Could not join; keep the caller's read
                return node
            fields = ("input", "input_chars", "input_truncated", "attrs")
            return node.model_copy(update={field: getattr(one, field) for field in fields})
    return node


async def _find_span(
    trace_gcs: ObjectStore,
    source_uri: str,
    name: str,
    trace_id: str,
    span_id: str,
    body_limit: int,
    inner: bool,
) -> SpanNode | None:
    """Find a span in one object, skipping unreadable lines."""
    chunks = trace_gcs.read_chunks(source_uri, name)
    async with aclosing(trim_lines(chunks, body_limit, inner=inner)) as lines:
        async for line in lines:
            try:
                row = json.loads(line.text)
                if not isinstance(row, dict) or row.get("trace_id") not in (None, trace_id):
                    continue
                node = parse_jsonl_row(row, line.cut, body_limit)
            except (json.JSONDecodeError, SpanError):
                continue
            if node.span_id == span_id:
                return node
    return None


async def _read_trace_file(
    trace_gcs: ObjectStore,
    source_uri: str,
    name: str,
    trace_id: str,
    body_limit: int,
    inner: bool,
    kind: str | None = None,
) -> list[SpanNode]:
    """Spans of one object. With `kind`, only lines of that kind become nodes."""
    nodes: list[SpanNode] = []
    chunks = trace_gcs.read_chunks(source_uri, name)
    async with aclosing(trim_lines(chunks, body_limit, inner=inner)) as lines:
        async for line in lines:
            try:
                row = json.loads(line.text)
                if not isinstance(row, dict):
                    raise SpanError("span jsonl line is not an object")
                if row.get("trace_id") not in (None, trace_id):
                    continue
                if kind is not None and row.get("type") != kind:
                    continue
                node = parse_jsonl_row(row, line.cut, body_limit)
            except (json.JSONDecodeError, SpanError) as exc:
                logger.warning("skipping malformed trace line: trace_id=%s: %s", trace_id, exc)
                continue
            nodes.append(node)
    return nodes


async def stream_trace_spans(
    trace_gcs: ObjectStore | None, source_uri: str, trace_id: str
) -> AsyncIterator[SpanNode]:
    """Yield the trace's spans one by one in `(start, span_id)` order with bodies uncut; used by
    bundle.

    Lines within one object are not in time order either. Holding and sorting them all would grow
    memory with the trace size, so lines are copied to a temp file and only the sort key and offset
    are held. Each object is read once. Unreadable lines are skipped, as on the Trace screen.

    Lines are not cut, so tool output lines of tens of MB are handled whole. Parsing, temp file
    writes and rereads go to `asyncio.to_thread` so other requests on the same loop do not stall.
    What stays on the loop is `trim_lines` joining chunks into lines.

    An llm span carrying only new messages comes out joined with the earlier spans as the whole
    conversation (`PrefixedInputs`). The joined lists share message objects, so memory holds one
    conversation plus a list per span.
    """
    if trace_gcs is None or not source_uri:
        raise TraceNotConfigured("trace lookup is not configured.")
    with tempfile.TemporaryFile() as spool:
        places: list[tuple[float, str, int, int, str | None]] = []
        try:
            for item in await trace_gcs.list_objects(source_uri, trace_id):
                chunks = trace_gcs.read_chunks(source_uri, item.name)
                async with aclosing(trim_lines(chunks, UNTRIMMED)) as lines:
                    async for line in lines:
                        place = await asyncio.to_thread(_spool_span, spool, line.text, trace_id)
                        if place is not None:
                            places.append(place)
            places.sort()
            joined = PrefixedInputs(wanted={place[4] for place in places if place[4]})
            for _start, _span_id, offset, size, _prefix in places:
                node = await asyncio.to_thread(_unspool_span, spool, offset, size, trace_id)
                assert node is not None
                node = joined.join(node)
                yield node
                del node
        except GCSError as exc:
            logger.error(
                "trace GCS bundle read failed: trace_id=%s: %s: %s",
                trace_id,
                type(exc).__name__,
                exc,
            )
            raise BadGateway(GCS_TRACE_UNAVAILABLE, code="trace_storage_unavailable") from exc


def _spool_span(
    spool: IO[bytes], text: str, trace_id: str
) -> tuple[float, str, int, int, str | None] | None:
    """Write the line at the end of `spool` and yield `(start, span_id, offset, length, prior
    span)`; None for lines to skip.

    The prior span is the id of the span holding the messages that come before this span's `input`
    (`INPUT_PREFIX_SPAN_ID`).
    """
    node = _whole_span(text, trace_id)
    if node is None:
        return None
    data = text.encode()
    offset = spool.tell()
    spool.write(data)
    prefix = (node.attrs or {}).get(INPUT_PREFIX_SPAN_ID)
    return node.start, node.span_id, offset, len(data), prefix if isinstance(prefix, str) else None


def _unspool_span(spool: IO[bytes], offset: int, size: int, trace_id: str) -> SpanNode | None:
    """Read a line written by `_spool_span` back into a node."""
    spool.seek(offset)
    return _whole_span(spool.read(size).decode(), trace_id)


def _whole_span(text: str, trace_id: str) -> SpanNode | None:
    """Turn one uncut line into a node; None if it is not from this trace or cannot be read.

    Goes through `parse_spans` instead of `parse_jsonl_row`. The latter puts the body length in
    `input_chars` to signal a cut, but an uncut body has no cut to signal, and `spans.json` has
    always left that field empty.
    """
    try:
        row = json.loads(text)
        if not isinstance(row, dict):
            raise SpanError("span jsonl line is not an object")
        if row.get("trace_id") not in (None, trace_id):
            return None
        return parse_spans([row])[0]
    except (json.JSONDecodeError, SpanError) as exc:
        logger.warning("skipping malformed trace line: trace_id=%s: %s", trace_id, exc)
        return None


def writes_runlog(run: Run) -> bool:
    """Whether this run is on a runtime that writes a run log, i.e. one that takes `AGENT_LOG`
    (`Runtime.agent_sdk_env`).

    False for runs whose runtime is unknown (the Agent was deleted), to avoid looking for a missing
    file.
    """
    runtime = RUNTIMES.get(run.agent_runtime or "")
    return runtime is not None and runtime.agent_sdk_env


async def read_runlog(
    gcs: ObjectStore, run: Run, trial: str, trace_id: str | None, span_ids: Collection[str]
) -> TrialRunlog:
    """This trial's run log. A record is placed on a span only when its `span_id` is in `span_ids`.

    A missing file gives an empty list. Whether the runtime writes run logs is checked by the
    caller with `writes_runlog`.

    Chunks are streamed and each line becomes a record. `info` logs hold model requests and tool
    results and get large, so the file is never held as one string, and each record's `fields` is
    capped (`runlog.FIELDS_LIMIT`). Lines break only at `\n`; `splitlines` also breaks at raw U+2028
    and U+0085 inside values. Decoding uses `errors="replace"`, so a half-cut last character still
    keeps the records before it.

    Read failures fold into `unreadable`. The run log is a side record, so the lookup itself is 200.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    records: list[RunlogRecord] = []
    rest = ""

    def take(line: str) -> None:
        record = parse_runlog_line(line, trace_id, span_ids) if line.strip() else None
        if record is not None:
            records.append(record)

    # Once a record past the cap (`RECORD_LIMIT`) shows up, stop receiving and keep only the front;
    # receiving to the end and discarding would download a large file for nothing.
    truncated = False

    try:
        # Close the GCS stream right away even if the lookup is cancelled midway, like other chunk
        # consumers.
        async with aclosing(_artifact_chunks(gcs, run, f"{trial}/{RUNLOG_FILE}")) as chunks:
            async for chunk in chunks:
                *lines, rest = (rest + decoder.decode(chunk)).split("\n")
                for line in lines:
                    take(line)
                if len(records) > RECORD_LIMIT:
                    truncated = True
                    break
    except NotFound:
        return TrialRunlog(records=[])
    except BadGateway:
        logger.warning("could not read the run log of %s/%s", run.run_id, trial, exc_info=True)
        return TrialRunlog(records=None, unreadable=True)
    if not truncated:
        take(rest + decoder.decode(b"", final=True))
        truncated = len(records) > RECORD_LIMIT
    return TrialRunlog(records=records[:RECORD_LIMIT], truncated=truncated)


async def fork_point_spans(
    gcs: ObjectStore, run: Run, trial: str, edits: frozenset[str], nodes: list[SpanNode]
) -> list[SpanNode]:
    """Span of a fork trial's branch step, shown again with the values the fork actually used.

    A fork records the branch step as a step inherited from the original run (`is_copied_context`),
    and span conversion does not carry such steps (`from_atif` in harbor's `spans.py`). So the
    screen keeps only the inherited original branch span, hiding the changed calls and their
    results, the changed results and the added message. Harness modules leave the calls and
    observations the fork used on the branch step. Added user text is a user step in some harnesses
    and is appended to the end of the branch step's observation in others (mini-swe-agent; `resume`
    in each module of `studio.fork.harnesses`), and the span is built from that record.

    `edits` are the kinds of changes that fork made. Without changes nothing is built: the fork ran
    the same calls as the original, so the inherited branch span is already right. The branch is the
    last inherited agent step.

    The branch is looked for only in the fork's first segment (`trajectory.json`). The harness
    module writes the steps inherited up to the branch and the added user text at the front of that
    segment, while the front of the segments terminus-2 splits off after summarizing with
    `linear_history` on (`trajectory.cont-N.json`) copies the post-summary conversation and carries
    the same `is_copied_context`.

    The time is set just before the fork's own first span; the branch step's recorded time belongs
    to the original run and would otherwise land among the inherited steps. Nothing is built if the
    ATIF is missing or unreadable (a running fork).

    The body is not cut to `TRACE_BODY_LIMIT`. Full download looks stored spans up by id again, and
    this span is not stored, so a cut part could never be recovered.
    """
    if not edits & {EDIT_TOOL_CALL, EDIT_TOOL_RESULT, APPEND_USER_MESSAGE}:
        return []
    try:
        steps = await _first_part_steps(gcs, run, trial)
    except (GCSError, ValueError):
        return []
    point = next(
        (
            index
            for index in range(len(steps) - 1, -1, -1)
            if steps[index].get("source") == "agent" and steps[index].get("is_copied_context")
        ),
        None,
    )
    if point is None:
        return []
    tools, rest = _point_tools(steps[point])
    # The added message is the user step after the branch. In ATIF that carries user text as the
    # observation of the previous step (mini-swe-agent), it stays at the end of the branch step's
    # observation. If every call was removed, that one observation is the added message and does not
    # show as a tool span. If a call-less branch had an original observation (a format error
    # notice), the added message follows it.
    added = next((step for step in steps[point + 1 :] if step.get("source") == "user"), None)
    appended = APPEND_USER_MESSAGE in edits
    if appended and added is None and not steps[point].get("tool_calls") and tools and not rest:
        rest, tools = [tools[0].output], []
    made: list[SpanNode] = []
    if edits & {EDIT_TOOL_CALL, EDIT_TOOL_RESULT}:
        made.extend(tools)
    if appended:
        message = added.get("message") if added is not None else (rest[-1] if rest else None)
        # In a trial whose span conversion uploaded that user step as a user span (harbor `spans.py`
        # `from_atif`, #1849), the stored span is the message; building it again shows the same
        # text twice in the trace.
        stored = added is not None and any(
            node.kind == "user"
            and not node.fork_point
            and node.step is not None
            and (node.step.part, node.step.step_id) == (0, added.get("step_id"))
            for node in nodes
        )
        if message is not None and not stored:
            made.append(_point_node("message", "user", "user message", message, None))
    anchor = min((node.start for node in nodes), default=0.0)
    gap = 1e-3
    # Put the trial in the id. A fork-of-fork screen lists the ancestor fork's branch rows
    # (`/trace/inherited`) and its own (`/trace`) together and finds position and selection by span
    # id, so clashes would hide one another.
    return [
        node.model_copy(
            update={
                "span_id": f"fork-point::{run.id}::{trial}::{node.span_id}",
                "start": anchor - gap * (len(made) - index),
                "end": anchor - gap * (len(made) - index - 1),
            }
        )
        for index, node in enumerate(made)
    ]


def _point_tools(step: dict[str, Any]) -> tuple[list[SpanNode], list[Any]]:
    """One tool span per call of the branch step, plus leftover observations tied to no call.

    How observations pair with calls depends on the ATIF shape.

    - If an observation points at a call (`source_call_id`; agent SDK and mini-swe-agent), it goes
      on that call. Observations pointing nowhere are user text added after the branch
      (mini-swe-agent carries that text as an observation too).
    - If none point and there are at least as many as calls, pair them in order. The record leaves
      one result per call and carries the following user text as an observation too
      (mini-swe-agent), so leftover observations are user text added after the branch.
    - If none point and there are fewer than calls, the step is several commands with one screen
      (terminus-2), so they go on the first call. Same rule as attaching result changes to the
      inherited branch span (`_inherited_spans` in `api/runs.py`).

    A step with every call removed and only observations left shows them as one tool span.
    """
    calls = [call for call in step.get("tool_calls") or [] if isinstance(call, dict)]
    observation = step.get("observation") if isinstance(step.get("observation"), dict) else {}
    results = [r for r in observation.get("results") or [] if isinstance(r, dict)]
    by_call = {r["source_call_id"]: r for r in results if isinstance(r.get("source_call_id"), str)}
    loose = [r for r in results if not isinstance(r.get("source_call_id"), str)]
    in_order = not by_call and len(loose) >= len(calls)
    made = []
    for index, call in enumerate(calls):
        call_id = call.get("tool_call_id")
        result = by_call.get(call_id) if isinstance(call_id, str) else None
        if result is None and in_order:
            result = loose[index]
        elif result is None and index == 0 and loose and not by_call:
            result = loose[0]
        made.append(
            _point_node(
                f"tool::{index}",
                "tool",
                str(call.get("function_name") or "tool"),
                call.get("arguments"),
                result.get("content") if result else None,
                tool_call_id=call_id if isinstance(call_id, str) else None,
                ok=_result_ok(result),
            )
        )
    if not calls and loose:
        made.append(_point_node("tool::0", "tool", "observation", None, loose[0].get("content")))
        return made, [r.get("content") for r in loose[1:]]
    rest = loose if by_call else loose[len(calls) :] if in_order else []
    return made, [r.get("content") for r in rest]


def _result_ok(result: dict[str, Any] | None) -> bool | None:
    """Whether an observation succeeded (`extra.studio.ok`). Only mini-swe-agent records it;
    terminus-2 does not, and the agent SDK records it only on model call steps (`to_atif`), so
    both are unknown."""
    ours = ((result or {}).get("extra") or {}).get(EXTRA_NAMESPACE)
    ok = ours.get(EXTRA_OK) if isinstance(ours, dict) else None
    return ok if isinstance(ok, bool) else None


def _point_node(
    key: str,
    kind: str,
    name: str,
    input: Any,
    output: Any,
    *,
    tool_call_id: str | None = None,
    ok: bool | None = None,
) -> SpanNode:
    """One branch span. The id is the position in the step; the caller adds the trial."""
    return SpanNode(
        span_id=key,
        parent_span_id=None,
        kind=kind,
        name=name,
        start=0.0,
        end=0.0,
        ok=ok,
        error=None,
        input=input,
        output=output,
        usage=None,
        tool_call_id=tool_call_id,
        fork_point=True,
    )


async def _first_part_steps(gcs: ObjectStore, run: Run, trial: str) -> list[dict[str, Any]]:
    """Steps of the trial's first ATIF segment (`trajectory.json`)."""
    part = json.loads(await _read_artifact_streamed(gcs, run, f"{trial}/{TRAJECTORY_FILE}"))
    found = part.get("steps") if isinstance(part, dict) else None
    return [step for step in found if isinstance(step, dict)] if isinstance(found, list) else []


def _parsed_progress(content: str) -> RunProgress:
    """Our own format, so pydantic validation is the parse; malformed shapes fold into upstream
    errors."""
    try:
        return RunProgress.model_validate_json(content)
    except ValidationError as exc:
        raise BadGateway(f"unexpected {PROGRESS_FILE} payload") from exc


def _parsed[T](content: str, parse: Callable[[str], T], name: str) -> T:
    """Malformed raw content is also a GCS-side problem, so it must be 502, not 500."""
    try:
        return parse(content)
    except HarborResultError as exc:
        raise BadGateway(f"unexpected {name} payload") from exc


async def _artifact(gcs: ObjectStore, run: Run, name: str) -> str:
    """Read one artifact in the caller's terms, folding the raw exceptions of `_read_artifact`."""
    try:
        return await _read_artifact(gcs, run, name)
    except (GCSNotFound, GCSDenied) as exc:
        # The record exists but the file is missing from the source directory, or source_uri points
        # outside the results bucket. Which one is not said, since a request can plant that value.
        raise NotFound(NO_ARTIFACTS, code="no_artifacts") from exc
    except GCSError as exc:
        raise BadGateway(GCS_UNAVAILABLE, code="storage_unavailable") from exc


async def _artifact_list(gcs: ObjectStore, run: Run, name: str) -> list[GCSObject]:
    """Read the artifact listing in the caller's terms, with the same mapping as `_artifact`."""
    try:
        return await _list_artifacts(gcs, run, name)
    except (GCSNotFound, GCSDenied) as exc:
        raise NotFound(NO_ARTIFACTS, code="no_artifacts") from exc
    except GCSError as exc:
        raise BadGateway(GCS_UNAVAILABLE, code="storage_unavailable") from exc


async def _read_trials(
    gcs: ObjectStore, run: Run, names: list[str], file: str
) -> list[str | BaseException]:
    """One artifact at the same place per trial; a trial that failed to read holds its exception.

    The totals just read already hold the names, so no GCS listing is needed. Exceptions are kept
    rather than raised because the caller treats unreadable (`GCSError`) and missing
    (`GCSNotFound`) differently per trial.
    """
    gate = asyncio.Semaphore(TRIAL_RESULT_READS)

    async def one(name: str) -> str:
        async with gate:
            return await _read_artifact(gcs, run, f"{name}/{file}")

    return await asyncio.gather(*(one(name) for name in names), return_exceptions=True)


def _priced(run: Run, published: RunProgress | None) -> bool:
    """Whether per-task cost uses the span sum before the reported value.

    True when the Job pod plugin rewrote span costs at gateway prices (`priced_spans`) and the
    runtime's spans are confirmed to hold every call (`Runtime.span_cost_first`). If either is
    false, the reported value comes first.
    """
    runtime = RUNTIMES.get(run.agent_runtime or "")
    return (
        published is not None
        and published.priced_spans
        and runtime is not None
        and runtime.span_cost_first
    )


async def _apply_trial_costs(
    gcs: ObjectStore,
    run: Run,
    names: list[str],
    results: list[str | BaseException],
    span_costs: dict[str, float],
    trial_spans: dict[str, dict[str, Any]],
    *,
    priced: bool,
) -> None:
    """Write `trial_costs` from the trial `result.json` files (`results`) of `names`.

    Both places that finalize a run (`sync_status`, `_apply_published`) use it. Kept apart, one
    side's source order could change alone and the same trial's cost would depend on which path
    finalized it. The caller reads the artifacts first and passes them in; `_apply_usage` picks
    per-trial usage from the same files (`_per_trial_usage`), so they are read once and shared.

    Must be called after `_apply_usage`; for mini-swe-agent runs this overwrites `cost_usd`.

    `priced` runs are overwritten too. `_priced` sets `priced` when both hold: the plugin rewrote
    span costs at gateway prices (`priced_spans`, `priced` in `harbor/spans.py`), and the runtime's
    `Runtime.span_cost_first` is true. In such runs per-task cost is the span value, while the
    reported run cost is either the agent's own price list or empty, so the two differ. It is
    overwritten when every trial has a value; a sum with missing trials is lower than the truth, so
    the reported value is kept. If the reported run cost is 0, it is overwritten even with missing
    trials, since the sum is closer than 0 (agents that report only tokens, like
    `automationbench-parity-agent`).

    Non-`priced` runs are overwritten only when no trial reported a cost: every trial's
    `result.json` was read and all their `agent_result.cost_usd` are empty. For those runs
    `_apply_usage` writes 0 as run cost while `_trial_cost` fills per-task cost from span sums, so
    the screen's run total and per-task costs differ. A reported 0 is a value and is not
    overwritten. Runtimes with `span_cost_first` false (`terminus-2` and others) have calls missing
    from spans, so overwriting a reported cost with the span sum would freeze it too low.

    Trials that picked a router (`_routed`) also take the span value first. Those span costs are
    counted at the price of the model that actually served each call, while the reported value uses
    the model name the agent asked for. If any such trial exists, the run cost is overwritten with
    the per-task sum under the same conditions as above. Calls missing from spans are left out of
    that sum, since their serving model is unknown.
    """
    # The record file is opened only for this runtime; other runtimes do not have it, and opening it
    # would waste one read per trial. Not split by `run.agent`: that is also a repo name, so a
    # `SWE-agent/mini-swe-agent` repo would give the same string.
    mini = run.agent_runtime == "mini-swe-agent"
    gateways = await _gateway_costs(gcs, run, names) if mini else None
    routed = {name for name in names if _routed(run, trial_spans.get(name))}
    run.trial_costs = _settled_costs(
        run, names, results, gateways, span_costs, priced=priced, routed=routed
    )
    # With trials of unknown value, the per-task sum is lower than the truth, so the reported run
    # cost is kept. A reported 0 is the exception, as the sum is closer: agents that do not report
    # cost (`automationbench-parity-agent`) report only tokens, so `_apply_usage` writes 0, and if
    # one trial of such a run breaks, the total stays $0.00 even though the other trials have span
    # costs. Same reason as the mini branch below.
    #
    # A 0 in non-`priced` runs is overwritten only when no trial reported a cost. A trial's
    # `agent_result.cost_usd` of 0.0 is a value and makes `unreported` false, and so does a trial
    # whose `result.json` could not be read. The run cost then comes from the totals (job totals or
    # progress `usage`), not a per-trial pick, so the 0 may be a run-level report (`_apply_usage`).
    reports = [_trial_report(result) for result in results]
    unreported = bool(reports) and all(
        report is not None and report["cost_usd"] is None for report in reports
    )
    if (
        not mini
        and names
        and (
            (
                (priced or routed)
                and (all(name in run.trial_costs for name in names) or run.cost_usd == 0)
            )
            or (run.cost_usd == 0 and unreported)
        )
    ):
        run.cost_usd = sum(run.trial_costs.values())
    if mini:
        # Job totals' cost is harbor's sum of the 0.0 mini-swe-agent wrote, so it is discarded;
        # keeping it would fix only per-task cost and leave the run total at $0.00.
        #
        # Trials of unknown value are not in the map and drop out of this sum, so the total freezes
        # lower than the truth when they exist. The column is NOT NULL and cannot be empty, and the
        # totals' 0.0 would be lower still.
        run.cost_usd = sum(run.trial_costs.values())


async def _gateway_costs(
    gcs: ObjectStore, run: Run, names: list[str]
) -> list[float | None | BaseException]:
    """Gateway amount from the mini-swe-agent record file per trial. A trial that failed to read or
    has a malformed shape holds the exception.

    Raw content is not held: only the amount is kept where it is read, concurrent opens are capped
    by `TRAJECTORY_READS`, and reads are streamed so no body stays in the response
    (`_read_artifact_streamed`). Collecting raw content like `_read_trials` would keep one record
    file per trial in memory until finalization ends.
    """
    gate = asyncio.Semaphore(TRAJECTORY_READS)

    async def one(name: str) -> float | None:
        async with gate:
            path = f"{name}/{MINI_SWE_AGENT_TRAJECTORY_FILE}"
            return parse_mini_swe_agent_cost(await _read_artifact_streamed(gcs, run, path))

    return await asyncio.gather(*(one(name) for name in names), return_exceptions=True)


def _settled_costs(
    run: Run,
    names: list[str],
    results: list[str | BaseException],
    gateways: list[float | None | BaseException] | None,
    spans: dict[str, float],
    *,
    priced: bool,
    routed: set[str],
) -> dict[str, float]:
    """Per-task cost written at finalization, picked per trial by `_trial_cost`. Trials that picked
    a router (`routed`) are treated as `priced` trials (`_apply_trial_costs`).

    It starts from the span map because some trials are in progress but not in the totals. Their
    artifacts were never opened, so the span sum is all that is known.

    Trials of unknown value have their key removed and their names logged. Finalization happens
    once, so the gap stays, and without the log there is no way to tell when or why it dropped out.
    """
    costs = dict(spans)
    unknown: list[str] = []
    for index, name in enumerate(names):
        gateway = gateways[index] if gateways is not None else None
        try:
            cost = _trial_cost(
                results[index], gateway, spans.get(name), priced=priced or name in routed
            )
        except Exception as exc:
            unknown.append(f"{name}: {type(exc).__name__}")
            cost = None
        if cost is None:
            costs.pop(name, None)
        else:
            costs[name] = cost
    if unknown:
        logger.warning(
            "trial costs stay unset, their artifacts were unreadable: run_id=%s: %s",
            run.run_id,
            "; ".join(unknown),
        )
    return costs


def _trial_cost(
    result: str | BaseException,
    gateway: float | None | BaseException,
    span: float | None,
    *,
    priced: bool,
) -> float | None:
    """Cost of one trial: the gateway amount from the record file, `agent_result.cost_usd`, then the
    span sum.

    In `priced` runs the span sum comes before `agent_result.cost_usd`. Those span costs were
    rewritten at gateway prices by the Job pod plugin, while the reported value uses the agent's
    price list. The record file's gateway amount is what the gateway actually charged, so it still
    comes first.

    The reported value comes before the span sum, which is last because Trace misses some calls:
    the last call of a terminus-2 run cut by timeout, and openhands-sdk spans that carry no tokens.

    An `agent_result.cost_usd` of 0.0 counts as a value and does not fall through to the span sum,
    because harbor 0.25.0 has no case where the span sum exceeds a recorded 0.0. By runtime,
    terminus-2 (`Terminus2`), openhands (`OpenHands`) and pi (`Pi`) write None instead of 0, and
    deepseek-harness does not fill it. The three that can write 0.0:

    - mini-swe-agent (`instance_cost` in `MiniSweAgent`): the record file is checked first. If
      there is no record file and this value is reached, span cost is empty too; the converter
      `_build_step_metrics` adds step cost only when `instance_cost` is above 0.
    - openhands-sdk (`final_metrics.total_cost_usd` in `OpenHandsSDK`): spans carry no amount.
    - agent SDK (`usage_update.cost.amount` in `AcpAgent`): the same SDK emits the spans too.

    A None gateway means the run is not mini-swe-agent or the record file has no amount. A missing
    file (`GCSNotFound`) also means that source is absent, so it moves on. Unreadable or malformed
    files mean the value is unknown, so the exception is raised; moving on would freeze a lower
    value as that trial's cost, since finalized runs are never written again.
    """
    if isinstance(gateway, BaseException) and not isinstance(gateway, GCSNotFound):
        raise gateway
    if isinstance(gateway, float):
        return gateway
    # Spans rewritten at gateway prices come before the reported value, which the agent counted with
    # its own price list and so prices the same calls differently (`_apply_trial_costs`).
    if priced and span is not None:
        return span
    if isinstance(result, GCSNotFound):
        return span
    if isinstance(result, BaseException):
        raise result
    cost = parse_trial_cost(result)
    return span if cost is None else cost


def _trial_counts(
    names: list[str], results: list[str | BaseException], trial_spans: dict[str, dict[str, Any]]
) -> tuple[int | None, int | None]:
    """Tool call and compaction totals reported by the trial artifacts.

    Trial files are opened one by one instead of reading the totals because harbor does not sum
    these two. It sums only tokens and cost because `AgentContext` has room only for those.

    A value needs the agent to send `usage_update`, and the SDK sends none at all when it does not
    know the context window size. The submission carries that size (`_model_limits`), but upstream
    does not report it for some models, so those runs leave these two fields empty for the same
    reason as `cost_usd`.

    If any file fails to read, both are left empty. Finalized runs return at the first line of
    `sync_status` and never call this again, so summing only what was read would freeze a count
    lower than the truth.

    Trials that did not report are skipped instead. A trial that ended in an exception with a null
    `agent_result` had nothing to count, while an unreadable trial means we do not know what it
    counted. Treating the former like the latter would wipe the measured values of the other trials
    in every run with one exception. harbor sums tokens and cost by the same rule
    (`compute_token_cost_totals`).

    Trials with no tool calls in `_meta` are filled with the number of `tool` spans in their trace
    (`tool_calls` of `trial_spans`). Runtimes other than the agent SDK do not send that update, so
    their tool calls are only in the trace. The converter makes one span per call, so both counts
    mean the same (`harbor/spans.py`). `_meta` is checked first so agent SDK runs keep their source.
    Trials without a trace have no key and are skipped like trials that did not report.

    Trials with no spans at all are skipped too. Unlike files, this is not counted as unreadable,
    because a trial whose span publishing failed cannot be told from one that ended at environment
    startup with no spans; `trace_id` is attached first during environment setup
    (`harbor/plugins/progress.py`). Counting it as unreadable would empty tool calls in every run
    with one startup failure. So runs with a failed publish show fewer tool calls than the truth.

    Failures are swallowed here because the value is for observation. Status and grading are already
    final, and one unreadable artifact must not undo them.
    """
    contents = [read for read in results if isinstance(read, str)]
    if len(contents) != len(results):
        return None, None
    try:
        counters = [parse_trial_counters(content) for content in contents]
    except HarborResultError:
        return None, None
    tool_calls = (
        _tool_calls(counter.tool_calls, trial_spans.get(name))
        for name, counter in zip(names, counters, strict=True)
    )
    return (
        _summed(tool_calls),
        _summed(counter.compactions for counter in counters),
    )


def _tool_calls(reported: int | None, span: dict[str, Any] | None) -> int | None:
    """Tool calls of one trial: the value `_meta` reported first, else the trace's span count."""
    if reported is not None:
        return reported
    return None if span is None else span["tool_calls"]


def _span_tokens(span: dict[str, Any] | None) -> dict[str, int | None]:
    """Trial tokens taken from the trace sums; all None without a trace."""
    return {axis: (span or {}).get(axis) for axis in _TRIAL_TOKENS}


def _reported_tokens(report: str, span: dict[str, Any] | None) -> dict[str, int | None]:
    """Tokens from `agent_result`. All three empty falls to the span sum; broken token fields are
    unknown."""
    try:
        reported = parse_trial_tokens(report)
    except HarborResultError:
        return {}
    return reported if any(value is not None for value in reported.values()) else _span_tokens(span)


def _trial_metrics(
    names: list[str], results: list[str | BaseException], trial_spans: dict[str, dict[str, Any]]
) -> dict[str, dict[str, int]]:
    """Trial name to tokens, call counts and seconds taken. Unknown fields and trials with nothing
    known get no key. Tokens and tool calls, like `_trial_cost`, take `result.json` first and the
    span sum last. Seconds taken come only from `result.json`."""
    reports = dict(zip(names, results, strict=True))
    metrics: dict[str, dict[str, int]] = {}
    for name in dict.fromkeys([*names, *trial_spans]):
        span = trial_spans.get(name)
        values: dict[str, int | None] = {"llm_calls": (span or {}).get("llm_calls")}
        report = reports.get(name)
        if report is None or isinstance(report, GCSNotFound):
            values |= _span_tokens(span) | {"tool_calls": _tool_calls(None, span)}
        elif isinstance(report, str):
            values |= _reported_tokens(report, span)
            with suppress(HarborResultError):
                values["tool_calls"] = _tool_calls(parse_trial_counters(report).tool_calls, span)
            with suppress(HarborResultError):
                values["duration_seconds"] = parse_trial_seconds(report)
        # An unread artifact means the reported value is unknown, so spans do not fill it; doing so
        # would freeze a lower value.
        if known := {key: value for key, value in values.items() if value is not None}:
            metrics[name] = known
    return metrics


def _trial_rewards(problems: list[ProblemResult]) -> dict[str, float]:
    """Trial name to reward. Trials that were not graded get no key."""
    return {
        problem.trial_name: problem.raw_reward
        for problem in problems
        if problem.raw_reward is not None
    }


def _trial_tool_calls(trial_spans: dict[str, dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Trial name to call counts per tool name. Only spans have it, so trials without a trace get no
    key."""
    return {name: span["tool_names"] for name, span in trial_spans.items()}


def _trial_model_order(trial_spans: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Trial name to the stretches where the serving model changed. `llm` calls are ordered by start
    time and consecutive calls to the same model become one entry (`model`, `llm_calls`). Calls with
    no serving model recorded form entries whose `model` is None. Trials with no timed calls get no
    key.

    Calls at the same time are ordered by model name; otherwise the order objects were read in would
    change the stretches.
    """
    order: dict[str, list[dict[str, Any]]] = {}
    for name, span in trial_spans.items():
        calls = sorted(
            span.get("model_order") or [],
            key=lambda call: (call[0], call[1] is None, call[1] or ""),
        )
        segments: list[dict[str, Any]] = []
        for _, model in calls:
            if segments and segments[-1]["model"] == model:
                segments[-1]["llm_calls"] += 1
            else:
                segments.append({"model": model, "llm_calls": 1})
        if segments:
            order[name] = segments
    return order


def _trial_tasks(run: Run, names: list[str], results: list[str | BaseException]) -> dict[str, str]:
    """Trial name to the task name before truncation. Only trials whose name was cut get a key.

    harbor builds the trial name from the first 32 characters of the task name's last segment
    (`TrialConfig.generate_trial_name` in harbor 0.25.0 `models/trial/config.py`). Only that name
    reaches the totals, so the full name lives only in the trial `result.json`'s `task_name`. The
    task progress carries is the same value (`harbor/plugins/progress.py` carries the hook event's
    `task_name`).

    It is written only when `task_name`'s last segment, cut by the same rule, matches the start of
    the trial name. `task_name` is the `[task] name` of task.toml when set (harbor 0.25.0
    `Task.__init__`), so it can differ from the task id the trial name came from. Writing those too
    would rename tasks whose last segment is 32 characters or less, and the screen, unable to match
    the task set's names, would draw the same task as two rows. Unreadable or malformed trials get
    no key either.
    """
    tasks: dict[str, str] = {}
    for name, result in zip(names, results, strict=True):
        if not isinstance(result, str):
            continue
        with suppress(HarborResultError):
            full = parse_trial_result(result, benchmark=run.benchmark).task
            last = full.rsplit("/", 1)[-1]
            cut = name.rsplit(TRIAL_SUFFIX_SEPARATOR, 1)[0]
            if last != cut and last[:TRIAL_NAME_TASK_CHARS].rstrip("_-") == cut:
                tasks[name] = full
    return tasks


def _with_full_task(run: Run, problem: ProblemResult) -> ProblemResult:
    """Replace the task in lines restored from the totals with the name written at finalization;
    unchanged if there is none.

    Finalization, `/results` and the trial lookup must all use this name; if any uses the cut name,
    the list and the detail diverge.
    """
    full = (run.trial_tasks or {}).get(problem.trial_name)
    return problem if full is None else problem.model_copy(update={"task": full})


def _summed[T: (int, float)](values: Iterable[T | None]) -> T | None:
    """Sum only what was reported; empty if nothing was, since 0 means "used nothing"."""
    reported = [value for value in values if value is not None]
    return sum(reported) if reported else None


def _finish(run: Run, status: RunStatus, job: bench.BenchRun | None) -> None:
    """Finalize the end status, using only times the cluster gave.

    If the Job is already gone, start and end times cannot be known. Putting now there would record
    the time of the lookup as the time of the run.
    """
    run.status = status
    if job is not None:
        run.started_at = run.started_at or _naive_utc(job.started_at)
        run.finished_at = run.finished_at or _naive_utc(job.finished_at)


def _naive_utc(moment: datetime | None) -> datetime | None:
    """Fit the time column rule: convert to UTC and drop tzinfo (`_now` in tables/run.py).

    Times from k8s carry an offset (kubernetes_asyncio parses them with dateutil). Writing them as
    is to a naive column makes the driver refuse or silently shifts the time.
    """
    if moment is None or moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def provider_of(model: str) -> str:
    """First segment of the model name; openrouter for `openrouter/google/gemini-2.5-flash-lite`.

    Without a prefix the whole name is the provider. If it matches a registered key name that is
    used, otherwise it is refused as a missing key (422); harbor cannot resolve unprefixed names
    either.
    """
    return model.split("/", 1)[0]


def _key_env_name(runtime: Runtime, provider: str, base_url: str | None) -> str:
    """Name to put in the run Secret; the agent in the task container looks up the key by it.

    Neither this repo nor the adapter decides the name. The adapter passes the key name through
    `agents[].env` without interpreting it (`_agent_config` in services/bench.py), so what is read
    is the agent's convention.

    For runtimes reading the agent SDK convention (`agent_sdk_env`), that convention is the SDK's
    closed table. A name built from the slug falls outside the table and the SDK reads no name at
    all, so the table is looked up with the name `_agent_sdk_provider` folds to.

    Other runtimes split on whether the run goes through a gateway. When the executor knows the
    destination, the built name is right as is, and sending the table's name instead would keep
    harbor from finding the key: `mini-swe-agent` is such a case, where `resolve_model_connection`
    never reads names outside the provider's `api_key_envs` and the adapter stops with no key.

    In gateway runs nothing reads the built name, since a name made from a user-given slug is in no
    table, so the name set in the table is sent.

    What reads that name differs per row and no single prefix explains it. The `model_key_env`
    description in `Runtime` above splits the sources three ways (the name the adapter declares,
    harbor's provider table, litellm's own fallback); this function only picks the table value
    without looking at which. Repeating the sources here would put one fact in two places, and a
    mismatch would only show inside the Job pod.

    Only rows with `agent_sdk_env` true have an empty name, and they return in the branch above
    before reaching the build.
    """
    if runtime.agent_sdk_env:
        return AGENT_SDK_KEY_ENV_NAMES[_agent_sdk_provider(provider, base_url)]
    if runtime.model_key_env and not points_at_its_official_api(provider, base_url):
        return runtime.model_key_env
    return f"{_NOT_IN_ENV_NAME.sub('_', provider.upper())}_API_KEY"


def _base_url_env(runtime: Runtime, provider: str, base_url: str | None) -> dict[str, str]:
    """Name and value the runtime looks up the address by; an empty dict when there is nowhere to
    put it.

    It goes with the key, so it splits on the same condition. Registrations pointing at the
    official endpoint need nothing, since harbor's provider table and litellm already know that
    address. Only rows with `agent_sdk_env` true have an empty address name; their address goes to
    `AGENT_BASE_URL` separately.

    Whether the value goes to `agents[].env` or stays only in the Job pod env is not decided here.
    It travels the same way as the key (the run-only Secret), and `model_keys_in_agent_env` decides.
    So for `terminus-2`, which runs inside the Job pod, the name appears only in that process's
    os.environ.

    The runtime sets the end of the address (`model_base_url_suffix`). Sending `/v1` to a runtime
    whose client appends the path itself would put it in twice and give 404.
    """
    if not runtime.model_base_url_env or points_at_its_official_api(provider, base_url):
        return {}
    return {
        runtime.model_base_url_env: _api_base(provider, base_url, runtime.model_base_url_suffix)
    }


def _model_name(runtime: Runtime, model: str, provider: str, base_url: str | None) -> str:
    """Model string for job.yaml. History keeps the submission as is (`Run.model`).

    The two are kept apart because the prefix means different things in each. In history it is the
    name of the key the user picked (`provider_of` finds the key by it); in job.yaml it is the name
    the receiver (litellm or the harbor adapter) resolves the destination by. Using one string would
    make one of them wrong.

    The rewrite lives in the runtime table because each runtime handles the prefix differently; the
    variants are in `gateway_model_prefix` above.

    Registrations pointing at the official endpoint are kept as is. Rewriting would lose litellm's
    provider-specific route; `anthropic` would go through the OpenAI-compatible shim instead of the
    native Messages API. Gateways need the rewrite: a user-given slug is not in litellm's provider
    list, so no destination is found and the call ends before an HTTP request is made.

    Prefix and address must move together. Rewriting only the prefix without an address sends
    `litellm_proxy` to its default with no address, OpenAI, and the provider's key goes there whole.
    `_base_url_env` above uses the same condition for that reason.
    """
    if runtime.gateway_model_prefix is None or points_at_its_official_api(provider, base_url):
        return model
    model_id = model.split("/", 1)[-1]
    if not runtime.gateway_model_prefix:
        return model_id
    return f"{runtime.gateway_model_prefix}/{model_id}"


def _agent_sdk_provider(provider: str, base_url: str | None) -> str:
    """Provider name to tell the agent SDK.

    The user-given name is not sent as is. The SDK knows a closed set of two names; any other name
    has no place to read a key and is refused at configuration (`configure` in the agent SDK's
    wiring.py). Endpoints other than public openrouter are treated as OpenAI-compatible gateways
    and folded into one name.

    It splits on destination, not name. A gateway can be registered under the name openrouter, and
    nothing says the SDK reads the address when told `openrouter`, since it knows the address-taking
    side only as `litellm` (the comment on `AGENT_SDK_DIRECT_PROVIDER` above). Then public
    openrouter would not know the id the screen picked from the gateway's list.

    Whether the SDK actually calls the model with this name and address is not settled in this repo.
    The SDK package is not a backend dependency (`pyproject.toml`) and runs inside the Job pod, so
    tests here can see only what is written to `agents[].env`.

    So the tests here pin only "what was sent". Only the bench smoke test checks "did it run with
    it" (`tests/integration/test_bench_smoke.py`), and it needs cluster access, so `make test` skips
    it.

    Registrations pointing at the official OpenAI endpoint also land here. The combination is not
    blocked separately because blocking it would confirm nothing more: such runs take the same path
    as gateway runs, the main use this table opens. Unconfirmed differences per provider are
    protocol differences, which `points_at_anthropics_own_api` already blocks at submission.

    Running providers with other protocols (`anthropic`, `gemini` and others) natively is separate
    work.
    """
    # Names are compared with this file's constants. With `points_at_openrouters_own_api`, a change
    # to the `KEYLESS_LIST_PROVIDER` it compares would silently drag along the name and key env
    # given to the SDK, the drift the comment on `AGENT_SDK_DIRECT_PROVIDER` above forbids.
    # Splitting on destination stays.
    if provider == AGENT_SDK_DIRECT_PROVIDER and points_at_its_official_api(provider, base_url):
        return AGENT_SDK_DIRECT_PROVIDER
    return AGENT_SDK_GATEWAY_PROVIDER


def _api_base(provider: str, base_url: str | None, suffix: str) -> str:
    """Address the agent calls; an empty string when the registration has none.

    `suffix` is the end appended to the stored address. It differs per receiving client, so the
    caller picks it.

    An empty string means drop that name from job.yaml (`bench._agent_config`); an empty value would
    be read by the agent as the address.

    It splits on destination, not name. openrouter can also be registered with an address (its Base
    URL field is optional, `SettingsPage` in `frontend`), and a key registered that way passed
    validation at that address (`validate_key` in `providers/llm/openai_compatible.py`). Sending
    only that run to the official endpoint would hand the key to a place it was never checked
    against.

    Conversely, a registration whose field holds openrouter's official address as is targets public
    openrouter and gives an empty value; there is no reason to add an address the SDK already knows.

    Reading the model list and window size splits on the same basis. If the bases differ, the model
    the screen picked and the model the agent calls diverge. The constants that side compares are
    not this file's, though; the reason is in `_agent_sdk_provider`.
    """
    # The check is not written here a second time. With two copies, fixing only one would split the
    # name told to the SDK from the address sent, and the only ground for `AGENT_PROVIDER` being
    # `openrouter` and `AGENT_BASE_URL` being empty excluding each other is that the two checks are
    # the same (`bench._agent_config`).
    if not base_url or _agent_sdk_provider(provider, base_url) == AGENT_SDK_DIRECT_PROVIDER:
        return ""
    return f"{base_url.rstrip('/')}{suffix}"


def _new_run_id() -> str:
    """Identifier used as Job name and label value; it must pass bench's DNS-1123 check.

    It differs in shape from the history id harbor makes (`time__agent__model__…`), which mixes
    upper case and underscores and cannot be a Job name.

    The time goes first so Jobs sort visibly when picked by eye in the cluster; the random suffix
    covers two submissions in the same second.
    """
    return f"run-{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
