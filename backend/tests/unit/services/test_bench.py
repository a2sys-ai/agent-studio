import json
import logging

import pytest
import yaml

from studio.core.config import ExecutionCluster, Settings
from studio.core.errors import ValidationFailed
from studio.providers import k8s
from studio.providers.k8s import jobs
from studio.services import bench
from studio.services.runs import RUNTIMES

IMAGE = "registry.example.com/example-project-dev/agent-studio/harbor-runner:abc123"

# The adapter that loads the agent repo into the task container. It is on the harbor image's
# PYTHONPATH, and this repo handles it only as a string.
ADAPTER = "agents.example_acp_agent:ExampleAcpAgent"


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    """Runner image and cluster coordinates come from deployment settings, not arguments.

    ENV and DATABASE_URL are cleared because this repo does not control a self-hosted runner's
    environment; an ambient ENV=dev would make Settings die in an unrelated validator and break
    this whole file.
    """
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # If this value is in the shell, Settings(_env_file=None) still picks it up from os.environ and
    # breaks the check of the harbor_task_image_registry_mirror default (empty string).
    monkeypatch.delenv("HARBOR_TASK_IMAGE_REGISTRY_MIRROR", raising=False)
    monkeypatch.delenv("HARBOR_TASK_BUILD_SERVICE_ACCOUNT", raising=False)
    monkeypatch.delenv("HARBOR_TASK_BUILD_SOURCE_STAGING", raising=False)
    monkeypatch.delenv("HARBOR_TASK_BUILD_BASE_MIRROR", raising=False)
    monkeypatch.delenv("HARBOR_TASK_BUILDKIT_ADDRESS", raising=False)
    monkeypatch.delenv("HARBOR_TASK_BUILD_REGISTRY", raising=False)
    monkeypatch.delenv("HARBOR_GKE_REGISTRY_PROJECT", raising=False)
    monkeypatch.delenv("EXECUTION_CLUSTERS", raising=False)
    monkeypatch.delenv("HARBOR_ENVIRONMENT", raising=False)
    # Cleared for the same reason: with this value in the shell, checks that expect an empty span
    # destination break on that machine only.
    monkeypatch.delenv("AGENT_TRACE_URI", raising=False)
    # A claim in the shell would add a volume to every Job these tests build.
    monkeypatch.delenv("K8S_JOB_STORAGE_CLAIM", raising=False)
    monkeypatch.delenv("K8S_JOB_STORAGE_MOUNT_PATH", raising=False)
    fixed = Settings(
        _env_file=None,
        gcp_project="example-project-dev",
        k8s_job_service_account="harbor-runner",
        harbor_job_image=IMAGE,
        harbor_agent="studio_agents.ap:ApAgent",
        harbor_results_uri="gs://studio-dev/runs",
        harbor_gke_project="example-project-dev",
        harbor_gke_cluster="devops-dev",
        harbor_gke_region="asia-northeast3",
        harbor_task_namespace="benchmarks",
        harbor_gke_registry_location="asia-northeast3",
        harbor_gke_registry="agent-studio",
    )
    monkeypatch.setattr(bench, "get_settings", lambda: fixed)
    return fixed


def build(**overrides):
    params = {
        "run_id": "run-abc",
        "agent": "studio_agents.ap:ApAgent",
        "model": "openrouter/z-ai/glm-5.2",
        "dataset": "hello-world",
        "dataset_version": "1.0",
        "task_names": ["hello-world"],
        "cluster": "in-cluster",
    }
    return bench._build_job_request(**(params | overrides))


def job_config(request) -> dict:
    """The harbor JobConfig the Job passes to the pod; the entrypoint writes it to a file."""
    return yaml.safe_load(request.env["HARBOR_JOB_CONFIG"])


def test_job_runs_the_injected_harbor_image():
    assert build().image == IMAGE


def test_job_name_is_the_run_id_so_the_same_run_cannot_be_submitted_twice():
    """A name clash makes the adapter raise JobAlreadyExists, which is the basis of idempotency."""
    assert build(run_id="run-xyz").name == "run-xyz"


def test_labels_carry_the_run_id_so_the_reaper_can_select_the_pod():
    assert build(run_id="run-xyz").labels["run-id"] == "run-xyz"


def test_argv_goes_through_the_entrypoint_that_prepares_the_pod():
    """command replaces the image's ENTRYPOINT entirely (JobRequest.command).

    Without the entrypoint up front, kubeconfig creation and writing job.yaml are skipped and harbor
    dies in preflight.
    """
    command = build().command

    # Written as a literal: comparing against the constant would pass whatever it became, failing
    # to pin the path that must match the image.
    assert command[0] == "/entrypoint.sh"
    assert command[1] == "harbor"
    assert command[2] == "run"


def test_argv_points_harbor_at_the_config_the_entrypoint_writes():
    command = build().command

    # Without -y, harbor waits for a confirmation and the Job hangs.
    assert "-y" in command
    assert command[command.index("-c") + 1] == "/workspace/job.yaml"
    assert command[command.index("--jobs-dir") + 1] == "/workspace/jobs"


def test_cluster_coordinates_also_reach_the_entrypoint_as_env():
    """The entrypoint uses it to build a kubeconfig with gcloud get-credentials.

    job.yaml carries the same value, but harbor reads that one and the shell reads this one;
    putting it in both places is cheaper than making the shell parse yaml.
    """
    env = build().env

    assert env["HARBOR_GKE_CLUSTER"] == "devops-dev"
    assert env["HARBOR_GKE_REGION"] == "asia-northeast3"
    assert env["HARBOR_GKE_PROJECT"] == "example-project-dev"


PROD_CLUSTER = {
    "name": "agent-studio-prod",
    "endpoint": "gke-prod.us-central1.gke.goog",
    "max_workflow_runs": 50,
    "harbor_gke_project": "example-agent-studio-prod",
    "harbor_gke_region": "us-central1",
    "harbor_gke_cluster": "agent-studio-prod",
    "max_total_concurrent_trials": 100,
}


def test_a_listed_cluster_puts_its_own_coordinates_in_the_env_and_the_job_config(
    monkeypatch, settings
):
    """The region differs from in-cluster to tell which value was used."""
    monkeypatch.setattr(settings, "execution_clusters", [ExecutionCluster(**PROD_CLUSTER)])

    request = build(cluster="agent-studio-prod")

    assert (
        request.env["HARBOR_GKE_PROJECT"],
        request.env["HARBOR_GKE_REGION"],
        request.env["HARBOR_GKE_CLUSTER"],
    ) == ("example-agent-studio-prod", "us-central1", "agent-studio-prod")
    kwargs = job_config(request)["environment"]["kwargs"]
    assert (kwargs["project_id"], kwargs["region"], kwargs["cluster_name"]) == (
        "example-agent-studio-prod",
        "us-central1",
        "agent-studio-prod",
    )
    # namespace and the task image repository are not per cluster.
    assert (kwargs["namespace"], kwargs["registry_name"]) == ("benchmarks", "agent-studio")


