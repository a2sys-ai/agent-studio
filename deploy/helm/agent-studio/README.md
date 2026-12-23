# Agent Studio Helm chart

The Agent Studio Helm chart installs Agent Studio on an existing Kubernetes cluster, such as one created with kind or k3s, with one `helm install` and one values file.

It runs:

- the Agent Studio server (`Deployment` and `Service`, optionally an `Ingress`),
- a PostgreSQL 17 database with its data on a PersistentVolumeClaim (`StatefulSet`), unless the chart is set to use an existing database,
- the schema migrations, in an init container of the server pod before the server starts.

With a runner image in the values file, the server can also start Runs: see [Runs](#runs).

## Prerequisites

- Kubernetes 1.25 or later, with a default StorageClass for the bundled database. A cluster created with kind or k3s already has one.
- Helm 3.
- The server image, built from the `Dockerfile` at the repository root.
- The address people will open Agent Studio at in the browser, such as `https://studio.example.com`, for `publicBaseUrl`. The server refuses to start without it.
- An email address and a password of at least 12 characters for the first admin (`initialAdmin.email` and `initialAdmin.password`).
  If `initialAdmin.email` and `initialAdmin.password` are not set, Google or GitHub sign-in must be turned on instead. The first account created through it becomes the admin. See [First admin](#first-admin).
- Optional: a Google OAuth client with the redirect URI `<publicBaseUrl>/api/auth/callback`.
  Setting `google.clientId` and `google.clientSecret` turns on Google sign-in.

## Install

Build the server image from the repository root and load it into the cluster, since no prebuilt image is published yet:

```sh
docker build -t agent-studio:0.1.1 .
kind load docker-image agent-studio:0.1.1   # kind
docker save agent-studio:0.1.1 | sudo k3s ctr images import -   # k3s
```

On any other cluster, push the image to a registry the cluster can pull from and set `image.repository` to it.

Write a values file, `my-values.yaml`:

```yaml
# my-values.yaml
publicBaseUrl: https://studio.example.com
initialAdmin:
  email: admin@example.com
  password: a-password-of-12-or-more-characters
# Optional: Google sign-in.
google:
  clientId: 1234567890-abc.apps.googleusercontent.com
  clientSecret: your-client-secret
```

Install the chart from the repository root:

```sh
helm install studio deploy/helm/agent-studio \
  --namespace agent-studio --create-namespace \
  --values my-values.yaml
```

Wait for the pods and check the server:

```sh
kubectl --namespace agent-studio get pods -w
kubectl --namespace agent-studio port-forward service/studio-agent-studio 8000:8000
curl http://127.0.0.1:8000/healthz
```

Sign in with `initialAdmin.email` and `initialAdmin.password`.
Google sign-in is optional.

By default every Google account can sign in, and a new account becomes a member.
To let in only the Google accounts of one Google Workspace domain, set `google.allowedEmailDomain` to the bare lowercase domain:

```yaml
google:
  allowedEmailDomain: example.com
```

The domain limits Google sign-in and password sign-up (see [Sign up](#sign-up)), not the first admin.
GitHub sign-in is off unless the `GITHUB_APP_*` variables are set through `extraEnv`, and it does not check the domain.

The server sets its session cookie as `Secure`, so sign-in works only over HTTPS.
The server needs an HTTPS ingress or proxy in front of it, with the proxy's address as `publicBaseUrl`.

## First admin

The server creates an admin account from `initialAdmin.email` and `initialAdmin.password` when it starts, and that account signs in with email and password.
Both must be set, or neither: the chart refuses to render with only one.
The email must not belong to an account that already signs in with Google or GitHub, or the server refuses to start.
If both are left empty, the first account created by a Google or GitHub sign-in becomes the admin, and accounts created after it become members.
Until that first sign-in, whoever reaches the server first gets the admin role, so the installer's own sign-in has to come before the server is exposed, unless `initialAdmin.email` and `initialAdmin.password` are set.
This happens once per database, and only while the installation has no admin; an account that already exists keeps its role.

The chart stores the password as `INITIAL_ADMIN_PASSWORD` in a Secret of its own (`studio-agent-studio-initial-admin` for the release `studio`), not in the Deployment.
Unlike the Secret that holds the [session and encryption keys](#session-and-encryption-keys), it does not stay after `helm uninstall`.

The password is applied once.
A restart with the same value leaves the account's password as it is.

### Recover a lost password

Set a new `initialAdmin.password` in `my-values.yaml` and upgrade:

```sh
helm upgrade studio deploy/helm/agent-studio --namespace agent-studio --values my-values.yaml
```

A changed password changes the pod's `checksum/secret` annotation, so the server restarts.
It sets the account's password again, makes the account an admin, lifts a sign-in lock, deletes its personal API tokens and signs the account out everywhere.
This works only for the account named by `initialAdmin.email`.

## Sign up

The login screen has a **Sign up** link, so anyone who reaches the server can create an account with an email and password.
A signed-up account is a member, never an admin, and signs in with the password it chose.
When `google.allowedEmailDomain` is set, only addresses at that domain can sign up.
Sign-up does not confirm that the person owns the email, so someone who reaches the server first can take the email of a person who has not signed in with Google yet, and that person's Google sign-in is then refused.
On a server that people outside the team can reach, sign-up is best turned off.
To leave new accounts to admins, who add them in **Users**, sign-up is turned off through `extraEnv`:

```yaml
extraEnv:
  - name: PASSWORD_SIGNUP_ENABLED
    value: "false"
```

The **Sign up** link then disappears, and accounts that already exist keep signing in.

## GitHub token

The server reads agent repositories on GitHub: their branches, commits and agent files.
A GitHub token is recommended even when only public repositories are used.

- Without a token, GitHub allows 60 requests an hour from the server's IP address, shared by every user.
  Opening an experiment with a few agents a couple of times can use them up.
  Until the hour resets, branch and commit lists then fail: the server answers them with HTTP 502 `Could not connect to GitHub. Try again in a moment.`, which looks like a GitHub outage but is the limit.
- With a token, the limit is 5,000 requests an hour for the GitHub account that owns the token.
  The account's other API use, such as scripts or other tools with tokens of the same account, counts against the same 5,000.
- Without a token, the server cannot read private repositories, and it does not sync the tasks' `task.toml`, so the **Tasks** tab of a dataset shows no difficulty, category or network.

See GitHub's [rate limits for the REST API](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).

### Who can read through the token

Every signed-in user can read, through the server, the branches, commits and agent files of every repository the token can read.
The server does not check the user's own GitHub access.
If the token can read private repositories and `google.allowedEmailDomain` is empty, every Google account can sign in and read them.
To prevent it, `google.allowedEmailDomain` is set to the organization's Google Workspace domain, or the server gets a token that reads only repositories everyone who signs in may see.
The same value limits password sign-up to addresses at that domain, but sign-up does not confirm that the person owns the address, so anyone who reaches the server can still sign up as a member.
On a server whose token reads private repositories, sign-up is best turned off with `PASSWORD_SIGNUP_ENABLED=false` in `extraEnv` (see [Sign up](#sign-up)).

### Create a read-only token

Create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) with the least access the server needs.
The server only reads; a token with write access could change the repositories if it leaked.

- Public repositories only: set "Repository access" to "Public repositories". The token needs no permission.
- Private repositories: choose "Only select repositories", select the repositories the agents live in, and set the "Contents" repository permission to "Read-only". GitHub adds "Metadata: Read-only" by itself.
  For repositories of an organization, choose the organization as the resource owner; the organization may have to approve the token.

The token needs no other permission.

Put the token in `my-values.yaml`:

```yaml
github:
  token: github_pat_...
```

The chart stores it as `GITHUB_TOKEN` in a Secret of its own (`studio-agent-studio-github` for the release `studio`), not in the Deployment, so `kubectl get deployment -o yaml` does not show it.
The token is optional: without it the server starts and reads public repositories within the limit above, and `helm install` prints a note that recommends one.
`GITHUB_TOKEN` must not also be set through `extraEnv`: a variable there wins over the Secret, and removing `github.token` would not remove it.

### Replace or remove the token

Fine-grained tokens expire; GitHub emails the owner before that.
When the token expires or is revoked, GitHub rejects every request the server makes with it, for public repositories too.
Branch lists in **Add agent**, commit lists and agent files then fail with HTTP 502 `Could not connect to GitHub. Try again in a moment.` on every try, not only for an hour.

To replace it, create a new token, put it in `my-values.yaml` and upgrade:

```sh
helm upgrade studio deploy/helm/agent-studio --namespace agent-studio --values my-values.yaml
```

The server pod restarts with the new token, because a changed token changes the pod's `checksum/secret` annotation.
The old token should then be revoked.
To remove the token, delete `github.token` from `my-values.yaml` and upgrade the same way: the chart deletes the token's Secret and restarts the server.

A `helm upgrade` without `--values` or `--set` reuses the values of the last release, token included.
Every upgrade should therefore pass `my-values.yaml`, or add `--reset-values`.

Unlike the Secret that holds the [session and encryption keys](#session-and-encryption-keys), the token's Secret does not stay after `helm uninstall`, so a later install without `github.token` runs without a token.

## Grading with a model

Datasets whose verifier asks a model for the score, such as simpleqa, bixbench and scale-ai/swe-atlas-qna, call it with `VERIFIER_API_KEY` at `VERIFIER_BASE_URL` (an OpenAI-compatible endpoint, up to `/v1`).
Without either, a Run of such a dataset is refused with `no_studio_verifier_key`.
`VERIFIER_MODEL` is the judge model a Run uses when it names none; without both, the Run is refused with `no_studio_verifier_model`.
Set them through `extraEnv`, with the key read from a Secret you create:

```yaml
extraEnv:
  - name: VERIFIER_API_KEY
    valueFrom:
      secretKeyRef:
        name: agent-studio-verifier
        key: api-key
  - name: VERIFIER_BASE_URL
    value: https://llm.example.com/v1
  - name: VERIFIER_MODEL
    value: openai/gpt-4o-mini
```

Write `VERIFIER_MODEL` as `<label>/<model name as the endpoint expects it>`: the server drops the label before the first slash, so `openai/gpt-4o-mini` is sent as `gpt-4o-mini`, and a gateway model named `team/model-x` is set as `gateway/team/model-x`. A judge model a Run picks from the list is sent unchanged.

## Session and encryption keys

The server needs two keys:

| Key | Used for | Format |
|---|---|---|
| `SESSION_SECRET` | Signs login sessions | At least 32 characters |
| `ENCRYPTION_KEY` | Encrypts the API keys users store | Fernet key: urlsafe base64 of 32 bytes |

If `my-values.yaml` does not set them, the chart generates both on the first install.
Every later `helm upgrade` reads them back from the release's Secret (`<release>-agent-studio`) and keeps them, and pod restarts read the same Secret, so the keys never change on their own.
If they changed, every user would be signed out and no stored API key could be decrypted.

An existing installation moved to the chart keeps its old keys by setting them in `my-values.yaml`:

```yaml
auth:
  sessionSecret: <the old SESSION_SECRET>
  encryptionKey: <the old ENCRYPTION_KEY>
```

A value in `my-values.yaml` always wins over the stored one.
The chart refuses a session key shorter than 32 characters or an encryption key that is not a Fernet key, before anything is installed.
To generate a Fernet key:

```sh
python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

When the chart generates the keys:

- The Secret has the `helm.sh/resource-policy: keep` annotation, so `helm uninstall` leaves it in place, like the database volume.
  Installing again under the same release name in the same namespace reuses the keys with the data.
  [Uninstall](#uninstall) shows how to delete both.
- The chart reads the stored keys with Helm's `lookup`.
  `helm template` and `helm install --dry-run` cannot reach the cluster, so they print new random keys that are never applied.
  Tools that render the chart without cluster access, such as Argo CD, generate new keys on every sync, so both keys belong in the values file there.
- The Secret needs a backup. Losing it has the same effect as changing the keys.

## Database

By default the chart runs PostgreSQL 17 as a `StatefulSet` with an 8 GiB volume.
The database password is generated on the first install and kept the same way as the keys.
PostgreSQL reads the password only when it creates its data directory, so changing `postgresql.auth.password` later does not change it inside an existing volume.

To use an existing PostgreSQL instead, set its URL.
The chart then creates no database of its own and the migration builds the schema in the existing one:

```yaml
externalDatabase:
  url: postgresql+asyncpg://studio:password@db.example.com:5432/studio
```

The URL must start with `postgresql+asyncpg://`, the only driver the server ships with.
Special characters in the password must be percent-encoded.
The migrations are tested on PostgreSQL 17.

## Runs

Runs are off until `runs.runnerImage` is set in `my-values.yaml`.
Without one the server refuses to submit a Run, and the chart creates no ServiceAccount, Role or results volume.

The server does not run agents itself.
For each Run it starts a runner `Job` in the release's namespace, and the runner starts one task pod per trial in the same namespace.
The task pods must be in the runner's namespace, because each is owned by its runner pod and Kubernetes accepts only an owner in the same namespace.

### Build the runner image

No public runner image is published yet.
Build it from the repository root without the gcloud CLI, which a cluster outside GKE does not need:

```sh
docker buildx build --platform linux/amd64 \
  -f harbor/Dockerfile --build-context fork=backend/src/studio/fork \
  --build-arg GCLOUD=false \
  -t harbor-runner:0.1.1 \
  --load harbor
```

The command needs Docker's buildx plugin; check with `docker buildx version`.
If Docker does not know the `buildx` command, install the plugin: `sudo apt-get install docker-buildx` on Ubuntu's `docker.io` package, which leaves it out, or `sudo apt-get install docker-buildx-plugin` with Docker's own packages.

Then make the image available to the cluster, the same way as the [server image](#install):

```sh
kind load docker-image harbor-runner:0.1.1   # kind
docker save harbor-runner:0.1.1 | sudo k3s ctr images import -   # k3s
```

On any other cluster, tag the image with the registry's address, push it, and set `runs.runnerImage` to the image's address in the registry.
For a private registry, list its pull Secret in `imagePullSecrets`: the chart gives it to the server pod and to the runner's ServiceAccount, so runner pods pull with it too.

### Turn Runs on

Add the image, with its tag, to `my-values.yaml` and run `helm upgrade`:

```yaml
runs:
  runnerImage: harbor-runner:0.1.1
```

The chart then creates:

| Object | Name for the release `studio` | What it is for |
|---|---|---|
| ServiceAccount, Role and RoleBinding | `studio-agent-studio-server` | The server runs as this ServiceAccount. In the release's namespace only, it may create, get and delete `jobs`, list `pods`, get `pods/log`, and create, patch and delete `secrets`. |
| ServiceAccount, Role and RoleBinding | `studio-agent-studio-runner` | Runner pods run as this ServiceAccount. In the release's namespace only, it may create, get and delete `pods`, create and get `pods/exec`, and create, patch and delete `networkpolicies`. |
| PersistentVolumeClaim | `studio-agent-studio-runs` | The results volume. Runners write each Run's results and spans to it, and the server reads them back. |

Both Roles are namespaced and hold nothing else, so neither ServiceAccount can change resources outside the namespace.
Inside the namespace the runner's Role reaches further than its rules suggest.
A pod it creates can mount any Secret of the namespace, such as the release's keys and database password, or run as any ServiceAccount there, such as the server's.
The task pods where agents run mount no ServiceAccount token, so only the runner pod holds it.
The release therefore belongs in a namespace of its own, with nothing else in it.

Tasks and the cluster must meet the conditions in [Running on Kubernetes without GKE](../../../harbor/README.md#running-on-kubernetes-without-gke): each task must declare its `docker_image`, a task that restricts the network needs a CNI that enforces NetworkPolicy, and a task with `environment/docker-compose.yaml` needs a namespace that allows privileged pods.

### The results volume

The server pod and every running runner pod mount the volume at once, at `runs.storage.mountPath` (`/var/lib/agent-studio/runs` by default).
Results go to `results/` and spans to `spans/` under it.
The server mounts it read-only.

The access mode decides where those pods may run:

- `ReadWriteOnce` (the default) can be mounted by pods on one node only.
  It works on a single-node cluster such as kind or k3s on one machine.
  On a cluster with more nodes, a runner pod scheduled on another node than the server cannot start.
- `ReadWriteMany` can be mounted on every node.
  A cluster with more nodes needs a storage class that offers it, such as an NFS provisioner:

  ```yaml
  runs:
    runnerImage: registry.example.com/harbor-runner:0.1.1
    storage:
      storageClass: nfs-client
      accessModes:
        - ReadWriteMany
  ```

Kubernetes does not let a claim's access modes or storage class change after it is created, so changing `runs.storage.accessModes` or `runs.storage.storageClass` later fails `helm upgrade`.
Moving to `ReadWriteMany` takes either a new claim, created outside the chart, with `runs.storage.existingClaim` pointed at it, or deleting the chart's claim, and the Runs' results on it, before the upgrade.
A larger `runs.storage.size` works only on a storage class that allows volume expansion.

To use a claim created outside the chart, set `runs.storage.existingClaim` to its name.
It must be in the release's namespace; the chart then creates no claim, and `runs.storage.size`, `storageClass` and `accessModes` do nothing.

`helm uninstall` keeps the claim the chart created, like the database's, so a reinstall under the same name finds the earlier Runs' results.
[`uninstall.sh`](#uninstall) lists it as left in place and deletes it with `--delete-data`, together with the database.

### Read a runner's output

The **Raw log** on a Run's page shows a running Run's runner output: until the runner stores Harbor's `job.log` in the results volume, it reads the last 200 lines of the runner pod's log, and reads them again every 10 seconds.
It also shows why the runner pod has not started: for example `ErrImagePull` when the runner image cannot be pulled, or `Unschedulable` when no node can take the pod.
A Run whose runner pod has not started stays `queued`, and the note at the top of its page shows that reason without opening the **Raw log**.
The server does not end such a Run: once the cause is fixed, for example the image registry answers again, the pod starts and so does the Run.
**Stop** on the Run's page ends it instead.
When Harbor ends and the runner stores `job.log`, the **Raw log** shows that whole file instead.
A finished Run's **Raw log** also shows the runner's own output under `runner-output.log`: the `[harbor-runner ...]` and `runner_timing` lines the runner printed before its final upload, which `job.log` does not hold.
The runner stores it in the results volume with the other results, so it stays after the Job and its pod are gone, and it is there too when Harbor ended without writing `job.log`.

A runner can also end before it stores anything: for example when it cannot write to the results volume, which it checks before it starts Harbor, or when its container cannot start at all, as with a runner image that has no `/entrypoint.sh`.
When the server ends such a Run as `failed`, it saves in its database the last 200 lines of the runner pod's log (at most their last 65,536 characters) and the reason the pod's container ended.
The **Raw log** shows them, and **Why failed** shows that the runner ended without leaving results and why, after the Job and its pod are gone too.
The server keeps them only while the pod still exists and it can read the pod; a read that fails is tried again until about five minutes after the runner Job ended.
A Run whose Job was deleted before the server ended it, or whose runner pod the server could not read in that time, has nothing to show.

For more than those last 200 lines, of a running Run or of one that failed, or when the **Raw log** of a failed Run has nothing, `kubectl` reads the runner's output while the Job exists.

Each runner Job is named after its Run's ID and carries the `run-id` label:

```sh
kubectl --namespace agent-studio get jobs -l run-id --sort-by=.metadata.creationTimestamp
kubectl --namespace agent-studio logs job/<run ID> --all-containers
kubectl --namespace agent-studio describe pods -l run-id=<run ID>   # image pull and scheduling errors
```

A finished Job and its pod are deleted an hour after the Job ends, and their output goes with them, apart from what the runner stored in `runner-output.log` and what the server kept of a Run that ended without results.

## Try a sample run

When the server creates the first admin account, it also creates a sample for that account to own: the experiment `Sample experiment`, the agent `sample-terminus-2` in it, and the task set `sample-fix-git`.
The agent is Terminus 2, which comes with Harbor, so it needs no repo and no GitHub token.
The task set holds one task, `fix-git` from Terminal-Bench 2.0.
The sample is created once: if it is deleted, a restart does not bring it back.
An install upgraded from a version without the sample, which already has an admin, gets none.

The sample holds no model key. To start a Run with it, turn [Runs](#runs) on, then:

1. Sign in as the first admin.
2. Open **Settings** from the user menu at the top right. On the **User Settings** screen, add an API key under **API Keys** for the provider of the model to use.
3. Open **Experiments**, then **Sample experiment**, and choose **Add runs**.
   Pick `sample-terminus-2`, a model of that provider and the task set `sample-fix-git`, and start the Run.
4. Open the Run. It is done when its status is `completed`, which means the task ran to the end; the score says whether the agent fixed it.
   If it ends in `failed`, open **Raw log** on the Run's page: it shows the runner's output, or why the runner could not start.
   If the runner ends before leaving any results, the **Raw log** still shows the failure reason after the runner Job is gone: the runner pod's last lines and why its container ended.
   If the **Raw log** has nothing, or more than its last 200 lines are needed, read the runner's output with `kubectl` while its Job exists, as in [Read a runner's output](#read-a-runners-output):

   ```sh
   kubectl --namespace agent-studio logs job/<run ID> --all-containers
   ```

The task's image, `alexgshaw/fix-git:20251031`, is published for `linux/amd64` only.
On an arm64 machine the task pod runs only where the node can emulate amd64, as Docker Desktop on Apple silicon does.
On an arm64 Linux node without amd64 emulation the task pod does not start.

## Verify the install

`scripts/verify-install.py` goes through what a user does on the install and prints one line per step: `PASS <step>`, `FAIL <step>` or `SKIP <step>`.
The steps are the first admin's sign-in, the dataset list, a test account's sign-in, password change and admin password reset, Agent registration, then a Run of one task to its end, its score, its Trace, a Fork of it and a Compare of the two.
It needs Python 3 and the address of the install, and takes the first admin's email and password from the environment.
Reach the server as in [Install](#install), for example with `kubectl port-forward`, then run it from the repository root:

```sh
STUDIO_URL=http://localhost:8000 \
STUDIO_ADMIN_EMAIL='<initialAdmin.email>' STUDIO_ADMIN_PASSWORD='<the admin password>' \
VERIFY_PROVIDER_KEY='<a model key>' \
python3 scripts/verify-install.py
```

The Run, score, Trace, Fork and Compare steps need [Runs](#runs) on and a model key in `VERIFY_PROVIDER_KEY`, which the test account registers for the run.
Without the key they print `SKIP`, and the steps before them still run.
The key's provider is `openrouter` and the model `openrouter/openai/gpt-4.1-mini` unless `VERIFY_PROVIDER` and `VERIFY_MODEL` are set.
The Run takes one task, `fix-git` from Terminal-Bench 2.0, as the [sample run](#try-a-sample-run) does, and the Fork runs it again from the first agent step, so both call the model and cost a little.
The script does not print passwords or keys.

It signs in as the account `verify-install@example.com` (`VERIFY_ACCOUNT_EMAIL`), which it creates as a member the first time and keeps for later runs.
On each run it sets a new password for that account, and at the end it deletes the account's model keys, API tokens and its `verify-install` Experiments with their Agents, Runs and Compare reports, so it can run again on the same install.
Only one run at a time is supported on an install: a second run that starts while the first is still running resets the account's password and deletes what the first one made.
The records a Fork keeps of the original and the forked trial stay.
It exits with 1 when a step fails.

## Upgrade

```sh
helm upgrade studio deploy/helm/agent-studio --namespace agent-studio --values my-values.yaml
```

The new server pod runs `alembic upgrade head` in its init container before it starts, so schema changes apply on upgrade.
`replicaCount` should stay at 1 during an upgrade that changes the schema, so two migrations do not run at once.

## Uninstall

Run the uninstall script from the repository root with the release name and namespace:

```sh
sh deploy/helm/uninstall.sh --namespace agent-studio studio
```

It runs `helm uninstall`, which deletes the server, the bundled PostgreSQL `StatefulSet`, their Services, the Ingress and the GitHub token's Secret.
With [Runs](#runs) on, it then deletes the runner Jobs the server started, finished or still running, and waits up to 3 minutes for their pods to stop.
The Jobs' pods, the task pods of their Runs, the task pods' NetworkPolicies and each Run's Secret go with them, so no Run keeps calling its model after the uninstall.
The server labels a runner Job only with its Run's id, so the script tells the release's Jobs by the runner ServiceAccount their pods run as.
It reads that name from the release's server. Once the release is gone, for example after a plain `helm uninstall`, it uses the name the chart gives without `nameOverride` or `fullnameOverride`.
If that finds no Job and the release's results claim is still there, it lists the ServiceAccounts of the other Runs' Jobs in the namespace, so the Jobs of a release installed with either override can be found and deleted.
A release on `runs.storage.existingClaim` leaves no such claim, so after a plain `helm uninstall` of one with an override, its Jobs have to be found by hand with `kubectl get jobs`.
It touches only that release: other releases in the namespace keep running, their Runs included.
It does not delete the namespace.

These stay, so that installing the same release name in the same namespace again finds the data and can read it:

| Left in place | Name for the release `studio` | What it holds |
|---|---|---|
| Secret | `studio-agent-studio` | `SESSION_SECRET`, `ENCRYPTION_KEY` and the database password |
| PersistentVolumeClaim | `data-studio-agent-studio-postgresql-0` | The bundled database's data. Absent with an external database. |
| PersistentVolumeClaim | `studio-agent-studio-runs` | The Runs' results and spans. Present only with Runs on. |

The script ends by printing what is left and the command that deletes it.
Running the script again after the release is gone prints the same list.
If `helm status` fails for any reason other than a missing release, or Helm finds no release while its workloads still run, the script stops and deletes nothing.
The script needs the same `HELM_DRIVER` the install used.

To delete the data as well, add `--delete-data`:

```sh
sh deploy/helm/uninstall.sh --delete-data --namespace agent-studio studio
```

It deletes the claims and the Secret together.
Deleting only one of them breaks the install: a database volume without its keys cannot decrypt the stored API keys, and a new install would generate a database password that the existing volume does not accept.
The Runs' results go with the database, because results whose database is gone belong to no Run; deleting only the results leaves Runs in the list whose results are missing.
If a claim's volume has the reclaim policy `Retain`, the volume and its data outlive the claim; the script names it and prints the `kubectl delete persistentvolume` command.

A claim given as `runs.storage.existingClaim` is not the chart's, so the script never deletes it, with or without `--delete-data`.
While the release is installed, the script lists it as left in place; results on it that are no longer needed have to be deleted by hand.
Once the release is gone, nothing in the cluster names that claim, so a later run of the script does not list it.

With an external database (`externalDatabase.url`), the script never connects to it, with or without `--delete-data`, and lists it as left in place.
`--delete-data` then deletes the Secret, and the bundled database's claim if one is left from before the switch to the external database.
The values encrypted with its `ENCRYPTION_KEY`, such as the API keys users stored, stay in the external database and can no longer be decrypted, and the script says so.
A later install on the same database generates new keys, so users sign in again and enter their API keys again.
Agent Studio's tables in the external database, if no longer needed, have to be dropped by hand.

## Values

| Value | Default | Description |
|---|---|---|
| `publicBaseUrl` | `""` | Public URL people open, such as `https://studio.example.com`. Required by the server. |
| `google.clientId` | `""` | Google OAuth client ID. Set it with `google.clientSecret` to turn on Google sign-in. |
| `google.clientSecret` | `""` | Google OAuth client secret. Set it with `google.clientId` to turn on Google sign-in. |
| `google.allowedEmailDomain` | `""` | Google Workspace domain whose Google accounts may sign in, such as `example.com`, and whose addresses may sign up with a password. Empty lets every Google account in. |
| `initialAdmin.email` | `""` | Email of the first admin, who signs in with email and password. Set it with `initialAdmin.password`. See [First admin](#first-admin). |
| `initialAdmin.password` | `""` | Password of the first admin, at least 12 characters. Changing it sets the account's password again. |
| `github.token` | `""` | GitHub token the server reads repositories with. Optional but recommended; see [GitHub token](#github-token). |
| `allowedPrivateLlmHosts` | `""` | Private hosts, IP addresses or CIDR ranges that an API key's Base URL may point to, comma separated. Empty refuses private addresses. See [Configuration](../../../docs/configuration.md). |
| `auth.sessionSecret` | `""` | Session key. Generated and kept when empty. |
| `auth.encryptionKey` | `""` | Fernet key for stored API keys. Generated and kept when empty. |
| `env` | `production` | Server environment: `dev`, `staging` or `production`. |
| `image.repository` | `agent-studio` | Server image. |
| `image.tag` | `""` | Image tag. Empty means the chart's `appVersion`. Must be a string: quote a numeric tag in a values file (`tag: "1.10"`) or pass it with `--set-string image.tag=1.10`; the chart refuses a number or a boolean. |
| `image.pullPolicy` | `IfNotPresent` | Image pull policy. |
| `imagePullSecrets` | `[]` | Secrets for a private registry. |
| `replicaCount` | `1` | Server replicas. |
| `logLevel` | `INFO` | Server log level. |
| `issueReportUrl` | Unset | Where Report an issue in the user menu goes. Unset opens the bug report form on GitHub. Another http(s) address is opened as it is, and `""` hides the entry. |
| `extraEnv` | `[]` | Extra environment variables for the server and the migration. |
| `service.type` | `ClusterIP` | Service type. |
| `service.port` | `8000` | Service port. |
| `ingress.enabled` | `false` | Create an Ingress. |
| `ingress.className` | `""` | Ingress class. |
| `ingress.host` | `""` | Ingress host. Required when the Ingress is enabled. |
| `ingress.tlsSecretName` | `""` | TLS secret for the host. |
| `ingress.annotations` | `{}` | Ingress annotations. |
| `resources` | `{}` | Server container resources. |
| `migration.resources` | `{}` | Migration init container resources. |
| `externalDatabase.url` | `""` | URL of an existing PostgreSQL. Disables the bundled one when set. |
| `postgresql.image.repository` | `docker.io/library/postgres` | Bundled PostgreSQL image. |
| `postgresql.image.tag` | `"17"` | Bundled PostgreSQL version. |
| `postgresql.auth.username` | `studio` | Database user. |
| `postgresql.auth.database` | `studio` | Database name. |
| `postgresql.auth.password` | `""` | Database password. Generated and kept when empty. |
| `postgresql.persistence.size` | `8Gi` | Data volume size. |
| `postgresql.persistence.storageClass` | `""` | Data volume storage class. Empty means the cluster default. |
| `postgresql.resources` | `{}` | PostgreSQL container resources. |
| `runs.runnerImage` | `""` | Runner image with its tag. Empty leaves Runs off. See [Runs](#runs). |
| `runs.storage.existingClaim` | `""` | Existing PersistentVolumeClaim for the results volume. Empty means the chart creates one. |
| `runs.storage.size` | `20Gi` | Results volume size. |
| `runs.storage.storageClass` | `""` | Results volume storage class. Empty means the cluster default. |
| `runs.storage.accessModes` | `[ReadWriteOnce]` | Results volume access modes. A cluster with more nodes needs `ReadWriteMany`. |
| `runs.storage.mountPath` | `/var/lib/agent-studio/runs` | Absolute path where the server and the runners mount the results volume. |

`nodeSelector`, `tolerations`, `affinity` and `podAnnotations` apply to the server pod, and `postgresql.nodeSelector`, `postgresql.tolerations` and `postgresql.affinity` to the database pod.

## Testing the chart

Four scripts check the chart, and CI runs all of them:

- `deploy/helm/test-chart.sh` renders the chart with several values and checks the result. It needs `helm` only.
- `deploy/helm/test-chart-upgrade.sh` installs the chart into the current `kubectl` context and checks that the generated keys and the database password stay the same across `helm upgrade`, `kubectl rollout restart`, switching to an external database and back, and uninstall followed by install, and that removing `github.token`, by `helm upgrade` or `helm uninstall`, removes `GITHUB_TOKEN` from the cluster and restarts the server. Pods do not need to start, so a kind cluster without the server image is enough. It creates and deletes its own namespace.
- `deploy/helm/test-uninstall.sh` installs releases into the current `kubectl` context and checks that `uninstall.sh` deletes the release, keeps the database's claim and the keys' Secret so a reinstall finds the same rows and keys, deletes both with `--delete-data`, leaves another release in the namespace alone, and leaves an external database's rows in place. With Runs on, it checks that a running runner Job, its pod, its Run's task pod, NetworkPolicy and Secret are deleted while another release's Job keeps running, that the results claim stays until `--delete-data`, and that a claim given as `runs.storage.existingClaim` always stays. The bundled PostgreSQL pods and the stand-in runner pods must start, so the cluster needs a default StorageClass and access to the `postgres:17` and `busybox:1.36` images; the server and runner images are not needed. It creates and deletes its own namespace.
- `deploy/helm/test-runs.sh` installs the chart with a runner image into the current `kubectl` context and checks with `kubectl auth can-i` what the server and runner ServiceAccounts may do, and that the results volume's claim stays after `helm uninstall`. Pods do not need to start. It creates and deletes its own namespace.

```sh
sh deploy/helm/test-chart.sh
sh deploy/helm/test-chart-upgrade.sh
sh deploy/helm/test-uninstall.sh
sh deploy/helm/test-runs.sh
```
