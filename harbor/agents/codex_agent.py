"""Run codex as is, but pass the model id with only the provider slug removed.

harbor 0.25.0 `Codex.run` passes the whole string through LiteLLM's provider parsing, which
cannot resolve gateway slugs, so `litellm/z-ai/glm-5.2` would reach a gateway that expects
`z-ai/glm-5.2`. `test_codex_agent.py` checks the override still takes effect.

After upstream writes ATIF, this adds what its converter does not read from the rollout: exit
codes as tool success, response ids (unwrapped from LiteLLM's base64), reasoning text and tokens,
call windows, and sub-agent rollouts as ATIF-v1.7 `subagent_trajectories`. Upstream picks the
rollout with the largest name, which can be a sub-agent's, so the parent rollout is chosen here.

The tools sent with each call exist only in request bodies, which codex prints to stderr with
`codex_http_client::transport=trace`. For that the gateway is set up as a provider with websocket
disabled (otherwise no lines are printed), `RUST_LOG` gains that target (a task's own `RUST_LOG`
wins), and stderr goes through `request_tools/codex.mjs`, which drops the bodies. A response's
call ids come from the next request, so a run cut short leaves the last tool step without tools.
"""

from __future__ import annotations

import base64
import binascii
import json
import shlex
import tempfile
from pathlib import Path
from typing import Any

from harbor.agents.installed.codex import Codex
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Trajectory
from spans import TRAJECTORY_FILE, _number, epoch

from agents import atif_dump
from agents.gateway_model import split_model
from agents.halt_on_cancel import HaltOnCancel

# codex 0.162.0 rollout event carrying a command's call id and exit code.
ITEM_COMPLETED = "item_completed"

# Sub-agent rollouts record the parent thread id under `source.subagent.thread_spawn` (0.158.0).
SESSION_META = "session_meta"
SUBAGENT = "subagent"
THREAD_SPAWN = "thread_spawn"
# `id` is the call id and `receiver_thread_ids` the spawned thread ids (codex 0.158.0).
COLLAB_TOOL_CALL = "CollabAgentToolCall"
SPAWN_AGENT = "spawn_agent"
FOLDED_METRICS = (
    "total_prompt_tokens",
    "total_completion_tokens",
    "total_cached_tokens",
    "total_cost_usd",
)

# codex 0.162.0; upstream closes a call at `token_count`.
TOKEN_USAGE_RECORD = "token_usage_record"
TOKEN_COUNT = "token_count"
# Upstream counts these as model output only with a `call_id`.
TOOL_CALLS = ("function_call", "custom_tool_call")
# codex 0.162.0 leaves `summary` empty and puts the text in `content`, which upstream ignores.
REASONING = "reasoning"
REASONING_TEXT = "reasoning_text"
# Upstream writes the first name; `spans._usage` reads the second.
REASONING_OUTPUT_TOKENS = "reasoning_output_tokens"
COMPLETION_DETAILS = "completion_tokens_details"

# LiteLLM 1.105.1 `ResponsesAPIRequestUtils._decode_responses_api_response_id`.
WRAPPED_PREFIX = "resp_"
WRAPPED_FIELD = "response_id:"

REQUEST_TOOLS_SCRIPT = Path(__file__).parent / "request_tools" / "codex.mjs"
REQUEST_TOOLS_REMOTE = "/opt/agent-studio/codex-request-tools.mjs"
# Imported by the filter as `./messages.mjs`, so it must sit next to it.
MESSAGES_SCRIPT = Path(__file__).parent / "request_tools" / "messages.mjs"
MESSAGES_REMOTE = "/opt/agent-studio/messages.mjs"
REQUEST_TOOLS_FILE = "codex-request-tools.jsonl"

# codex rejects overriding the built-in `openai` provider.
PROVIDER = "agent_studio"
RUST_LOG = "error,opentelemetry_sdk=off,opentelemetry_otlp=off,codex_http_client::transport=trace"

MERGED_STDERR = "2>&1 </dev/null | tee "