def test_registry_project_env_is_empty_by_default_so_the_runner_uses_the_cluster_project():
    assert build().env["HARBOR_GKE_REGISTRY_PROJECT"] == ""


def test_registry_project_env_carries_the_configured_project(monkeypatch, settings):
    monkeypatch.setattr(settings, "harbor_gke_registry_project", "example-project-dev")

    request = build()

    assert request.env["HARBOR_GKE_REGISTRY_PROJECT"] == "example-project-dev"


def test_task_image_mirror_env_is_empty_by_default_so_docker_hub_pulls_stay_unchanged():
    """When empty, the rewrite in harbor/agents/prebuilt_image.py is off and images still come
    straight from Docker Hub."""
    assert build().env["HARBOR_TASK_IMAGE_REGISTRY_MIRROR"] == ""


def test_task_image_mirror_env_carries_the_configured_prefix(monkeypatch, settings):
    mirror = "registry.example.com/example-project-dev/dockerhub-cache"
    with_mirror = settings.model_copy(update={"harbor_task_image_registry_mirror": mirror})
    monkeypatch.setattr(bench, "get_settings", lambda: with_mirror)

    assert build().env["HARBOR_TASK_IMAGE_REGISTRY_MIRROR"] == mirror


def test_the_bench_pod_keeps_the_configured_service_account_and_its_token(monkeypatch, settings):
    """The runner writes to GCS and creates task pods with this account's permissions."""
    monkeypatch.setattr(k8s.jobs, "get_settings", lambda: settings)

    pod = k8s.jobs._build_job(build(), "bench").spec.template.spec

    assert pod.service_account_name == "harbor-runner"
    assert pod.automount_service_account_token is None


def test_runner_image_env_carries_the_job_image_for_the_start_environment_record(settings):
    """The runner records this per trial in the start environment record
    (`harbor/start_environment.py`). terminus-2 is code inside this image, so without this value a
    fork cannot pick the same harness version."""
    request = build()

    assert request.env["HARBOR_RUNNER_IMAGE"] == request.image == settings.harbor_job_image


def test_agent_ref_kind_env_tells_the_runner_which_version_to_record():
    """The runner records the harness version with this kind in the start environment record
    (`start_environment.record_agent`); nothing is recorded when empty."""
    assert build().env["HARBOR_AGENT_REF_KIND"] == ""
    assert build(agent_ref_kind="package").env["HARBOR_AGENT_REF_KIND"] == "package"


def test_run_id_env_carries_the_run_id_for_the_task_pod_label():
    """The runner puts this value on task pods as the `studio_run` label
    (`harbor/agents/task_pod_owner.py`). It must equal the Job pod's `run-id` label for the Monitor
    dashboard to select that Run's trials."""
    request = build(run_id="run-xyz")

    assert request.env["HARBOR_STUDIO_RUN_ID"] == request.labels["run-id"] == "run-xyz"


def test_task_build_env_is_empty_by_default_so_the_submit_flags_stay_off():
    """When empty, harbor/agents/prebuilt_image.py does not add that flag, so applying the
    infrastructure and merging this code do not block each other."""
    env = build().env

    assert env["HARBOR_TASK_BUILD_SERVICE_ACCOUNT"] == ""
    assert env["HARBOR_TASK_BUILD_SOURCE_STAGING"] == ""
    assert env["HARBOR_TASK_BUILD_BASE_MIRROR"] == ""


def test_task_build_env_carries_the_configured_identity_and_staging(monkeypatch, settings):
    account = "projects/p/serviceAccounts/harbor-task-build@p.iam.gserviceaccount.com"
    staging = "gs://p-cloudbuild-source/source"
    configured = settings.model_copy(
        update={
            "harbor_task_build_service_account": account,
            "harbor_task_build_source_staging": staging,
        }
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)
    env = build().env

    assert env["HARBOR_TASK_BUILD_SERVICE_ACCOUNT"] == account
    assert env["HARBOR_TASK_BUILD_SOURCE_STAGING"] == staging


def test_argv_never_names_the_agent():
    """With `-a`, harbor empties config.agents and rebuilds it from CLI flags (`build_job_config` in
    harbor 0.25.0 cli/jobs.py), discarding job.yaml's agents along with the registry_entry and env
    put there. `-m` and `--ak` are in the same branch."""
    command = build().command

    assert "-a" not in command
    assert "-m" not in command
    assert "--ak" not in command


def test_job_config_selects_the_agent_and_model():
    agent = job_config(build())["agents"][0]

    assert agent["name"] == "studio_agents.ap:ApAgent"
    assert agent["model_name"] == "openrouter/z-ai/glm-5.2"


def test_agent_kwargs_go_to_the_agent_config():
    """A harbor adapter kwarg; this repo passes key names without interpreting them."""
    request = build(agent_kwargs={"ap_url": "https://signed", "ap_provider": "openrouter"})

    assert job_config(request)["agents"][0]["kwargs"] == {
        "ap_url": "https://signed",
        "ap_provider": "openrouter",
    }


def test_boolean_and_nested_agent_kwargs_keep_their_types_in_the_job_yaml():
    """The receiving constructor reads it as a boolean (`store_all_messages` of `Terminus2` in
    harbor 0.25.0); as text, "false" would be true."""
    kwargs = {"store_all_messages": True, "trajectory_config": {"linear_history": True}}
    request = build(agent_kwargs=kwargs)

    assert job_config(request)["agents"][0]["kwargs"] == kwargs


def test_the_agent_repo_is_passed_to_the_adapter_not_interpreted_here():
    """This repo passes only the agent repo's location and version; the adapter decides how to
    fetch it into the container. Interpreting it here would make this file change with the
    executor."""
    request = build(
        agent=ADAPTER,
        agent_source="https://github.com/org/agent.git",
        agent_ref="abc1234",
    )

    agent = job_config(request)["agents"][0]
    # harbor reads `module:Class` as an import path
    # (`AgentFactory.create_agent_from_config` in harbor 0.25.0 agents/factory.py).
    assert agent["name"] == ADAPTER
    assert agent["kwargs"] == {
        "agent_source": "https://github.com/org/agent.git",
        "agent_ref": "abc1234",
    }


def test_a_ref_is_omitted_when_not_given():
    """An empty string would make the adapter clone with `--branch ''`, so the key is omitted."""
    request = build(agent=ADAPTER, agent_source="https://github.com/org/agent.git")

    assert job_config(request)["agents"][0]["kwargs"] == {
        "agent_source": "https://github.com/org/agent.git"
    }


def test_the_agent_env_reaches_the_agent_as_plain_values():
    """Model limits are a model property, not a secret, so they skip the Secret. harbor substitutes
    only values that are entirely `${...}` and passes the rest through (resolve_env_vars in harbor
    0.25.0 utils/env.py). The caller decides what to add (`services/model_limits.py`)."""
    request = build(agent=ADAPTER, agent_env={"AGENT_CONTEXT_SIZE": "200000"})

    assert job_config(request)["agents"][0]["env"]["AGENT_CONTEXT_SIZE"] == "200000"


