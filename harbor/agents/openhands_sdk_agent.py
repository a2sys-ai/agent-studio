"""Run a registered repo on the openhands-sdk runtime.

harbor 0.25.0's `OpenHandsSDK` runs its own runner with a fixed tool set and loop, so this
adapter overrides `install` and `run`. Tokens and cost are still read by upstream from
`final_metrics`; this adds only per-call tools and response ids.

job.yaml:

    agents:
      - name: agents.openhands_sdk_agent:OpenHandsSdkAgent
        model_name: openrouter/z-ai/glm-5.2
        kwargs:
          agent_source: https://github.com/<org>/<repo>.git
          agent_ref: <sha>
          entry_file: main.py
        env:
          OPENROUTER_API_KEY: ${OPENROUTER_API_KEY}

## Contract for the repo

1. Entry point. The `[project.scripts]` name if declared, else the file `entry_file` points to
   (`agent_repo.resolve_entry`), as for `deepseek-harness`.
2. Instruction. Passed as the entry point's first argument.
3. trajectory. Write the shape harbor's runner wrote at the path `TRAJECTORY_PATH` names:
   `final_metrics` gives tokens and `steps` the trace.

   ```json
   {"final_metrics": {"total_prompt_tokens": 0, "total_completion_tokens": 0,
                      "total_cached_tokens": 0, "total_cost_usd": 0.0}}
   ```

   Upstream's steps carry no token counts, so this runtime's trace has no per-call cost.

   Optional: each tool result's success in `observation.results[].extra.studio.ok`. Leave it
   empty when unknown; false marks the call as failed.

Completion log (optional). The tools sent with each call remain only in the SDK's completion log.
A repo passing `LLM_LOG_COMPLETIONS` and `LLM_LOG_COMPLETIONS_FOLDER` to `LLM(...)` gets the sent
tools, messages and response ids on Trace model calls. Names also need `agent.tool_definitions`.

Model and key names are upstream runner's (`LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`), so repos
copied from it need no change. `LLM_MODEL` keeps the provider prefix, which litellm reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, override

from harbor.agents.installed.base import with_prompt_template
from harbor.agents.installed.openhands_sdk import OpenHandsSDK, OpenHandsSDKOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trial.paths import EnvironmentPaths
from spans import (
    EXTRA_REQUEST_TOOL_FORMAT,
    EXTRA_REQUEST_TOOLS,
    REQUEST_TOOL_FORMAT_NATIVE,
    REQUEST_TOOL_FORMAT_TEXT,
    TRAJECTORY_FILE,
)

from agents import atif_dump
from agents.agent_repo import (
    AGENT_ENTRY,
    DEFAULT_AGENT_DIR,
    agent_root,
    materialize,
    own_command,
    record_commit,
    resolve_entry,
    run_command,
    sync_command,
    uv_command,
)
from agents.halt_on_cancel import HaltOnCancel
from agents.openhands_agent import COMPLETIONS_DIR
from studio.fork.harnesses import request_messages

# Upstream's file name, which its `populate_context_post_run` reads.
TRAJECTORY_PATH = str(EnvironmentPaths.agent_dir / OpenHandsSDK._TRAJECTORY_FILENAME)
TRAJECTORY_ENV = "TRAJECTORY_PATH"

MODEL_ENV = "LLM_MODEL"
KEY_ENV = "LLM_API_KEY"
BASE_URL_ENV = "LLM_BASE_URL"

# Names `LLM.load_from_env` reads. The folder is shared with the `openhands` adapter on purpose.
LOG_COMPLETIONS_ENV = "LLM_LOG_COMPLETIONS"
LOG_COMPLETIONS_FOLDER_ENV = "LLM_LOG_COMPLETIONS_FOLDER"
COMPLETIONS_PATH = str(EnvironmentPaths.agent_dir / COMPLETIONS_DIR)


class OpenHandsSdkOptions(OpenHandsSDKOptions):
    """kwargs studio passes to this runtime that upstream `OpenHandsSDKOptions` lacks.

    harbor rejects the whole job for any kwarg not declared here.
    """

    agent_source: str | None = None
    agent_ref: str | None = None
    agent_subdir: str | None = None
    entry_file: str | None = None


class OpenHandsSdkAgent(HaltOnCancel, OpenHandsSDK):
    """Agent running a registered repo on the openhands-sdk runtime."""

    # Two levels below the shell are the agent's tool commands, so they are left alone.
    HALT_TREE_DEPTH = 1

    # Keys under provider names are found through upstream's table; `run` moves them to `LLM_*`.
    options_model = OpenHandsSdkOptions

    def __init__(
        self,
        *args: Any,
        agent_source: str,
        agent_ref: str | None = None,
        agent_subdir: str | None = None,
        entry_file: str | None = None,
        **kwargs: Any,
    ) -> None:
        self._agent_source = agent_source
        self._agent_ref = agent_ref
        # Where the agent package sits in the repo, for monorepos (`agent_repo.agent_root`).
        self._agent_subdir = agent_subdir.strip("/") if agent_subdir else ""
        self._agent_root = agent_root(self._agent_subdir)
        # The leading `/` is stripped, or `resolve_entry` would check the Job pod's root instead.
        self._entry_file = (entry_file or "").strip().strip("/") or AGENT_ENTRY
        # Decided by `install`, which has the repo files.
        self._agent_entry = ""
        super().__init__(*args, **kwargs)

    @override
    def get_version_command(self) -> str | None:
        """Do not ask the container for the version; `install` already set the checked-out commit.

        Upstream's venv does not exist here. `None` makes harbor skip this step.
        """
        return None

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the repo and install its dependencies there.

        `super().install()` is not called: the repo decides the venv and the runner.
        """
        source, head = materialize(self._agent_source, self._agent_ref)
        if failure := record_commit(self.logs_dir, head):
            self.logger.warning(f"시작 환경 기록에 commit 을 쓰지 못했다: {failure}")
        await environment.upload_dir(source, DEFAULT_AGENT_DIR)
        self._agent_entry = resolve_entry(
            source, self._agent_subdir, self._entry_file, self._agent_root
        )
        # Runs without `agent_ref` record their commit too; a local worktree gives "".
        if head:
            self._version = head
        await self.ensure_system_dependencies(environment, ("curl",))
        await self.exec_as_root(environment, command=uv_command())
        await self.exec_as_root(environment, command=own_command(environment.default_user))
        await self.exec_as_agent(environment, command=sync_command(self._agent_root))

    @override
    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """Pass the instruction to the entry point. There is no place for run options.

        A missing key stops here rather than as an auth error inside the SDK.
        """
        connection = self.model_connection
        if connection.api_key is None:
            raise ValueError(f"{KEY_ENV} must be set")
        env = {
            KEY_ENV: connection.api_key,
            TRAJECTORY_ENV: TRAJECTORY_PATH,
            LOG_COMPLETIONS_ENV: "true",
            LOG_COMPLETIONS_FOLDER_ENV: COMPLETIONS_PATH,
        }
        # `candidate_base_url` falls back to a table default, which must not override litellm's.
        if connection.user_supplied_base_url is not None:
            env[BASE_URL_ENV] = connection.user_supplied_base_url
        if self.model_name:
            env[MODEL_ENV] = self.model_name
        await self.exec_as_agent(
            environment,
            command=run_command(self._agent_root, self._agent_entry, instruction),
            env=env,
        )

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """After upstream reads tokens and cost, add per-call tools and response ids from the
        completion log."""
        super().populate_context_post_run(context)
        path = self.logs_dir / TRAJECTORY_FILE
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_requested(
                path, *_requests(self.logs_dir / COMPLETIONS_DIR, _defined(path))
            ),
        )


