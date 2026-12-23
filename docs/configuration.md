# Configuration

The server reads its settings from environment variables when it starts.
Names are not case-sensitive, and a `.env` file in the server's working directory is read too; a variable set in the environment wins over the file.
A setting that takes a list takes it as JSON.
[`backend/.env.example`](../backend/.env.example) has an example value for most settings.

This page lists every setting, with where each install method sets it:

- Helm value: the value in [`values.yaml`](../deploy/helm/agent-studio/values.yaml) that sets it.
  The chart sets some settings itself, and `extraEnv` passes any other one, as a list of `{name, value}` objects.
- Compose: how [Docker Compose](../deploy/compose/README.md) passes it.
  `.env` means `deploy/compose/.env` or the shell.
  `STUDIO_RUNS=k3s` means [`runs/k3s.env`](../deploy/compose/runs/k3s.env) sets it when Runs are on.
  Compose passes only the variables `compose.yaml` names, so a setting marked "Not passed" keeps its default.

The Default column is the server's own default, which applies when nothing sets the variable.

## Server settings

The `Settings` class in [`backend/src/studio/core/config.py`](../backend/src/studio/core/config.py).

Outside `ENV=local` and `ENV=demo` the server refuses to start without `PUBLIC_BASE_URL`, `SESSION_SECRET`, `ENCRYPTION_KEY` and a `DATABASE_URL` that is not SQLite.

### Server

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `ENV` | `env` | `production` | `local` | Environment name: `local`, `demo`, `dev`, `staging` or `production`. `local` and `demo` accept the throwaway SQLite default and skip the startup checks above. `demo` also cannot start Runs. |
| `PUBLIC_BASE_URL` | `publicBaseUrl` | `.env` (`http://localhost:` and `STUDIO_PORT`, `8000` by default) | Empty | Address people open in the browser, without a trailing slash. Sign-in builds its redirect URIs from it. |
| `LOG_LEVEL` | `logLevel` | `.env` (`INFO`) | `INFO` | Server log level. |
| `ISSUE_REPORT_URL` | `issueReportUrl` | `.env` (unset) | The bug report form on GitHub (`https://github.com/a2sys-ai/agent-studio/issues/new?template=bug_report.yml`) | Where Report an issue in the user menu goes. The default form opens with the version filled in. Another address is opened as it is, for an install whose users report problems somewhere else. An empty value hides the entry. Anything but an `http` or `https` address stops the server from starting. The screen reads the address from `issue_report_url` of `/healthz`. |
| `COMMIT_SHA` | Set by the image | `GIT_SHA` when building | `unknown` | Commit the image was built from, shown as `commit` by `/healthz`. The image sets it from the `GIT_SHA` build argument. |
| `METRICS_PORT` | `extraEnv` | Not passed | Empty | Port that serves Prometheus metrics at `/metrics`, apart from the app port. Empty serves no metrics. |

### Database

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `DATABASE_URL` | `externalDatabase.url`, else the bundled PostgreSQL | `.env`, else the bundled Postgres | A new SQLite file per process | Database address. Use `postgresql+asyncpg://USER:PASSWORD@HOST:PORT/DATABASE`. The SQLite default is deleted when the process stops, and only `local` and `demo` accept it. |
| `DB_POOL_SIZE` | `extraEnv` | Not passed | `5` | PostgreSQL connections the server keeps open when idle. |
| `DB_MAX_OVERFLOW` | `extraEnv` | Not passed | `10` | Extra PostgreSQL connections the server may open under load. |

### Sign-in and keys

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `SESSION_SECRET` | `auth.sessionSecret`, generated when empty | `.env`, generated when unset | Empty | Key that signs sign-in sessions, at least 32 characters. Changing it signs everyone out. |
| `SESSION_MAX_AGE` | `extraEnv` | Not passed | `43200` | Lifetime of a sign-in session, in seconds. |
| `ENCRYPTION_KEY` | `auth.encryptionKey`, generated when empty | `.env`, generated when unset | Generated per process | Fernet key (urlsafe base64 of 32 bytes) that encrypts stored API keys. Without the same key, stored API keys cannot be read. |
| `GOOGLE_CLIENT_ID` | `google.clientId` | `.env` | Empty | Google OAuth client ID. Google sign-in is on only when this and `GOOGLE_CLIENT_SECRET` are both set; setting only one refuses to start. |
| `GOOGLE_CLIENT_SECRET` | `google.clientSecret` | `.env` | Empty | Google OAuth client secret. |
| `ALLOWED_EMAIL_DOMAIN` | `google.allowedEmailDomain` | `.env` | Empty | Domain, such as `example.com`, whose Google accounts may sign in and whose addresses may sign up with a password. Empty accepts any Google account and any sign-up address. |
| `EXTERNAL_API_TOKEN` | `extraEnv` | Not passed | Empty | Shared token that API calls from outside the browser may carry as a bearer token instead of a personal API token. Such a call is recorded as the existing user named in the `X-User-Email` header, has admin permissions and cannot delete. Empty refuses the shared token. |