def test_no_agent_env_adds_no_env():
    request = build(agent=ADAPTER)

    assert "AGENT_CONTEXT_SIZE" not in job_config(request)["agents"][0].get("env", {})


def test_the_provider_and_the_endpoint_reach_the_agent_as_plain_values():
    """Deployment coordinates, not secrets, so they skip the Secret. Both names are agent repo
    conventions, and the caller sends values in the form the agent expects (services/runs.py).

    The address is left untouched: if this layer knew the suffix to add, this file would know the
    agent's expected form and change along with the executor."""
    request = build(agent=ADAPTER, agent_provider="litellm", api_base="https://gateway.invalid/v1")

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_PROVIDER"] == "litellm"
    assert env["AGENT_BASE_URL"] == "https://gateway.invalid/v1"


def test_a_run_without_a_provider_or_an_endpoint_sends_no_such_env():
    """An empty string would be read by the agent as a provider name or address and fail at setup,
    as in runs of runtimes that do not read that convention."""
    request = build(agent=ADAPTER)

    env = job_config(request)["agents"][0].get("env", {})
    assert "AGENT_PROVIDER" not in env
    assert "AGENT_BASE_URL" not in env


def test_the_verifier_model_reaches_the_verifier_and_its_key_stays_out_of_the_agent():
    """The grader model's name and address go into `verifier.env` as values and the key by name. A
    key in `agents[].env` would let the evaluated agent read the grading key."""
    request = build(
        agent=ADAPTER,
        model_env={"OPENROUTER_API_KEY": "sk-agent", bench.VERIFIER_API_KEY_KEY: "sk-judge"},
        verifier_env={
            "JUDGE_MODEL": "anthropic/claude-opus-5",
            "JUDGE_BASE_URL": "https://openrouter.ai/api/v1",
        },
    )

    config = job_config(request)
    assert config["verifier"]["env"] == {
        "JUDGE_MODEL": "anthropic/claude-opus-5",
        "JUDGE_BASE_URL": "https://openrouter.ai/api/v1",
        "JUDGE_API_KEY": "${JUDGE_API_KEY}",
    }
    assert config["agents"][0]["env"] == {"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY}"}
    assert "sk-judge" not in request.env["HARBOR_JOB_CONFIG"]


def test_the_collector_token_is_named_in_the_agent_env_for_scrubbing():
    """harbor masks only secret-named values of `agents[].env` in trial artifacts
    (`Trial._scrub_jobs_dir`). The collector token goes into headers claude's Bash tool receives and
    could show in the trajectory, so its name is written; the value resolves from the Job pod's
    Secret."""
    request = build(
        agent=ADAPTER,
        model_env={"ANTHROPIC_API_KEY": "sk-ant", "CLAUDE_CODE_OTEL_TOKEN": "otel-tok"},
    )

    assert job_config(request)["agents"][0]["env"] == {
        "ANTHROPIC_API_KEY": "${ANTHROPIC_API_KEY}",
        "CLAUDE_CODE_OTEL_TOKEN": "${CLAUDE_CODE_OTEL_TOKEN}",
    }
    assert "otel-tok" not in request.env["HARBOR_JOB_CONFIG"]


def test_the_index_credential_stays_out_of_the_agent_env():
    """`agents[].env` is also passed to execution-phase exec and readable from the task shell, so
    the adapter passes it only to `uv sync`."""
    request = build(
        agent=ADAPTER,
        model_env={"OPENROUTER_API_KEY": "sk-agent"}
        | bench.agent_index_credential("_json_key_base64", "a-key"),
    )

    assert job_config(request)["agents"][0]["env"] == {
        "OPENROUTER_API_KEY": "${OPENROUTER_API_KEY}"
    }


def test_a_run_without_a_verifier_model_sends_no_verifier_block():
    """Nothing to override the task's `[verifier.env]` with, so no empty block is added either."""
    request = build(agent=ADAPTER, model_env={"OPENROUTER_API_KEY": "sk-agent"})

    assert "verifier" not in job_config(request)


def test_a_provider_that_knows_its_own_endpoint_sends_the_name_without_an_address():
    """Some providers have no registered address; sending only the name lets the agent call its
    known address. An empty address alongside would be read as the destination."""
    request = build(agent=ADAPTER, agent_provider="openrouter")

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_PROVIDER"] == "openrouter"
    assert "AGENT_BASE_URL" not in env


def test_the_trace_destination_reaches_the_agent_when_the_caller_gives_one():
    """The name sent differs from the setting name and follows the agent repo convention; the
    caller gives the value. It must go only to agents reading this convention, and this layer does
    not know which those are (`RUNTIMES` in services/runs.py).

    Even with this value, spans go out only if the agent is installed with the extra supporting
    that destination, which this layer cannot check."""
    request = build(agent=ADAPTER, trace_uri="gcs://example-agent-traces/spans")

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_TRACE"] == "gcs://example-agent-traces/spans"


def test_a_run_without_a_trace_destination_sends_no_such_env():
    """An empty string would be read by the agent as the destination and fail at startup; turning
    tracing off differs from breaking the run. This covers deployments with the setting empty
    (local, preview) and runs of agents that do not read that convention."""
    request = build(agent=ADAPTER)

    assert "AGENT_TRACE" not in job_config(request)["agents"][0].get("env", {})


@pytest.mark.parametrize("level", ["info", "debug"])
def test_the_log_level_reaches_the_agent_with_the_destination(level):
    """Verbosity alone has nowhere to write, so no log appears. This layer decides the destination,
    since `/logs/agent/` is the one place harbor collects."""
    request = build(agent=ADAPTER, log_level=level)

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_LOG"] == "/logs/agent/run.jsonl"
    assert env["AGENT_LOG_LEVEL"] == level


def test_a_run_without_a_log_level_sends_no_log_env():
    """The case for runs of runtimes not reading the agent SDK convention (`agent_log` false, no
    verbosity). Agent SDK runs get the destination even without verbosity (test below)."""
    request = build(agent=ADAPTER)

    env = job_config(request)["agents"][0].get("env", {})
    assert "AGENT_LOG" not in env
    assert "AGENT_LOG_LEVEL" not in env


def test_a_run_that_keeps_the_log_sends_the_destination_without_a_level():
    """Agent SDK runs get the destination even without a chosen verbosity. Verbosity is not added,
    so the agent's own choice stands; hook events are recorded at the SDK default verbosity
    (`info`)."""
    request = build(agent=ADAPTER, agent_log=True)

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_LOG"] == "/logs/agent/run.jsonl"
    assert "AGENT_LOG_LEVEL" not in env


