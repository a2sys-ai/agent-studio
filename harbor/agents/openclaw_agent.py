"""Run openclaw as is, but upload the config file even where the logs directory is not shared.

harbor 0.25.0 `OpenClaw.run` copies the config from `/logs/agent`, which exists in the container
only when logs are mounted, so this adapter uploads the file first, as upstream `oracle.py` does.

It also adjusts the run for OpenClaw 2.0 and Studio's traces:
- The gateway model entry gets `reasoning: true`, or OpenClaw rejects `--thinking`, and an output
  limit from Studio (`max_output_tokens`), since the 8192 default can leave no room for an answer.
- The result JSON is read even when a log line follows it.
- Session history kept in SQLite is exported with `openclaw sessions export-trajectory`.
- Tool success, session tool definitions (from `context.compiled`), response ids and reasoning are
  added to the ATIF upstream writes.
- The tools sent with each call come from the `diagnostics-otel` plugin's OTLP spans, received by
  `request_tools/openclaw.mjs`; a run stopped by timeout exports none.
- Subagent tools are denied, because subagents cannot finish without the openclaw gateway, which
  `openclaw agent --local` does not start.
"""

from __future__ import annotations

import inspect
import json
import shlex
from pathlib import Path
from typing import Any

from harbor.agents.installed.openclaw import OpenClaw, OpenClawOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from spans import TRAJECTORY_FILE, epoch

from agents import atif_dump
from agents.halt_on_cancel import HaltOnCancel

# Same as upstream's `_nvm24`; it must match the node version upstream install set up.
NVM_24 = ". ~/.nvm/nvm.sh && nvm use 24 >/dev/null"

SESSION_FILE = "openclaw.session.jsonl"

# Repeated in `_export_session_transcript`, which runs alone in the container.
TOOLS_FILE = "openclaw.tools.json"
# `diagnostics-otel` never exports the system prompt (2026.9.5), so it comes from the export.
SYSTEM_PROMPT_FILE = "openclaw.system-prompt.json"

REQUEST_TOOLS_SCRIPT = Path(__file__).parent / "request_tools" / "openclaw.mjs"
REQUEST_TOOLS_REMOTE = "/opt/agent-studio/openclaw-request-tools.mjs"
# Imported by the receiver as `./messages.mjs`, so it must sit next to it.
MESSAGES_SCRIPT = Path(__file__).parent / "request_tools" / "messages.mjs"
MESSAGES_REMOTE = "/opt/agent-studio/messages.mjs"
REQUEST_TOOLS_FILE = "openclaw-request-tools.jsonl"
# Not the OTLP default 4318, which a task-started collector may use.
OTLP_PORT = 43180
RECEIVER_PID = "/tmp/agent-studio-openclaw-otlp.pid"
# It also runs in cleanup of cancelled runs, where a hanging exec would keep the trial alive.
RECEIVER_TIMEOUT_SEC = 60
OTEL_PLUGIN = "diagnostics-otel"

# Subagent tools hidden from the model; they cannot finish in `--local` runs.
SUBAGENT_TOOLS = ("sessions_spawn", "subagents", "sessions_yield")

AGENT_COMMAND = "openclaw agent --local "


def _oks(path) -> list[tuple[Any, bool | None]]:
    """(call id, success) per session toolResult: failure on `isError` or a non-zero `exitCode`."""
    oks: list[tuple[Any, bool | None]] = []
    for row in atif_dump.read_events(path):
        message = row.get("message")
        if row.get("type") != "message" or not isinstance(message, dict):
            continue
        if message.get("role") != "toolResult":
            continue
        is_error = message.get("isError")
        details = message.get("details")
        exited = atif_dump.exited_ok(details.get("exitCode") if isinstance(details, dict) else None)
        if not isinstance(is_error, bool) and exited is None:
            ok = None
        else:
            ok = is_error is not True and exited is not False
        oks.append((message.get("toolCallId"), ok))
    return oks


def _calls(path) -> list[dict[str, Any]]:
    """Response id, the call's (start, end) epoch seconds and reasoning per assistant message.

    The start is the message's `timestamp`, stamped when the stream opens; the line's `timestamp`
    is the end. Reasoning comes from `thinking` blocks, which upstream's converter drops.
    """
    calls: list[dict[str, Any]] = []
    for row in atif_dump.read_events(path):
        message = row.get("message")
        if row.get("type") != "message" or not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            calls.append(
                {
                    "response_id": message.get("responseId"),
                    "reasoning": atif_dump.joined(message.get("content"), "thinking", "thinking"),
                    "window": (
                        atif_dump.millis(message.get("timestamp")),
                        epoch(row.get("timestamp")),
                    ),
                }
            )
    return calls


