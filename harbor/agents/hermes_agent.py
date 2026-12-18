"""Run hermes as is, but install it with the chosen version's install script and call the given
base URL.

Install. `Hermes.install` fetches the script from `main`, whose `pm/` step fails on release tags,
and checks with `hermes version`, which v2026.9.24 lacks. This fetches the tag's script and checks
with `hermes --version`.

Base URL. hermes since 2026-08 reads `config.yaml`'s `model.base_url`, not `OPENAI_BASE_URL`.
With a base URL set, the config and CLI provider become `custom`. The URL is read from the Job
pod's env, where the run Secret puts it.

Tokens. v2026.9.24 exports no per-message `usage`, so upstream records 0. Per-call tokens come from
`API call #N` lines in `$HERMES_HOME/logs/agent.log`, attached to the N-th assistant message. If
the call count or cache sums disagree with the session totals, the totals are used instead.
hermes's `input_tokens` excludes cache, so input is the sum of the three.

Tool result success comes from `exit_code` in the result JSON (`atif_dump.exited_ok`), fixed after
upstream's conversion because upstream drops tokens when the conversion raises.

The tools sent with each call are recorded by the `hermes_request_tools` plugin around provider
calls, since the `pre_api_request` hook gets a truncated copy. Per-call reasoning comes from
`reasoning_content`, which upstream does not copy.

Sub-agents from `delegate_task` are sessions with source `subagent` in the parent's `state.db`,
which upstream's export misses. They are converted like the parent and attached as ATIF-v1.7
`subagent_trajectories` (`_with_subagents`).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

import yaml
from harbor.agents.agent_auth_resolution import ResolvedModelConnection
from harbor.agents.installed.hermes import Hermes, HermesOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import FinalMetrics, Metrics, Trajectory
from spans import TRAJECTORY_FILE, _number

from agents import atif_dump
from agents.gateway_model import split_model
from agents.halt_on_cancel import HaltOnCancel

BASE_URL_ENV = "OPENAI_BASE_URL"
KEY_ENV = "OPENAI_API_KEY"
# Switched to `custom` when a base URL is set.
UPSTREAM_PROVIDER = "openai-api"
# Left for the shell to expand, so a preset `HERMES_HOME` is followed.
CONTAINER_AGENT_LOG = '"${HERMES_HOME:-/tmp/hermes}/logs/agent.log"'
AGENT_LOG_FILE = "hermes-agent.log"
# Upstream's 30 seconds can cut large session exports off mid-way, emptying the trajectory.
EXPORT_TIMEOUT_SEC = 300
_API_CALL = re.compile(r"\[(?P<session>[^\]]+)\] agent\.conversation_loop: API call #(?P<n>\d+): ")
_FIELD = re.compile(r" (?P<name>in|out|cache|write)=(?P<value>\d+)")
# The name matches `plugin.yaml`'s `name`, and the file the plugin's `OUTPUT`. `/tmp/hermes` is
# the `HERMES_HOME` upstream `Hermes.run` sets.
REQUEST_TOOLS_PLUGIN = Path(__file__).parent / "hermes_request_tools"
REQUEST_TOOLS_DIR = "/opt/agent-studio/hermes-request-tools"
REQUEST_TOOLS_NAME = "agent-studio-request-tools"
REQUEST_TOOLS_HOME = f"/tmp/hermes/plugins/{REQUEST_TOOLS_NAME}"
REQUEST_TOOLS_FILE = "hermes-request-tools.jsonl"
SUBAGENT_SOURCE = "subagent"
SUBAGENT_SESSIONS_FILE = "hermes-subagent-sessions.jsonl"
DELEGATE_TOOL = "delegate_task"
INSTALL_SCRIPT = (
    "https://raw.githubusercontent.com/NousResearch/hermes-agent/{ref}/scripts/install.sh"
)


def _call_usage(log_text: str, session_ids: set[str]) -> list[dict[str, int]]:
    """Those sessions' `API call #N` lines in call order, as input (including cache), output,
    cache reads and cache writes."""
    calls: list[tuple[int, dict[str, int]]] = []
    for line in log_text.splitlines():
        head = _API_CALL.search(line)
        if not head or head["session"] not in session_ids:
            continue
        fields = {m["name"]: int(m["value"]) for m in _FIELD.finditer(line[head.end() :])}
        if "in" not in fields or "out" not in fields:
            continue
        calls.append((int(head["n"]), fields))
    return [fields for _, fields in sorted(calls, key=lambda item: item[0])]


def _oks(sessions: list[dict[str, Any]]) -> list[tuple[Any, bool | None]]:
    """(call id, success) for each tool message of the exported sessions, from `exit_code` in the
    content JSON."""
    oks: list[tuple[Any, bool | None]] = []
    for session in sessions:
        messages = session.get("messages")
        for message in messages if isinstance(messages, list) else []:
            if not isinstance(message, dict) or message.get("role") != "tool":
                continue
            try:
                content = json.loads(message.get("content") or "")
            except (TypeError, ValueError):
                content = None
            code = content.get("exit_code") if isinstance(content, dict) else None
            oks.append((message.get("tool_call_id"), atif_dump.exited_ok(code)))
    return oks


def _session_totals(path) -> tuple[int, int, int, int] | None:
    """Token totals of the exported sessions (input without cache, output, cache reads, cache
    writes), or None when unreadable."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    sessions = []
    for line in lines:
        try:
            sessions.append(json.loads(line))
        except ValueError:
            continue
    return _session_totals_of(sessions)