def test_the_selection_reaches_the_agent_as_one_env():
    """The agent reads the selection as JSON in a single name (agent SDK). Split into per-kind env
    vars, the SDK would not read them and the values would be dropped."""
    request = build(agent=ADAPTER, selection='{"tools": ["read_file"]}')

    env = job_config(request)["agents"][0]["env"]
    assert env["AGENT_SELECTION"] == '{"tools": ["read_file"]}'


def test_a_run_without_a_selection_sends_no_such_env():
    """The case for submissions that turn nothing off. An empty object would run the agent the same
    yet record the run in job.yaml as one that chose a selection."""
    request = build(agent=ADAPTER)

    assert "AGENT_SELECTION" not in job_config(request)["agents"][0].get("env", {})


def test_model_keys_stay_out_of_the_agent_env_when_the_agent_reads_them_in_the_job_pod():
    """Agents running in the Job pod look for keys in their own process os.environ, which
    `env_from_secrets` already fills, so there is nothing to write in `agents[].env`; writing it
    would only export the value into the task shell harbor creates.

    The Secret is still created; not writing the name differs from not sending the value."""
    request = build(
        agent="terminus-2",
        model_env={"OPENROUTER_API_KEY": "sk-real-secret"},
        model_keys_in_agent_env=False,
    )

    assert "env" not in job_config(request)["agents"][0]
    assert request.env_from_secrets == ["run-abc"]


def test_argv_attaches_the_progress_plugin():
    """The only place progress publishing is attached; without it runs go on but the screen stays
    empty until they end. The import path is a literal because it must match the image's file
    layout (COPY in `harbor/Dockerfile`), and comparing against a constant would pass whatever it
    became."""
    command = build().command

    assert command[command.index("--plugin") + 1] == "plugins.progress:ProgressPlugin"


def test_secrets_reach_the_agent_by_name_not_by_value():
    """Values written in job.yaml would stay in plain text in the Job manifest. They are written as
    templates harbor resolves from the Job pod env, which comes from the run-only Secret model_env
    creates."""
    request = build(
        agent=ADAPTER,
        agent_source="https://github.com/org/agent.git",
        model_env={"OPENROUTER_API_KEY": "sk-real-secret"},
    )
    body = request.env["HARBOR_JOB_CONFIG"]

    assert job_config(request)["agents"][0]["env"]["OPENROUTER_API_KEY"] == "${OPENROUTER_API_KEY}"
    assert "sk-real-secret" not in body


def test_a_git_credential_switches_on_in_the_job_pod_not_the_task_pod():
    """Cloning happens in the Job pod (task containers have no git). The two values enabling the
    rule are literals, not secrets, so they go into the Job pod's plain env; the token itself
    enters the same pod from the Secret via `env_from_secrets`.

    `agents[].env` is the task container's exec env (`scoped_exec_env` in harbor 0.25.0
    environments/base.py), which the Job pod process cannot see. Putting it there would make clone
    run without credentials and only leak the token to the task pod.
    """
    with_pat = build(
        agent=ADAPTER,
        agent_source="https://github.com/org/agent.git",
        model_env={"GIT_CONFIG_KEY_0": "url.https://x-access-token:pat@github.com/.insteadOf"},
    )

    assert with_pat.env["GIT_CONFIG_COUNT"] == "1"
    assert with_pat.env["GIT_CONFIG_VALUE_0"] == "https://github.com/"
    # The token goes neither into job.yaml nor into the task container env.
    assert "GIT_CONFIG_KEY_0" not in job_config(with_pat)["agents"][0].get("env", {})
    assert "pat@github.com" not in with_pat.env["HARBOR_JOB_CONFIG"]
    # The rule itself must not be in the Job pod's plain env either, or the token would stay baked
    # into the Job manifest. `env_from_secrets` is the only way in.
    assert "GIT_CONFIG_KEY_0" not in with_pat.env


def test_the_insteadof_switches_are_absent_without_a_credential():
    """Enabling the rule for a run without credentials makes git read the config with an empty key
    and die."""
    plain = build(agent=ADAPTER, agent_source="https://h/r.git")

    assert "GIT_CONFIG_COUNT" not in plain.env
    assert "env" not in job_config(plain)["agents"][0]


def test_a_builtin_agent_carries_no_registry_entry():
    """Agents harbor already has, like oracle, are picked by name only. An empty registry_entry
    would make harbor look for an ACP deployment and die inside the pod."""
    agent = job_config(build(agent="oracle"))["agents"][0]

    assert agent["name"] == "oracle"
    assert "kwargs" not in agent


def test_job_config_targets_the_gke_environment_with_the_configured_cluster():
    config = job_config(build())

    assert config["environment"]["type"] == "gke"
    # These are required constructor arguments of harbor's GKEEnvironment, passed only as kwargs.
    assert config["environment"]["kwargs"] == {
        "project_id": "example-project-dev",
        "cluster_name": "devops-dev",
        "region": "asia-northeast3",
        "namespace": "benchmarks",
        "registry_location": "asia-northeast3",
        "registry_name": "agent-studio",
    }


def test_job_config_names_the_run_and_pins_the_dataset():
    """Tasks come from the harbor registry, since the Job pod has no task files.

    A version, when present, is always pinned: comparing runs needs the version that ran recorded
    in the result. Omitting the key when empty is covered by the versionless dataset test below.
    """
    config = job_config(
        build(
            run_id="run-xyz", dataset="terminal-bench", dataset_version="2.0", task_names=["a", "b"]
        )
    )

    assert config["job_name"] == "run-xyz"
    assert config["jobs_dir"] == "/workspace/jobs"
    assert config["datasets"] == [
        {"name": "terminal-bench", "version": "2.0", "task_names": ["a", "b"]}
    ]


def test_job_config_has_no_local_task_paths():
    """`tasks:` would point at a local directory in the Job pod, where no such files exist."""
    assert "tasks" not in job_config(build())


def test_model_env_is_referenced_as_a_secret_not_inlined_as_plaintext():
    """Model API keys differ per run; the caller's key must go only to that run.

    The spec carries only names. Values in `env` (plain text) would stay in the Job spec, readable
    with kubectl. `start` creates the Secret of that name, and the kubelet injects the value into
    the pod.
    """
    request = build(model_env={"OPENROUTER_API_KEY": "sk-or-x"})

    assert request.env_from_secrets == ["run-abc"]
    assert "OPENROUTER_API_KEY" not in request.env
    assert "sk-or-x" not in str(request.model_dump())


def test_no_model_env_references_no_secret():
    """Runs that call no model, like oracle, run without keys. Referencing a missing Secret keeps
    the pod from starting, so the spec must not point at one that will not be created."""
    assert build().env_from_secrets == []


def test_an_unversioned_dataset_omits_the_version_key():
    """An empty string sent as version: '' would make harbor look for a version named ''; the key
    is omitted."""
    config = job_config(build(dataset_version=""))

    assert "version" not in config["datasets"][0]