class CodexAgent(HaltOnCancel, Codex):
    """codex with the gateway model id fixed and per-call details added to ATIF."""

    # The shell calls npm's node wrapper, and the native `codex` that calls the model runs below it.
    HALT_TREE_DEPTH = 2

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """For `codex exec` commands, print request lines and filter them."""
        if "codex exec " in command:
            command, env = _recording_requests(command, env or {})
        return await super().exec_as_agent(
            environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec
        )

    def _resolved_model_name(self) -> str:
        """Run upstream's check, then return the id for the CLI without the provider slug."""
        super()._resolved_model_name()
        return split_model(self.model_name)[1]

    async def install(self, environment: BaseEnvironment) -> None:
        """Upload the request line filter after upstream installs."""
        await super().install(environment)
        # Not guarded: without the filter nothing would receive codex's stderr.
        await environment.upload_file(REQUEST_TOOLS_SCRIPT, REQUEST_TOOLS_REMOTE)
        await environment.upload_file(MESSAGES_SCRIPT, MESSAGES_REMOTE)

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Add the rollout details and sub-agent rollouts to the ATIF upstream wrote."""
        super().populate_context_post_run(context)
        # Unreadable files give empty values, so nothing raises here.
        main = _main_rollout(self.logs_dir)
        if main is None:
            return
        events = atif_dump.read_events(main)
        requests = atif_dump.read_events(self.logs_dir / REQUEST_TOOLS_FILE)
        self._annotate(self.logs_dir, events, _thread_lines(requests, _thread(events), main=True))
        atif_dump.write(
            self.logs_dir, lambda: self._with_subagents(main, events, requests, context)
        )

    def convert_trajectory(self, logs_dir: Path) -> Trajectory | None:
        """Run the upstream converter on the parent rollout only. None when there is no rollout."""
        rollout = _main_rollout(logs_dir)
        return self._converted(rollout) if rollout else None

    def _converted(self, rollout: Path) -> Trajectory | None:
        """The ATIF the upstream converter builds from one rollout."""
        # Upstream picks the largest `*.jsonl` in the directory, and without `session_meta` it uses
        # the directory name as the session id.
        with tempfile.TemporaryDirectory() as tmp:
            view = Path(tmp) / rollout.parent.name
            view.mkdir()
            (view / rollout.name).symlink_to(rollout.resolve())
            return self._convert_events_to_trajectory(view)

    def _annotate(
        self, logs_dir: Path, events: list[dict[str, Any]], requests: list[dict[str, Any]]
    ) -> None:
        """Attach the rollout's details to `logs_dir`'s ATIF; a failure in one still attaches the
        others."""
        path = logs_dir / TRAJECTORY_FILE
        atif_dump.write(logs_dir, lambda: atif_dump.with_ok(path, self._oks(events)))
        atif_dump.write(logs_dir, lambda: atif_dump.with_called_requests(path, requests))
        atif_dump.write(logs_dir, lambda: atif_dump.with_calls(path, _calls(events)))
        atif_dump.write(logs_dir, lambda: _with_reasoning_tokens(path))

    def _with_subagents(
        self,
        main: Path,
        events: list[dict[str, Any]],
        requests: list[dict[str, Any]],
        context: AgentContext,
    ) -> dict[str, Any] | None:
        """Attach sub-agent rollouts to this trial's ATIF as `subagent_trajectories`. None without
        sub-agents.

        Start order puts each parent first, which also avoids cycles between rollouts.
        """
        path = self.logs_dir / TRAJECTORY_FILE
        if not path.exists():
            return None
        root = json.loads(path.read_text(encoding="utf-8"))
        made = {_thread(events): (root, events)}
        for rollout in _rollout_paths(self.logs_dir):
            if rollout == main or not _spawned(rollout):
                continue
            spawned = atif_dump.read_events(rollout)
            thread = _thread(spawned)
            if thread is None or thread in made:
                continue
            child = self._subagent(rollout, spawned, _thread_lines(requests, thread, main=False))
            if child is None:
                continue
            child["trajectory_id"] = thread
            holder, _ = made.get(_parent_thread(spawned), (root, None))
            holder.setdefault("subagent_trajectories", []).append(child)
            made[thread] = (child, spawned)
        if len(made) == 1:
            return None
        for trajectory, made_from in made.values():
            _with_refs(trajectory, made_from)
        _fold_subagents(root, context)
        return root

    def _subagent(
        self, rollout: Path, events: list[dict[str, Any]], requests: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        trajectory = self._converted(rollout)
        if trajectory is None:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp)
            path = logs_dir / TRAJECTORY_FILE
            path.write_text(json.dumps(trajectory.to_json_dict()), encoding="utf-8")
            self._annotate(logs_dir, events, requests)
            return json.loads(path.read_text(encoding="utf-8"))

    def _oks(self, events: list[dict[str, Any]]) -> list[tuple[Any, bool | None]]:
        """(call id, success) for each `item_completed` in the rollout."""
        oks: list[tuple[Any, bool | None]] = []
        for event in events:
            payload = event.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != ITEM_COMPLETED:
                continue
            item = payload.get("item")
            if isinstance(item, dict):
                oks.append((item.get("id"), atif_dump.exited_ok(item.get("exit_code"))))
        return oks


def _rollout_paths(logs_dir: Path) -> list[Path]:
    """Rollouts under `logs_dir/sessions` in path order, which is start order."""
    sessions = logs_dir / "sessions"
    return sorted(sessions.rglob("*.jsonl")) if sessions.is_dir() else []


def _main_rollout(logs_dir: Path) -> Path | None:
    """The rollout with the largest path under `logs_dir/sessions` that is not a sub-agent's.

    All of `sessions/` is searched, since a sub-agent may start in the next day's directory.
    """
    rollouts = [path for path in _rollout_paths(logs_dir) if not _spawned(path)]
    return rollouts[-1] if rollouts else None


def _spawned(path: Path) -> bool:
    """Whether the rollout's `session_meta` says it belongs to a sub-agent. False if unreadable.

    Reads only up to `session_meta`, the first line of every rollout seen.
    """
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == SESSION_META:
                    payload = event.get("payload")
                    return _subagent_of(payload if isinstance(payload, dict) else {}) is not None
    except OSError:
        return False
    return False


def _subagent_of(session: dict[str, Any]) -> Any:
    """`source.subagent` of a `session_meta` payload, or None for a non-sub-agent rollout.

    codex 0.158.0 serializes some kinds (`review`, `compact`) as strings, not dicts.
    """
    source = session.get("source")
    return source.get(SUBAGENT) if isinstance(source, dict) else None


def _session(events: list[dict[str, Any]]) -> dict[str, Any]:
    """The payload of the rollout's first `session_meta`, or an empty dict."""
    for event in events:
        if event.get("type") == SESSION_META:
            payload = event.get("payload")
            return payload if isinstance(payload, dict) else {}
    return {}


