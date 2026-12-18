"""Run one bench run end to end on a real cluster.

It covers what fake adapters cannot: whether the assembled Job really starts on the harbor image,
and whether a finished run's logs can be read from Cloud Logging.

It imports only `studio.services.bench` and never calls harbor, k8s or Cloud Logging directly,
which makes it the first consumer checking that boundary really holds.

What to run comes from `SMOKE_AGENT`, `SMOKE_MODEL`, `SMOKE_DATASET` and `SMOKE_TASK_NAMES`, each
non-empty, plus `SMOKE_DATASET_VERSION`, which must be set even when empty for datasets without a
version. The rest is deployment config, split between what bench reads itself and what this file
reads and passes as arguments. Write both in a `.env.smoke` and run:

    uv run --env-file .env.smoke pytest -m integration tests/integration/test_bench_smoke.py

`make test-integration` passes no `--env-file`, so SMOKE_* is missing and this is skipped. The run
uses a cluster and GCS, so only people who provide the settings run it.

It does not submit in the same shape as the submission path. `start_run` in `services/runs.py`
reads `RUNTIMES` and passes different arguments per runtime, while this file calls `bench.start`
directly without that table, so arguments the table varies go out as fixed values here. Two are
exceptions: `AGENT_PROVIDER` and `AGENT_BASE_URL` cannot be fixed, since they depend on the model
and gateway the runner picks, so they come as `SMOKE_AGENT_PROVIDER` and `SMOKE_AGENT_BASE_URL`.
Where the two paths differ now:

    model_keys_in_agent_env     default true; the table varies it per runtime
    spans_from_trajectory       default false; the table varies it per runtime
    trace_uri                   always the deployment value; the submission path decides by
                                `agent_sdk_env`
    agent_env                   not passed, so empty; the submission path adds env a binding
                                produces
    agents[].kwargs.version     nowhere to put it; required for `takes_version` runtimes
    agents[].kwargs.entry_file  nowhere to put it; the submission path adds the registered value
                                for repo runtimes
    AGENT_INDEX_*               not added; the submission path adds them for `reads_agent_index`
                                runtimes

The list is not counted; it grows as the table gains fields.

So runtimes that choose a version or entry point install something else here than the submission
path would, and runtimes whose spans harbor writes from the trajectory run with `AGENT_TRACE` and
`GCS_SPAN_PREFIX` flipped.

Checking the env names of keys and addresses is mostly unaffected: the other fields decide
version, entry point, dependency install and where spans and logs go, not the right to call a
model.

The exception is the first line of the list. For runtimes where the table sets
`model_keys_in_agent_env` false, the submission path writes no key names to `agents[].env` at all,
but here they are written, so for those runtimes the very thing this harness checks differs and
the names are exported into the task container's exec env too. Checking that in the same shape
would need the table's arguments as SMOKE_ variables.

Combinations that really call a model take the key as two values. Name and value are separate
because the runtime, not this repo, decides which env it reads. Keys are never written in the
template, only passed at run time.

    SMOKE_MODEL_KEY_NAME=OPENROUTER_API_KEY SMOKE_MODEL_KEY="$(cat ~/.openrouter-key)" \\
      uv run --env-file .env.smoke pytest -m integration tests/integration/test_bench_smoke.py

Combinations that need the address in env take one more pair of the same shape. The names vary
per runtime, so try combinations here. If `.env.smoke` sets `SMOKE_AGENT` to `oracle`, override it
too to really call a model; inline env wins over `--env-file`.

    SMOKE_AGENT=openhands SMOKE_MODEL=litellm_proxy/solar-pro4 \\
    SMOKE_MODEL_KEY_NAME=LLM_API_KEY SMOKE_MODEL_KEY="$(cat ~/.litellm-key)" \\
    SMOKE_MODEL_BASE_URL_NAME=LLM_BASE_URL \\
    SMOKE_MODEL_BASE_URL=https://litellm.internal.example.com/v1 \\
      uv run --env-file .env.smoke pytest -m integration tests/integration/test_bench_smoke.py
"""

import asyncio
import os
import time
from uuid import uuid4

import aiohttp
import pytest
from kubernetes_asyncio.config import ConfigException

from studio.core.config import IN_CLUSTER, get_settings
from studio.core.errors import NotFound
from studio.services import bench
from studio.services.runs import AGENT_SDK_GATEWAY_PROVIDER, AGENT_SDK_KEY_ENV_NAMES