class HermesAgentOptions(HermesOptions):
    """Upstream kwargs plus the `context_window` Studio passes; harbor rejects unknown names."""

    context_window: int | None = None


class HermesAgent(HaltOnCancel, Hermes):
    """hermes installed with the chosen version's script and called at the given base URL if set."""

    # `hermes` `exec`s the venv's python, so tool commands and `background=true` services sit two
    # levels below; a depth of 2 would kill them.
    HALT_TREE_DEPTH = 1

    options_model = HermesAgentOptions

    def __init__(self, *args: Any, context_window: int | str | None = None, **kwargs: Any) -> None:
        # Written as `model.context_length`; without it hermes looks it up from `/models`.
        self._context_window = int(context_window) if context_window else None
        super().__init__(*args, **kwargs)

    async def install(self, environment: BaseEnvironment) -> None:
        """Like upstream `install`, but fetch the script from the chosen version's ref."""
        await self.ensure_system_dependencies(environment, ("curl", "git", "ripgrep", "xz"))
        ref = self._version or "main"
        branch_flag = f" --branch {shlex.quote(self._version)}" if self._version else ""
        await self.exec_as_agent(
            environment,
            command=(
                "set -euo pipefail; "
                f"curl -fsSL {INSTALL_SCRIPT.format(ref=shlex.quote(ref))} "
                f"| bash -s -- --skip-setup{branch_flag} && "
                'export PATH="$HOME/.local/bin:$PATH" && '
                'export HERMES_HOME="${HERMES_HOME:-/tmp/hermes}" && '
                'mkdir -p "$HERMES_HOME" "$HERMES_HOME/sessions" "$HERMES_HOME/skills" '
                '"$HERMES_HOME/memories" && '
                "hermes --version"
            ),
        )
        # Failing to place the plugin does not stop the install: observation never blocks a run.
        # A failed upload means a broken image, so that does stop it.
        await environment.upload_dir(REQUEST_TOOLS_PLUGIN, REQUEST_TOOLS_DIR)
        source = shlex.quote(REQUEST_TOOLS_DIR)
        await self.exec_as_agent(
            environment,
            command=(
                f"mkdir -p {REQUEST_TOOLS_HOME} && cp -R {source}/. {REQUEST_TOOLS_HOME}/ "
                f'|| echo "기록 플러그인을 두지 못했다: {source}" >&2'
            ),
        )

    def _build_config_yaml(
        self,
        model: str,
        max_turns: int | None = None,
        *,
        connection: ResolvedModelConnection | None = None,
    ) -> str:
        """Enable the record plugin in upstream's config and add the given base URL and context
        window as the `model` block. Without a base URL that block stays upstream's."""
        config = yaml.safe_load(Hermes._build_config_yaml(model, max_turns, connection=connection))
        # Appended so a future upstream `plugins` list is kept.
        plugins = config.setdefault("plugins", {})
        plugins["enabled"] = [*(plugins.get("enabled") or []), REQUEST_TOOLS_NAME]
        base_url = os.environ.get(BASE_URL_ENV)
        if not base_url or not self.model_name:
            return yaml.dump(config, default_flow_style=False)
        config.pop("provider", None)
        config["model"] = {
            "default": split_model(self.model_name)[1],
            "provider": "custom",
            "base_url": base_url,
            "key_env": KEY_ENV,
        }
        if self._context_window:
            config["model"]["context_length"] = self._context_window
        return yaml.dump(config, default_flow_style=False)

    def _convert_hermes_session_to_atif(
        self, jsonl_text: str, session_id: str
    ) -> Trajectory | None:
        """Add per-call reasoning and tokens to upstream's conversion. Without a match those values
        stay upstream's."""
        trajectory = super()._convert_hermes_session_to_atif(jsonl_text, session_id)
        if trajectory is None:
            return None
        sessions = [json.loads(line) for line in jsonl_text.splitlines() if line.strip()]
        messages = [
            message
            for session in sessions
            if isinstance(session, dict)
            for message in session.get("messages", [])
            if message.get("role") == "assistant"
        ]
        agent_steps = [step for step in trajectory.steps if step.source == "agent"]
        # Upstream makes no step from an assistant message with neither text nor tool calls; that
        # call's share goes on the next step.
        made_step = [bool(m.get("tool_calls")) or bool(_text(m.get("content"))) for m in messages]
        # Reasoning of a message that made no step is dropped, not put on the next call's step.
        if sum(made_step) == len(agent_steps):
            builders = [m for m, built in zip(messages, made_step, strict=True) if built]
            for step, message in zip(agent_steps, builders, strict=True):
                reasoning = message.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning and not step.reasoning_content:
                    step.reasoning_content = reasoning
        log_path = self.logs_dir / AGENT_LOG_FILE
        if not log_path.is_file():
            return trajectory
        calls = _call_usage(
            log_path.read_text(encoding="utf-8", errors="replace"),
            {str(session.get("id")) for session in sessions if isinstance(session, dict)},
        )
        totals = _session_totals_of(sessions)
        cache_read = sum(call.get("cache", 0) for call in calls)
        cache_write = sum(call.get("write", 0) for call in calls)
        if (
            len(calls) != len(messages)
            or sum(made_step) != len(agent_steps)
            or (totals is not None and (cache_read, cache_write) != totals[2:])
        ):
            return trajectory
        pending = {"in": 0, "out": 0, "cache": 0, "write": 0}
        steps = iter(agent_steps)
        step = None
        for call, made in zip(calls, made_step, strict=True):
            for name in pending:
                pending[name] += call.get(name, 0)
            if made:
                step = next(steps)
                step.metrics = _metrics(pending)
                pending = dict.fromkeys(pending, 0)
        if step is not None and any(pending.values()):
            leftover = {name: pending[name] + _metric(step.metrics, name) for name in pending}
            step.metrics = _metrics(leftover)
        prompt = sum(call["in"] for call in calls)
        trajectory.final_metrics = FinalMetrics(
            total_steps=len(trajectory.steps),
            total_prompt_tokens=prompt,
            total_completion_tokens=sum(call["out"] for call in calls),
            total_cached_tokens=cache_read,
        )
        return trajectory

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Attach tool result success, the tools sent with each call (`_with_requests`) and
        sub-agents (`_with_subagents`), and fill tokens from the exported sessions' totals if
        upstream recorded 0.

        Sub-agent session totals are added on top of the parent's, attached or not, since those
        calls happened.
        """
        super().populate_context_post_run(context)
        session_path = self.logs_dir / "hermes-session.jsonl"
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_ok(
                self.logs_dir / TRAJECTORY_FILE, _oks(atif_dump.read_events(session_path))
            ),
        )
        atif_dump.write(
            self.logs_dir,
            lambda: _with_requests(
                self.logs_dir / TRAJECTORY_FILE, session_path, self.logs_dir / REQUEST_TOOLS_FILE
            ),
        )
        atif_dump.write(self.logs_dir, self._with_subagents)
        if context.n_input_tokens or context.n_output_tokens:
            if context.n_cache_tokens is None:
                context.n_cache_tokens = _trajectory_cached(self.logs_dir / TRAJECTORY_FILE)
        else:
            _add_totals(context, _session_totals(session_path))
        _add_totals(context, _session_totals(self.logs_dir / SUBAGENT_SESSIONS_FILE))

    def _with_subagents(self) -> dict[str, Any] | None:
        """Attach sub-agent sessions to the ATIF. None when nothing was attached.

        Each goes under the session its `parent_session_id` points to; orphans are skipped.
        """
        path = self.logs_dir / TRAJECTORY_FILE
        pending = atif_dump.read_events(self.logs_dir / SUBAGENT_SESSIONS_FILE)
        if not pending or not path.exists():
            return None
        trajectory = json.loads(path.read_text(encoding="utf-8"))
        lines = atif_dump.read_events(self.logs_dir / REQUEST_TOOLS_FILE)
        # Per session id: (the trajectory holding that session's steps, the session).
        owners = {
            str(session.get("id")): (trajectory, session)
            for session in atif_dump.read_events(self.logs_dir / "hermes-session.jsonl")
        }
        # Start order keeps the output stable across conversions.
        pending.sort(key=lambda session: _started(session) or 0.0)
        attached = False
        while placed := [s for s in pending if str(s.get("parent_session_id")) in owners]:
            for session in placed:
                pending.remove(session)
                parent, parent_session = owners[str(session.get("parent_session_id"))]
                child = self._subagent_trajectory(session, lines)
                if child is None:
                    continue
                parent.setdefault("subagent_trajectories", []).append(child)
                parent["schema_version"] = atif_dump.SCHEMA_VERSION
                _refer(parent, parent_session, session)
                owners[str(session.get("id"))] = (child, session)
                attached = True
        return trajectory if attached else None

    def _subagent_trajectory(
        self, session: dict[str, Any], lines: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """ATIF of one child session converted by the parent's rules. None without steps."""
        session_id = str(session.get("id"))
        converted = self._convert_hermes_session_to_atif(json.dumps(session), session_id)
        if converted is None:
            return None
        child = converted.to_json_dict()
        child["trajectory_id"] = session_id
        atif_dump.put_ok(child, _oks([session]))
        _put_requests(child, [session], lines)
        return child

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """With a base URL, switch the provider passed to `hermes chat` to `custom` like the config.
        For the session export command, extract `agent.log` before it and sub-agent sessions after
        it, and extend the time limit."""
        if "hermes sessions export " in command:
            # The log goes first, so per-call tokens survive even if the export runs out of time.
            copy_log = f"cp {CONTAINER_AGENT_LOG} /logs/agent/{AGENT_LOG_FILE} 2>/dev/null || true"
            # Output is discarded because upstream reads the session id from this command's stdout
            # (`Hermes._extract_native_session_id`).
            export_subagents = (
                f"hermes sessions export /logs/agent/{SUBAGENT_SESSIONS_FILE} "
                f"--source {SUBAGENT_SOURCE} >/dev/null 2>&1 || true"
            )
            command = f"{copy_log}; {command}; {export_subagents}"
            timeout_sec = max(timeout_sec or 0, EXPORT_TIMEOUT_SEC)
        if self.model_name and os.environ.get(BASE_URL_ENV) and "hermes --yolo chat" in command:
            model = f"--model {shlex.quote(split_model(self.model_name)[1])}"
            command = command.replace(
                f"{model} --provider {UPSTREAM_PROVIDER}", f"{model} --provider custom", 1
            )
        return await super().exec_as_agent(
            environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec
        )