def test_a_versioned_dataset_keeps_its_pin():
    assert job_config(build(dataset_version="1.0"))["datasets"][0]["version"] == "1.0"


def test_the_job_pod_gets_room_for_harbor_and_agent_upload():
    """OOMKilled (exit 137) was seen at the provider default of 1Gi. The harbor runtime adds gcloud
    and the websocket buffer that loads the agent binary into the task container."""
    request = build()

    assert request.memory == "2Gi"


def test_the_job_pod_gets_disk_for_a_large_dataset():
    """Without it the cluster attaches 1Gi, too little to fetch large datasets without eviction."""
    request = build()

    assert request.ephemeral_storage == "4Gi"


def test_the_job_pod_gets_time_to_take_its_task_pods_down():
    """The only way to reduce task pods a stop leaves behind. Task pods have no ownerReference, so
    deleting the Job does not delete them; harbor deletes them itself on SIGTERM. The k8s default of
    30 seconds is shorter than the 60 seconds harbor spends confirming one environment's
    deletion."""
    request = build()

    assert request.termination_grace_period_seconds == 120


def test_the_job_pod_is_held_back_from_node_scale_down():
    """If the autoscaler took a running Job pod, the artifacts harbor finished would be cut off mid
    upload. A Job is a controller, so without this value the pod is classed as movable."""
    request = build()

    assert request.pod_annotations == {"cluster-autoscaler.kubernetes.io/safe-to-evict": "false"}


def test_job_config_runs_one_trial_at_a_time_unless_asked():
    """harbor's default is 4; omitted, it goes to 1 so 4x credits are not burned unknowingly."""
    assert job_config(build())["n_concurrent_trials"] == 1


def test_the_caller_can_widen_the_trial_concurrency():
    """500 tasks one at a time would never finish; the caller decides how much to run in
    parallel."""
    assert job_config(build(n_concurrent_trials=8))["n_concurrent_trials"] == 8


@pytest.mark.parametrize("n", [0, -1])
def test_a_trial_concurrency_below_one_is_refused(n):
    """0 or a negative value passed to harbor fails inside the pod and shows only as phase=failed.

    Like an empty task list, it is the request's fault, so it returns 422 before submission.
    """
    with pytest.raises(ValidationFailed, match="n_concurrent_trials"):
        build(n_concurrent_trials=n)


def test_result_destination_is_scoped_to_the_run(settings, monkeypatch):
    """The prefix includes run_id so one run's artifacts do not overwrite another's."""
    monkeypatch.setattr(settings, "env", "dev")

    assert build(run_id="run-xyz").env["GCS_RESULT_PREFIX"] == "gs://studio-dev/runs/run-xyz"


def test_ephemeral_envs_keep_their_artifacts_out_of_the_deployed_path():
    """Runs tried locally or in demo also start Jobs on the real cluster and write artifacts to the
    same bucket; mixed with deployed runs, nobody could tell which run belongs in the history.

    The fixture's env is local."""
    assert build(run_id="run-xyz").env["GCS_RESULT_PREFIX"] == "gs://studio-dev/runs/local/run-xyz"


def test_trailing_slash_in_the_results_uri_does_not_double_the_separator(monkeypatch, settings):
    """Writing a trailing / like a directory is natural.

    GCS treats // literally, so joining as is would pile results somewhere other than the path
    readers build, and the Job would succeed while the artifacts stay invisible.
    """
    with_slash = settings.model_copy(
        update={"harbor_results_uri": "gs://studio-dev/runs/", "env": "dev"}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: with_slash)

    assert build().env["GCS_RESULT_PREFIX"] == "gs://studio-dev/runs/run-abc"


@pytest.fixture
def traced(monkeypatch, settings):
    """A deployment with the span location set; the default fixture leaves it empty."""
    configured = settings.model_copy(update={"agent_trace_uri": "gcs://example-agent-traces/spans"})
    monkeypatch.setattr(bench, "get_settings", lambda: configured)
    return configured


def test_span_destination_is_empty_when_no_trace_uri_is_configured():
    """When empty, the Job pod plugin only skips publishing spans; artifact upload and the run go
    on.

    The fixture does not give `agent_trace_uri`."""
    assert build(spans_from_dump=True).env["GCS_SPAN_PREFIX"] == ""


def test_span_destination_translates_the_scheme_gcloud_understands(traced):
    """`agent_trace_uri` uses the agent SDK's `gcs://`, but the Job pod's gcloud, which uses this
    value, knows only `gs://`. Passed as is, the upload would be rejected by scheme and only the
    Trace screen would go blank."""
    assert build(spans_from_dump=True).env["GCS_SPAN_PREFIX"] == ("gs://example-agent-traces/spans")


def test_span_destination_is_withheld_from_runs_that_send_their_own(traced):
    """Not given to runs where the agent sends spans itself.

    Both paths write to the same place under the same trace id. With both on, the run's spans would
    be recorded twice and the lookup sums every llm span of that trace, doubling tokens and cost.
    harbor leaves an ATIF for agent SDK runs too, so that overlap is the default, not a hypothesis.
    """
    assert build(spans_from_dump=False).env["GCS_SPAN_PREFIX"] == ""


def test_a_local_results_directory_gives_the_run_a_file_address(monkeypatch, settings):
    """The run's `source_uri` and the runner's `GCS_RESULT_PREFIX` name the same directory."""
    local = settings.model_copy(
        update={
            "harbor_results_uri": "file:///var/lib/agent-studio/results",
            "env": "dev",
            "k8s_job_storage_claim": "agent-studio-results",
            "k8s_job_storage_mount_path": "/var/lib/agent-studio",
        }
    )
    monkeypatch.setattr(bench, "get_settings", lambda: local)

    uri = bench.result_uri("run-xyz")

    assert uri == "file:///var/lib/agent-studio/results/run-xyz/"
    assert build(run_id="run-xyz").env["GCS_RESULT_PREFIX"] == uri.removesuffix("/")


def test_a_local_span_directory_is_handed_to_the_runner_as_is(monkeypatch, settings, tmp_path):
    local = settings.model_copy(
        update={
            "agent_trace_uri": f"file://{tmp_path}/",
            "k8s_job_storage_claim": "agent-studio-results",
            "k8s_job_storage_mount_path": str(tmp_path),
        }
    )
    monkeypatch.setattr(bench, "get_settings", lambda: local)

    assert build(spans_from_dump=True).env["GCS_SPAN_PREFIX"] == f"file://{tmp_path}"
    assert build(spans_from_dump=False).env["GCS_SPAN_PREFIX"] == ""


def pod_spec(monkeypatch, settings, request):
    """The pod spec `jobs.job_spec` builds for a bench request under the same deployment."""
    monkeypatch.setattr(jobs, "get_settings", lambda: settings)
    return jobs.job_spec(request).template.spec