pytestmark = pytest.mark.integration

SMOKE_VARS = (
    "SMOKE_AGENT",
    "SMOKE_MODEL",
    "SMOKE_DATASET",
    "SMOKE_TASK_NAMES",
)

# Checked for presence, not truthiness: it is empty for datasets without a registry version.
VERSION_VAR = "SMOKE_DATASET_VERSION"

# The model API key differs per run, so bench takes it as an argument rather than a setting.
KEY_NAME_VAR = "SMOKE_MODEL_KEY_NAME"
KEY_VALUE_VAR = "SMOKE_MODEL_KEY"

# The runtime decides the env name of the model address. It goes through the same channel as the
# key, since plain `agent_env` never reaches runtimes that read the Job pod env.
BASE_URL_NAME_VAR = "SMOKE_MODEL_BASE_URL_NAME"
BASE_URL_VALUE_VAR = "SMOKE_MODEL_BASE_URL"

# Without these the agent SDK falls back to openrouter and never calls the model, yet harbor exits
# 0 and the test stays green. The address ends in `/v1`, as `_api_base` in `services/runs.py` gives.
AGENT_PROVIDER_VAR = "SMOKE_AGENT_PROVIDER"
AGENT_BASE_URL_VAR = "SMOKE_AGENT_BASE_URL"

# For agents harbor does not ship. Empty runs the harbor built-in agent named by SMOKE_AGENT.
SOURCE_VAR = "SMOKE_AGENT_SOURCE"
REF_VAR = "SMOKE_AGENT_REF"

# Where the agent package sits in a monorepo; empty when the repo root is the package.
SUBDIR_VAR = "SMOKE_AGENT_SUBDIR"

# PAT to clone a private repo. The clone runs in the Job pod, since task containers have no git.
GIT_PAT_VAR = "SMOKE_GIT_PAT"

UNFINISHED = (bench.BenchPhase.PENDING, bench.BenchPhase.RUNNING)

# A cap so the test ends at all, not a measured run time.
FINISH_TIMEOUT_SECONDS = 900
POLL_SECONDS = 5

# ConfigException without a kubeconfig, aiohttp when the host is unreachable; bench passes both up.
UNREACHABLE = (ConfigException, aiohttp.ClientError)


@pytest.fixture
def smoke_run() -> dict[str, str | list[str] | dict[str, str]]:
    """What to run; skipped when not given.

    Missing values are the only reason to skip. Swallowing missing config (BenchNotConfigured) too
    would leave a bench that cannot be assembled green.
    """
    missing = [name for name in SMOKE_VARS if not os.environ.get(name)]
    if VERSION_VAR not in os.environ:
        missing.append(VERSION_VAR)
    if missing:
        pytest.skip(f"no smoke target: {', '.join(missing)} not set")

    target = {
        "agent": os.environ["SMOKE_AGENT"],
        "model": os.environ["SMOKE_MODEL"],
        "dataset": os.environ["SMOKE_DATASET"],
        "dataset_version": os.environ[VERSION_VAR],
        "task_names": os.environ["SMOKE_TASK_NAMES"].split(","),
        # `bench.start` takes this as an argument; without it the run passes without sending spans.
        "trace_uri": get_settings().agent_trace_uri,
    }
    source = os.environ.get(SOURCE_VAR)
    if source:
        target["agent_source"] = source
        ref = os.environ.get(REF_VAR)
        if ref:
            target["agent_ref"] = ref
        subdir = os.environ.get(SUBDIR_VAR)
        if subdir:
            target["agent_kwargs"] = {"agent_subdir": subdir}

    agent_provider = os.environ.get(AGENT_PROVIDER_VAR)
    api_base = os.environ.get(AGENT_BASE_URL_VAR)
    key_name = os.environ.get(KEY_NAME_VAR)
    if api_base and not agent_provider:
        # With only an address the SDK falls back to openrouter and the run still ends SUCCEEDED.
        pytest.fail(f"{AGENT_BASE_URL_VAR} 를 주려면 {AGENT_PROVIDER_VAR} 도 준다")
    if agent_provider and agent_provider not in AGENT_SDK_KEY_ENV_NAMES:
        # A name outside the table leaves no key to read; the agent dies at setup, yet SUCCEEDED.
        pytest.fail(
            f"{AGENT_PROVIDER_VAR} 는 {', '.join(sorted(AGENT_SDK_KEY_ENV_NAMES))} 중 하나다"
        )
    if agent_provider == AGENT_SDK_GATEWAY_PROVIDER and not api_base:
        # Only the gateway needs an address; the agent knows the others (`bench._agent_config`).
        pytest.fail(
            f"{AGENT_PROVIDER_VAR} 가 {AGENT_SDK_GATEWAY_PROVIDER} 면 {AGENT_BASE_URL_VAR} 도 준다"
        )
    if not agent_provider and key_name == AGENT_SDK_KEY_ENV_NAMES[AGENT_SDK_GATEWAY_PROVIDER]:
        # Without a provider name the SDK looks for `OPENROUTER_API_KEY`, so a gateway key goes
        # unread while the phase is SUCCEEDED.
        pytest.fail(f"{KEY_NAME_VAR} 이 {key_name} 이면 {AGENT_PROVIDER_VAR} 도 준다")
    if agent_provider and key_name != AGENT_SDK_KEY_ENV_NAMES[agent_provider]:
        # With mismatched names the agent cannot find its key and dies at setup, again SUCCEEDED.
        pytest.fail(
            f"{AGENT_PROVIDER_VAR} 가 {agent_provider} 면 "
            f"{KEY_NAME_VAR} 은 {AGENT_SDK_KEY_ENV_NAMES[agent_provider]} 다"
        )
    if agent_provider:
        target["agent_provider"] = agent_provider
    if api_base:
        target["api_base"] = api_base

    model_env: dict[str, str] = {
        **_named_env(KEY_NAME_VAR, KEY_VALUE_VAR),
        **_named_env(BASE_URL_NAME_VAR, BASE_URL_VALUE_VAR),
    }
    pat = os.environ.get(GIT_PAT_VAR)
    if pat:
        # Taken from bench rather than copied, since this is the only place a real clone runs.
        model_env.update(bench.git_credential(pat))
    if model_env:
        target["model_env"] = model_env
    return target