def _with_requests(path: Path, session_path: Path, lines_path: Path) -> dict[str, Any] | None:
    """`_put_requests` on `path`'s ATIF with the sessions in `session_path` and the record lines in
    `lines_path`. None when nothing was attached."""
    lines = atif_dump.read_events(lines_path)
    if not lines or not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    if not _put_requests(trajectory, atif_dump.read_events(session_path), lines):
        return None
    return trajectory


def _put_requests(
    trajectory: dict[str, Any], sessions: list[dict[str, Any]], lines: list[dict[str, Any]]
) -> bool:
    """Attach each ATIF agent step's tools and response id from the record plugin's lines.

    The N-th line of a session goes to its N-th assistant message, ordered by session then number,
    as numbering may restart per session. On any count mismatch nothing is attached.
    """
    order = {str(session.get("id")): index for index, session in enumerate(sessions)}
    messages = [
        message
        for session in sessions
        for message in session.get("messages") or []
        if isinstance(message, dict) and message.get("role") == "assistant"
    ]
    made_step = [bool(m.get("tool_calls")) or bool(_text(m.get("content"))) for m in messages]
    # Definitions are written only on change, so they are carried per session, not in file order.
    by_session: dict[str, list[dict[str, Any]]] = {}
    for line in lines:
        session = str(line.get("session_id"))
        if session in order and isinstance(line.get("api_call_count"), int):
            by_session.setdefault(session, []).append(line)
    entries = [
        entry
        for session in sorted(by_session, key=order.__getitem__)
        for entry in sorted(
            atif_dump.carried(by_session[session]), key=lambda entry: entry[0]["api_call_count"]
        )
    ]
    # A missing line plus a duplicate would pass a count check, so duplicates attach nothing.
    # Numbers may not start at 1 after a compaction session change.
    repeated = sorted(
        session
        for session, rows in by_session.items()
        if len({line["api_call_count"] for line in rows}) != len(rows)
    )
    if repeated:
        atif_dump.logger.warning(
            f"[hermes] 세션 안에서 기록 줄의 번호가 겹쳐 tools 와 응답 id 를 싣지 않는다:"
            f" {repeated}"
        )
        return False
    # Per session, so one session's error is not carried into later ones.
    replies = {
        str(session.get("id")): sum(
            isinstance(message, dict) and message.get("role") == "assistant"
            for message in session.get("messages") or []
        )
        for session in sessions
    }
    uneven = {
        session: (len(by_session.get(session, [])), count)
        for session, count in replies.items()
        if len(by_session.get(session, [])) != count
    }
    if uneven:
        atif_dump.logger.warning(
            f"[hermes] 세션별 기록 줄 수가 assistant 메시지 수와 달라 tools 와 응답 id 를 싣지"
            f" 않는다(세션: (줄, 메시지)): {uneven}"
        )
        return False
    # Broken lines may arrive as non-dict steps (same reason as `atif_dump.with_ok`).
    steps = [
        step
        for step in trajectory.get("steps") or []
        if isinstance(step, dict) and step.get("source") == "agent"
    ]
    if len(entries) != len(messages) or sum(made_step) != len(steps):
        atif_dump.logger.warning(
            f"[hermes] 기록 줄 {len(entries)}, assistant 메시지 {len(messages)}, "
            f"step 을 만든 메시지 {sum(made_step)}, ATIF agent 스텝 {len(steps)} 이 맞지 않아 "
            "tools 와 응답 id 를 싣지 않는다"
        )
        return False
    picked = [
        atif_dump.recorded_call(entry)
        for entry, made in zip(entries, made_step, strict=True)
        if made
    ]
    return atif_dump.with_ordered_calls(trajectory, steps, picked)


