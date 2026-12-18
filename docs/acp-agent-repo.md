# ACP agent repositories

The `acp` runtime runs your own agent, kept in a GitHub repository, on benchmark tasks.
The agent speaks the [Agent Client Protocol](https://agentclientprotocol.com) (ACP) over standard input and output, and Agent Studio runs it the same way an editor would: it starts the agent, opens a session in the task's working directory, sends the task as one prompt and records what the agent reports back.

This page is the contract between your repository and the runner.
The adapter that implements it is [`harbor/agents/acp_repo_agent.py`](../harbor/agents/acp_repo_agent.py), and [`harbor/agents/acp_repo_samples/shell-agent`](../harbor/agents/acp_repo_samples/shell-agent) is a minimal repository that follows it.
The `openhands` and `deepseek-harness` folders next to it start the OpenHands CLI and the DeepSeek harness in their ACP modes.

## Register the agent

In an Experiment, add an Agent with the runtime `acp` and fill in:

| Field | Meaning |
|---|---|
| GitHub repo | `owner/name` of the GitHub repository. A private repository needs the server's GitHub token to have access to it. |
| Branch | The branch whose commits you pick when you start a Run. Each Run pins one commit. |
| Package Dir (optional) | Optional. The folder of the agent's Python project inside the repository, for a monorepo. Blank means the repository root. |
| Entry file | Optional. The file to run, relative to Package Dir. Blank means `main.py`. Ignored when the project declares `[project.scripts]`. |

The same fields are accepted by `POST /api/experiments/{id}/agents` with `"runtime": "acp"`.

## Repository layout

The agent is a Python project managed with [uv](https://docs.astral.sh/uv/): what `uv init` creates, plus your dependencies.

```text
pyproject.toml   # [project] with requires-python and dependencies
uv.lock          # optional; used when present
main.py          # the entry point, unless [project.scripts] says otherwise
```

- `pyproject.toml` must list the ACP library you use, for example `agent-client-protocol`.
- The project does not need to be installable. `[build-system]` is needed only if you declare `[project.scripts]`.
- Everything in the repository is uploaded, so a project in Package Dir can refer to sibling folders (`[tool.uv.sources] path = "../shared"`).
- The repository's `.git` folder is not uploaded.

## Entry point

The runner starts the agent with the project's own virtual environment, without `uv run`:

1. If `pyproject.toml` declares exactly one console script in `[project.scripts]`, that script runs.
   With several scripts, the one named after the project runs; otherwise the run fails at install.
2. Otherwise `python <Entry file>` runs, with the project's Python.

The process must speak ACP on standard input and output until the prompt ends.
It starts in the task's working directory, which is also the `cwd` of `session/new`.
Write logs to standard error, never to standard output, which carries the protocol.

## Install

For each trial, the runner:

1. clones the repository at the Run's commit and uploads it to `/opt/agent` in the task container;
2. installs Python 3.12 and uv for the ACP client;
3. runs `uv sync --project <Package Dir>` as the agent user, creating `<Package Dir>/.venv`.

`uv sync` uses the Python 3.12 installed for the ACP client when your `requires-python` allows it (a dependency group's own `requires-python` included), and otherwise downloads the Python it asks for. Your `[tool.uv]` `python-preference` and `python-downloads` settings are not used during this install.
Install runs before the task's network rules apply, so the agent can run on tasks that block the network as long as everything it needs at run time was installed by `uv sync`.
The model host stays reachable on such tasks.

## Environment variables

The agent process receives these variables:

| Variable | Value |
|---|---|
| `AGENT_MODEL` | The model id to call, without the API key's provider name: `z-ai/glm-5.2` for the Run model `openrouter/z-ai/glm-5.2`. |
| `AGENT_API_KEY` | The API key of the Run's model, from the requester's API keys. |
| `AGENT_BASE_URL` | The OpenAI-compatible base URL to call with that key, ending in `/v1`: append `/chat/completions` to it. For a key registered with an address, it is that address without a trailing `/`, plus `/v1`; the address must serve the OpenAI chat completions API there, since registering the key only checks that it lists models. For a key at the OpenAI or OpenRouter official endpoint, it is that provider's official base (`https://api.openai.com/v1`, `https://openrouter.ai/api/v1`). Missing for a key at the Anthropic official endpoint, which has no OpenAI-compatible API. |
| `AGENT_ROOT` | The project folder in the container, such as `/opt/agent`. Use it to find files shipped in the repository. |

When the task's time for the agent runs out, the agent process is stopped, along with any process it still runs through the client's terminal. The terminal starts the command without a shell, so this is the process named in `terminal/create`. Processes that one started (for example the commands under a `sh -c`) are not stopped and may keep running until the task container is removed.

The agent picks its own model settings and options in its code; the Run has no option fields for this runtime.
The ACP client does not ask the agent to switch models (`session/set_model`); read `AGENT_MODEL` instead.

## What the agent must report

Results come from the task's tests, not from the agent: the agent changes files in the working directory and ends its turn with a `PromptResponse`.

The Trace tab is built from the ACP session updates the agent sends while it works, so report them:

| ACP update | Shown as |
|---|---|
| `agent_message_chunk`, `agent_thought_chunk` | The model's reply and reasoning, one `llm` span per step |
| `tool_call`, then `tool_call_update` with `status: completed` | One `tool` span per call, named by its `kind` (its `title` when the kind is `other` or missing), with `rawInput` as its input and `rawOutput` or `content` as its output |
| `PromptResponse.usage` (`inputTokens`, `outputTokens`, `cachedReadTokens`, `cachedWriteTokens`) | Token totals of the trial, and its cost when the model has a price |

A step ends after its tool calls complete, so send each step's message before its tool calls.
Tool calls the agent runs itself must still be reported with `tool_call` updates to appear in the trace.
The Timeline places each span by the time its updates arrive, so send an update when the thing it reports happens: `tool_call` before the tool starts and the `completed` update when it returns.
A tool span runs from its first update to the one with `status: completed` or `failed`, and an `llm` span from the previous step's last update to the step's first `tool_call` (to its last update when the step calls no tool).
Commands run through the client's terminal (`terminal/create`) run in the task container.