def test_the_storage_claim_is_mounted_in_the_runner_container(monkeypatch, settings):
    """The runner writes a `file://` directory into the claim, so it outlives the pod."""
    stored = settings.model_copy(
        update={
            "harbor_results_uri": "file:///var/lib/agent-studio/results",
            "k8s_job_storage_claim": "agent-studio-results",
            "k8s_job_storage_mount_path": "/var/lib/agent-studio",
        }
    )
    monkeypatch.setattr(bench, "get_settings", lambda: stored)

    pod = pod_spec(monkeypatch, stored, build())

    assert len(pod.volumes) == 1
    assert pod.volumes[0].persistent_volume_claim.claim_name == "agent-studio-results"
    assert not pod.volumes[0].persistent_volume_claim.read_only
    runner = pod.containers[0]
    assert [(mount.name, mount.mount_path, mount.read_only) for mount in runner.volume_mounts] == [
        (pod.volumes[0].name, "/var/lib/agent-studio", None)
    ]


def test_without_a_storage_claim_the_runner_pod_has_no_volume(monkeypatch, settings):
    """A GCS deployment's Job is what it was before the claim setting existed."""
    pod = pod_spec(monkeypatch, settings, build())

    assert pod.volumes is None
    assert pod.containers[0].volume_mounts is None


@pytest.mark.parametrize("name", ["harbor_results_uri", "agent_trace_uri"])
def test_a_local_directory_without_a_storage_claim_cannot_submit(monkeypatch, settings, name):
    """The runner would write into its own pod and the results or spans would go with it."""
    local = settings.model_copy(update={name: "file:///var/lib/agent-studio/results"})
    monkeypatch.setattr(bench, "get_settings", lambda: local)

    assert not bench.is_configured()


async def test_submitting_to_a_local_directory_without_a_storage_claim_is_refused(
    monkeypatch, settings, caplog
):
    local = settings.model_copy(
        update={"harbor_results_uri": "file:///var/lib/agent-studio/results"}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: local)
    submitted = []

    async def submit_job(request, **_kwargs):
        submitted.append(request)

    monkeypatch.setattr(k8s, "submit_job", submit_job)

    with pytest.raises(bench.BenchNotConfigured), caplog.at_level(logging.ERROR):
        await bench.start(
            run_id="run-abc",
            agent="studio_agents.ap:ApAgent",
            model="openrouter/z-ai/glm-5.2",
            dataset="hello-world",
            dataset_version="1.0",
            task_names=["hello-world"],
            cluster="in-cluster",
        )

    assert submitted == []
    assert "K8S_JOB_STORAGE_CLAIM" in caplog.text


PRICING = {"input": 0.0000014, "output": 0.0000044, "cache_read": 1.5e-7}


@pytest.mark.parametrize("spans_from_dump", [True, False])
def test_gateway_prices_reach_the_job_pod(spans_from_dump):
    """The Job pod records cost with these prices: per span in the plugin for runs that move the
    dump (`priced` in `harbor/spans.py`), and per trial in the ACP adapter for agent SDK runs whose
    spans the SDK sends (`gateway_cost`). The Job pod process reads it, not the agent, so it goes
    into the Job env, not `agents[].env`."""
    env = build(spans_from_dump=spans_from_dump, model_pricing=PRICING).env

    assert json.loads(env[bench.PRICING_ENV]) == PRICING


def test_gateway_prices_are_empty_for_a_run_without_them():
    """When empty, the plugin and adapter carry over the cost the agent recorded as is."""
    assert build(spans_from_dump=True).env[bench.PRICING_ENV] == ""


def test_span_destination_is_not_scoped_to_the_run(monkeypatch, settings):
    """Not split by run, unlike artifacts.

    The agent SDK writes flat directly under this prefix, and the pattern of the external table
    reading it matches that shape. One more level would leave newly uploaded spans outside that
    pattern, so loading succeeds while the screen stays empty. The trailing / is stripped so no
    `//` appears.
    """
    configured = settings.model_copy(
        update={"agent_trace_uri": "gcs://example-agent-traces/spans/"}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)

    for run_id in ("run-one", "run-two"):
        assert build(run_id=run_id, spans_from_dump=True).env["GCS_SPAN_PREFIX"] == (
            "gs://example-agent-traces/spans"
        )


def test_unconfigured_deployment_is_refused_before_submission(monkeypatch):
    """Submitted without injection, the bench would run to the end, burn credits, and lose only the
    results.

    The settings may be empty so the app can start, not so runs are allowed.
    """
    monkeypatch.setattr(bench, "get_settings", lambda: Settings(_env_file=None))

    with pytest.raises(bench.BenchNotConfigured):
        build()


def test_a_run_with_no_tasks_is_refused():
    """An empty list makes harbor run the whole dataset; swebench-verified has 500 tasks."""
    with pytest.raises(ValidationFailed, match="task"):
        build(task_names=[])


@pytest.mark.parametrize(
    "run_id",
    ["", "Run-ABC", "run_abc", "run abc", "-run-abc", "run-abc-", "r" * 64],
)
def test_a_run_id_that_k8s_would_reject_is_refused_before_submission(run_id):
    """run_id becomes the Job name and a label value; a mismatch makes the API server reject it.

    That rejection surfaces as KubernetesError, not an AppError, so a bad request would become a
    500 with its reason erased. The request is at fault, so it returns 422 before submission.
    """
    with pytest.raises(ValidationFailed, match="run id"):
        build(run_id=run_id)


def test_a_deployment_without_the_job_service_account_is_refused(monkeypatch, caplog):
    """The Job pod's GCS writes and task pod creation depend on `Settings.k8s_job_service_account`.

    Left empty, jobs._build_job passes None and the namespace's default SA runs it, which can do
    neither. Submission would succeed and the run would fail inside the cluster, so it is rejected
    before submission like other missing settings.
    """
    partial = Settings(
        _env_file=None,
        gcp_project="p",
        harbor_job_image=IMAGE,
        harbor_results_uri="gs://b/runs",
        harbor_gke_project="p",
        harbor_gke_cluster="c",
        harbor_gke_region="r",
        harbor_task_namespace="benchmarks",
        harbor_gke_registry_location="r",
        harbor_gke_registry="reg",
    )
    monkeypatch.setattr(bench, "get_settings", lambda: partial)

    with pytest.raises(bench.BenchNotConfigured), caplog.at_level(logging.ERROR):
        build()

    # The log, not the response, says which value is empty; without that, whoever fixes the
    # deployment cannot know what to add.
    assert "K8S_JOB_SERVICE_ACCOUNT" in caplog.text


def test_a_malformed_request_is_refused_even_when_the_deployment_is_unconfigured(monkeypatch):
    """Missing settings are a server problem (500), an empty task list a request problem (422).

    If the settings check ran first, a bad request would get 500, hiding that the fix is on the
    request side.
    """
    monkeypatch.setattr(bench, "get_settings", lambda: Settings(_env_file=None))

    with pytest.raises(ValidationFailed, match="task"):
        build(task_names=[])