def _defined(path: Path) -> set[str]:
    """Names in ATIF `agent.tool_definitions`. Empty set if the repo did not write that field.

    Malformed entries are skipped one by one, so one does not drop all per-call tools.
    """
    if not path.exists():
        return set()
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    agent = trajectory.get("agent") if isinstance(trajectory, dict) else None
    definitions = agent.get("tool_definitions") if isinstance(agent, dict) else None
    return {
        name
        for definition in (definitions if isinstance(definitions, list) else [])
        if isinstance(definition, dict)
        for function in [definition.get("function")]
        if isinstance(function, dict)
        for name in [function.get("name")]
        if isinstance(name, str)
    }


def _requests(
    directory: Path, defined: set[str]
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """From the completion log: (response id per tool call id, the tools format and names and all
    messages (`atif_dump.SENT`) sent per response id).

    A log with `raw_messages` is `text` (tools sent as a prompt), one without `tools` is skipped,
    and the rest are `native` (openhands-sdk 1.51.0).

    Log entries lack the sent name, so `title` stands in; a call is skipped if a name is missing
    from `defined` or repeats. Ids seen in different responses are dropped, since text mode
    renumbers from `toolu_01` after summarization.
    """
    responses: dict[str, str] = {}
    shared: set[str] = set()
    requests: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            completion = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        response = completion.get("response") if isinstance(completion, dict) else None
        response_id = response.get("id") if isinstance(response, dict) else None
        if not isinstance(response_id, str):
            continue
        choices = response.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            message = choice.get("message") if isinstance(choice, dict) else None
            calls = message.get("tool_calls") if isinstance(message, dict) else None
            for call in calls if isinstance(calls, list) else []:
                if not isinstance(call, dict) or not isinstance(call.get("id"), str):
                    continue
                if responses.get(call["id"], response_id) != response_id:
                    shared.add(call["id"])
                responses[call["id"]] = response_id
        sent = request_messages.chat_messages(completion.get("messages"))
        if sent is not None:
            requests.setdefault(response_id, {})[atif_dump.SENT] = sent
        if "raw_messages" in completion:
            requests.setdefault(response_id, {})[EXTRA_REQUEST_TOOL_FORMAT] = (
                REQUEST_TOOL_FORMAT_TEXT
            )
            continue
        # A missing field is unknown, not `[]`; null means no tools were sent.
        if "tools" not in completion:
            continue
        tools = [] if completion["tools"] is None else completion["tools"]
        if not isinstance(tools, list):
            continue
        names = [_sent_name(tool) for tool in tools]
        if all(name in defined for name in names) and len(set(names)) == len(names):
            requests.setdefault(response_id, {}).update(
                {
                    EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE,
                    EXTRA_REQUEST_TOOLS: names,
                }
            )
    for call_id in shared:
        del responses[call_id]
    return responses, requests


def _sent_name(tool: Any) -> str | None:
    """Sent name read from a completion log tool entry: `mcp_tool.name` for MCP, else `title`."""
    if not isinstance(tool, dict):
        return None
    mcp_tool = tool.get("mcp_tool")
    name = mcp_tool.get("name") if isinstance(mcp_tool, dict) else tool.get("title")
    return name if isinstance(name, str) else None