def _thread(events: list[dict[str, Any]]) -> str | None:
    """The rollout's thread id (`session_meta.payload.id`), or None if not a string."""
    thread = _session(events).get("id")
    return thread if isinstance(thread, str) else None


def _parent_thread(events: list[dict[str, Any]]) -> str | None:
    """The parent thread id of a sub-agent rollout spawned with `spawn_agent`, else None."""
    subagent = _subagent_of(_session(events))
    spawn = subagent.get(THREAD_SPAWN) if isinstance(subagent, dict) else None
    parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    return parent if isinstance(parent, str) else None


def _thread_lines(
    lines: list[dict[str, Any]], thread: str | None, *, main: bool
) -> list[dict[str, Any]]:
    """The request lines of that thread. The parent (`main`) also gets lines without a thread."""
    return [
        line
        for line in lines
        if (isinstance(line.get("thread"), str) and line["thread"] == thread)
        or (main and "thread" not in line)
    ]


def _spawns(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(call id, spawned sub-agent thread id) for each `spawn_agent` in the rollout."""
    found: list[tuple[str, str]] = []
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != ITEM_COMPLETED:
            continue
        item = payload.get("item")
        if (
            not isinstance(item, dict)
            or item.get("type") != COLLAB_TOOL_CALL
            or item.get("tool") != SPAWN_AGENT
            or not isinstance(item.get("id"), str)
        ):
            continue
        threads = item.get("receiver_thread_ids")
        for thread in threads if isinstance(threads, list) else []:
            if isinstance(thread, str):
                found.append((item["id"], thread))
    return found


def _with_refs(trajectory: dict[str, Any], events: list[dict[str, Any]]) -> None:
    """Give `trajectory`'s `spawn_agent` results the refs of the sub-agents attached under it."""
    present = {
        sub.get("trajectory_id")
        for sub in trajectory.get("subagent_trajectories") or []
        if isinstance(sub, dict)
    }
    spawned: dict[str, list[str]] = {}
    for call_id, thread in _spawns(events):
        if thread in present:
            spawned.setdefault(call_id, []).append(thread)
    for step in trajectory.get("steps") or []:
        observation = step.get("observation") if isinstance(step, dict) else None
        results = observation.get("results") if isinstance(observation, dict) else None
        for result in results if isinstance(results, list) else []:
            call_id = result.get("source_call_id") if isinstance(result, dict) else None
            if isinstance(call_id, str) and call_id in spawned:
                result["subagent_trajectory_ref"] = [
                    {"trajectory_id": thread} for thread in spawned.pop(call_id)
                ]


def _fold_subagents(root: dict[str, Any], context: AgentContext) -> None:
    """Add the sub-agents' tokens and cost to the root's `final_metrics` and fill the context from
    them, as harbor 0.25.0 `QwenCode._fold_subagent_metrics` does.
    """
    sums = dict.fromkeys(FOLDED_METRICS, 0.0)
    pending = list(root.get("subagent_trajectories") or [])
    while pending:
        sub = pending.pop()
        pending.extend(sub.get("subagent_trajectories") or [])
        metrics = sub.get("final_metrics") if isinstance(sub.get("final_metrics"), dict) else {}
        for key in FOLDED_METRICS:
            value = metrics.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                sums[key] += value
    final = root.get("final_metrics")
    if not isinstance(final, dict):
        final = root["final_metrics"] = {}
    for key, value in sums.items():
        if value:
            total = (final.get(key) or 0) + value
            final[key] = total if key == "total_cost_usd" else int(total)
    context.cost_usd = final.get("total_cost_usd")
    context.n_input_tokens = final.get("total_prompt_tokens") or 0
    context.n_cache_tokens = final.get("total_cached_tokens") or 0
    context.n_output_tokens = final.get("total_completion_tokens") or 0


def _with_reasoning_tokens(path: Path) -> dict[str, Any] | None:
    """Copy `reasoning_output_tokens` into `completion_tokens_details.reasoning_tokens` for each
    step of `path`'s ATIF. None when there is nothing to copy.

    0 is copied too, since it differs from unknown (null).
    """
    if not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for step in trajectory.get("steps") or []:
        metrics = step.get("metrics") if isinstance(step, dict) else None
        extra = metrics.get("extra") if isinstance(metrics, dict) else None
        reasoning = _number(extra.get(REASONING_OUTPUT_TOKENS)) if isinstance(extra, dict) else None
        if reasoning is not None:
            extra[COMPLETION_DETAILS] = {"reasoning_tokens": reasoning}
            changed = True
    return trajectory if changed else None


def _calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For each call upstream turns into an agent step: its response id, (start, end) in epoch
    seconds, and reasoning.

    Boundaries match upstream's. The start is the previous call's `token_count`, since upstream's
    step time is the output time and would shift windows by one call.
    """
    calls: list[dict[str, Any]] = []
    current: str | None = None
    produced = False
    recorded = False
    opened: float | None = None
    closed: float | None = None
    thoughts: list[str] = []
    for event in events:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = event.get("type")
        stamp = epoch(event.get("timestamp"))
        if kind == TOKEN_USAGE_RECORD:
            value = payload.get("response_id")
            current = _unwrapped(value) if isinstance(value, str) else None
            recorded = True
            closed = stamp
        elif kind == "response_item":
            item = payload.get("type")
            if item == REASONING:
                thoughts.extend(
                    part["text"]
                    for part in payload.get("content") or []
                    if isinstance(part, dict)
                    and part.get("type") == REASONING_TEXT
                    and isinstance(part.get("text"), str)
                    and part["text"]
                )
            elif (
                item == "web_search_call"
                or (item == "message" and payload.get("role") == "assistant")
                or (item in TOOL_CALLS and payload.get("call_id"))
            ):
                if not recorded:
                    closed = stamp
                produced = True
            elif item == "message" and payload.get("role") == "user" and not produced:
                opened = stamp if stamp is not None else opened
        elif kind == "event_msg" and payload.get("type") == TOKEN_COUNT:
            if produced:
                calls.append(
                    {
                        "response_id": current,
                        "window": (opened, closed),
                        "reasoning": "\n".join(thoughts) or None,
                    }
                )
            thoughts = []
            current = None
            produced = recorded = False
            opened, closed = stamp, None
    return calls


def _unwrapped(response_id: str) -> str:
    """The original id inside a Responses API response id LiteLLM wrapped, or the id as is."""
    if not response_id.startswith(WRAPPED_PREFIX):
        return response_id
    try:
        decoded = base64.b64decode(response_id[len(WRAPPED_PREFIX) :], validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return response_id
    for part in decoded.split(";"):
        if part.startswith(WRAPPED_FIELD) and part[len(WRAPPED_FIELD) :]:
            return part[len(WRAPPED_FIELD) :]
    return response_id


def _recording_requests(command: str, env: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Rewrite a `codex exec` command and env to print and filter request lines, or return them
    unchanged when that is not possible."""
    base_url = env.get("OPENAI_BASE_URL")
    if not base_url or not env.get("OPENAI_API_KEY") or MERGED_STDERR not in command:
        return command, env
    # Process substitution needs bash, which agent commands already run in.
    # TOML basic strings have the same form as JSON strings.
    provider = (
        f'{{name="{PROVIDER}",base_url={json.dumps(base_url)},env_key="OPENAI_API_KEY",'
        'wire_api="responses",supports_websockets=false}'
    )
    flags = (
        f"-c {shlex.quote(f'model_providers.{PROVIDER}={provider}')} -c model_provider={PROVIDER} "
    )
    command = command.replace("codex exec ", f"codex exec {flags}", 1)
    output = f"/logs/agent/{REQUEST_TOOLS_FILE}"
    command = command.replace(
        MERGED_STDERR, f"2> >(node {REQUEST_TOOLS_REMOTE} {output}) </dev/null | tee ", 1
    )
    return command, {**env, "RUST_LOG": RUST_LOG}
