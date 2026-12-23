import json

import pytest
from pydantic import ValidationError

from studio.core.config import Settings, build_local_database_url

# Cleared so values set in a developer's shell cannot fail these tests on that machine only.
SHELL_SETTINGS = (
    "ENV",
    "DATABASE_URL",
    "HARBOR_RESULTS_URI",
    "AGENT_TRACE_URI",
    "EXECUTION_CLUSTERS",
    "K8S_JOB_STORAGE_CLAIM",
    "K8S_JOB_STORAGE_MOUNT_PATH",
    "HARBOR_TASK_BUILDKIT_ADDRESS",
    "HARBOR_TASK_BUILD_REGISTRY",
)


@pytest.fixture(autouse=True)
def no_settings_from_the_shell(monkeypatch):
    for name in SHELL_SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_database_url_defaults_to_a_local_sqlite_file(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    settings = Settings(_env_file=None)

    assert settings.env == "local"
    assert settings.database_url.startswith("sqlite+aiosqlite:///")


def test_each_process_gets_its_own_database_file():
    assert build_local_database_url() != build_local_database_url()


def test_demo_may_use_a_throwaway_database():
    url = build_local_database_url()

    settings = Settings(_env_file=None, env="demo", database_url=url)

    assert settings.database_url == url


def test_sqlite_is_rejected_outside_local_and_demo():
    """Keep dev and production from quietly starting on an empty DB when Secret injection failed."""
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        Settings(_env_file=None, env="dev", database_url=build_local_database_url())


def test_harbor_job_image_comes_from_the_environment(monkeypatch):
    """This repo does not build the image; it receives a fully tagged reference."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("HARBOR_JOB_IMAGE", "ar.example/harbor-runner:abc123")

    settings = Settings(_env_file=None)

    assert settings.harbor_job_image == "ar.example/harbor-runner:abc123"


def test_harbor_job_image_is_empty_when_not_injected(monkeypatch):
    """The app must start without injection; only bench runs are unavailable and serving goes on."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HARBOR_JOB_IMAGE", raising=False)

    assert Settings(_env_file=None).harbor_job_image == ""


BUILDER = {
    "harbor_task_buildkit_address": "tcp://buildkitd:1234",
    "harbor_task_build_registry": "r:5000",
}


@pytest.mark.parametrize(
    ("environment", "builder", "builds"),
    [
        ("gke", {}, True),
        ("kubernetes", {}, False),
        ("kubernetes", BUILDER, True),
        ("kubernetes", {"harbor_task_buildkit_address": "tcp://buildkitd:1234"}, False),
        ("kubernetes", {"harbor_task_build_registry": "r:5000"}, False),
    ],
)
def test_only_a_deployment_with_a_builder_builds_task_images(environment, builder, builds):
    """Cloud Build makes a `gke` deployment's task images, and a `kubernetes` one builds them only
    with both its BuildKit address and registry set."""
    settings = Settings(_env_file=None, harbor_environment=environment, **builder)

    assert settings.task_image_build_configured is builds


def test_results_bucket_comes_from_the_write_prefix(monkeypatch):
    """There is no separate read bucket; if the two diverged, submission would work but details
    404."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("HARBOR_RESULTS_URI", "gs://example-agent-studio-runs-dev/runs")

    assert Settings(_env_file=None).results_bucket == "example-agent-studio-runs-dev"


def test_results_bucket_is_empty_when_the_write_prefix_is_not_injected(monkeypatch):
    """When empty, no bucket is read, and runs cannot be submitted either."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HARBOR_RESULTS_URI", raising=False)

    assert Settings(_env_file=None).results_bucket == ""


