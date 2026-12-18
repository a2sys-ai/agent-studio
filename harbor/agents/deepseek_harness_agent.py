"""Run a registered repo with the deepseek-harness SDK runner.

harbor 0.25.0 has no deepseek agent. The way in is `deepseek-harness-sdk` on PyPI, whose
executable needs glibc 2.28 or later. ACP is not used because it carries no usage. Versions come
from the repo's `pyproject.toml` and `uv.lock`, not from this file.

job.yaml:

    agents:
      - name: agents.deepseek_harness_agent:DeepseekHarnessAgent
        model_name: deepseek/deepseek-v4-flash
        kwargs:
          agent_source: https://github.com/<org>/<repo>.git
          agent_ref: <sha>
          entry_file: main.py
        env:
          DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY}

## Contract for the repo

1. **Entry point.** The `[project.scripts]` name if declared, otherwise the file `entry_file` points
   to (`agent_repo.resolve_entry`).
2. **Instruction.** Passed as the entry point's first argument.
3. **Event dump.** Write `RunResult.events` unchanged to the path in `AGENT_EVENTS`, one JSON
   object per line. Tokens and traces come from this file (`atif_dump.from_deepseek_harness`):

       {"type": "assistant/message", "data": {"turn": 1, "step": 1,
        "usage": {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0}}}

4. **Notification dump.** To show sub-agents, write `RunResult.notifications` to the path in
   `AGENT_NOTIFICATIONS`, one `{"method": ..., "payload": ...}` per line. Child sessions appear
   only there.

The model arrives in `AGENT_MODEL` without the provider prefix, and the key in `DEEPSEEK_API_KEY`
(with optional `DEEPSEEK_BASE_URL`), which the SDK reads itself.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple, override

from harbor.agents.agent_auth_resolution import ModelConnectionSpec
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trial.paths import EnvironmentPaths
from spans import EXTRA_END, EXTRA_NAMESPACE, EXTRA_START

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
from agents.gateway_model import split_model
from agents.halt_on_cancel import HaltOnCancel

# Same string as the backend's runtime name in `RUNTIMES`.
AGENT_NAME = "deepseek-harness"

# harbor downloads `/logs/agent` into the trial's `logs_dir`.
EVENTS_FILE = "deepseek-harness-events.jsonl"
EVENTS_PATH = str(EnvironmentPaths.agent_dir / EVENTS_FILE)
EVENTS_ENV = "AGENT_EVENTS"

MODEL_ENV = "AGENT_MODEL"

# Must equal the first `api_key_envs` entry of `PROVIDERS["deepseek"]`.
KEY_ENV = "DEEPSEEK_API_KEY"

# Upstream `docs/persistence-catalog.md`; `usage` is optional on each event.
USAGE_EVENT = "assistant/message"

NOTIFICATIONS_FILE = "deepseek-harness-notifications.jsonl"
NOTIFICATIONS_PATH = str(EnvironmentPaths.agent_dir / NOTIFICATIONS_FILE)
NOTIFICATIONS_ENV = "AGENT_NOTIFICATIONS"

SPAWN_TOOL = "subagent"


class DeepseekHarnessAgent(HaltOnCancel, BaseInstalledAgent):
    """An agent that runs a registered repo with the deepseek-harness SDK."""

    # The shell calls the repo's entry point; tool commands start two levels below.
    HALT_TREE_DEPTH = 1

    # The provider is fixed: the backend always passes the key and base URL under deepseek's names,
    # whatever the model prefix (`_parse_model_name_for_connection`).
    MODEL_CONNECTION = ModelConnectionSpec(default_provider="deepseek")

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
        # Where the agent package sits in the repo, for monorepos.
        self._agent_subdir = agent_subdir.strip("/") if agent_subdir else ""
        self._agent_root = agent_root(self._agent_subdir)
        # A leading `/` would make `resolve_entry` check the Job pod's root instead of the repo.
        self._entry_file = (entry_file or "").strip().strip("/") or AGENT_ENTRY
        self._agent_entry = ""
        super().__init__(*args, **kwargs)

    @staticmethod
    @override
    def name() -> str:
        return AGENT_NAME

    @staticmethod
    @override
    def _parse_model_name_for_connection(
        model_name: str, *, skip_model_parsing: bool = False
    ) -> tuple[str | None, str]:
        """Leave the provider empty so `MODEL_CONNECTION.default_provider` is always used.

        Otherwise a gateway prefix litellm knows (`openai/m`) would look for `OPENAI_API_KEY`.
        """
        return None, split_model(model_name)[1]

    @override
    def get_version_command(self) -> str | None:
        """Do not ask the container for a version; `install` already set the checked-out commit."""
        return None

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the repo and install its dependencies in place.

        `curl` is installed with harbor's helper, which skips images that already have it.
        """
        source, head = materialize(self._agent_source, self._agent_ref)
        if failure := record_commit(self.logs_dir, head):
            self.logger.warning(f"시작 환경 기록에 commit 을 쓰지 못했다: {failure}")
        await environment.upload_dir(source, DEFAULT_AGENT_DIR)
        self._agent_entry = resolve_entry(
            source, self._agent_subdir, self._entry_file, self._agent_root
        )
        # Runs without `agent_ref` still record their commit; a local work tree gives "".
        if head:
            self._version = head
        await self.ensure_system_dependencies(environment, ("curl",))
        await self.exec_as_root(environment, command=uv_command())
        # The uploaded tree is owned by root, and `uv sync` creates `.venv` in it.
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
        """Pass the instruction to the entry point; there is no place for run options.

        A missing key stops here rather than as an SDK auth error inside the container.
        """
        env = dict(self.model_connection.env)
        if KEY_ENV not in env:
            raise ValueError(
                f"{KEY_ENV} must be set. Submit a model whose stored key points at a gateway, "
                f"or a deepseek model; got {self.model_name!r}"
            )
        env[EVENTS_ENV] = EVENTS_PATH
        env[NOTIFICATIONS_ENV] = NOTIFICATIONS_PATH
        if self.model_name:
            env[MODEL_ENV] = split_model(self.model_name)[1]
        await self.exec_as_agent(
            environment,
            command=run_command(self._agent_root, self._agent_entry, instruction),
            env=env,
        )

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """Sum tokens, child sessions included, from the events the repo left.

        `cost_usd` stays empty because dsh events carry no currency amount. Input includes cache
        reads, as harbor's `n_input_tokens` does. A missing file does not raise, so grading stays.
        """
        events_file = self.logs_dir / EVENTS_FILE
        if not events_file.exists():
            self.logger.debug(f"No deepseek-harness event dump at {events_file}")
            return

        # dsh writes no ATIF. Written before summing, which raises on a non-UTF-8 byte.
        children = _subagent_sessions(atif_dump.read_events(self.logs_dir / NOTIFICATIONS_FILE))
        atif_dump.write(
            self.logs_dir,
            lambda: _with_subagents(
                atif_dump.from_deepseek_harness(atif_dump.read_events(events_file), AGENT_NAME),
                children,
            ),
        )

        events: list[Any] = []
        for line in events_file.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        events.extend(event for child in children for event in child.events)

        n_input = 0
        n_output = 0
        n_cache = 0
        for event in events:
            if not isinstance(event, dict) or event.get("type") != USAGE_EVENT:
                continue
            data = event.get("data")
            usage = data.get("usage") if isinstance(data, dict) else None
            if not isinstance(usage, dict):
                continue
            n_input += _count(usage.get("inputTokens"))
            n_output += _count(usage.get("outputTokens"))
            n_cache += _count(usage.get("cacheReadTokens"))

        context.n_input_tokens = n_input + n_cache
        context.n_output_tokens = n_output
        context.n_cache_tokens = n_cache