def test_task_names_are_stringified_so_yaml_never_sees_a_foreign_object():
    """PyYAML cannot represent values that are not str subclasses and dies with RepresenterError."""

    class TaskName(str):
        pass

    config = job_config(build(task_names=[TaskName("hello-world")]))

    assert config["datasets"][0]["task_names"] == ["hello-world"]


def test_a_missing_setting_is_not_reported_as_a_server_bug():
    """If missing settings and server bugs shared a code, clients could not tell them apart.

    `AppError` defaults to internal_error, which it would inherit without its own code. This follows
    the existing exception of the same kind (NotConfigured in api/auth.py), which has its own code.
    """
    assert bench.BenchNotConfigured.code == "not_configured"


def test_the_missing_setting_names_stay_out_of_the_response(monkeypatch):
    """The handler puts AppError messages into the body as is (`_app_error` in errors.py). Which env
    var is empty is a server internal, so it goes to the log, not the response."""
    partial = Settings(_env_file=None, gcp_project="p")
    monkeypatch.setattr(bench, "get_settings", lambda: partial)

    with pytest.raises(bench.BenchNotConfigured) as caught:
        build()

    assert "HARBOR_JOB_IMAGE" not in str(caught.value)


def test_git_credential_is_empty_without_a_token():
    """In a deployment without a token, adding the rule would send a credential string with None
    in it to the Secret."""
    assert bench.git_credential(None) == {}
    assert bench.git_credential("") == {}


def test_the_index_credential_is_empty_unless_both_halves_are_set():
    """Not added when only one side is filled; the adapter's launcher decision relies on this
    rule."""
    assert bench.agent_index_credential("", "") == {}
    assert bench.agent_index_credential("_json_key_base64", "") == {}
    assert bench.agent_index_credential("", "a-key") == {}


def test_the_index_credential_carries_both_names_when_configured():
    """The name is fixed regardless of the index; the adapter maps it to the per-index name uv
    reads."""
    credential = bench.agent_index_credential("_json_key_base64", "a-key")

    assert credential == {
        bench.AGENT_INDEX_USERNAME_KEY: "_json_key_base64",
        bench.AGENT_INDEX_PASSWORD_KEY: "a-key",
    }


def test_git_credential_makes_the_rule_the_switches_turn_on():
    """The rule and its switch pair on the same address; changing one alone breaks the match."""
    credential = bench.git_credential("ghp_secret")
    rule = credential[bench.GIT_INSTEAD_OF_KEY]
    switches = bench._git_insteadof_switches(credential)

    assert rule == f"url.https://x-access-token:ghp_secret@{bench.GIT_REWRITE_HOST}/.insteadOf"
    assert switches["GIT_CONFIG_VALUE_0"] == f"https://{bench.GIT_REWRITE_HOST}/"
    assert switches["GIT_CONFIG_COUNT"] == "1"


@pytest.mark.parametrize(
    ("dataset", "task"),
    [
        ("terminal-bench/terminal-bench-2-1", "terminal-bench/fix-git"),
        ("datacurve/deep-swe-1-1", "datacurve/abs-module-cache-flags"),
    ],
)
def test_a_package_dataset_pins_its_version_as_a_ref(dataset, task):
    """With '/' in the name, harbor resolves it as a package and reads ref, not version.

    Sent as version, the value would be ignored and latest taken, splitting the recorded version
    from the one that ran.
    """
    request = build(dataset=dataset, dataset_version="sha256:7d7bdc1c", task_names=[task])

    assert job_config(request)["datasets"] == [
        {"name": dataset, "ref": "sha256:7d7bdc1c", "task_names": [task]}
    ]


def test_an_in_house_dataset_pins_its_commit_on_the_repo(settings, monkeypatch):
    """harbor reads custom datasets as `repo`; the version is the commit after `@` in the repo URL.

    registry.json's version field is not sent, since it cannot tell apart tasks rebuilt under the
    same name.
    """
    sha = "cbdad5072e9f85a5b378d7f907841bc7c4927284"
    monkeypatch.setattr(settings, "repo_datasets_repo", "example-org/harbor-datasets")
    request = build(
        dataset="automationbench",
        dataset_version=sha,
        task_names=["automationbench__sales-multi-hop-lookup"],
        in_house_dataset=True,
    )

    assert job_config(request)["datasets"] == [
        {
            "repo": f"https://github.com/example-org/harbor-datasets.git@{sha}",
            "name": "automationbench",
            "task_names": ["automationbench__sales-multi-hop-lookup"],
        }
    ]


@pytest.mark.parametrize("version", ["", "main", "--upload-pack=touch /tmp/pwned", "CBDAD50"])
def test_an_in_house_dataset_takes_only_a_commit_sha(version):
    """harbor resolves a non-sha ref with `git ls-remote <url> <ref>` without `--`, so
    `--upload-pack=...` would become a git option and run a command in the Job pod holding the
    clone token. Empty values and branch names leave no version."""
    with pytest.raises(ValidationFailed, match="40-character commit"):
        build(dataset="automationbench", dataset_version=version, in_house_dataset=True)


def test_the_automationbench_parity_runtime_goes_out_as_the_first_agent_of_the_job():
    """The adapter path and model that runtime's submission passes go into job.yaml's `agents[0]`
    as is. No key name is added; with that adapter, litellm reads the key from the Job pod env."""
    request = build(
        agent=RUNTIMES["automationbench-parity-agent"].agent,
        model="litellm_proxy/z-ai/glm-5.2",
        model_env={"LITELLM_PROXY_API_KEY": "sk-under-test"},
        model_keys_in_agent_env=False,
    )

    assert job_config(request)["agents"][0] == {
        "name": "agents.automationbench_agent:AutomationBenchAgent",
        "model_name": "litellm_proxy/z-ai/glm-5.2",
    }


def test_a_package_dataset_without_a_version_omits_the_ref():
    request = build(dataset="scale-ai/swe-atlas-qna", dataset_version="")

    assert job_config(request)["datasets"] == [
        {"name": "scale-ai/swe-atlas-qna", "task_names": ["hello-world"]}
    ]


def test_a_registry_dataset_still_pins_its_version():
    """Names without '/' are registry paths, so version is actually used."""
    request = build(dataset="hello-world", dataset_version="1.0")

    assert job_config(request)["datasets"] == [
        {"name": "hello-world", "version": "1.0", "task_names": ["hello-world"]}
    ]


def test_the_runner_job_carries_no_reward_hacking_judge():
    request = build(model_env={"OPENAI_API_KEY": "evaluated-key"})

    assert "REWARD_HACKING_CONFIG" not in request.env