def test_agent_trace_source_is_derived_from_the_trace_uri(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AGENT_TRACE_URI", "gcs://example-agent-traces/spans")

    settings = Settings(_env_file=None)

    assert settings.agent_trace_bucket == "example-agent-traces"
    assert settings.agent_trace_prefix == "spans"
    assert settings.agent_trace_source_uri == "gs://example-agent-traces/spans"


def test_a_local_agent_trace_uri_is_its_own_source(monkeypatch):
    """A `file://` span directory has no bucket; it must not read as "not configured"."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("AGENT_TRACE_URI", "file:///var/lib/agent-studio/spans/")

    settings = Settings(_env_file=None)

    assert settings.agent_trace_source_uri == "file:///var/lib/agent-studio/spans"


def test_agent_trace_source_is_empty_when_not_injected(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AGENT_TRACE_URI", raising=False)

    assert Settings(_env_file=None).agent_trace_source_uri == ""


def test_pool_size_defaults_to_sqlalchemy_values(monkeypatch):
    """An unconfigured environment keeps the current pool; shrinking it is up to the values."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DB_POOL_SIZE", raising=False)
    monkeypatch.delenv("DB_MAX_OVERFLOW", raising=False)

    settings = Settings(_env_file=None)

    assert (settings.db_pool_size, settings.db_max_overflow) == (5, 10)


def test_pool_size_comes_from_the_environment(monkeypatch):
    """Environments with few connection slots on a shared Cloud SQL shrink the per-process share
    here."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_POOL_SIZE", "2")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "3")

    settings = Settings(_env_file=None)

    assert (settings.db_pool_size, settings.db_max_overflow) == (2, 3)


def test_pool_size_must_keep_at_least_one_connection(monkeypatch):
    """In SQLAlchemy a pool_size of 0 removes the pool size limit, the opposite of what shrinking
    the connection slots intends. A separate guard from max_overflow's ge=0."""
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_POOL_SIZE", "0")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


GITHUB_APP = {
    "github_app_id": "12345",
    "github_app_private_key": "-----BEGIN PRIVATE KEY-----",
    "github_app_webhook_secret": "hook",
    "github_app_client_id": "Iv1.abc",
    "github_app_client_secret": "secret",
    "github_app_slug": "example-studio",
}


def test_github_app_is_off_without_any_setting():
    assert not Settings(_env_file=None).github_app_configured


def test_github_app_is_on_with_every_setting():
    assert Settings(_env_file=None, **GITHUB_APP).github_app_configured


def test_partial_github_app_settings_refuse_to_start():
    """Do not start half-enabled, receiving webhooks but unable to issue tokens."""
    partial = {**GITHUB_APP, "github_app_client_secret": " "}

    with pytest.raises(ValidationError, match="GITHUB_APP_CLIENT_SECRET"):
        Settings(_env_file=None, **partial)


PROD_CLUSTER = {
    "name": "agent-studio-prod",
    "endpoint": "gke-x.asia-northeast3.gke.goog",
    "max_workflow_runs": 50,
    "harbor_gke_project": "example-agent-studio-prod",
    "harbor_gke_region": "us-central1",
    "harbor_gke_cluster": "agent-studio-prod",
    "max_total_concurrent_trials": 100,
}


def test_execution_clusters_parse_from_json_env(monkeypatch):
    monkeypatch.setenv("EXECUTION_CLUSTERS", json.dumps([PROD_CLUSTER]))

    clusters = Settings(_env_file=None).execution_clusters

    assert clusters[0].endpoint == "gke-x.asia-northeast3.gke.goog"


def test_a_listed_cluster_cannot_be_named_in_cluster():
    with pytest.raises(ValidationError, match="in-cluster"):
        Settings(_env_file=None, execution_clusters=[{**PROD_CLUSTER, "name": "in-cluster"}])


def test_listed_cluster_names_are_unique():
    with pytest.raises(ValidationError, match="agent-studio-prod"):
        Settings(_env_file=None, execution_clusters=[PROD_CLUSTER, PROD_CLUSTER])


def test_the_default_cluster_must_be_known():
    with pytest.raises(ValidationError, match="DEFAULT_EXECUTION_CLUSTER"):
        Settings(_env_file=None, default_execution_cluster="gone")


