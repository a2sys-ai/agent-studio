"""Run an ACP agent from a registered git repo, in place, in the task container.

The repo does not know harbor. It is an ACP (Agent Client Protocol) agent that talks JSON-RPC over
stdio, laid out as `uv init` leaves it plus its dependencies, and it runs the same way it does
locally under `uv run`. The repo format and the env it receives are in
`docs/acp-agent-repo.md`.

This class subclasses harbor's `AcpAgent` to reuse its ACP machinery: the ACP runner, the ATIF
trajectory built from ACP session updates, and the tool call record. What changes is delivery and
launch. The task container has neither git nor credentials, so the Job pod clones the repo and
uploads it (`agent_repo.materialize`). The uploaded repo is not installed as a package: `uv sync`
installs its dependencies during `install`, and the launcher calls the synced venv's entry point.
harbor runs install outside a task's agent-phase network policy and the agent inside it, so a task
that blocks the network still gets the dependencies (harbor 0.25.0 `Trial._prepare`).

The trace comes from harbor's own record. Upstream `AcpAgent.populate_context_post_run` converts
the ACP session updates in `agent/acp-events.jsonl` to `agent/trajectory.json`, and the Job pod's
progress plugin converts that ATIF to spans (`from_atif` in `harbor/spans.py`), so the repo writes
no dump of its own. Upstream's steps carry no times; they are added from the times the runner
loader stamps on the events (`put_event_times`).

job.yaml:

    agents:
      - name: agents.acp_repo_agent:AcpRepoAgent
        model_name: openrouter/z-ai/glm-5.2
        kwargs:
          agent_source: https://github.com/<org>/<repo>.git
          agent_ref: <sha>
          entry_file: main.py
        env:
          AGENT_API_KEY: ${AGENT_API_KEY}
          AGENT_BASE_URL: https://openrouter.ai/api/v1
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any, override

from harbor.agents.agent_auth_resolution import ModelConnectionSpec, ProviderAccess
from harbor.agents.installed.acp import AcpAgent, AcpOptions, _AcpStepState
from harbor.environments.base import BaseEnvironment
from harbor.models.model_api_format import ModelApiFormat
from spans import EXTRA_END, EXTRA_NAMESPACE, EXTRA_START, epoch

from agents import atif_dump
from agents.acp_runner_compat import EVENT_TIME, AcpRunnerCompat
from agents.agent_repo import (
    AGENT_ENTRY,
    DEFAULT_AGENT_DIR,
    agent_root,
    materialize,
    own_command,
    record_commit,
    resolve_entry,
)
from agents.gateway_model import PRICING_ENV, parse_gateway_model_name, split_model
from agents.halt_on_cancel import HaltOnCancel

# Must match the `acp` row of `RUNTIMES` in `services/runs.py` (`harbor/test_runtime_table.py`).
KEY_ENV = "AGENT_API_KEY"
BASE_URL_ENV = "AGENT_BASE_URL"

# The model id without the provider prefix, such as `z-ai/glm-5.2` for `openrouter/z-ai/glm-5.2`.
# `AcpRunnerCompat.run` turns off harbor's session model negotiation, so the model goes here.
MODEL_ENV = "AGENT_MODEL"

# Where the agent finds its own files. The ACP session's working directory is the task's, which the
# runner sends in `session/new`, so the two never overlap.
ROOT_ENV = "AGENT_ROOT"

# Where `uv sync` installs a Python the repo asks for when harbor's 3.12 does not fit. Inside the
# uploaded tree, which the agent user owns; harbor's own Python dir belongs to root.
PYTHON_DIR = ".uv-python"

# The session updates that report a tool call, and the statuses that end one (ACP
# `ToolCallStatus`). Upstream takes these updates only with a non-empty string `toolCallId`.
_TOOL_UPDATES = ("tool_call", "tool_call_update")
_TOOL_ENDED = ("completed", "failed")


class AcpRepoOptions(AcpOptions):
    """kwargs this adapter takes on top of upstream `AcpOptions`.

    harbor 0.25.0 checks kwargs against this model before any environment starts and rejects the
    whole job for an unknown name (`Job._preflight_agents`), so without it Studio's `agent_source`
    would be rejected.
    """

    agent_source: str
    agent_ref: str | None = None
    agent_subdir: str | None = None
    entry_file: str | None = None


class AcpRepoAgent(HaltOnCancel, AcpRunnerCompat, AcpAgent):
    """Upload a whole repo and run its entry point as an ACP agent."""

    options_model = AcpRepoOptions

    # The shell runs the ACP runner, and the runner spawns the launcher one level below. The
    # launcher `exec`s the agent, so both share a PID. Commands the agent runs in the client's
    # terminal (`terminal/create`) are started by the runner without a shell, so the process a
    # terminal started directly is a runner child and is stopped with the agent at the timeout.
    # Processes that one started (a `sh -c` command's children) are deeper and may keep running.
    HALT_TREE_DEPTH = 2

    # Pinned names, so the agent finds the key and address under the same names whatever the
    # provider is. Without them harbor would export the key under the provider's own name.
    MODEL_CONNECTION = ModelConnectionSpec(
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=[KEY_ENV], base_url_candidate_names=[BASE_URL_ENV]
        ),
        api_key_destination_names={"default": KEY_ENV},
        base_url_destination_names={"default": BASE_URL_ENV},
    )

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
        # The agent package inside a monorepo. The whole repo is uploaded, since the package can
        # refer to sibling paths (`[tool.uv.sources] path = "../sdk"`).
        self._agent_subdir = agent_subdir.strip("/") if agent_subdir else ""
        self._agent_root = agent_root(self._agent_subdir)
        # Leading `/` is dropped, or `resolve_entry` would look at the Job pod's root.
        self._entry_file = (entry_file or "").strip().strip("/") or AGENT_ENTRY
        # Set by `install`, which needs the cloned repo to decide.
        self._agent_entry = ""
        # Set by `run`; see `exec_as_agent`.
        self._connection_env: dict[str, str] = {}
        # Callers do not write a registry entry: the only value that differs here is the uploaded
        # path, so asking for the rest would make job.yaml know harbor's schema.
        name = Path(agent_source).name.removesuffix(".git") or "agent"
        kwargs.setdefault(
            "registry_entry",
            {
                "id": f"acp-repo/{name}",
                "name": name,
                "version": agent_ref or "workdir",
                "description": "ACP agent repo, run in place",
                "distribution": {
                    "uvx": {"package": self._agent_root, "env": {ROOT_ENV: self._agent_root}}
                },
            },
        )
        # Passed on too: harbor also checks kwargs with `options_model` in the constructor
        # (`BaseAgent.__init__`), and `agent_source` would be missing otherwise.
        super().__init__(
            *args,
            agent_source=agent_source,
            agent_ref=agent_ref,
            agent_subdir=agent_subdir,
            entry_file=entry_file,
            **kwargs,
        )
        uvx = self._require_registry_entry().distribution.uvx
        if uvx is not None and self.model_name:
            uvx.env.setdefault(MODEL_ENV, split_model(self.model_name)[1])
            if BASE_URL_ENV not in self.model_connection.env and (
                default := self._official_base_url()
            ):
                uvx.env.setdefault(BASE_URL_ENV, default)

    def _official_base_url(self) -> str | None:
        """The provider's OpenAI-compatible address from harbor's provider table, if it has one.

        Keys registered at a provider's official endpoint arrive without an address (backend
        `_base_url_env`), and harbor only moves the key. Giving the address keeps one contract for
        the repo: `AGENT_BASE_URL` is always an OpenAI chat completions base when present.
        """
        provider = self.model_connection.provider
        return self.MODEL_CONNECTION.default_base_url(
            provider, ModelApiFormat.OPENAI_CHAT_COMPLETIONS
        )

    @staticmethod
    @override
    def _parse_model_name_for_connection(
        model_name: str, *, skip_model_parsing: bool = False
    ) -> tuple[str | None, str]:
        """Fill a gateway model's provider with the slug so the result's `model_info` records it.

        With no provider, `AcpAgent.to_agent_info` drops `model_info`, which the problem screen's
        Model and Provider read.
        """
        return parse_gateway_model_name(model_name, skip_model_parsing=skip_model_parsing)

    async def run(self, instruction: str, environment: BaseEnvironment, context: Any) -> None:
        """Keep the resolved connection for `exec_as_agent`.

        Taken here because `AcpRunnerCompat.run` clears `model_name` for the call, and the
        connection resolved without a model is empty.
        """
        self._connection_env = dict(self.model_connection.env)
        await super().run(instruction, environment, context)

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """Put the resolved key and address on the exec that starts the ACP runner.

        harbor's exec env carries only names already in `agents[].env` (`BaseAgent.extra_env`),
        so a key registered at a provider's official endpoint would stay under the provider's name
        (`OPENROUTER_API_KEY`) and never reach `AGENT_API_KEY`. The runner hands its env to the
        agent process. Not written into the launcher, which is uploaded and kept with the logs.
        """
        if self._RUNNER_REMOTE_PATH in command:
            env = {**self._connection_env, **(env or {})}
        return await super().exec_as_agent(
            environment, command=command, env=env, cwd=cwd, timeout_sec=timeout_sec
        )

    def populate_context_post_run(self, context: Any) -> None:
        """Write the cost from the session's token totals at gateway prices, when prices came.

        Upstream fills the cost from the amount in ACP `usage_update`, which agents often leave
        out. Other runtimes price every span the same way (`priced` in `harbor/spans.py`), so a
        priced run overwrites the agent's own amount to keep runtimes comparable.

        Upstream's trajectory carries only input and output tokens, so the cache shares are added
        to it (`with_cache_usage`); without them the Trace would price cached input at the full
        input price and its cost would differ from the trial's.
        """
        super().populate_context_post_run(context)
        summary = self._load_summary() or {}
        usage = (summary.get("prompt_response") or {}).get("usage") or {}
        cost = gateway_cost(usage, os.environ.get(PRICING_ENV, ""))
        if cost is not None:
            context.cost_usd = cost
        path = self.logs_dir / atif_dump.TRAJECTORY_FILE
        atif_dump.write(self.logs_dir, lambda: with_cache_usage(path, usage))

    def _convert_events_to_trajectory(self, *, summary: Any, events: list[dict[str, Any]]) -> Any:
        """Add the times the runner received the events to the steps upstream builds from them.

        Upstream groups events into steps inside this method and keeps no record of the grouping,
        so it is observed instead of copied: `_AcpStepState.count` runs once for every event a
        step takes, and it is wrapped for this call to note which event went to which step. The
        call is synchronous, so no other conversion runs while the wrapper is in place.
        """
        taken: list[tuple[_AcpStepState, dict[str, Any]]] = []
        # The event upstream is on, set as it takes each one.
        current: list[dict[str, Any]] = [{}]

        def marked() -> Any:
            for event in events:
                current[0] = event
                yield event

        count = _AcpStepState.count

        def noted(state: _AcpStepState, name: str) -> None:
            taken.append((state, current[0]))
            count(state, name)

        _AcpStepState.count = noted  # type: ignore[method-assign]
        try:
            trajectory = super()._convert_events_to_trajectory(summary=summary, events=marked())  # type: ignore[arg-type]
        finally:
            _AcpStepState.count = count  # type: ignore[method-assign]
        if trajectory is not None:
            grouped: dict[int, list[dict[str, Any]]] = {}
            for state, event in taken:
                # Upstream drops a step that ended up with no content.
                if state.has_content():
                    grouped.setdefault(id(state), []).append(event)
            put_event_times(trajectory, list(grouped.values()))
        return trajectory

    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the repo first, let harbor install the ACP runner, then sync the dependencies.

        The sync comes last because harbor's setup step installs uv. It runs as the agent user,
        which owns the venv afterwards; harbor runs install and the agent as the same user.
        """
        source, head = materialize(self._agent_source, self._agent_ref)
        if failure := record_commit(self.logs_dir, head):
            self.logger.warning(f"Could not record the commit in the start environment: {failure}")
        if head:
            # harbor puts this in `HARBOR_ACP_AGENT_VERSION` and the result's AgentInfo.
            self._require_registry_entry().version = head
        await environment.upload_dir(source, DEFAULT_AGENT_DIR)
        self._agent_entry = resolve_entry(
            source, self._agent_subdir, self._entry_file, self._agent_root
        )
        await super().install(environment)
        # The uploaded tree is owned by root, and `uv sync` creates `.venv` in it.
        await self.exec_as_root(environment, command=own_command(environment.default_user))
        await self.exec_as_agent(environment, command=self._sync_command())

    def _venv(self) -> str:
        """Where the sync creates the env and where the launcher finds the entry point.

        One function, since a mismatch would kill the launcher inside the container.
        """
        return f"{self._agent_root}/.venv"

    def _sync_command(self) -> str:
        """Install the uploaded repo's dependencies and required Python into its venv.

        `uv sync` rather than upstream's `uvx <package>`: `uvx` needs an installable package
        (`[build-system]` and `[project.scripts]`), while `uv sync` sets up any project.

        `UV_PROJECT_ENVIRONMENT` pins the venv to where the launcher looks; uv would put a
        workspace member's env at the workspace root.

        One sync picks the Python itself, so its own error is what a failure shows. harbor's
        Python 3.12 (from its setup step) is put first on `PATH`, where uv looks after its managed
        installs, so uv uses it when it fits every `requires-python` the sync applies, a
        dependency group's included. Letting uv download first would pick the newest release,
        which may lack wheels for the dependencies. When nothing installed fits, uv downloads a
        Python into the uploaded tree: harbor's Python dir is owned by root, so a non-root agent
        user could not install there. The preference and download settings are pinned for the
        sync, overriding the repo's `[tool.uv]` ones, since an `only-managed` or no-download
        setting would hide harbor's Python, which is not in the uploaded tree's install dir.
        `--system` keeps an image's active `VIRTUAL_ENV` out of the lookup for harbor's Python.
        The image's env could still steer it: an active conda base is looked at before `PATH`,
        and `UV_MANAGED_PYTHON` or `UV_NO_MANAGED_PYTHON` stops uv on the pinned preference, so
        they are unset for the install.
        """
        uv = f"{self._RUNNER_VENV_PATH}/bin/uv"
        find = shlex.join(
            [uv, "python", "find", "--system", "--no-project", self._RUNNER_PYTHON_VERSION]
        )
        sync = shlex.join([uv, "sync", "--project", self._agent_root])
        harbor_python = (
            f"UV_PYTHON_INSTALL_DIR={shlex.quote(self._PYTHON_INSTALL_DIR)} "
            "UV_PYTHON_DOWNLOADS=never UV_PYTHON_PREFERENCE=only-managed"
        )
        venv = f"UV_PROJECT_ENVIRONMENT={shlex.quote(self._venv())}"
        own_python = (
            f"UV_PYTHON_INSTALL_DIR={shlex.quote(f'{self._agent_root}/{PYTHON_DIR}')} "
            "UV_PYTHON_PREFERENCE=managed UV_PYTHON_DOWNLOADS=automatic"
        )
        return (
            "unset CONDA_PREFIX UV_MANAGED_PYTHON UV_NO_MANAGED_PYTHON; "
            f"if python=$({harbor_python} {find} 2>/dev/null); "
            'then PATH="${python%/*}:$PATH"; fi; '
            f"{venv} {own_python} {sync}"
        )

    def _build_launcher_script(self, kind: Any, target: Any) -> str:
        """A launcher that calls the synced venv's entry point.

        The agent runs in the launcher's working directory, which is the task's, since the ACP
        runner starts it there and graders look there too.

        The entry point is called by absolute path, not with `uv run`, which would put the venv
        first on `PATH` and in `VIRTUAL_ENV`. Tool commands would inherit that, and the task's
        `python` would become the agent's venv instead of the task image's.
        """
        env_exports = "".join(
            f"export {key}={shlex.quote(value)}\n" for key, value in sorted(target.env.items())
        )
        venv = self._venv()
        entry = self._agent_entry
        command = shlex.join(
            [f"{venv}/bin/python", entry] if entry.startswith("/") else [f"{venv}/bin/{entry}"]
        )
        return f'#!/usr/bin/env sh\nset -eu\n{env_exports}exec {command} "$@"\n'


