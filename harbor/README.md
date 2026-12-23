# harbor

Each Run started in an Experiment becomes a runner Job on Kubernetes, and this folder builds the image that Job runs: it runs the agent on the Run's tasks with [Harbor](https://github.com/harbor-framework/harbor), scores each trial, and records its trace.
[Architecture overview](../docs/architecture/overview.md) shows how the server starts that Job and reads its results back.

## Where task pods run

`HARBOR_ENVIRONMENT` on the runner Job picks where each trial's task pod runs.
The `job.yaml` environment must match it: `type: gke` for `gke`, and for `kubernetes` only `import_path: agents.kubernetes_environment:KubernetesEnvironment` with `kwargs: {namespace: <task namespace>}`.

| Value | Task pods run on | Runner image |
|---|---|---|
| `gke` (default) | The GKE cluster named by `HARBOR_GKE_CLUSTER`, `HARBOR_GKE_REGION` and `HARBOR_GKE_PROJECT`. The entrypoint writes a kubeconfig with `gcloud container clusters get-credentials`. | Default build (with gcloud) |
| `kubernetes` | The cluster the runner pod runs in, through the runner pod's ServiceAccount (`agents/kubernetes_environment.py`). No `HARBOR_GKE_*` value and no gcloud call. | Either build; the one without gcloud is enough |

## Runner image without gcloud

The default build is the GKE image, based on the Google Cloud CLI image.
`GCLOUD=false` builds the same runner on Debian without the gcloud CLI and its plugins:

```sh
docker buildx build --platform linux/amd64 \
  -f harbor/Dockerfile --build-context fork=backend/src/studio/fork \
  --build-arg GCLOUD=false \
  -t <registry>/harbor-runner:<tag>-kubernetes \
  harbor
```

It works only with `HARBOR_ENVIRONMENT=kubernetes`. There the entrypoint stores results through `plugins/gcs_upload.py` instead of gcloud, for both a `gs://` and a `file://` `GCS_RESULT_PREFIX`. A `gke` run still calls gcloud and needs the default image.
Under `kubernetes` the entrypoint also copies its own `[harbor-runner ...]` lines and Harbor's stdout and stderr up to the final upload into `jobs/runner-output.log` of that upload, which the Run's **Raw log** shows beside Harbor's `job.log`.

## Running on Kubernetes without GKE

### Tasks

- A task that declares `[environment] docker_image` runs that image as declared, or rewritten to `HARBOR_TASK_IMAGE_REGISTRY_MIRROR` when that is set.
- A task without the declaration is built from its `environment/Dockerfile` when `HARBOR_TASK_BUILDKIT_ADDRESS` (buildkitd, `tcp://host:port`) and `HARBOR_TASK_BUILD_REGISTRY` (a plain HTTP registry, `host:port`) are both set.
  The runner runs `buildctl` against that buildkitd and pushes `<registry>/tasks:<environment_id>`, where `environment_id` is harbor's hash of `environment/`; an image already in the registry is not built again.
  The cluster must pull from that registry over HTTP. The Compose install (`deploy/compose/runs/`) sets all of this up, unless `STUDIO_TASK_BUILDS=off`.
- Without those settings, a task without the declaration fails before any pod is created, and so does any run with `force_build`.
- A task without the declaration that starts from `environment/docker-compose.yaml` is never built, with or without those settings, and fails before any pod is created. Studio refuses the registry.json tasks it knows to be such (`COMPOSE_WITHOUT_IMAGE` in `backend/src/studio/services/task_tomls.py`) at submission and shows them as not runnable, with or without a builder; with a builder set, it does not refuse such a task elsewhere.
- The cluster must be able to pull the declared images.
- A task that asks for GPUs or TPUs gets GKE's accelerator node selectors (`cloud.google.com/gke-accelerator`, `cloud.google.com/gke-tpu-*`), so its pod is scheduled only on nodes that carry those labels.
- A task that also ships `environment/docker-compose.yaml` runs its services in a privileged Docker-in-Docker pod, as on GKE. The task namespace must then allow privileged pods.

### Runner pod

- The task namespace (`kwargs.namespace` of the `job.yaml` environment) must be the runner pod's own namespace.
  Each task pod is owned by the runner pod so that deleting the runner Job deletes its task pods, and Kubernetes only accepts an owner in the same namespace.
  A trial whose namespaces differ fails before its task pod is created.
- The runner pod must pass its own name, uid and namespace through the downward API as `K8S_POD_NAME` (`metadata.name`), `K8S_POD_UID` (`metadata.uid`) and `K8S_POD_NAMESPACE` (`metadata.namespace`).
  A trial fails before its task pod is created when one is missing.
- The runner pod must mount its ServiceAccount token (the Kubernetes default).

### ServiceAccount permissions

The runner's ServiceAccount needs a Role in the task namespace with these rules:

| API group | Resource | Verbs | Used for |
|---|---|---|---|
| `""` (core) | `pods` | `create`, `get`, `delete` | Create the task pod, wait for it, record how it ended, delete it |
| `""` (core) | `pods/exec` | `create`, `get` | Run commands in the task pod and copy files in and out |
| `networking.k8s.io` | `networkpolicies` | `create`, `patch`, `delete` | Only for tasks that restrict the network |

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: harbor-runner
  namespace: <task namespace>
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["create", "get", "delete"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create", "get"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["networkpolicies"]
    verbs: ["create", "patch", "delete"]
```

### Tasks that restrict the network

A task that declares `no-network` or an allowlist for a phase gets a NetworkPolicy for that phase.
The runner then checks from inside the task pod that the policy is enforced before the phase starts.

- The cluster's CNI must enforce NetworkPolicy, such as Calico or Cilium.
  On a CNI that ignores NetworkPolicy the check fails with `EgressPolicyNotEnforced` and the trial ends, instead of running without the restriction.
- The check connects to the Kubernetes API server's Service address (`KUBERNETES_SERVICE_HOST:KUBERNETES_SERVICE_PORT` of the runner pod), which a task pod reaches without internet access when no policy applies.
  A task whose allowlist covers that address is refused, because the check could not tell whether the policy applies.
  NetworkPolicy matches the API server's endpoint address behind that Service, so an allowlist that covers the endpoint (for example the node network of a kind cluster) also keeps the address reachable, and the trial ends with `EgressPolicyNotEnforced`.
- The task namespace must not have other NetworkPolicies that select task pods.
  A default-deny egress policy blocks the address before the runner applies its own, and the check fails; a policy that allows egress adds to the runner's and the restriction never applies.
- Only IPv4 addresses and IPv4 CIDRs are enforced in an allowlist. A task that lists a hostname or IPv6 entry is refused.
