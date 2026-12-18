# Architecture overview

Agent Studio is a web server with a PostgreSQL database.
It hands each benchmark Run to a runner Job on Kubernetes. The runner runs the agent on every task with [Harbor](https://github.com/harbor-framework/harbor), scores each trial, and writes the results and the agent's spans to storage.
The server reads them back from that storage for the Run's page and its Trace.

This page shows how the pieces connect and what happens during one Run.

## Components

```mermaid
flowchart LR
  browser["Browser<br/>web interface"]
  server["Server<br/>/api, /docs,<br/>Run status sync"]
  db[("PostgreSQL")]

  subgraph cluster["Kubernetes"]
    runner["Runner Job<br/>Harbor,<br/>progress plugin"]
    tasks["Task pods<br/>one per trial"]
  end

  storage[("Result storage<br/>gs:// or file://")]
  github["GitHub<br/>agent repos,<br/>datasets"]
  models["Model<br/>providers"]

  browser -->|"HTTP"| server
  server --> db
  server -->|"creates the Job<br/>and its Secret,<br/>reads its status"| runner
  runner -->|"creates and<br/>runs commands in"| tasks
  runner -->|"results, progress, spans"| storage
  server -->|"reads results and spans"| storage
  runner -->|"agent code, task files"| github
  server -->|"branches, commits,<br/>dataset registry"| github
  runner -->|"the agent's model calls"| models
  tasks -.->|"or from the task pod,<br/>for some agents"| models
  server -->|"checks keys,<br/>reads model information"| models
```

The server checks the sign-in on every API request that needs a signed-in user; [Sign-in](auth.md#how-a-request-is-authenticated) lists the order.

| Component | What it does |
|---|---|
| Web interface | The React app. The server image serves it; in development the Vite dev server does and sends `/api` to the server. |
| Server | The FastAPI app that serves the API and starts Runs. |
| Run status sync | A loop the server starts when it has the Run settings. Every 60 seconds it brings unfinished Runs up to date from the cluster and the result storage; a second loop copies the results of fork Runs to their forks. |
| PostgreSQL | Users, Agents, Experiments, task sets, API keys, and for each Run its status, score and cost and each trial's reward and token counts once they are known. `make dev` uses SQLite. |
| Runner Job | One Kubernetes Job per Run. It runs Harbor, which fetches the agent's code and the tasks' files, runs the agent on each task and scores each trial with the task's tests. |
| Task pods | One pod per trial, created by Harbor from the task's image. |
| Result storage | Each Run's result files, such as the trials' logs and `result.json`, and the agents' spans, under `HARBOR_RESULTS_URI` and `AGENT_TRACE_URI` in [Configuration](../configuration.md#runs). |
| Fork engine | Replays a finished trial up to a chosen step and runs the agent again. It runs in the runner, and the server uses it to check a fork before it starts one. |

## Folders

Each folder's README lists what is inside; these are the places to start reading.

| Folder | Component | Start here |
|---|---|---|
| [`backend/`](../../backend/README.md) | Server, Run status sync, database schema | `src/studio/main.py` starts the app and its loops. |
| [`frontend/`](../../frontend/README.md) | Web interface | `src/app/` holds the router and the list of screens. |
| [`harbor/`](../../harbor/README.md) | Runner image | `entrypoint.sh` starts Harbor and stores the results, and `plugins/progress.py` publishes progress and spans while a Run goes. |
| [`backend/src/studio/fork/`](../../backend/src/studio/fork/README.md) | Fork engine | `replay.py` replays a trial. The server's fork API is `src/studio/api/rollouts.py` in `backend/`. |
| [`deploy/`](../../deploy/README.md) | Installs | Docker Compose and the Helm chart. |

The `Dockerfile` at the repository root builds the server image with the web interface and `backend/` in it.

## How a Run goes

1. **Submit.** **Add runs** sends `POST /api/runs/batch`, even for one Run. `POST /api/runs` starts a single Run through the API. Both are in `backend/src/studio/api/runs.py`.
2. **Check.** `start_run_batch` and `start_run` in `backend/src/studio/services/runs.py` resolve the Agent and the tasks, look up the submitter's API key for the model's provider, and check that enough trial slots are free for the Run's concurrent trials plus its runner.
3. **Start the Job.** `start` in `backend/src/studio/services/bench.py` creates a Secret with the Run's model keys, then a Job named after the Run ID, such as `run-20261215-054739-dd7f8d`.
   The Job runs the runner image (`HARBOR_JOB_IMAGE`) with this command, and gets the Harbor job configuration in the environment variable `HARBOR_JOB_CONFIG`:

   ```sh
   /entrypoint.sh harbor run -c /workspace/job.yaml -y --jobs-dir /workspace/jobs \
     --plugin plugins.progress:ProgressPlugin
   ```

4. **Record.** Only after the Job exists does the server write the Run's row, with status `queued` and the Run's place in the result storage.
   If the row cannot be written, the server tries to delete the Job and its Secret; **Add runs** does this for a failed commit too.
   A failed commit through `POST /api/runs`, or a failure to delete the Job, can still leave a Job running without a Run.
5. **Run the trials.** `harbor/entrypoint.sh` writes the job configuration to `/workspace/job.yaml` and starts Harbor.
   Harbor creates a task pod for each trial, runs the agent on it, then runs the task's tests to score the trial.
6. **Publish progress.** While Harbor runs, the progress plugin (`harbor/plugins/progress.py`) writes `progress.json` and each finished trial's directory under the Run's results.
   The agent's spans go under `AGENT_TRACE_URI`: agents that write their own spans put them there, and for the others the plugin turns the trial's output into span lines (`harbor/spans.py`).
7. **Store the results.** When Harbor exits, the entrypoint copies `/workspace/jobs` to the Run's results.
   On SIGTERM, for example when the Run is stopped, it copies what is there without waiting for Harbor.
8. **Settle the status.** The status sync asks the cluster for the Job's state: a running Job makes the Run `running`.
   A failed Job makes the Run `failed`.
   Once the Job has succeeded or is gone, the server reads `jobs/<run id>/result.json` from the Run's results and writes the Run's status (`completed` or `failed`), score, token counts, cost and per-trial results to its row.
   When `result.json` is missing, the Run becomes `failed` once the Job is gone too. A finished Job becomes due for deletion one hour after it ends.
   When the cluster cannot be asked, or `result.json` cannot be read or parsed, the Run keeps its status, and the next sync tries again.
   `completed` means the Run went to the end, not that the agent passed; the score says that.
   **Stop** on the Run's page deletes the Job and marks the Run `stopped`.
9. **Read the results.** The Run's page reads the row and the files under the Run's results.
   A trial's **Trace** (`GET /api/runs/{id}/trace`) finds the trial's trace ID in the Run's results and reads that trace's span files under `AGENT_TRACE_URI`.

A Run's results look like this in the result storage.
With `ENV=local` or `ENV=demo` there is one more folder, named after `ENV`, before the Run ID.

```
<HARBOR_RESULTS_URI>/<run id>/jobs/
  runner-output.log            # the runner's own output, with HARBOR_ENVIRONMENT=kubernetes
  <run id>/
    result.json                # Harbor's result for the whole Run
    progress.json              # published by the progress plugin while the Run goes
    job.log
    <task>__<trial id>/
      result.json              # one trial's result
      trial.log
      agent/  verifier/  artifacts/
```

A fork is a Run too: the server starts a single-task Run whose agent replays the original trial up to the chosen step and continues from there (`backend/src/studio/services/rollouts.py`, `harbor/agents/fork_agent.py`).