def put_event_times(trajectory: Any, grouped: list[list[dict[str, Any]]]) -> None:
    """Put event times on the agent steps of `trajectory`; `grouped` holds each step's events.

    Every value is the time the runner received an event (`EVENT_TIME`), none is derived:

    - `timestamp`: the step's first event.
    - A tool call's `extra.studio.start`: the first event with its `toolCallId`, the agent
      announcing the call. Its `end`: the event that reported a final status (`_TOOL_ENDED`). A
      call that never reported one gets no `end` and is drawn with zero width, since its last
      progress update is not when it stopped.
    - The step's `extra.studio.end`, the end of its model call: the first tool call it announced,
      or its last event when it announced none.
    - The step's `extra.studio.start`: the previous step's last event. ACP does not report when
      the agent sent a model request, and the time between a tool result and the next output is
      spent waiting for the model, so that wait is drawn as the model call and not as a gap. A
      step holding only tool calls is treated the same way: a reply without text looks the same
      as the next tool of an earlier reply, and the second case leaves almost no wait to draw.
      The first step has no earlier event and starts at its own first event, so the wait for the
      first output is not drawn.

    Upstream closes a step at a `usage_update`, so a tool still running then reports its result in
    the next step, which lists the call again. The last listing, the one holding the result,
    keeps the whole run; earlier ones sit with zero width at their first event. The updates of
    earlier calls that open a step are not model output: the step's model call starts after them,
    and a step holding nothing else gets a zero-width call instead of one covering the tool's run.
    Two things stay as upstream split them, since joining them would mean merging its steps: the
    listing with the run may lack the input or an output sent with an earlier update, and the
    run reaches back before the step that holds it.

    Nothing is written when any event lacks a time (runs recorded before the loader stamped them)
    or the groups do not line up with the agent steps, so such a run keeps upstream's trajectory.
    """
    steps = [step for step in trajectory.steps if step.source == "agent"]
    times = [[epoch(event.get(EVENT_TIME)) for event in events] for events in grouped]
    if len(steps) != len(grouped) or any(at is None for group in times for at in group):
        return
    # Per step, (tool call id, receive time, whether the update reported a final status).
    reports = [
        [
            (update["toolCallId"], received, update.get("status") in _TOOL_ENDED)
            for event, received in zip(events, at, strict=True)
            for update in [event["payload"]["update"]]
            if update.get("sessionUpdate") in _TOOL_UPDATES
        ]
        for events, at in zip(grouped, times, strict=True)
    ]
    # The steps that first and last listed each call, and its times over the whole session.
    first: dict[str, int] = {}
    last: dict[str, int] = {}
    opened: dict[str, float] = {}
    closed: dict[str, float] = {}
    for index, step_reports in enumerate(reports):
        for call_id, received, final in step_reports:
            first.setdefault(call_id, index)
            last[call_id] = index
            opened.setdefault(call_id, received)
            if final:
                closed[call_id] = received
    ended: float | None = None
    for index, (step, events, at) in enumerate(zip(steps, grouped, times, strict=True)):
        step.timestamp = events[0][EVENT_TIME]
        seen: dict[str, float] = {}
        for call_id, received, _ in reports[index]:
            seen.setdefault(call_id, received)
        for call in step.tool_calls or []:
            call_id = call.tool_call_id
            if call_id not in seen:
                continue
            window = {EXTRA_START: seen[call_id], EXTRA_END: seen[call_id]}
            if last[call_id] == index:
                window = {EXTRA_START: opened[call_id]}
                if call_id in closed:
                    window[EXTRA_END] = closed[call_id]
            call.extra = {**(call.extra or {}), EXTRA_NAMESPACE: window}
        # Positions of the step's own events: model output and the calls it announced. The rest
        # are updates of calls an earlier step listed, which come first, and a usage update.
        own = [
            position
            for position, event in enumerate(events)
            for update in [event["payload"]["update"]]
            if update.get("sessionUpdate") != "usage_update"
            and (
                update.get("sessionUpdate") not in _TOOL_UPDATES
                or first[update["toolCallId"]] == index
            )
        ]
        if not own:
            start = called = at[0]
        else:
            start = at[own[0] - 1] if own[0] else at[0] if ended is None else ended
            called = min(
                (seen[call_id] for call_id in seen if first[call_id] == index), default=at[-1]
            )
        step.extra = {
            **(step.extra or {}),
            EXTRA_NAMESPACE: {EXTRA_START: start, EXTRA_END: called},
        }
        ended = at[-1]