### GitHub

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `GITHUB_TOKEN` | `github.token` | `.env` | Empty | Token the server reads repositories with and runner Jobs clone agent repositories with. Set it even if you only use public repositories: without it only public repositories work, and GitHub allows 60 requests an hour from the server's address, after which the task definitions and branch lists it reads from GitHub stop loading until the hour resets. |
| `GITHUB_APP_ID` | `extraEnv` | Not passed | Empty | ID of the GitHub App for GitHub sign-in. GitHub sign-in is on only when all six `GITHUB_APP_*` values are set; setting only some refuses to start. A private App lets only its owner's members sign in. |
| `GITHUB_APP_PRIVATE_KEY` | `extraEnv` | Not passed | Empty | Private key of the GitHub App. |
| `GITHUB_APP_WEBHOOK_SECRET` | `extraEnv` | Not passed | Empty | Webhook secret of the GitHub App. |
| `GITHUB_APP_CLIENT_ID` | `extraEnv` | Not passed | Empty | OAuth client ID of the GitHub App. |
| `GITHUB_APP_CLIENT_SECRET` | `extraEnv` | Not passed | Empty | OAuth client secret of the GitHub App. |
| `GITHUB_APP_SLUG` | `extraEnv` | Not passed | Empty | Slug of the GitHub App. Its bot login is `{slug}[bot]`. |

### Runs