def _refer(parent: dict[str, Any], parent_session: dict[str, Any], child: dict[str, Any]) -> None:
    """Give the `delegate_task` result that spawned the `child` session a reference to its
    trajectory.

    hermes does not write the child id in the result, so the first `delegate_task` to finish after
    the child started is taken. Safe because that tool runs sequentially and, in a `chat -q`
    session, synchronously (v2026.9.24).
    """
    began = _started(child)
    if began is None:
        return
    finished = sorted(
        (
            (message["timestamp"], message.get("tool_call_id"))
            for message in parent_session.get("messages") or []
            if isinstance(message, dict)
            and message.get("role") == "tool"
            and message.get("tool_name") == DELEGATE_TOOL
            and _number(message.get("timestamp")) is not None
        ),
        key=lambda pair: pair[0],
    )
    call_id = next((call for stamp, call in finished if stamp >= began), None)
    if call_id is None:
        return
    for step in parent.get("steps") or []:
        observation = step.get("observation") if isinstance(step, dict) else None
        results = observation.get("results") if isinstance(observation, dict) else None
        for result in results if isinstance(results, list) else []:
            if isinstance(result, dict) and result.get("source_call_id") == call_id:
                refs = result.setdefault("subagent_trajectory_ref", [])
                refs.append({"trajectory_id": str(child.get("id"))})
                return


