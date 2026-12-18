<!-- Banner: add the Agent Studio banner image here once v0.1.0 ships. -->

<div align="center">
  <h1>Agent Studio</h1>
  <p>
    <strong>English</strong> | <a href="README.ko.md">한국어</a>
  </p>
  <p>
    <a href="#self-hosting"><strong>Self-host</strong></a> ·
    <a href="#documentation"><strong>Docs</strong></a> ·
    <a href="https://github.com/a2sys-ai/agent-studio/issues/new?template=bug_report.yml"><strong>Report a bug</strong></a> ·
    <a href="https://github.com/a2sys-ai/agent-studio/issues/new?template=feature_request.yml"><strong>Request a feature</strong></a>
  </p>
</div>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-blue.svg"></a>
  <a href="https://github.com/a2sys-ai/agent-studio/actions/workflows/ci.yaml"><img alt="CI" src="https://github.com/a2sys-ai/agent-studio/actions/workflows/ci.yaml/badge.svg?branch=main"></a>
  <a href="CONTRIBUTING.md#developer-certificate-of-origin-dco"><img alt="Contributions: DCO" src="https://img.shields.io/badge/contributions-DCO-green.svg"></a>
</p>

Agents now write code, run experiments and operate systems for hours at a time. Making them better is demanding work: trusting a single change can take hundreds of trials and thousands of recorded steps.<br>
Agent Studio is built to bear that weight and, over time, hand more of the workload to the agents themselves. It runs any commit on benchmarks, separates a real gain from repeat-to-repeat noise, and reruns a failed trial from the exact step where it went wrong, so every failure becomes something to test, fix and learn from.<br>
Agent Studio is the foundation of a larger loop that starts in an agent's traces and reaches all the way down to the infrastructure the agents run on, aimed at agents to finish more tasks, faster and for less.

> [!NOTE]
> Agent Studio is at an early stage, and v0.1.0 is its first open source release.
> Features and settings may change between releases.

<p align="center">
  <img src="docs/images/demo.gif" alt="Starting a Run from Sample experiment with Add runs, then reading its result and Trace" width="960">
</p>

## Why Agent Studio?

Improving an agent is iterative work, and Agent Studio is built to make experiments cheap to set up and easy to trust.
A single experiment holds a whole matrix of agents, commits, models and tasksets, any trial can be replayed up to a chosen step and branched from there, and every model call and tool call is kept in its trace.
Together, these turn improving an agent into a loop:
 
1. **Evaluate:** each commit runs on the same benchmarks, showing whether a change helped or the score just moved by chance.
2. **Trace:** a failed trial is followed step by step to where it went wrong, and what the trace reveals becomes a hint: an added instruction, a different tool result, another model.
3. **Optimize:** reruns at exact desired points in time, instead of a full benchmark, shows whether the hint fixes the failure, and what works carries into the next build.
 
Every turn of the loop starts with building the agent and ends with knowing exactly what to build next.
Improvement does not stop at the agent: what it really takes to finish a task, in time and in money, must comprehensively consider the serving and infrastructure beneath it. The research behind Agent Studio connects the full loop.
Each release aims to close more of the loop, achieving faster and better agents.

## Core features

- Benchmark runs: run agents on a taskset an Admin builds from the tasks of a benchmark dataset, and get a scored result for every task.
- Agents: pick an agent runtime built into Agent Studio, or, with the `pi`, `openhands-sdk` and `acp` runtimes, add an agent from a branch of a GitHub repository and run any commit of it.
- Scoring: score each trial with the task's tests, or with an LLM judge where tests are not enough.
- Experiments: group the agents and runs for one evaluation goal, and see each run's score, cost and per-task results.
- Comparison: compare runs on the same taskset to see which tasks a change fixed or broke, and whether the difference is real or just repeat-to-repeat noise.
- Trace analysis: follow every model call and tool call of a trial, step by step, to find where and why the agent went wrong.
- Fork: continue a finished trial from a chosen step with one change, such as a different tool result, an added instruction or another model, to check whether that change fixes it.
 
> [!NOTE]
> Later releases go deeper into trace analysis, agent run management and more.

<table>
  <tr><th width="50%">Experiments</th><th width="50%">Run</th></tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/experiments.png" alt="Experiments list with Sample experiment" width="480"></td>
    <td width="50%" valign="top"><img src="docs/images/run-result.png" alt="Run with score, cost and per-task status" width="480"></td>
  </tr>
  <tr><th width="50%">Trace</th><th width="50%">Compare</th></tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/trace.png" alt="Trace of a task, with steps and their LLM and tool calls" width="480"></td>
    <td width="50%" valign="top"><img src="docs/images/compare.png" alt="Two runs compared on the same taskset" width="480"></td>
  </tr>
</table>

## Self-hosting

Agent Studio is self-hosted, with two installation methods:

- [Docker Compose](deploy/compose/README.md): run it on one machine to try it out.
- Kubernetes (Helm): install it on a kind or k3s cluster with the [Helm chart](deploy/helm/agent-studio/README.md).

## Quickstart

The quickstart guide focuses on the Docker Compose method. 
Git and Docker with Docker Compose v2.24.0 or later need to be installed before starting installation.