With `HARBOR_ENVIRONMENT=kubernetes`, a Run needs `K8S_JOB_SERVICE_ACCOUNT`, `HARBOR_JOB_IMAGE`, `HARBOR_AGENT`, `HARBOR_RESULTS_URI` and `HARBOR_TASK_NAMESPACE`.
With `gke`, it also needs the settings marked as required in [Runs on GKE](#runs-on-gke).
When one is empty the server still serves, but it refuses Run submission and does not start the background task that follows unfinished Runs.
When `runs.runnerImage` is set, Helm sets every setting in this table whose Helm value is not `extraEnv`.
When `STUDIO_RUNS=k3s`, Compose sets the ones marked `STUDIO_RUNS=k3s`.
The rest go through `extraEnv` in Helm, and Compose does not pass them.

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `HARBOR_ENVIRONMENT` | `kubernetes` when Runs are on | `STUDIO_RUNS=k3s` | `gke` | Where a Run's trials execute. `kubernetes` runs task pods in `HARBOR_TASK_NAMESPACE` of the server's own cluster. `gke` runs them on the GKE cluster named by the `HARBOR_GKE_*` settings. |
| `HARBOR_JOB_IMAGE` | `runs.runnerImage` | `STUDIO_RUNS=k3s` | Empty | Runner image with its tag, built from `harbor/Dockerfile`. |
| `HARBOR_AGENT` | Set by the chart | `STUDIO_RUNS=k3s` | Empty | Import path, in the runner image, of the adapter for a runtime that names none. Every runtime names its own, but Run submission still requires it. |
| `HARBOR_RESULTS_URI` | `file://` under `runs.storage.mountPath` | `STUDIO_RUNS=k3s` | Empty | Where run artifacts are stored: a GCS prefix (`gs://`) or a local directory (`file://` and an absolute path). Each run adds its ID below it. |
| `K8S_NAMESPACE` | The release namespace | `STUDIO_RUNS=k3s` | `default` | Namespace of the runner Jobs. |
| `K8S_JOB_SERVICE_ACCOUNT` | Created by the chart | `STUDIO_RUNS=k3s` | Empty | ServiceAccount of the runner Job pods, which write results and create task pods with it. Empty uses the namespace's default ServiceAccount, which can do neither. |
| `K8S_JOB_STORAGE_CLAIM` | `runs.storage.existingClaim`, else created by the chart | `STUDIO_RUNS=k3s` | Empty | Existing PersistentVolumeClaim in `K8S_NAMESPACE` that the server and every runner pod mount. A `file://` `HARBOR_RESULTS_URI` or `AGENT_TRACE_URI` must lie under its mount path. With more than one node, use a ReadWriteMany claim. Requires `EXECUTION_CLUSTERS` to be empty. |
| `K8S_JOB_STORAGE_MOUNT_PATH` | `runs.storage.mountPath` | `STUDIO_RUNS=k3s` | Empty | Absolute path where `K8S_JOB_STORAGE_CLAIM` is mounted. Required when the claim is set. |
| `HARBOR_TASK_NAMESPACE` | The release namespace | `STUDIO_RUNS=k3s` | Empty | Namespace of the task pods. Outside `K8S_NAMESPACE`, nothing removes task pods when their runner ends. |
| `HARBOR_TASK_BUILDKIT_ADDRESS` | `extraEnv` | `STUDIO_RUNS=k3s`, unless `STUDIO_TASK_BUILDS=off` | Empty | With `HARBOR_ENVIRONMENT=kubernetes`, the BuildKit daemon (`tcp://host:port`) that builds tasks declaring no `docker_image` from their `environment/Dockerfile`. Set it together with `HARBOR_TASK_BUILD_REGISTRY`; with either empty, those tasks are refused at submission. |
| `HARBOR_TASK_BUILD_REGISTRY` | `extraEnv` | `STUDIO_RUNS=k3s`, unless `STUDIO_TASK_BUILDS=off` | Empty | Registry (`host:port`, plain HTTP) that those builds push to and the cluster pulls the built images from, at the same address. |
| `MAX_TOTAL_CONCURRENT_TRIALS` | `extraEnv` | Not passed | `100` | Benchmark pods that may run at once in the server's own cluster: the concurrent trials of running Runs plus one runner pod per Run. A submission over the limit is refused. |
| `AGENT_INDEX_USERNAME` | `extraEnv` | Not passed | Empty | User name for a private package index that agent repositories install their dependencies from. Runs carry the credentials only when both are set. |
| `AGENT_INDEX_PASSWORD` | `extraEnv` | Not passed | Empty | Password for that package index. |
| `REPO_DATASETS_REPO` | `extraEnv` | Not passed | Empty | GitHub repository (`owner/name`) whose root `registry.json` lists datasets beyond the public Harbor registry. It is read with `GITHUB_TOKEN`. Empty lists only the public registry. |
| `MODEL_GATEWAY_HOST` | `extraEnv` | Not passed | Empty | Host of a LiteLLM gateway (`/v1/model/info`) that prices a Run's models when their endpoint gives no price. Empty leaves those models without a price. |

### Runs on GKE

These settings apply when `HARBOR_ENVIRONMENT=gke`.
Neither install method sets them.
A `gke` Run needs `GCP_PROJECT`, `HARBOR_GKE_PROJECT`, `HARBOR_GKE_CLUSTER`, `HARBOR_GKE_REGION`, `HARBOR_GKE_REGISTRY_LOCATION` and `HARBOR_GKE_REGISTRY`, on top of the five settings above.

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `GCP_PROJECT` | `extraEnv` | Not passed | Empty | Google Cloud project whose Cloud Logging holds runner logs. A `gke` Run needs it, and without it runner logs cannot be read from Cloud Logging. |
| `HARBOR_GKE_PROJECT` | `extraEnv` | Not passed | Empty | Google Cloud project of the GKE cluster that runs task pods. |
| `HARBOR_GKE_CLUSTER` | `extraEnv` | Not passed | Empty | Name of that GKE cluster. |
| `HARBOR_GKE_REGION` | `extraEnv` | Not passed | Empty | Region of that GKE cluster. |
| `HARBOR_GKE_REGISTRY_LOCATION` | `extraEnv` | Not passed | Empty | Location of the Artifact Registry that task images are built into. |
| `HARBOR_GKE_REGISTRY` | `extraEnv` | Not passed | Empty | Name of that Artifact Registry repository. |
| `HARBOR_GKE_REGISTRY_PROJECT` | `extraEnv` | Not passed | Empty | Project of that registry, shared by every cluster. Empty uses `HARBOR_GKE_PROJECT`. |
| `HARBOR_TASK_IMAGE_REGISTRY_MIRROR` | `extraEnv` | Not passed | Empty | Prefix that Docker Hub task images are pulled through. Empty pulls from Docker Hub. |
| `HARBOR_TASK_BUILD_SERVICE_ACCOUNT` | `extraEnv` | Not passed | Empty | Service account of the task image builds that run during a Run. Empty uses the build's default. |
| `HARBOR_TASK_BUILD_SOURCE_STAGING` | `extraEnv` | Not passed | Empty | Source staging location of those builds. Empty uses the build's default. |
| `HARBOR_TASK_BUILD_BASE_MIRROR` | `extraEnv` | Not passed | Empty | Pull-through cache that those builds take their base images from. Empty pulls them from where the Dockerfile names. |
| `EXECUTION_CLUSTERS` | `extraEnv` | Not passed | `[]` | Clusters other than the server's own that take runner Jobs, as a JSON list of objects with `name`, `endpoint` (host name of the cluster's DNS endpoint), `max_workflow_runs`, `harbor_gke_project`, `harbor_gke_region`, `harbor_gke_cluster` and `max_total_concurrent_trials`. Every cluster must have the same namespaces and Job ServiceAccount. Must be empty with `HARBOR_ENVIRONMENT=kubernetes` or `K8S_JOB_STORAGE_CLAIM`. An empty string refuses to start; use `[]`. |
| `DEFAULT_EXECUTION_CLUSTER` | `extraEnv` | Not passed | `in-cluster` | Cluster for an account that has not chosen one: `in-cluster` or a name in `EXECUTION_CLUSTERS`. |