class _Subagent(NamedTuple):
    """One child session read from the notification dump."""

    session: str
    parent: str
    # From the parent session's `subagent/catalog`, if any.
    label: Any
    listed_at: float | None
    # Shaped like `RunResult.events` items.
    events: list[Any]


def _subagent_sessions(notices: list[dict[str, Any]]) -> list[_Subagent]:
    """Child sessions announced by `subagent.started`, in announcement order."""
    events: dict[str, list[Any]] = {}
    parents: dict[str, str] = {}
    labels: dict[str, tuple[Any, float | None]] = {}
    for notice in notices:
        payload = notice.get("payload")
        if not isinstance(payload, dict):
            continue
        # Repo-written ids may not be hashable, and this read is outside `atif_dump.write`'s guard.
        event, session = payload.get("event"), payload.get("sessionId")
        if notice.get("method") == "session.event" and isinstance(event, dict):
            if isinstance(session, str):
                events.setdefault(session, []).append(event)
            data = event.get("data")
            child = data.get("childId") if isinstance(data, dict) else None
            if event.get("type") == "subagent/catalog" and isinstance(child, str):
                labels.setdefault(child, (data.get("label"), atif_dump.millis(event.get("time"))))
        elif notice.get("method") == "subagent.started":
            child, parent = payload.get("childSessionId"), payload.get("parentSessionId")
            if isinstance(child, str) and isinstance(parent, str):
                parents.setdefault(child, parent)
    return [
        _Subagent(child, parent, *labels.get(child, (None, None)), events.get(child, []))
        for child, parent in parents.items()
    ]