def _truncated(value: Any) -> bool:
    """Whether openclaw truncated anything while recording, so the schema differs from what was
    sent (v2026.10.9 `limitTrajectoryPayloadValue`)."""
    if isinstance(value, dict):
        reason = value.get("reason")
        if value.get("truncated") is True and str(reason).startswith("trajectory-"):
            return True
        return any(_truncated(item) for item in value.values())
    if isinstance(value, list):
        return any(_truncated(item) for item in value)
    return False


def _with_system_prompt(lines: list[dict[str, Any]], logs_dir: Path) -> list[dict[str, Any]]:
    """Prepend the system prompt to recorded lines that carry the full sent messages.

    The prompt is the first `context.compiled`'s; harbor runs one prompt per trial.
    """
    try:
        system = json.loads((logs_dir / SYSTEM_PROMPT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return lines
    if not isinstance(system, str) or not system:
        return lines
    head = {"role": "system", "content": system}
    return [
        {**line, "input": [head, *line["input"]]}
        if isinstance(line.get("input"), list) and line.get("input_continues") is not True
        else line
        for line in lines
    ]


def _with_session_tools(logs_dir: Path) -> dict[str, Any] | None:
    """Put session definitions in upstream ATIF's `agent.tool_definitions`. None when nothing
    changes, including when any entry is truncated or cannot be converted.
    """
    tools_path = logs_dir / TOOLS_FILE
    trajectory_path = logs_dir / TRAJECTORY_FILE
    if not tools_path.exists() or not trajectory_path.exists():
        return None
    tools = json.loads(tools_path.read_text(encoding="utf-8"))
    if not isinstance(tools, list) or _truncated(tools):
        return None
    definitions = atif_dump.function_tools(tools)
    if definitions is None:
        return None
    trajectory = json.loads(trajectory_path.read_text(encoding="utf-8"))
    trajectory["agent"]["tool_definitions"] = definitions
    return trajectory


def _export_session_transcript(logs_dir: str = "/logs/agent", openclaw: str = "openclaw") -> None:
    """Stdlib-only function run in the container with `python3 -c`; serialized whole.

    Writes the first `context.compiled`'s tools and system prompt. Versions before 2026.8.1 keep
    them in `<session>.trajectory.jsonl`; later ones need a session export, which also writes
    `openclaw.session.jsonl`. Failures end quietly, like upstream's copy.
    """
    import json
    import os
    import subprocess
    from pathlib import Path

    def first_tools(lines):
        # Only the first `context.compiled` counts; later lists are not the starting definitions.
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("source") != "runtime" or event.get("type") != "context.compiled":
                continue
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            if isinstance(data.get("systemPrompt"), str):
                (logs / "openclaw.system-prompt.json").write_text(
                    json.dumps(data["systemPrompt"]), encoding="utf-8"
                )
            sent = data.get("providerVisibleTools", data.get("tools"))
            return sent if isinstance(sent, list) else None
        return None

    logs = Path(logs_dir)
    dst = logs / "openclaw.session.jsonl"
    stdout = logs / "openclaw.txt"
    if not stdout.is_file():
        return
    text = stdout.read_text(encoding="utf-8", errors="replace")
    start = text.rfind("\n{") + 1
    try:
        envelope, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return
    meta = (envelope.get("meta") or {}).get("agentMeta") or {}
    if dst.is_file():
        session_file = meta.get("sessionFile")
        if not isinstance(session_file, str) or not session_file:
            return
        stem = session_file[:-6] if session_file.endswith(".jsonl") else session_file
        try:
            lines = Path(stem + ".trajectory.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        tools = first_tools(lines)
        if tools is not None:
            (logs / "openclaw.tools.json").write_text(json.dumps(tools), encoding="utf-8")
        return
    key = meta.get("sessionKey") or meta.get("sessionFile")
    if not isinstance(key, str) or not key:
        return
    workspace = "/tmp/openclaw-export"
    os.makedirs(workspace, exist_ok=True)
    done = subprocess.run(
        [openclaw, "sessions", "export-trajectory", "--session-key", key]
        + ["--workspace", workspace, "--output", "harbor", "--json"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0 or "{" not in done.stdout:
        return
    try:
        result, _ = json.JSONDecoder().raw_decode(done.stdout[done.stdout.index("{") :])
        events = (Path(result["outputDir"]) / "events.jsonl").read_text(encoding="utf-8")
    except (ValueError, KeyError, TypeError, OSError):
        return
    rows = []
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        message = (event.get("data") or {}).get("message")
        if event.get("source") != "transcript" or not isinstance(message, dict):
            continue
        if message.get("role") in ("user", "assistant", "toolResult"):
            rows.append(
                json.dumps({"type": "message", "timestamp": event.get("ts"), "message": message})
            )
    if rows:
        dst.write_text("\n".join(rows) + "\n", encoding="utf-8")
    tools = first_tools(events.splitlines())
    if tools is not None:
        (logs / "openclaw.tools.json").write_text(json.dumps(tools), encoding="utf-8")


def _receiver_command(start: bool) -> str:
    """Command to start or stop the OTLP receiver.

    `;` after nvm, since with `&&` `$!` would be a subshell and the stop command would miss node.
    """
    if not start:
        return f'kill "$(cat {RECEIVER_PID})"; rm -f {RECEIVER_PID}'
    output = f"/logs/agent/{REQUEST_TOOLS_FILE}"
    return (
        f"{NVM_24}; nohup node {REQUEST_TOOLS_REMOTE} {OTLP_PORT} {output} "
        f">/dev/null 2>&1 </dev/null & echo $! > {RECEIVER_PID}"
    )


def _provider_models(cfg: dict[str, Any], provider: str | None) -> list[dict[str, Any]]:
    """That provider's model entries in the config. Empty list if none."""
    providers = cfg.get("models", {}).get("providers", {})
    models = providers.get(provider, {}).get("models") if provider else None
    return models if isinstance(models, list) else []


class OpenClawAgentOptions(OpenClawOptions):
    """Upstream kwargs plus Studio's `max_output_tokens`; harbor rejects undeclared ones."""

    max_output_tokens: int | None = None


class OpenClawAgent(HaltOnCancel, OpenClaw):
    """openclaw that gets the config file without a shared logs dir and records tool success."""

    # `OPENCLAW_NO_RESPAWN=1` keeps the model-calling process right under the shell; otherwise
    # whether openclaw relaunches itself depends on the task image's node env (2026.8.1).
    HALT_TREE_DEPTH = 1

    # Read by upstream `_merge_harbor_headless_tool_denies`.
    _HEADLESS_TOOL_DENY = (*OpenClaw._HEADLESS_TOOL_DENY, *SUBAGENT_TOOLS)

    options_model = OpenClawAgentOptions

    def __init__(self, *args: Any, max_output_tokens: str | int | None = None, **kwargs: Any):
        self._max_output_tokens = int(max_output_tokens) if max_output_tokens else None
        # Without the plugin, neither the config nor the receiver is set up.
        self._otel_installed = False
        super().__init__(*args, **kwargs)

    async def _copy_openclaw_session_file_to_agent_logs(
        self, environment: BaseEnvironment, env: dict[str, str]
    ) -> None:
        """After upstream's copy, if nothing was left, export the session to the same place."""
        await super()._copy_openclaw_session_file_to_agent_logs(environment, env)
        script = inspect.getsource(_export_session_transcript) + "\n_export_session_transcript()\n"
        try:
            await self.exec_as_agent(
                environment,
                command=f"{NVM_24} && python3 -c {shlex.quote(script)}",
                env=env,
            )
        except Exception:
            self.logger.debug("Could not export the OpenClaw session (non-fatal)", exc_info=True)

    def _parse_stdout(self) -> dict[str, Any] | None:
        """When upstream cannot parse, read the JSON from the last `{` at a line start."""
        parsed = super()._parse_stdout()
        if parsed is not None:
            return parsed
        output_path = self.logs_dir / "openclaw.txt"
        if not output_path.exists():
            return None
        text = output_path.read_text(encoding="utf-8", errors="replace")
        start = text.rfind("\n{") + 1
        if not text[start:].startswith("{"):
            return None
        try:
            envelope, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            return None
        return envelope if isinstance(envelope, dict) else None

    def populate_context_post_run(self, context: AgentContext) -> None:
        """Add tool success, session definitions, per-call tools and response ids to ATIF."""
        super().populate_context_post_run(context)
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_ok(
                self.logs_dir / TRAJECTORY_FILE, _oks(self.logs_dir / SESSION_FILE)
            ),
        )
        atif_dump.write(self.logs_dir, lambda: _with_session_tools(self.logs_dir))
        path = self.logs_dir / TRAJECTORY_FILE
        requests = self.logs_dir / REQUEST_TOOLS_FILE
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_called_requests(
                path, _with_system_prompt(atif_dump.read_events(requests), self.logs_dir)
            ),
        )
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_calls(
                self.logs_dir / TRAJECTORY_FILE,
                _calls(self.logs_dir / SESSION_FILE),
            ),
        )

    async def install(self, environment: BaseEnvironment) -> None:
        """After upstream install, upload the OTLP receiver and fetch the same version of
        `diagnostics-otel`; a failed plugin install only leaves per-call tools empty.
        """
        await super().install(environment)
        await environment.upload_file(REQUEST_TOOLS_SCRIPT, REQUEST_TOOLS_REMOTE)
        await environment.upload_file(MESSAGES_SCRIPT, MESSAGES_REMOTE)
        spec = shlex.quote(f"@openclaw/{OTEL_PLUGIN}@{self._version or 'latest'}")
        try:
            await self.exec_as_agent(
                environment,
                command=f"{NVM_24} && openclaw plugins install --accept-capabilities {spec}",
            )
            self._otel_installed = True
        except Exception:
            self.logger.debug(
                "Could not install the OpenClaw OTel plugin (non-fatal)", exc_info=True
            )

    def _build_full_openclaw_config(self) -> dict[str, Any]:
        """Add the plugin and its trace export to upstream's config; a user's `diagnostics.otel`
        is kept."""
        cfg = super()._build_full_openclaw_config()
        if not self._otel_installed:
            return cfg
        entries = cfg.setdefault("plugins", {}).setdefault("entries", {})
        entries.setdefault(OTEL_PLUGIN, {"enabled": True})
        diagnostics = cfg.setdefault("diagnostics", {})
        diagnostics.setdefault("enabled", True)
        diagnostics.setdefault(
            "otel",
            {
                "enabled": True,
                "endpoint": f"http://127.0.0.1:{OTLP_PORT}",
                "protocol": "http/protobuf",
                "traces": True,
                "metrics": False,
                "logs": False,
                "captureContent": True,
            },
        )
        return cfg

    def _normalize_provider_models_schema(self, cfg: dict[str, Any]) -> None:
        """Mark the model entry upstream filled as a reasoning model. User-written entries stay."""
        before = bool(_provider_models(cfg, self._model_provider()))
        super()._normalize_provider_models_schema(cfg)
        if before:
            return
        for entry in _provider_models(cfg, self._model_provider()):
            entry.setdefault("reasoning", True)
            if self._max_output_tokens:
                entry.setdefault("maxTokens", self._max_output_tokens)

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """Upload the config before upstream copies it where logs are not mounted, and disable the
        relaunch for every command."""
        target = f"{self._CONTAINER_LOGS_AGENT}/{self._UPLOAD_CONFIG_FILENAME}"
        if target in command and not environment.capabilities.mounted:
            await environment.upload_file(self.logs_dir / self._UPLOAD_CONFIG_FILENAME, target)
        env = {**(env or {}), "OPENCLAW_NO_RESPAWN": "1"}
        if AGENT_COMMAND not in command or not self._otel_installed:
            return await super().exec_as_agent(
                environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec
            )
        await self._receiver(environment, start=True)
        try:
            return await super().exec_as_agent(
                environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec
            )
        finally:
            await self._receiver(environment, start=False)

    async def _receiver(self, environment: BaseEnvironment, *, start: bool) -> None:
        """Start or stop the OTLP receiver, outside the agent's process tree. Failure does not stop
        the run."""
        try:
            await super().exec_as_agent(
                environment, command=_receiver_command(start), timeout_sec=RECEIVER_TIMEOUT_SEC
            )
        except Exception:
            self.logger.debug("Could not run the OTLP receiver command (non-fatal)", exc_info=True)