def _started(session: dict[str, Any]) -> int | float | None:
    """The session start time (epoch seconds) hermes writes as `started_at` in the session row."""
    return _number(session.get("started_at"))


def _text(content) -> str:
    """Read text the way upstream does: for a list, join only the text parts."""
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content) if content else ""


def _metrics(usage: dict[str, int]) -> Metrics:
    return Metrics(
        prompt_tokens=usage["in"],
        completion_tokens=usage["out"],
        cached_tokens=usage["cache"] or None,
        # `in` includes cache writes, as with claude-code (`spans._CACHE_WRITE_KEYS`).
        extra={"cache_creation_input_tokens": usage["write"]} if usage["write"] else None,
    )


def _metric(metrics: Metrics | None, name: str) -> int:
    if metrics is None:
        return 0
    if name == "write":
        return int((metrics.extra or {}).get("cache_creation_input_tokens") or 0)
    value = {
        "in": metrics.prompt_tokens,
        "out": metrics.completion_tokens,
        "cache": metrics.cached_tokens,
    }
    return int(value[name] or 0)


def _session_totals_of(sessions: list) -> tuple[int, int, int, int] | None:
    """Totals of the session lines (input without cache, output, cache reads, cache writes), or None
    without sessions."""
    names = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    rows = [session for session in sessions if isinstance(session, dict)]
    if not rows:
        return None
    return tuple(sum(int(row.get(name) or 0) for row in rows) for name in names)  # type: ignore[return-value]


def _add_totals(context: AgentContext, totals: tuple[int, int, int, int] | None) -> None:
    """Add session totals (`_session_totals`) to the context's tokens. hermes's `input_tokens`
    excludes cache, so input adds the sum of the three."""
    if totals is None:
        return
    uncached, output, cache_read, cache_write = totals
    context.n_input_tokens = (context.n_input_tokens or 0) + uncached + cache_read + cache_write
    context.n_output_tokens = (context.n_output_tokens or 0) + output
    context.n_cache_tokens = (context.n_cache_tokens or 0) + cache_read


def _trajectory_cached(path) -> int | None:
    """Cache tokens from the trajectory totals, or None when unreadable."""
    try:
        final = json.loads(path.read_text(encoding="utf-8")).get("final_metrics") or {}
    except (OSError, ValueError):
        return None
    cached = final.get("total_cached_tokens")
    return int(cached) if isinstance(cached, int) else None