def test_the_default_cluster_may_be_a_listed_one():
    settings = Settings(
        _env_file=None,
        execution_clusters=[PROD_CLUSTER],
        default_execution_cluster="agent-studio-prod",
    )

    assert settings.default_execution_cluster == "agent-studio-prod"


def test_harbor_environment_defaults_to_gke(monkeypatch):
    monkeypatch.delenv("HARBOR_ENVIRONMENT", raising=False)

    assert Settings(_env_file=None).harbor_environment == "gke"


def test_harbor_environment_rejects_a_value_it_does_not_run_on(monkeypatch):
    """A typo must stop the server, not fall back to gke and fail at the first Run."""
    monkeypatch.setenv("HARBOR_ENVIRONMENT", "docker")

    with pytest.raises(ValidationError, match="harbor_environment"):
        Settings(_env_file=None)


def test_kubernetes_refuses_listed_execution_clusters(monkeypatch):
    """A listed cluster is reached only with GKE coordinates and a Google token."""
    monkeypatch.setenv("HARBOR_ENVIRONMENT", "kubernetes")
    monkeypatch.setenv("EXECUTION_CLUSTERS", json.dumps([PROD_CLUSTER]))

    with pytest.raises(ValidationError, match="EXECUTION_CLUSTERS"):
        Settings(_env_file=None)


def test_kubernetes_runs_with_no_listed_execution_clusters(monkeypatch):
    monkeypatch.setenv("HARBOR_ENVIRONMENT", "kubernetes")
    monkeypatch.setenv("EXECUTION_CLUSTERS", "[]")

    assert Settings(_env_file=None).harbor_environment == "kubernetes"


STORED = {
    "k8s_job_storage_claim": "agent-studio-results",
    "k8s_job_storage_mount_path": "/var/lib/agent-studio",
}


@pytest.mark.parametrize("name", ["harbor_results_uri", "agent_trace_uri"])
@pytest.mark.parametrize(
    "uri",
    [
        "file:///var/lib/other",
        "file:///var/lib/agent-studio-results",
        "file:///var/lib/agent-studio/../other",
        "file://var/lib/agent-studio",
    ],
)
def test_a_local_directory_outside_the_storage_mount_refuses_to_start(name, uri):
    """The runner would write outside the volume and nothing would remain after its pod."""
    with pytest.raises(ValidationError, match=name.upper()):
        Settings(_env_file=None, **STORED, **{name: uri})


@pytest.mark.parametrize("name", ["harbor_results_uri", "agent_trace_uri"])
@pytest.mark.parametrize(
    "uri", ["file:///var/lib/agent-studio", "file:///var/lib/agent-studio/results/"]
)
def test_a_local_directory_at_or_under_the_storage_mount_starts(name, uri):
    assert getattr(Settings(_env_file=None, **STORED, **{name: uri}), name) == uri


def test_a_gcs_location_needs_nothing_from_the_storage_mount():
    settings = Settings(_env_file=None, **STORED, harbor_results_uri="gs://bucket/runs")

    assert settings.k8s_job_storage_claim == "agent-studio-results"


def test_a_storage_claim_refuses_listed_execution_clusters():
    """The claim is in the server's cluster; a Job in a listed cluster cannot mount it."""
    with pytest.raises(ValidationError, match="EXECUTION_CLUSTERS"):
        Settings(_env_file=None, **STORED, execution_clusters=[PROD_CLUSTER])


@pytest.mark.parametrize("mount_path", ["", "data/results"])
def test_a_storage_claim_needs_an_absolute_mount_path(mount_path):
    """Otherwise the Job fails only when its pod is created."""
    with pytest.raises(ValidationError, match="K8S_JOB_STORAGE_MOUNT_PATH"):
        Settings(
            _env_file=None,
            k8s_job_storage_claim="agent-studio-results",
            k8s_job_storage_mount_path=mount_path,
        )


def test_without_a_storage_claim_the_mount_path_is_not_checked():
    assert Settings(_env_file=None, k8s_job_storage_mount_path="data").k8s_job_storage_claim == ""