### Models, traces and grading

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `RUNTIME_MODELS` | `extraEnv` | Not passed | The Claude and Codex models in `config.py` | Model choices offered for Claude and Codex credentials, as a JSON list of objects with `runtime` (`claude` or `codex`), `id` and optional `efforts`. The first entry is the default model of a new agent. Saved values are not checked against it. |
| `ALLOWED_PRIVATE_LLM_HOSTS` | `allowedPrivateLlmHosts` | `.env` | Empty | Hosts that an API key's Base URL may point to even though they are on a private network, as a comma-separated list of host names, IP addresses and CIDR ranges, such as `localhost,10.0.0.0/24`. Registering an API key sends a check request from the server to its Base URL, so by default the server refuses a Base URL whose host is or resolves to a loopback, link-local or private address. List a host here to use a model server on the same machine or network: `localhost` for Ollama at `http://localhost:11434` when the server runs directly on that machine, or `litellm.internal.example.com` for a LiteLLM gateway on your internal network. Under Docker Compose, `localhost` is the server's own container; on Docker Desktop, reach Ollama on your machine at `http://host.docker.internal:11434` and list `host.docker.internal`. Ollama does not check API keys, so enter any value of at least 8 characters as the key. A host name matches as written apart from letter case, trailing dot included, so list the name your users enter, and write an internationalized name in its ASCII form (`xn--`). The list is checked whenever a key is saved with a new key or a new address. Keys saved before a host is removed stay saved, and the server and Runs keep calling them until the key or its address is changed. A Base URL that Runs use must also be reachable from the runner pods, where `localhost` is the pod itself. |
| `AGENT_TRACE_URI` | `file://` under `runs.storage.mountPath` | `STUDIO_RUNS=k3s` | Empty | Where agents send spans: `gcs://` and a bucket path, or `file://` and an absolute path. Empty turns the Trace screen off, and Runs still run. |
| `VERIFIER_API_KEY` | `extraEnv` | Not passed | Empty | API key that LLM judge grading calls `VERIFIER_MODEL` with. Grading does not use the submitter's API keys. |
| `VERIFIER_BASE_URL` | `extraEnv` | Not passed | Empty | OpenAI-compatible address that LLM judge grading calls. |
| `VERIFIER_MODEL` | `extraEnv` | Not passed | Empty | Default judge model of datasets graded by a model. |

## Password sign-in settings

The `PasswordAuthSettings` class in [`backend/src/studio/password_auth/settings.py`](../backend/src/studio/password_auth/settings.py).

| Variable | Helm value | Compose | Default | Description |
|---|---|---|---|---|
| `PASSWORD_AUTH_ENABLED` | `extraEnv` | `.env` (`true`) | `true` | Email and password sign-in. `false` turns it off, so set up Google sign-in first. |
| `PASSWORD_SIGNUP_ENABLED` | `extraEnv` | `.env` (`true`) | `true` | Sign up on the login screen: anyone who reaches the server can create a member account with an email and password. `false` leaves new accounts to admins in Users. Off when `PASSWORD_AUTH_ENABLED` is `false`. When `ALLOWED_EMAIL_DOMAIN` is set, only addresses at that domain can sign up, and others are told which domain is allowed. |
| `INITIAL_ADMIN_EMAIL` | `initialAdmin.email` | `.env` | Empty | Email of the first admin, who signs in with email and password. Set it with `INITIAL_ADMIN_PASSWORD`, or leave both empty. |
| `INITIAL_ADMIN_PASSWORD` | `initialAdmin.password` | `.env` | Empty | Password of the first admin, at least 12 characters. Changing it and restarting sets the password again. |

## Install variables

Docker Compose and the Helm chart also take values that configure the install rather than the server, such as `STUDIO_PORT`, `POSTGRES_PASSWORD` and `STUDIO_RUNS` for Compose.
See [`.env.example`](../deploy/compose/.env.example) for Compose and the [values table](../deploy/helm/agent-studio/README.md#values) for Helm.
