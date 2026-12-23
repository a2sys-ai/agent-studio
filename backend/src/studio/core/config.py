import os
import posixpath
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from uuid import uuid4

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The app deletes only database files with this prefix.
# A SQLite file someone points DATABASE_URL at is never deleted.
LOCAL_DATABASE_PREFIX = "agent-studio-"

# Environments whose data may be lost. Every other environment needs a persistent database.
EPHEMERAL_ENVS = frozenset({"local", "demo"})

# The preview environment. It cannot create Jobs to run Runs.
DEMO_ENV = "demo"

# Identity of a viewer who has not signed in.
# Requests (`DEMO_USER` in `api/deps.py`) and the dev sample share it, so the viewer owns the
# sample.
DEMO_USER_EMAIL = "demo@example.com"

# 32 bytes in urlsafe base64 are 43 characters. A shorter value is taken as a mistake.
MIN_SESSION_SECRET_LENGTH = 32

# The public repository, and its bug report form that Report an issue opens by default.
PUBLIC_REPO_URL = "https://github.com/a2sys-ai/agent-studio"
DEFAULT_ISSUE_REPORT_URL = f"{PUBLIC_REPO_URL}/issues/new?template=bug_report.yml"

GITHUB_APP_SETTINGS = (
    "github_app_id",
    "github_app_private_key",
    "github_app_webhook_secret",
    "github_app_client_id",
    "github_app_client_secret",
    "github_app_slug",
)

GOOGLE_SIGN_IN_SETTINGS = ("google_client_id", "google_client_secret")


def build_local_database_url() -> str:
    """Default database for local and demo: a new SQLite file per process, deleted on shutdown.

    In-memory SQLite cannot serve concurrent requests.
    Sessions share one connection, so requests undo each other's writes or fail on table locks.
    """
    name = f"{LOCAL_DATABASE_PREFIX}{os.getpid()}-{uuid4().hex[:8]}.db"
    return f"sqlite+aiosqlite:///{Path(tempfile.gettempdir()) / name}"


Env = Literal["local", "demo", "dev", "staging", "production"]

# Name of the cluster the server runs in. `EXECUTION_CLUSTERS` cannot use it.
IN_CLUSTER = "in-cluster"

# Where a Run's trials execute. The install tooling and the runner read these exact values.
HarborEnvironment = Literal["gke", "kubernetes"]


class ExecutionCluster(BaseModel):
    """A cluster other than the server's own. `endpoint` is the host name of its DNS endpoint.

    The other fields mean what the settings of the same names mean, for Runs sent to this cluster.
    """

    name: str
    endpoint: str
    max_workflow_runs: int = Field(ge=1)
    harbor_gke_project: str
    harbor_gke_region: str
    harbor_gke_cluster: str
    max_total_concurrent_trials: int = Field(ge=1)


class RuntimeModel(BaseModel):
    """A model called with Claude or Codex credentials. `id` is the string the SDK takes.

    `efforts` are the reasoning efforts it takes.
    When empty, the screen offers the efforts every model of the runtime with a list takes.
    """

    runtime: Literal["claude", "codex"]
    id: str = Field(min_length=1)
    efforts: list[str] | None = None


_UP_TO_MAX = ["low", "medium", "high", "xhigh", "max"]
_UP_TO_ULTRA = [*_UP_TO_MAX, "ultra"]


def _claude(id: str, efforts: list[str] | None = None) -> RuntimeModel:
    return RuntimeModel(runtime="claude", id=id, efforts=efforts)


def _codex(id: str, efforts: list[str]) -> RuntimeModel:
    return RuntimeModel(runtime="codex", id=id, efforts=efforts)


# Models of the SDK versions the runner pins.
# Codex leaves out gpt-5.5: it takes no max, so an empty Codex model would lose max.
DEFAULT_RUNTIME_MODELS = [
    # The first entry is the default model of a new agent.
    _claude("claude-fable-5-1", _UP_TO_MAX),
    _claude("claude-fable-5-2"),
    _claude("claude-opus-5-5", _UP_TO_MAX),
    _claude("claude-sonnet-5-5", _UP_TO_MAX),
    _claude("claude-haiku-5-5", _UP_TO_MAX),
    _codex("gpt-6.1-sol", _UP_TO_ULTRA),
    _codex("gpt-6-astra", _UP_TO_ULTRA),
    _codex("gpt-6-sol", _UP_TO_ULTRA),
    _codex("gpt-6-luna", _UP_TO_MAX),
    _codex("gpt-5.6-sol", _UP_TO_ULTRA),
    _codex("gpt-5.6-terra", _UP_TO_ULTRA),
    _codex("gpt-5.6-luna", _UP_TO_MAX),
]