1. Get the code:

   ```sh
   git clone https://github.com/a2sys-ai/agent-studio.git agent-studio
   cd agent-studio
   ```

2. Create the settings file:

   ```sh
   cp deploy/compose/.env.example deploy/compose/.env
   ```
   then set `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD` in the newly created .env file for the first admin.
   The password needs to be at least 12 characters in length.
   Set `GITHUB_TOKEN` there too, to a [read-only GitHub token](deploy/compose/README.md#github-token): without one GitHub allows the server 60 requests an hour, and the task definitions and branch lists it reads from GitHub stop loading once they are used up.

3. Start Agent Studio: 

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```
   The first start builds the server image, which takes a few minutes.

4. Open http://localhost:8000 and sign in with the email and password from step 2.
   If the page does not load yet, wait a few seconds while the server starts.

## First benchmark run

Runs execute on a single-node k3s cluster that comes with the Compose install and is off by default.
The k3s container runs privileged, refer to [Runs](deploy/compose/README.md#runs) before turning it on.

1. Open `deploy/compose/.env`, the settings file created in Quickstart step 2, and add this line:

   ```sh
   STUDIO_RUNS=k3s
   ```

   Restart Agent Studio:

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```
   The first start after Runs is turned on also builds the runner image, which takes several minutes.

2. Open **Settings** from the user menu at the top right, and add an API key for the model provider under **API Keys**.
   See [API Keys](docs/guide/en/12-user-settings.md#api-keys) in the user guide for the providers and fields.
3. Open **Experiments**, then **Sample experiment**, which the server created with the first admin.
   Choose **Add runs**, check that the agent `sample-terminus-2` and the taskset `sample-fix-git` are picked, add a model of that provider and choose **Start**.
   The sample task's image is published for `linux/amd64` only, so on an arm64 machine it needs amd64 emulation, as Docker Desktop on Apple silicon has.
4. When the Run is `completed`, open it to read its score and the result of each task.
   Open a task and choose **Trace** to follow the agent step by step.
   Add a second Run, for example with another model, and the experiment's **Compare** tab puts the two side by side.


For upgrades, uninstalling, and other settings refer to [deploy/compose/README.md](deploy/compose/README.md).
To install on Kubernetes, use the [Helm chart](deploy/helm/agent-studio/README.md).

## Repository structure

| Folder | Role |
|---|---|
| [`backend/`](backend/README.md) | API server and database schema |
| [`deploy/`](deploy/README.md) | Installs the server and its database: [Docker Compose](deploy/compose/README.md) on one machine, [Helm chart](deploy/helm/agent-studio/README.md) on Kubernetes |
| [`frontend/`](frontend/README.md) | Web interface |
| [`harbor/`](harbor/README.md) | Runner image that runs an agent on benchmark tasks with [Harbor](https://github.com/harbor-framework/harbor) and records each trial |

## Open source edition

This repository is the open source edition of Agent Studio.
It is free to use under the Apache License 2.0 and has its own version numbers, starting at v0.1.0.

## Documentation

- User guide ([English](docs/guide/en/), [Korean](docs/guide/ko/)): how to use the console, from the first API key to reading results. The app shows the same pages under User guide.
- [Configuration](docs/configuration.md): every server setting, with its environment variable, Helm value and default. To let API keys use a model server on a private network, such as Ollama or a LiteLLM gateway, see `ALLOWED_PRIVATE_LLM_HOSTS` there.
- [Third-party licenses](docs/third-party-licenses.md): the license of every package the server image is built from.
- [Contributing](CONTRIBUTING.md): development setup and the `make` targets for lint, tests and running locally.

## Support

- Report a bug or request a feature through [GitHub Issues](https://github.com/a2sys-ai/agent-studio/issues/new/choose).
- Report a vulnerability privately, as described in [Security](#security).

Questions go to GitHub Issues. While the project is at this early stage, responses may be slow.

## Contributing

Contributions are welcome:
 
- Bug reports and feature suggestions in [Issues](https://github.com/a2sys-ai/agent-studio/issues).
- Pull requests. [CONTRIBUTING.md](CONTRIBUTING.md) describes how to prepare one.
 
While the project is at this early stage, with other parts of Agent Studio still being brought into the open source edition, responses to issues and pull requests may be slow.
 
Every commit needs a Developer Certificate of Origin (DCO) sign-off (`git commit -s`). There is no CLA.
Maintainers apply an accepted pull request upstream, and the change is included in a future release.
The original pull request is then closed, so it shows as "closed" rather than "merged".
 
Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

"Harbor" in this repository means [harbor-framework/harbor](https://github.com/harbor-framework/harbor), a framework for evaluating agents.
It is not the CNCF Harbor container registry.

## Security

Vulnerabilities must not be reported in public issues.
They are reported through the [private vulnerability reporting form](https://github.com/a2sys-ai/agent-studio/security/advisories/new).
[SECURITY.md](SECURITY.md) lists the supported versions, the response process and the scope.

---

<p align="center">Copyright © 2026 <a href="https://a2sys.ai">a2sys</a></p>
