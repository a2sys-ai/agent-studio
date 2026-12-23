# Docker Compose

Docker Compose runs Agent Studio on one machine, for trying it out.
One command builds the server image, starts Postgres, creates the database schema and starts the server.

It runs:

- `keys`, which generates the session signing key and the encryption key on the first install, keeps them in the `keys` volume, then exits,
- `postgres`, a Postgres 17 database with its data in the `postgres-data` volume, unless an external database is set,
- `migrate`, which brings the database schema up to date (`alembic upgrade head`), then exits,
- `server`, the web interface and API on port 8000, which starts after `migrate` succeeds.

Benchmark Runs are off by default. To run them, turn on the bundled k3s cluster as described in [Runs](#runs).

## Requirements

- Docker Engine with Docker Compose v2.24.0 or later (`docker compose version`).
  Older versions leave out the bundled Postgres, and `migrate` then fails because it cannot find the host `postgres`.
- An email address and a password of at least 12 characters for the first admin.
- Optional: a Google OAuth client. Setting it turns on Google sign-in.

## Install

Run every command from the root of the repository.

1. Optional: to turn on Google sign-in, create an OAuth client in the Google Cloud console: type "Web application", with `http://localhost:8000/api/auth/callback` as an authorized redirect URI.
   If people reach the server at another address, use that address instead.
2. Create the settings file and fill in `PUBLIC_BASE_URL`, `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD`, and `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` if the OAuth client was created:

   ```sh
   cp deploy/compose/.env.example deploy/compose/.env
   ```

3. Start it:

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```

   The first run builds the server image from the root `Dockerfile`, which takes a few minutes.

4. Check that `server` and `postgres` are `healthy`, and that `keys` and `migrate` exited with code 0:

   ```sh
   docker compose -f deploy/compose/compose.yaml ps -a
   curl -fsS http://localhost:8000/healthz
   ```

5. Open `PUBLIC_BASE_URL` in a browser and sign in with `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD`.

The session cookie is marked secure, so browsers only send it over HTTPS or to `localhost`.
To be reached from other machines, the server needs a reverse proxy that serves HTTPS in front of it, with `PUBLIC_BASE_URL` set to the proxy's HTTPS address.

## First admin

The server creates an admin account from `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD` when it starts, and that account signs in with email and password.
Both must be set, or neither: with only one, the server refuses to start.
With `PASSWORD_AUTH_ENABLED=false` the server ignores both, and the first account created by a Google sign-in becomes the admin as described below.
The email must not belong to an account that already signs in with Google or GitHub.
Other people sign up on the login screen (see [Sign up](#sign-up)), get an account from an admin in **Users**, or sign in with Google or GitHub.
If both are left empty and Google sign-in is turned on, the first account created by a Google sign-in becomes the admin, and accounts created after it become members.
Until that first sign-in, whoever reaches the server first gets the admin role, so the installer's own sign-in has to come before the server is exposed, unless `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD` are set.
This happens once per database, and only while the installation has no admin; an account that already exists keeps its role.

The password is applied once.
A restart with the same value leaves the account's password as it is.

### Recover a lost password

Set a new `INITIAL_ADMIN_PASSWORD` in `deploy/compose/.env` and apply it:

```sh
docker compose -f deploy/compose/compose.yaml up -d
```

Compose recreates the `server` container, which sets the account's password again, makes the account an admin, lifts a sign-in lock, deletes its personal API tokens and signs the account out everywhere.
This works only for the account named by `INITIAL_ADMIN_EMAIL`.

Google sign-in is optional.
`ALLOWED_EMAIL_DOMAIN` limits Google sign-in and sign-up, not this account.

## Sign up

The login screen has a **Sign up** link, so anyone who reaches the server can create an account with an email and password.
A signed-up account is a member, never an admin, and signs in with the password it chose.
When `ALLOWED_EMAIL_DOMAIN` is set, only addresses at that domain can sign up.
Sign-up does not confirm that the person owns the email, so someone who reaches the server first can take the email of a person who has not signed in with Google yet, and that person's Google sign-in is then refused.
On a server that people outside the team can reach, sign-up is best turned off.
To leave new accounts to admins, who add them in **Users**, sign-up is turned off with `PASSWORD_SIGNUP_ENABLED=false` in `deploy/compose/.env`, applied with `docker compose -f deploy/compose/compose.yaml up -d`.
The **Sign up** link then disappears, and accounts that already exist keep signing in.

## Runs

The server hands each benchmark Run to a runner Job on Kubernetes.
Setting `STUDIO_RUNS=k3s` adds a single-node [k3s](https://k3s.io) cluster to the install for that:

| Service | What it does |
|---|---|
| `k3s` | A k3s server (`rancher/k3s:v1.34.1-k3s1`) that runs the runner Jobs and their task pods. Keeps its state in the `k3s-data` and `k3s-kubelet` volumes. |
| `runner-image` | Builds the runner image `agent-studio-runner:local` from `harbor/Dockerfile` without gcloud, then exits. |
| `runs-init` | On every `up`: loads the runner image into k3s, creates the namespace `agent-studio-runs` with the runner's ServiceAccount, Role and results claim, creates the server's ServiceAccount `agent-studio-server` and its Role, starts the task image builder and registry unless `STUDIO_TASK_BUILDS=off` (see [Task images](#task-images)), and writes a kubeconfig with that account's token for the server. Then exits. |

The server starts after `runs-init` succeeds.
Runners write results and spans to the `runs` volume, which k3s and the server both mount at `/var/lib/agent-studio/runs`.
The settings the server gets for this are in [`runs/k3s.env`](runs/k3s.env), and those of the task image builder in [`runs/task-builds-on.env`](runs/task-builds-on.env); they are part of the install, not values to change.

### Before turning it on

- The `k3s` container runs privileged, because k3s runs containerd and the kubelet inside it.
  `runs-init` mounts the Docker socket (`/var/run/docker.sock`, or `DOCKER_SOCKET` in `deploy/compose/.env`) to load the runner image into k3s.
  Both give full control of the Docker engine and the machine. Runs should be turned on only where that is acceptable.
- The server connects to k3s with its own ServiceAccount, which may only create, read and delete Jobs, list pods, read pod logs and manage Secrets in `agent-studio-runs`.
  A Job can still run a privileged pod, which tasks with `environment/docker-compose.yaml` need, so someone who takes over the server process can start one on the `k3s` node and, through the privileged `k3s` container, take control of the machine.
- k3s pulls each task's image from its public registry, such as Docker Hub, so the machine needs internet access.
  A task without a declared image is built on this machine instead (see [Task images](#task-images)). The task and cluster conditions are in [Running on Kubernetes without GKE](../../harbor/README.md#running-on-kubernetes-without-gke).
- The task image builder runs privileged in k3s, and neither it nor the registry asks for credentials. `STUDIO_TASK_BUILDS=off` leaves both out (see [Task images](#task-images)).
  Network policies let only runner pods, the builder and k3s itself reach them, so a task cannot build images or replace a cached one.
  The steps of a Dockerfile being built reach the internet and cluster DNS, but a firewall in the builder's pod keeps them off the registry, the builder and every other pod and service in k3s.
- Each runner Job requests 2 GiB of memory and 4 GiB of ephemeral storage, and its task pods need more on top.
  On Docker Desktop, the Docker VM needs enough memory and disk for the Runs started at once.
- Tested on linux/amd64 (Docker Engine on Ubuntu) and linux/arm64 (Docker Desktop on macOS).
  The runner image is built for the machine's own CPU architecture, and task images must exist for it too.

### Turn it on

1. Add to `deploy/compose/.env`:

   ```sh
   STUDIO_RUNS=k3s
   ```

2. Start or update the install:

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```

   The first run also builds the runner image, which takes several minutes.
   Every `up` loads the runner image into k3s again, which takes a little while.

3. Check that `k3s` and `server` are `healthy`, and that `runner-image` and `runs-init` exited with code 0:

   ```sh
   docker compose -f deploy/compose/compose.yaml ps -a
   ```

Run `kubectl` against the cluster inside the `k3s` container:

```sh
docker compose -f deploy/compose/compose.yaml exec k3s kubectl -n agent-studio-runs get jobs,pods
```

### Task images

A task that declares `[environment] docker_image` runs that image.
A task that declares none is built from its `environment/Dockerfile` the first time a Run needs it, for this machine's CPU architecture.
The image is kept in a registry inside k3s and tagged with a hash of the task's `environment/` folder, so later Runs, and other tasks with the same environment, use it without building again.
A task with neither fails before it starts, and the Run shows why.
A task that declares no image and starts from `environment/docker-compose.yaml` is not built either, and cannot run on this install.
Studio knows the registry.json datasets with such tasks, and a Run that picks those tasks is refused when it is submitted.
cooperbench, kumo, ml-dev-bench and swe-lancer-diamond have only such tasks: they are shown as not runnable in an admin's dataset list and left out of other users' lists.
The featurebench datasets and seta-env have some: they are listed as partly runnable, with how many tasks cannot run.
Such a task in any other dataset is refused like any task without a declared image while builds are off, and otherwise fails when the Run starts.

The first Run of such a dataset waits for the build, for up to the task's own `build_timeout_sec`.
The builder and the registry are the `buildkitd` and `task-image-registry` Deployments in `agent-studio-runs`.
They keep their data in the `task-images` volume: each image once in the registry, plus the builder's cache. k3s also keeps the copies it pulled in `k3s-data`.
For example, lawbench's image took 9 minutes to build and used 3.5 GB in the registry, 11 GB of builder cache and 3.75 GB in k3s.

To see how much it holds, and to clear it (the next Run of each dataset builds again):

```sh
docker system df -v | grep task-images
docker compose -f deploy/compose/compose.yaml down
docker volume rm agent-studio_task-images
docker compose -f deploy/compose/compose.yaml up -d
```

Builds are on whenever Runs are. To turn them off, set `STUDIO_TASK_BUILDS=off` in `deploy/compose/.env` and run `docker compose -f deploy/compose/compose.yaml up -d`.
`runs-init` then removes the builder and the registry from k3s, and a task without a declared image is refused before it starts. The `task-images` volume stays until you remove it as above.

### Runner output

The **Raw log** on a Run's page shows a running Run's runner output: until the runner writes `job.log` to the results, it reads the last 200 lines of the runner pod's log in k3s, and reads them again every 10 seconds.
It also shows why the runner pod has not started: for example `ErrImagePull` when the runner image cannot be pulled, or `Unschedulable` when k3s cannot place the pod.
A Run whose runner pod has not started stays `queued`, and the note at the top of its page shows that reason without opening the **Raw log**.
The server does not end such a Run: once the cause is fixed, for example the runner image is loaded into k3s, the pod starts and so does the Run.
**Stop** on the Run's page ends it instead.
When Harbor ends and the runner writes `job.log`, the **Raw log** shows that whole file instead.
A finished Run's **Raw log** also shows the runner's own output under `runner-output.log`: the `[harbor-runner ...]` and `runner_timing` lines the runner printed before its final upload, which `job.log` does not hold.
The runner writes it to the results with the other results, so it stays after the Job's pod is gone, and it is there too when Harbor ended without writing `job.log`.

A runner can also end before it writes anything: for example when it cannot write to the results, which it checks before it starts Harbor, or when its container cannot start at all, as with a runner image that has no `/entrypoint.sh`.
When the server ends such a Run as `failed`, it saves in its database the last 200 lines of the runner pod's log (at most their last 65,536 characters) and the reason the pod's container ended.
The **Raw log** shows them, and **Why failed** shows that the runner ended without leaving results and why, after the Job and its pod are gone too.
The server keeps them only while the pod still exists and it can read the pod; a read that fails is tried again until about five minutes after the runner Job ended.
A Run whose Job was deleted before the server ended it, or whose runner pod the server could not read in that time, has nothing to show.

For more than those last 200 lines, of a running Run or of one that failed, or when the **Raw log** of a failed Run has nothing, the runner's output can be read from k3s while the Job exists.
The Job is named after the Run's id:

```sh
docker compose -f deploy/compose/compose.yaml exec k3s kubectl -n agent-studio-runs logs job/<run id>
```

This works while the Job's pod exists. k3s keeps pod logs in memory, so they are gone after `docker compose down`.

### Stop, upgrade and turn it off

- `docker compose -f deploy/compose/compose.yaml down` keeps the `runs`, `k3s-data`, `k3s-kubelet`, `kubeconfig` and `task-images` volumes.
  The next `up` loads the runner image and creates the objects in k3s again, and the results of earlier Runs stay readable.
- `docker compose -f deploy/compose/compose.yaml up -d --build`, as in [Upgrade](#upgrade), rebuilds the runner image too, and `runs-init` loads it into k3s, so new Runs use the new runner.
- To turn Runs off, remove `STUDIO_RUNS` from `deploy/compose/.env` and run `docker compose -f deploy/compose/compose.yaml up -d --remove-orphans`.
  The volumes stay.
- The [uninstall script](#uninstall) removes the `k3s` container with the others and lists these volumes as left in place. `--delete-data` deletes them too, and with them the results of every Run.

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
   If the **Raw log** has nothing, or more than its last 200 lines are needed, read the runner's output from k3s while its Job exists, as in [Runner output](#runner-output):

   ```sh
   docker compose -f deploy/compose/compose.yaml exec k3s kubectl -n agent-studio-runs logs job/<run id>
   ```

The task's image, `alexgshaw/fix-git:20251031`, is published for `linux/amd64` only.
On an arm64 machine the task pod runs only where the node can emulate amd64, as Docker Desktop on Apple silicon does.
On an arm64 Linux node without amd64 emulation the task pod does not start.

## Verify the install

`scripts/verify-install.py` goes through what a user does on the install and prints one line per step: `PASS <step>`, `FAIL <step>` or `SKIP <step>`.
The steps are the first admin's sign-in, the dataset list, a test account's sign-in, password change and admin password reset, Agent registration, then a Run of one task to its end, its score, its Trace, a Fork of it and a Compare of the two.
It needs Python 3 and the address of the install, and takes the first admin's email and password from the environment.
Run it from the repository root:

```sh
STUDIO_URL=http://localhost:8000 \
STUDIO_ADMIN_EMAIL='<INITIAL_ADMIN_EMAIL>' STUDIO_ADMIN_PASSWORD='<the admin password>' \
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

## Settings

Docker Compose reads `deploy/compose/.env` because it sits next to `compose.yaml`.
A variable set in the shell wins over the file.
See [`.env.example`](.env.example) for every value.

A changed value takes effect after `docker compose -f deploy/compose/compose.yaml up -d`.

## Grading with a model

Datasets whose verifier asks a model for the score, such as simpleqa, bixbench and scale-ai/swe-atlas-qna, call it with `VERIFIER_API_KEY` at `VERIFIER_BASE_URL` (an OpenAI-compatible endpoint, up to `/v1`).
Without either, a Run of such a dataset is refused with `no_studio_verifier_key`.
`VERIFIER_MODEL` is the judge model a Run uses when it names none; without both, the Run is refused with `no_studio_verifier_model`.
Write `VERIFIER_MODEL` as `<label>/<model name as the endpoint expects it>`: the server drops the label before the first slash, so `openai/gpt-4o-mini` is sent as `gpt-4o-mini`, and a gateway model named `team/model-x` is set as `gateway/team/model-x`. A judge model a Run picks from the list is sent unchanged.
Set them in `deploy/compose/.env` (see [`.env.example`](.env.example)) and run `docker compose -f deploy/compose/compose.yaml up -d`.
A Run passes the key to its verifier only, never to the agent under evaluation.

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
If the token can read private repositories and `ALLOWED_EMAIL_DOMAIN` is empty, every Google account can sign in and read them.
To prevent it, `ALLOWED_EMAIL_DOMAIN` is set to the organization's Google Workspace domain, or the server gets a token that reads only repositories everyone who signs in may see.
The same setting limits password sign-up to addresses at that domain, but sign-up does not confirm that the person owns the address, so anyone who reaches the server can still sign up as a member.
On a server whose token reads private repositories, sign-up is best turned off with `PASSWORD_SIGNUP_ENABLED=false`.

### Create a read-only token

Create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) with the least access the server needs.
The server only reads; a token with write access could change the repositories if it leaked.

- Public repositories only: set "Repository access" to "Public repositories". The token needs no permission.
- Private repositories: choose "Only select repositories", select the repositories the agents live in, and set the "Contents" repository permission to "Read-only". GitHub adds "Metadata: Read-only" by itself.
  For repositories of an organization, choose the organization as the resource owner; the organization may have to approve the token.

The token needs no other permission.

Put the token in `deploy/compose/.env`:

```sh
GITHUB_TOKEN=github_pat_...
```

Only the `server` service gets it.
The token is optional: without it the server starts and reads public repositories within the limit above.

A `GITHUB_TOKEN` set in the shell that runs `docker compose` wins over the file and reaches the server, even when `deploy/compose/.env` has none.
GitHub Codespaces, CI jobs and some `gh` setups set one, often with write access to the user's repositories.
Run `unset GITHUB_TOKEN` in that shell first, and check which token the server gets:

```sh
docker compose -f deploy/compose/compose.yaml config | grep GITHUB_TOKEN
```

### Replace or remove the token

Fine-grained tokens expire; GitHub emails the owner before that.
When the token expires or is revoked, GitHub rejects every request the server makes with it, for public repositories too.
Branch lists in **Add agent**, commit lists and agent files then fail with HTTP 502 `Could not connect to GitHub. Try again in a moment.` on every try, not only for an hour.

To replace it, create a new token, put it in `deploy/compose/.env` and apply it:

```sh
docker compose -f deploy/compose/compose.yaml up -d
```

Compose recreates the `server` container, which reads the new token when it starts.
The old token should then be revoked.
To remove the token, delete the `GITHUB_TOKEN` line, unset `GITHUB_TOKEN` in the shell, and run the same command.

## Keys

The server needs two keys:

- `SESSION_SECRET` signs the session cookie. If it changes, everyone is signed out.
- `ENCRYPTION_KEY` encrypts the API keys people store. If it changes, the stored API keys can no longer be decrypted.

If they are not set, the `keys` service generates them on the first `up` and stores them in the `keys` volume.
Every later `up`, including after `docker compose down`, reuses the stored keys.
Deleting the install's data deletes them together with the database; see [Uninstall](#uninstall).

To move an existing install here, set `SESSION_SECRET` and `ENCRYPTION_KEY` in `deploy/compose/.env` to the values the old install used.
A value set in `deploy/compose/.env` or the shell always wins over the stored key.
If the volume has no key yet, the `keys` service stores that value, so it is kept even if it is later removed from the file.
If the volume already has keys, for example because `up` ran before they were set, the values in the file win but are not stored.
They must then stay in `deploy/compose/.env` for good: removing them switches the server back to the stored keys, which signs everyone out and leaves the API keys stored under the file's keys unreadable.

The `keys` service refuses to store a value the server would not accept (`SESSION_SECRET` shorter than 32 characters, `ENCRYPTION_KEY` that is not a Fernet key) and exits with an error instead.
A key that contains `$` goes in single quotes in `deploy/compose/.env`, for example `SESSION_SECRET='abc$def'`; Compose expands `$` in unquoted values.

To back up the keys the server uses:

```sh
docker compose -f deploy/compose/compose.yaml exec server studio-env sh -c 'printf "SESSION_SECRET=%s\nENCRYPTION_KEY=%s\n" "$SESSION_SECRET" "$ENCRYPTION_KEY"'
```

The server's settings also read the stored keys from `/app/.env`, which the server's entrypoint links to the `keys` volume, so commands run with `docker compose exec server` find them.
A key set in `deploy/compose/.env` or the shell goes in that file only if it consists of letters, digits and `._~+/=-`; otherwise `keys` says so in its log, and commands run with `docker compose exec` need the `studio-env` prefix shown above, which adds the stored keys to the command's environment.

The backup command's output must be kept somewhere safe. Anyone who has it can sign session cookies and decrypt the stored API keys.

## External Postgres

Set `DATABASE_URL` in `deploy/compose/.env` to use an existing Postgres instead of the bundled one:

```sh
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST:5432/DATABASE
```

- The URL must use the `postgresql+asyncpg://` scheme. The server and the migrations use the asyncpg driver only.
- Special characters in the user name and password must be percent-encoded, for example `@` as `%40`. A value that contains `$` goes in single quotes.
- The host must be reachable from the containers. `localhost` is the container itself, not the host machine; on Docker Desktop, a database on the host machine is reached at `host.docker.internal`.
- The user needs permission to create tables in the database.

The `postgres` container does not start, and `migrate` creates the schema in the external database.
Postgres 17 is the tested major version.

## Check the install

The schema version, which shows the head revision after a successful install:

```sh
docker compose -f deploy/compose/compose.yaml exec server alembic -c /app/backend/alembic.ini current
```

The logs of a service, for example when `migrate` or `server` fails:

```sh
docker compose -f deploy/compose/compose.yaml logs migrate server
```

## Upgrade

Pull the new version of the repository, then rebuild and restart:

```sh
docker compose -f deploy/compose/compose.yaml up -d --build
```

`migrate` applies new migrations before the new server starts.
With [Runs](#runs) on, it also rebuilds the runner image, which k3s then uses for new Runs.

`/healthz` reports the release as `version` and the commit the image was built from as `commit`.
Compose does not read the commit from Git, so `commit` shows `unknown` unless it is passed when building:

```sh
GIT_SHA=$(git rev-parse --short HEAD) docker compose -f deploy/compose/compose.yaml up -d --build
```

## Stop

```sh
docker compose -f deploy/compose/compose.yaml down
```

This keeps the `keys` and `postgres-data` volumes, so the next `up` starts with the same data and keys.
With [Runs](#runs) on, it also keeps the results of the Runs and the k3s cluster's state.

## Uninstall

Run the uninstall script from the repository root:

```sh
sh deploy/compose/uninstall.sh
```

It removes the containers and the network of the Compose project, including a bundled Postgres left running after `DATABASE_URL` was set.
With [Runs](#runs) on, that includes the k3s container, and every Run in it stops with it.
It touches only that project: other Compose projects on the same Docker engine keep running.
An install made with `-p` or `--env-file` needs the same `--project-name` or `--env-file` passed to the script.

These stay, so that the next `up` finds the data and can read it:

| Left in place | Name for the default project `agent-studio` | What it holds |
|---|---|---|
| Volume | `agent-studio_keys` | `SESSION_SECRET` and `ENCRYPTION_KEY` |
| Volume | `agent-studio_postgres-data` | The bundled database's data. Absent with an external database. |
| Volume | `agent-studio_runs` | The Runs' results and spans. Present only with [Runs](#runs) on, like the four below. |
| Volume | `agent-studio_k3s-data` | The k3s cluster's state and the task images it pulled |
| Volume | `agent-studio_k3s-kubelet` | The k3s kubelet's state |
| Volume | `agent-studio_kubeconfig` | The kubeconfig the server reaches k3s with |
| Volume | `agent-studio_task-images` | The task images built from Dockerfiles and their build cache |
| Image | `agent-studio-server:local` | The server image, under the tag `compose.yaml` builds it with. Every project of this file uses the same tag, so the script lists the image whenever the tag exists. |
| Image | `agent-studio-runner:local` | The runner image, under the tag `compose.yaml` builds it with when Runs are on. The script lists it whenever the tag exists, like the server image. |

The script ends by printing what is left and the commands that delete it.
Running the script again prints the same list.

To delete the data as well, add `--delete-data`:

```sh
sh deploy/compose/uninstall.sh --delete-data
```

It deletes the `keys` and `postgres-data` volumes together, and with [Runs](#runs) on, the volumes that hold the Runs' results and the k3s cluster.
Deleting only one of them breaks the install: a database without its keys cannot decrypt the stored API keys, and keys without their database protect nothing.
The Runs' results go with the database too, because results whose database is gone belong to no Run.
The script leaves the images, and the `postgres:17` image Docker pulled, for other projects that use them; `docker image rm` removes them once nothing uses them.

With an external database (`DATABASE_URL`), the script never connects to it, with or without `--delete-data`, and lists it as left in place.
`--delete-data` then deletes the `keys` volume, and the `postgres-data` volume if one is left from before `DATABASE_URL` was set.
The script reads the database the install uses from its containers. When none is left, for example after `docker compose down`, it reads `deploy/compose/.env` and the shell, so the script needs the same `DATABASE_URL` the install used.
The values encrypted with its `ENCRYPTION_KEY`, such as the API keys users stored, stay in the external database and can no longer be decrypted, and the script says so.
A later install on the same database generates new keys, so users sign in again and enter their API keys again.
Agent Studio's tables in the external database, if no longer needed, have to be dropped by hand.
