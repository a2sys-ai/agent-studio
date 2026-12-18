"""Run harbor 0.25.0's `OpenHands` as is, but stop the agent after a timeout.

This is a baseline runtime, so the run command and install are upstream's. Added after upstream
writes ATIF, from the event log (`EVENTS_FILE`) and completion logs (`COMPLETIONS_DIR`):

  - `HaltOnCancel`, since upstream keeps the agent running while grading starts.
  - Tool result success, which upstream's converter drops.
  - The tools sent with each call, response ids, call windows (upstream's step time is one call
    late) and reasoning, on the first step of each response.

Success: an integer `extras.metadata.exit_code` decides (only 0), else `success`; an `error`
observation is a failure, and `edit` and `read` stay empty.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from harbor.agents.installed.openhands import OpenHands
from harbor.models.agent.context import AgentContext
from spans import (
    EXTRA_END,
    EXTRA_REQUEST_TOOL_FORMAT,
    EXTRA_REQUEST_TOOLS,
    EXTRA_START,
    REQUEST_TOOL_FORMAT_NATIVE,
    REQUEST_TOOL_FORMAT_TEXT,
    TRAJECTORY_FILE,
    epoch,
)

from agents import atif_dump
from agents.halt_on_cancel import HaltOnCancel
from studio.fork.harnesses import request_messages

EVENTS_FILE = "openhands.trajectory.json"

# One file per call with request args (`kwargs`) and response (harbor 0.25.0).
COMPLETIONS_DIR = "completions"

ERROR_OBSERVATION = "error"


class OpenHandsAgent(HaltOnCancel, OpenHands):
    """`openhands` that halts after a timeout and puts tool result success where spans read it."""

    # Not 2: stopping `action_execution_server` would close the tmux session holding the agent's
    # services (openhands 1.6.0).
    HALT_TREE_DEPTH = 1

    def populate_context_post_run(self, context: AgentContext) -> None:
        """After upstream writes ATIF, move success, per-call tools and response ids from the event
        log."""
        super().populate_context_post_run(context)
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_ok(
                self.logs_dir / TRAJECTORY_FILE, _oks(self.logs_dir / EVENTS_FILE)
            ),
        )
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_requested(
                self.logs_dir / TRAJECTORY_FILE,
                _responses(self.logs_dir / EVENTS_FILE),
                _with_windows(
                    _requests(self.logs_dir / COMPLETIONS_DIR),
                    _windows(self.logs_dir / EVENTS_FILE),
                ),
                _replies(self.logs_dir / COMPLETIONS_DIR),
                _reasonings(self.logs_dir / COMPLETIONS_DIR),
            ),
        )


def _responses(path: Path) -> dict[str, str]:
    """Id of the model response that made each tool call in the event log. Empty dict without a log.

    A call id appearing in different responses is dropped, since its response cannot be told.
    """
    if not path.exists():
        return {}
    events = json.loads(path.read_text(encoding="utf-8"))
    responses: dict[str, str] = {}
    shared: set[str] = set()
    for event in events if isinstance(events, list) else []:
        call_id = _field(event, "tool_call_metadata", "tool_call_id")
        response_id = _field(event, "tool_call_metadata", "model_response", "id")
        if isinstance(call_id, str) and isinstance(response_id, str):
            if responses.get(call_id, response_id) != response_id:
                shared.add(call_id)
            responses[call_id] = response_id
    for call_id in shared:
        del responses[call_id]
    return responses


def _windows(path: Path) -> dict[str, tuple[float, float]]:
    """(start, end) epoch seconds of each call per response id in the event log.

    The end is the response's first event and the start the event right before it.
    """
    if not path.exists():
        return {}
    events = json.loads(path.read_text(encoding="utf-8"))
    windows: dict[str, tuple[float, float]] = {}
    previous: float | None = None
    for event in events if isinstance(events, list) else []:
        stamp = epoch(event.get("timestamp")) if isinstance(event, dict) else None
        response_id = _field(event, "tool_call_metadata", "model_response", "id")
        fresh = isinstance(response_id, str) and response_id not in windows
        if fresh and previous is not None and stamp is not None:
            windows[response_id] = (previous, stamp)
        if stamp is not None:
            previous = stamp
    return windows


def _with_windows(
    requests: dict[str, dict[str, Any]], windows: dict[str, tuple[float, float]]
) -> dict[str, dict[str, Any]]:
    """Add each call's window (`extra.studio.start`, `end`) to the values added per response id."""
    merged = {response_id: dict(values) for response_id, values in requests.items()}
    for response_id, (opened, closed) in windows.items():
        if opened <= closed:
            merged.setdefault(response_id, {}).update({EXTRA_START: opened, EXTRA_END: closed})
    return merged