def _named_env(name_var: str, value_var: str) -> dict[str, str]:
    """One env given as a name and value pair; nothing to add when both are empty.

    Giving only one submits it empty. Such a run ends SUCCEEDED even when trials fail on auth or a
    bad address, because harbor exits 0, and this file checks only the phase, so it would stay
    green. Reject it here instead of sending.
    """
    name = os.environ.get(name_var)
    value = os.environ.get(value_var)
    if bool(name) != bool(value):
        pytest.fail(f"{name_var} 와 {value_var} 는 둘 다 주거나 둘 다 비운다")
    return {name: value} if name and value else {}


async def test_a_run_goes_from_submit_to_logs(smoke_run):
    """A submitted run finishes and its logs can be read.

    `SUCCEEDED` does not mean the bench passed: harbor exits 0 even when trials error. Grading
    results are in the artifacts, which this layer does not read; this checks only that the run
    reached the end.
    """
    run_id = _smoke_run_id()

    try:
        try:
            submitted = await bench.start(run_id=run_id, cluster=IN_CLUSTER, **smoke_run)
        except UNREACHABLE as exc:
            pytest.skip(f"cannot reach a cluster ({type(exc).__name__}: {exc})")

        assert submitted.run_id == run_id

        finished = await _wait_until_finished(run_id)
        assert finished.phase is bench.BenchPhase.SUCCEEDED, finished.reason

        logs = await bench.read_logs(run_id)
        # harbor and the task decide what is printed, so only a match is asserted.
        assert logs != []
    finally:
        await _discard(run_id)


async def _wait_until_finished(run_id: str) -> bench.BenchRun:
    deadline = time.monotonic() + FINISH_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        run = await bench.get(run_id, IN_CLUSTER)
        if run.phase not in UNFINISHED:
            return run
        await asyncio.sleep(POLL_SECONDS)
    pytest.fail(f"run {run_id} did not finish in {FINISH_TIMEOUT_SECONDS}s")


def _smoke_run_id() -> str:
    """A new name per run.

    Finished Jobs stay for `TTL_AFTER_FINISHED_SECONDS`, so reusing a name causes a Conflict.
    """
    return f"smoke-{uuid4().hex[:8]}"


async def _discard(run_id: str) -> None:
    """Delete the created Job; nothing to do if it is already gone.

    Task pods harbor creates have no ownerReference and are not deleted with it; the reaper cleans
    them up.
    """
    try:
        await bench.stop(run_id, IN_CLUSTER)
    except (NotFound, *UNREACHABLE):
        pass