class Settings(BaseSettings):
    """Server settings from environment variables. A pluggable module reads its own settings."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: Env = "local"
    database_url: str = Field(default_factory=build_local_database_url)
    # Postgres connection pool of the server process.
    # It keeps db_pool_size connections when idle and opens up to db_max_overflow more under load.
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    # Port that serves /metrics. Empty serves none.
    # `MetricsServer` in core/metrics.py says why it is not the app port.
    metrics_port: int | None = Field(default=None, ge=0, le=65535)
    log_level: str = "INFO"
    # Set when the image is built: the commit SHA it was built from.
    # It only shows what is running, so the app runs without it.
    commit_sha: str = "unknown"
    # Where Report an issue in the user menu goes: the bug report form on GitHub unless an install
    # whose users report problems somewhere else names its own address. Empty hides the entry.
    issue_report_url: str = DEFAULT_ISSUE_REPORT_URL
    # Namespace of Jobs whose caller names none. It need not be the server's namespace.
    k8s_namespace: str = "default"
    # ServiceAccount of benchmark Job pods, which write results and create task pods with it.
    # Empty means the namespace's default ServiceAccount, which can do neither.
    k8s_job_service_account: str | None = None
    # An existing PersistentVolumeClaim in the runner Jobs' namespace (`k8s_namespace`), mounted
    # read-write in each runner Job's pod at `k8s_job_storage_mount_path`. A `file://`
    # `harbor_results_uri` or `agent_trace_uri` must lie at or under that path: the runner writes
    # there and the server, which mounts the same claim at the same path, reads it back. Empty
    # means no volume, and then a `file://` value refuses Run submission
    # (`bench.is_configured`). The claim lives in the server's own cluster, so
    # `execution_clusters` must be empty when it is set.
    # The server and the running runner pods mount it at once. With a ReadWriteOnce claim, a runner
    # pod the scheduler puts on another node fails to attach the volume; ReadWriteMany avoids that.
    k8s_job_storage_claim: str = ""
    # Absolute path where `k8s_job_storage_claim` is mounted. Required when the claim is set.
    k8s_job_storage_mount_path: str = ""
    # GitHub token for reading repositories and for cloning agent repos in the Run's Job pod.
    # Without it only public repositories can be read, and Agents in private repos fail to clone.
    github_token: str | None = None

    # GitHub App for GitHub sign-in, on only when all six values are set (`github_app_configured`).
    # Sign-in trusts that a private App lets only its owner's members in.
    # Making the App public lets any GitHub account sign in as a member.
    github_app_id: str | None = None
    github_app_private_key: str | None = None
    github_app_webhook_secret: str | None = None
    github_app_client_id: str | None = None
    github_app_client_secret: str | None = None
    # The App's bot login is `{slug}[bot]`.
    github_app_slug: str | None = None

    # Fernet key that encrypts stored API keys. Required outside local and demo.
    encryption_key: str | None = None
    # Hosts an API key's Base URL may point to even on a private network: comma-separated host
    # names, IP addresses and CIDR ranges. Any other address that is not public (loopback,
    # link-local, private ranges, including names that resolve to one) is refused at registration
    # (`refuse_private_base_url` in `api/api_keys.py`), because the registration check sends a
    # request from the server to it. It is checked whenever a key is saved with a new key or a
    # new address; keys already saved keep their address.
    allowed_private_llm_hosts: str = ""

    # Google sign-in is on only when both values are set (`google_sign_in_configured`).
    # Leaving both empty turns it off; setting only one refuses to start.
    google_client_id: str | None = None
    google_client_secret: str | None = None
    session_secret: str | None = None
    # Accounts outside this domain are refused. Empty accepts any account.
    allowed_email_domain: str = ""

    # Base of the OAuth redirect URIs. Required outside local and demo.
    # Behind a gateway a request looks like http, so a URI built from it fails to match.
    public_base_url: str | None = None
    # Session cookie lifetime in seconds.
    # The cookie carries the role and cannot be revoked, so it is shorter than Starlette's 14 days.
    session_max_age: int = 12 * 60 * 60
    # Token that API calls from outside the browser must carry. Empty closes that path.
    external_api_token: str | None = None
    # GCP project whose Cloud Logging holds the Job logs.
    # Empty means the ADC default project, which on a laptop is the developer's gcloud default.
    gcp_project: str = ""
    # The harbor_* settings below place a benchmark Run.
    # All may be empty: the server still serves, and only Run submission is refused.
    #
    # Where a Run's trials execute. `gke` runs task pods on the GKE cluster named by the
    # `harbor_gke_*` settings. `kubernetes` runs them in `harbor_task_namespace` of the cluster
    # the server runs in, and needs no GCP project or GKE settings
    # (`bench.KUBERNETES_REQUIRED_SETTINGS`). Any other value refuses to start.
    harbor_environment: HarborEnvironment = "gke"
    # Runner image with its tag. The server passes it to the Job as is.
    harbor_job_image: str = ""
    # Import path, in that image, of the adapter for a runtime that names none.
    # Every runtime now names its own, but Run submission still requires it.
    harbor_agent: str = ""
    # Where run artifacts are stored: a GCS prefix (`gs://`) or a local directory (`file://` and
    # an absolute path). Each run adds its id, and local and demo add the env name before it
    # (services/bench.py `_result_prefix`).
    harbor_results_uri: str = ""
    # GKE cluster where task pods run, for Runs in the server's own cluster.
    # Runs sent to a listed cluster use that entry's fields of the same names.
    harbor_gke_project: str = ""
    harbor_gke_cluster: str = ""
    harbor_gke_region: str = ""
    # Namespace of the task pods.
    # Outside `k8s_namespace` they get no owner (harbor/agents/task_pod_owner.py) to remove them.
    harbor_task_namespace: str = ""
    # Artifact Registry that harbor builds task images into and pushes them to.
    harbor_gke_registry_location: str = ""
    harbor_gke_registry: str = ""
    # Project of that registry, shared by every cluster. Empty means `harbor_gke_project`.
    harbor_gke_registry_project: str = ""
    # Prefix that Docker Hub images of tasks are pulled through (harbor/agents/prebuilt_image.py).
    # Empty pulls from Docker Hub.
    harbor_task_image_registry_mirror: str = ""
    # Service account and source staging location of the task image builds that run during a Run.
    # Empty leaves the build's own defaults.
    harbor_task_build_service_account: str = ""
    harbor_task_build_source_staging: str = ""
    # Pull-through cache those builds take FROM images from.
    # Empty pulls them from where the Dockerfile names.
    harbor_task_build_base_mirror: str = ""
    # Where a `kubernetes` deployment builds the images of tasks that declare none: the buildkitd
    # address (`tcp://host:port`) and the plain HTTP registry (`host:port`) the image goes to and
    # the cluster pulls from (harbor/agents/kubernetes_environment.py). Set both or neither;
    # neither leaves such tasks unable to run there. The Compose install sets them.
    harbor_task_buildkit_address: str = ""
    harbor_task_build_registry: str = ""
    # Host of the model gateway that prices a Run's models when its endpoint gives no price.
    # For now it reads only the LiteLLM `/v1/model/info` format (`_backend_model_infos`).
    # Empty skips the lookup, and those models stay without a price.
    model_gateway_host: str = ""

    # Benchmark pods that may run at once in the server's own cluster, or a submission is refused.
    # It counts the n_concurrent_trials of running Runs plus one runner pod per Run.
    max_total_concurrent_trials: int = Field(default=100, ge=1)

    # Clusters other than the server's own that take benchmark Jobs, as a JSON list.
    # Every cluster is assumed to have the same namespaces and Job ServiceAccount.
    execution_clusters: list[ExecutionCluster] = []
    # Cluster for an account that has not chosen one: `in-cluster` or a name in the list above.
    default_execution_cluster: str = IN_CLUSTER

    # Model choices for Claude and Codex credentials, returned by `GET /api/runtime-models`.
    # It only fills the screen, and saved values are not checked against it.
    runtime_models: list[RuntimeModel] = DEFAULT_RUNTIME_MODELS

    # GitHub repo (`owner/name`) of an extra Harbor dataset registry whose root `registry.json`
    # lists datasets that are not in the public Harbor registry. It is read with the GitHub token.
    # Leave it empty to list only the public registry datasets.
    repo_datasets_repo: str = ""

    # Where agents send spans. Empty turns the Trace screen off, and Runs still run.
    # A GCS value is written as `gcs://` and goes out as the `gs://` gcloud knows
    # (`bench._span_prefix`). A local directory is `file://` and an absolute path, and goes out
    # as it is. It is chosen apart from `harbor_results_uri`.
    agent_trace_uri: str = ""

    # Credentials uv uses when an agent repo takes its dependencies from a private package index.
    # Runs carry them only when both are set.
    agent_index_username: str = ""
    agent_index_password: str = ""

    # Key and OpenAI-compatible address that LLM judge grading calls `verifier_model` with.
    # Studio pays for grading, so the submitter's API keys are not used.
    verifier_api_key: str = ""
    verifier_base_url: str = ""

    # Default judge model of datasets whose grading calls a model (`catalog.VERIFIER_JUDGES`).
    # The model a Run used is kept in `Run.verifier_model`.
    verifier_model: str = ""

    @property
    def results_bucket(self) -> str:
        """The only bucket Run details read artifacts from, derived from `harbor_results_uri`.

        `run.source_uri` comes from requests, so nothing outside this bucket is read.
        """
        return urlparse(self.harbor_results_uri).netloc

    @property
    def agent_trace_bucket(self) -> str:
        """Bucket of the span files, derived from `agent_trace_uri`."""
        return urlparse(self.agent_trace_uri).netloc

    @property
    def agent_trace_prefix(self) -> str:
        """Prefix of the span files inside their bucket."""
        return urlparse(self.agent_trace_uri).path.strip("/")

    @property
    def agent_trace_source_uri(self) -> str:
        """Where span files are read from: `gs://` for a GCS value, the `file://` value as is."""
        if self.agent_trace_uri.startswith("file://"):
            return "file://" + (self.agent_trace_uri.removeprefix("file://").rstrip("/") or "/")
        if not self.agent_trace_bucket:
            return ""
        suffix = f"/{self.agent_trace_prefix}" if self.agent_trace_prefix else ""
        return f"gs://{self.agent_trace_bucket}{suffix}"

    @property
    def task_image_build_configured(self) -> bool:
        """Whether the runner can build the image of a task that declares none
        (`[environment] docker_image`) from its `environment/Dockerfile`. A `gke` deployment builds
        with Cloud Build, a `kubernetes` one with its own BuildKit when both
        `harbor_task_buildkit_address` and `harbor_task_build_registry` are set. When false, Run
        submission and the dataset list check the declarations (`tasks_without_image` in
        `services/task_tomls.py`)."""
        return self.harbor_environment == "gke" or bool(
            self.harbor_task_buildkit_address and self.harbor_task_build_registry
        )

    @property
    def runs_compose_tasks(self) -> bool:
        """Whether trials can start a task from `environment/docker-compose.yaml` without a
        declared image: `gke` runs it in a Docker-in-Docker pod, while the `kubernetes` environment
        refuses it. When false, Run submission and the dataset list treat the known such tasks as
        unable to run (`COMPOSE_WITHOUT_IMAGE` in `services/task_tomls.py`)."""
        return self.harbor_environment == "gke"

    @property
    def github_app_configured(self) -> bool:
        return all((getattr(self, name) or "").strip() for name in GITHUB_APP_SETTINGS)

    @model_validator(mode="after")
    def _github_app_all_or_none(self) -> "Settings":
        """A partly set App would start half working, so a partial set refuses to start."""
        given = [name for name in GITHUB_APP_SETTINGS if (getattr(self, name) or "").strip()]
        if given and len(given) != len(GITHUB_APP_SETTINGS):
            missing = [n.upper() for n in GITHUB_APP_SETTINGS if n not in given]
            raise ValueError(f"{', '.join(missing)} is required when any GITHUB_APP_* is set")
        return self

    @property
    def google_sign_in_configured(self) -> bool:
        return all((getattr(self, name) or "").strip() for name in GOOGLE_SIGN_IN_SETTINGS)

    @model_validator(mode="after")
    def _issue_report_url_is_a_web_address(self) -> "Settings":
        # The screen puts this value in a link, so nothing but a web address may reach it.
        if not self.issue_report_url:
            return self
        parsed = urlparse(self.issue_report_url)
        try:
            # Reading the port is what rejects one outside 0-65535.
            is_web_address = (
                parsed.scheme in ("http", "https")
                and bool(parsed.hostname)
                and not any(character.isspace() for character in self.issue_report_url)
            )
            _ = parsed.port
        except ValueError:
            is_web_address = False
        if not is_web_address:
            raise ValueError(
                "ISSUE_REPORT_URL must be an http or https address, "
                "or empty to hide Report an issue"
            )
        return self

    @model_validator(mode="after")
    def _google_sign_in_all_or_none(self) -> "Settings":
        """A half-set client is a setup mistake; starting would quietly leave Google sign-in off."""
        given = [name for name in GOOGLE_SIGN_IN_SETTINGS if (getattr(self, name) or "").strip()]
        if given and len(given) != len(GOOGLE_SIGN_IN_SETTINGS):
            missing = [n.upper() for n in GOOGLE_SIGN_IN_SETTINGS if n not in given]
            raise ValueError(f"{', '.join(missing)} is required when any GOOGLE_CLIENT_* is set")
        return self

    @model_validator(mode="after")
    def _execution_clusters_are_consistent(self) -> "Settings":
        names = [cluster.name for cluster in self.execution_clusters]
        if IN_CLUSTER in names:
            raise ValueError(f"EXECUTION_CLUSTERS must not name a cluster {IN_CLUSTER}")
        duplicated = sorted({name for name in names if names.count(name) > 1})
        if duplicated:
            raise ValueError(f"EXECUTION_CLUSTERS names must be unique: {', '.join(duplicated)}")
        if self.default_execution_cluster not in (IN_CLUSTER, *names):
            raise ValueError(
                "DEFAULT_EXECUTION_CLUSTER must be in-cluster or a name in EXECUTION_CLUSTERS"
            )
        return self

    @model_validator(mode="after")
    def _kubernetes_runs_only_in_cluster(self) -> "Settings":
        """A listed cluster is reached only with GKE coordinates and a Google token."""
        if self.harbor_environment == "kubernetes" and self.execution_clusters:
            raise ValueError("EXECUTION_CLUSTERS must be empty when HARBOR_ENVIRONMENT=kubernetes")
        return self

    @model_validator(mode="after")
    def _job_storage_holds_local_directories(self) -> "Settings":
        """Without these checks a runner writes outside the volume and its results vanish."""
        if not self.k8s_job_storage_claim:
            return self
        mount_path = self.k8s_job_storage_mount_path
        if not mount_path.startswith("/"):
            raise ValueError(
                "K8S_JOB_STORAGE_MOUNT_PATH must be an absolute path when K8S_JOB_STORAGE_CLAIM "
                f"is set, not {mount_path!r}"
            )
        if self.execution_clusters:
            raise ValueError(
                "EXECUTION_CLUSTERS must be empty when K8S_JOB_STORAGE_CLAIM is set: the claim "
                "is in the server's cluster"
            )
        for name in ("harbor_results_uri", "agent_trace_uri"):
            uri = getattr(self, name)
            if uri.startswith("file://") and not _path_within(
                uri.removeprefix("file://"), mount_path
            ):
                raise ValueError(
                    f"{name.upper()} must be at or under K8S_JOB_STORAGE_MOUNT_PATH "
                    f"({mount_path}) when K8S_JOB_STORAGE_CLAIM is set, not {uri}"
                )
        return self

    @model_validator(mode="after")
    def _reject_sqlite_outside_ephemeral_envs(self) -> "Settings":
        # DATABASE_URL has a default, so a missing Secret would otherwise leave a deployed
        # environment serving an empty throwaway database.
        if self.env not in EPHEMERAL_ENVS and self.database_url.startswith("sqlite"):
            raise ValueError(f"DATABASE_URL must not be sqlite when env={self.env}")
        return self

    @model_validator(mode="after")
    def _require_deployed_settings(self) -> "Settings":
        """Outside local and demo, a missing value would quietly break sign-in or key encryption.

        An empty value counts as missing, since a Secret key can exist with an empty value.
        """
        if self.env in EPHEMERAL_ENVS:
            return self

        required = (
            "session_secret",
            "public_base_url",
            # A generated key would change on every restart and leave stored API keys unreadable.
            "encryption_key",
        )
        missing = [name.upper() for name in required if not (getattr(self, name) or "").strip()]
        if missing:
            raise ValueError(f"{', '.join(missing)} is required when env={self.env}")

        if len(self.session_secret or "") < MIN_SESSION_SECRET_LENGTH:
            raise ValueError(
                f"SESSION_SECRET must be at least {MIN_SESSION_SECRET_LENGTH} characters"
            )

        # A malformed key would surface only as a 500 on the first saved key.
        try:
            Fernet((self.encryption_key or "").encode())
        except (ValueError, TypeError) as exc:
            raise ValueError("ENCRYPTION_KEY must be a urlsafe base64 Fernet key") from exc
        return self

    @model_validator(mode="after")
    def _generate_ephemeral_encryption_key(self) -> "Settings":
        """Local and demo get a key per process; their database goes away with the process too."""
        if not (self.encryption_key or "").strip():
            self.encryption_key = Fernet.generate_key().decode()
        return self


def _path_within(path: str, directory: str) -> bool:
    """Whether `path` is `directory` or below it, after resolving `.` and `..` in both."""
    if not path.startswith("/"):
        return False
    path, directory = posixpath.normpath(path), posixpath.normpath(directory)
    return path == directory or path.startswith(directory.rstrip("/") + "/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