def _with_subagents(
    trajectory: dict[str, Any] | None, children: list[_Subagent]
) -> dict[str, Any] | None:
    """Attach child sessions to their parent's `subagent_trajectories`, per ATIF-v1.7.

    The dump has no root session id, so a parent that is not a child is taken as the root.
    """
    if trajectory is None:
        return None
    built: dict[str, dict[str, Any]] = {}
    for child in children:
        converted = atif_dump.from_deepseek_harness(child.events, AGENT_NAME)
        if converted is not None:
            converted["trajectory_id"] = child.session
            built[child.session] = converted
    for child in children:
        if child.session in built:
            holder = built.get(child.parent, trajectory)
            holder.setdefault("subagent_trajectories", []).append(built[child.session])
            _refer(holder, child)
    return trajectory


def _refer(parent: dict[str, Any], child: _Subagent) -> None:
    """Give the `subagent` result that spawned `child` a reference to its trajectory.

    dsh does not record the spawning call on the child side. A background call's result names the
    child id; otherwise the `subagent/catalog` label and time must match exactly one call.
    """
    calls: dict[Any, tuple[Any, Any, Any]] = {}
    results: list[dict[str, Any]] = []
    for step in parent.get("steps") or []:
        for call in step.get("tool_calls") or []:
            if call.get("function_name") == SPAWN_TOOL:
                ours = (call.get("extra") or {}).get(EXTRA_NAMESPACE) or {}
                span = (ours.get(EXTRA_START), ours.get(EXTRA_END))
                calls[call.get("tool_call_id")] = (call.get("arguments"), *span)
        observation = step.get("observation") or {}
        results.extend(observation.get("results") or [])
    open_results = [
        result
        for result in results
        if result.get("source_call_id") in calls and "subagent_trajectory_ref" not in result
    ]
    found = [result for result in open_results if child.session in str(result.get("content") or "")]
    if not found and isinstance(child.label, str):
        found = [
            result
            for result in open_results
            if _listed_by(calls[result["source_call_id"]], child.label, child.listed_at)
        ]
    if len(found) == 1:
        found[0]["subagent_trajectory_ref"] = [{"trajectory_id": child.session}]


def _listed_by(call: tuple[Any, Any, Any], label: str, at: float | None) -> bool:
    """Whether the `subagent/catalog` that wrote `label` at `at` may belong to this call's child."""
    arguments, start, end = call
    if not isinstance(arguments, dict) or arguments.get("description") != label:
        return False
    if at is None:
        return True
    return (start is None or start <= at) and (end is None or at <= end)


def _count(value: Any) -> int:
    """One token field, 0 when missing or not a number; most `TokenUsage` fields are optional."""
    return int(value) if isinstance(value, int | float) else 0