def test_a_restricted_task_opens_the_model_host_by_ip_and_names_it_for_the_task_pod():
    """Opens the model host for tasks whose agent step is restricted. The GKE patch takes only IPv4
    in the allowlist, so IPs are sent, and the same pairs go to the Job pod so task pods with DNS
    blocked can resolve the name."""
    request = build(model_host="gateway.invalid", model_host_ips=["10.20.30.40"])

    [agent] = job_config(request)["agents"]
    assert agent["extra_allowed_hosts"] == ["10.20.30.40"]
    assert json.loads(request.env[bench.TASK_HOST_ALIASES_ENV]) == [
        {"ip": "10.20.30.40", "hostnames": ["gateway.invalid"]}
    ]


def test_a_run_without_a_model_host_keeps_the_job_config():
    """For tasks without a declaration, job.yaml is unchanged."""
    request = build()

    [agent] = job_config(request)["agents"]
    assert "extra_allowed_hosts" not in agent
    assert request.env[bench.TASK_HOST_ALIASES_ENV] == ""


def test_the_chosen_timeout_multiplier_goes_to_the_harbor_job_config():
    """harbor reads the multiplier from JobConfig's `timeout_multiplier` (`_resolve_timeout_sec` in
    harbor 0.25.0 trial/trial.py)."""
    assert job_config(build(timeout_multiplier=2.5))["timeout_multiplier"] == 2.5


def test_job_config_retries_only_agent_setup_failures():
    """Only trials that ended in setup are retried. Including `NonZeroAgentExitCodeError` or
    timeouts the agent hit while running would run an agent that already worked once more."""
    retry = job_config(build())["retry"]

    assert retry["max_retries"] == 2
    assert retry["include_exceptions"] == ["AgentSetupTimeoutError", "AgentSetupError"]


def test_a_run_without_a_multiplier_writes_the_harbor_default():
    """Runs without a choice also record the multiplier, so job.yaml alone tells this run's
    value."""
    assert job_config(build())["timeout_multiplier"] == 1.0


# The five settings a `kubernetes` deployment gives, and nothing from GCP.
KUBERNETES_SETTINGS = {
    "harbor_environment": "kubernetes",
    "k8s_job_service_account": "harbor-runner",
    "harbor_job_image": IMAGE,
    "harbor_agent": ADAPTER,
    "harbor_results_uri": "gs://studio-dev/runs",
    "harbor_task_namespace": "benchmarks",
}

GKE_AND_BUILD_ENV = (
    "HARBOR_GKE_CLUSTER",
    "HARBOR_GKE_REGION",
    "HARBOR_GKE_PROJECT",
    "HARBOR_GKE_REGISTRY_PROJECT",
    "HARBOR_TASK_BUILD_SERVICE_ACCOUNT",
    "HARBOR_TASK_BUILD_SOURCE_STAGING",
    "HARBOR_TASK_BUILD_BASE_MIRROR",
)


@pytest.fixture
def kubernetes(monkeypatch):
    configured = Settings(_env_file=None, **KUBERNETES_SETTINGS)
    monkeypatch.setattr(bench, "get_settings", lambda: configured)
    return configured


def test_kubernetes_submits_runs_with_only_its_five_settings(kubernetes):
    assert bench.is_configured()


@pytest.mark.parametrize("name", sorted(set(KUBERNETES_SETTINGS) - {"harbor_environment"}))
def test_kubernetes_without_one_of_its_five_settings_cannot_submit(monkeypatch, name):
    configured = Settings(_env_file=None, **(KUBERNETES_SETTINGS | {name: ""}))
    monkeypatch.setattr(bench, "get_settings", lambda: configured)

    assert not bench.is_configured()
    with pytest.raises(bench.BenchNotConfigured):
        build()


def test_gke_still_needs_the_gcp_project_and_gke_settings(monkeypatch, settings):
    """The default environment keeps its own list."""
    configured = settings.model_copy(update={"gcp_project": ""})
    monkeypatch.setattr(bench, "get_settings", lambda: configured)

    assert settings.harbor_environment == "gke"
    assert not bench.is_configured()


def test_kubernetes_job_config_names_the_runner_environment_class(kubernetes):
    """Harbor has no generic Kubernetes type, so the class is named by import path only."""
    assert job_config(build())["environment"] == {
        "import_path": "agents.kubernetes_environment:KubernetesEnvironment",
        "kwargs": {"namespace": "benchmarks"},
    }


def test_kubernetes_job_env_names_the_environment_and_carries_no_gke_or_cloud_build_value(
    kubernetes,
):
    env = build().env

    assert env["HARBOR_ENVIRONMENT"] == "kubernetes"
    assert [name for name in GKE_AND_BUILD_ENV if name in env] == []


def test_kubernetes_job_env_carries_the_local_builder_for_tasks_without_an_image(monkeypatch):
    """harbor/agents/kubernetes_environment.py builds a task without `docker_image` only when both
    are set; the Compose install sets them in task-builds-on.env."""
    configured = Settings(
        _env_file=None,
        **KUBERNETES_SETTINGS,
        harbor_task_buildkit_address="tcp://buildkitd:1234",
        harbor_task_build_registry="192.0.2.10:5000",
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)

    env = build().env

    assert env["HARBOR_TASK_BUILDKIT_ADDRESS"] == "tcp://buildkitd:1234"
    assert env["HARBOR_TASK_BUILD_REGISTRY"] == "192.0.2.10:5000"


def test_gke_job_env_carries_no_local_builder(settings):
    env = build().env

    assert "HARBOR_TASK_BUILDKIT_ADDRESS" not in env
    assert "HARBOR_TASK_BUILD_REGISTRY" not in env


def test_gke_job_config_and_env_are_unchanged_but_for_the_environment_name(monkeypatch, settings):
    """A deployment that never sets HARBOR_ENVIRONMENT keeps running on GKE as before."""
    configured = settings.model_copy(
        update={
            "harbor_gke_registry_project": "example-registry",
            "harbor_task_build_service_account": "build-sa",
            "harbor_task_build_source_staging": "gs://staging/source",
            "harbor_task_build_base_mirror": "registry.example.com/cache",
        }
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)

    request = build()

    environment = job_config(request)["environment"]
    assert environment["type"] == "gke"
    assert environment["kwargs"] == {
        "project_id": "example-project-dev",
        "cluster_name": "devops-dev",
        "region": "asia-northeast3",
        "namespace": "benchmarks",
        "registry_location": "asia-northeast3",
        "registry_name": "agent-studio",
    }
    assert {name: request.env[name] for name in GKE_AND_BUILD_ENV} == {
        "HARBOR_GKE_CLUSTER": "devops-dev",
        "HARBOR_GKE_REGION": "asia-northeast3",
        "HARBOR_GKE_PROJECT": "example-project-dev",
        "HARBOR_GKE_REGISTRY_PROJECT": "example-registry",
        "HARBOR_TASK_BUILD_SERVICE_ACCOUNT": "build-sa",
        "HARBOR_TASK_BUILD_SOURCE_STAGING": "gs://staging/source",
        "HARBOR_TASK_BUILD_BASE_MIRROR": "registry.example.com/cache",
    }
    assert request.env["HARBOR_ENVIRONMENT"] == "gke"