def with_cache_usage(path: Path, usage: dict[str, Any]) -> dict[str, Any] | None:
    """The trajectory at `path` with the session's cache tokens on the step holding its usage.

    Upstream puts the `PromptResponse.usage` input and output totals on the last agent step and
    drops `cachedReadTokens` and `cachedWriteTokens`. They go on the same step, as ATIF
    `cached_tokens` and as `cache_write_input_tokens` in `Metrics.extra` (which `harbor/spans.py`
    reads as included in the input, as ACP counts it). Cache reads also go into the trajectory's
    `final_metrics.total_cached_tokens`. None when there is nothing to add.
    """
    read, written = usage.get("cachedReadTokens"), usage.get("cachedWriteTokens")
    read = read if isinstance(read, int | float) and read else None
    written = written if isinstance(written, int | float) and written else None
    if (read is None and written is None) or not path.is_file():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    steps = [
        step
        for step in trajectory.get("steps") or []
        if isinstance(step, dict) and isinstance(step.get("metrics"), dict)
    ]
    if not steps:
        return None
    metrics = steps[-1]["metrics"]
    if read is not None:
        metrics["cached_tokens"] = int(read)
        final = trajectory.get("final_metrics")
        if isinstance(final, dict):
            final["total_cached_tokens"] = int(read)
    if written is not None:
        metrics["extra"] = {**(metrics.get("extra") or {}), "cache_write_input_tokens": written}
    return trajectory


def gateway_cost(usage: dict[str, Any], pricing: str) -> float | None:
    """Session token totals times the gateway's per-token prices; None without prices or tokens.

    `usage` is the ACP `PromptResponse.usage`. `inputTokens` includes cached reads and writes, so
    those shares are taken out and priced at their own rates, falling back to the input price. No
    value is written when input or output tokens are missing, since 0 would claim a free run.
    """
    try:
        price = json.loads(pricing)
    except ValueError:
        return None
    if not isinstance(price, dict) or price.get("input") is None or price.get("output") is None:
        return None
    prompt = usage.get("inputTokens")
    completion = usage.get("outputTokens")
    if not isinstance(prompt, int | float) or not isinstance(completion, int | float):
        return None
    cached = usage.get("cachedReadTokens")
    cache_read = min(cached, prompt) if isinstance(cached, int | float) else 0
    written = usage.get("cachedWriteTokens")
    cache_write = written if isinstance(written, int | float) else 0
    return (
        max(prompt - cache_read - cache_write, 0) * price["input"]
        + cache_read * price.get("cache_read", price["input"])
        + cache_write * price.get("cache_write", price["input"])
        + completion * price["output"]
    )