def _requests(directory: Path) -> dict[str, dict[str, Any]]:
    """Tools format and names and all messages (`atif_dump.SENT`) each request sent, per response id
    in the completion logs.

    `native` with `tools` in `kwargs`, else `text` (tools written into the prompt).
    """
    requests: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            completion = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        response_id = _field(completion, "response", "id")
        kwargs = _field(completion, "kwargs")
        if not isinstance(response_id, str) or not isinstance(kwargs, dict):
            continue
        sent = request_messages.chat_messages(completion.get("messages"))
        if sent is not None:
            requests.setdefault(response_id, {})[atif_dump.SENT] = sent
        if "tools" not in kwargs:
            requests.setdefault(response_id, {})[EXTRA_REQUEST_TOOL_FORMAT] = (
                REQUEST_TOOL_FORMAT_TEXT
            )
            continue
        # A non-list is unknown, not `[]`.
        tools = kwargs["tools"]
        if not isinstance(tools, list):
            continue
        names = [_field(tool, "function", "name") for tool in tools]
        if all(isinstance(name, str) for name in names):
            requests.setdefault(response_id, {}).update(
                {
                    EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE,
                    EXTRA_REQUEST_TOOLS: names,
                }
            )
    return requests


def _replies(directory: Path) -> dict[str, str]:
    """Response id per body of responses that called no tool, from the completion logs.

    Their events carry no response id. A body appearing in different responses is dropped.
    """
    replies: dict[str, str] = {}
    shared: set[str] = set()
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            completion = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        response_id = _field(completion, "response", "id")
        choices = _field(completion, "response", "choices")
        if not isinstance(response_id, str) or not isinstance(choices, list) or not choices:
            continue
        message = _field(choices[0], "message")
        content = _field(message, "content")
        if _field(message, "tool_calls") or not isinstance(content, str) or not content:
            continue
        if replies.get(content, response_id) != response_id:
            shared.add(content)
        replies[content] = response_id
    for content in shared:
        del replies[content]
    return replies


def _reasonings(directory: Path) -> dict[str, str]:
    """Reasoning (`reasoning_content`) per response id in the completion logs. Responses without one
    are left out."""
    reasonings: dict[str, str] = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            completion = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        response_id = _field(completion, "response", "id")
        choices = _field(completion, "response", "choices")
        if not isinstance(response_id, str) or not isinstance(choices, list) or not choices:
            continue
        reasoning = _field(choices[0], "message", "reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            reasonings[response_id] = reasoning
    return reasonings


def _oks(path: Path) -> list[tuple[Any, bool | None]]:
    """(call id, success) per observation in the event log. Empty list without a log."""
    if not path.exists():
        return []
    events = json.loads(path.read_text(encoding="utf-8"))
    oks: list[tuple[Any, bool | None]] = []
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or "observation" not in event:
            continue
        ok = atif_dump.exited_ok(_field(event, "extras", "metadata", "exit_code"))
        if ok is None and isinstance(event.get("success"), bool):
            ok = event["success"]
        if ok is None and event["observation"] == ERROR_OBSERVATION:
            ok = False
        oks.append((_field(event, "tool_call_metadata", "tool_call_id"), ok))
    return oks


def _field(value: Any, *keys: str) -> Any:
    """Value reached by following `keys` through nested dicts. None if a step is not a dict."""
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value
