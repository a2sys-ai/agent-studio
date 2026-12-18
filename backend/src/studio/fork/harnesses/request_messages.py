"""Rules for turning the request messages of a model call into an llm span's `input`.

Shared by the run adapters and the fork harness modules, so every runtime draws the same Trace.

- Shape: the OpenAI chat messages the Trace screen reads (`Message` in
  `frontend/src/routes/trace/format.ts`).
- New messages: when the previous request is a prefix of this one, only the rest is carried as a
  continuation; otherwise everything is.

`request_tools/messages.mjs` is a JS copy; `test_request_messages.py` checks both agree.
"""

from __future__ import annotations

import json
from typing import Any


def chat_message(message: Any) -> dict[str, Any] | None:
    """One message of an OpenAI chat completions request, in the shape the screen reads; None if
    it is not a message.

    Other fields are dropped, since providers change them per call and break prefix comparison.
    Object arguments become strings, or the screen renders `[object Object]`.
    """
    if not isinstance(message, dict) or not isinstance(message.get("role"), str):
        return None
    shaped: dict[str, Any] = {"role": message["role"]}
    if message.get("content") is not None:
        shaped["content"] = _content(message["content"])
    reasoning = message.get("reasoning_content")
    if reasoning is None:
        reasoning = message.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        shaped["reasoning"] = reasoning
    calls = [call for call in map(_tool_call, message.get("tool_calls") or []) if call]
    if calls:
        shaped["tool_calls"] = calls
    if isinstance(message.get("tool_call_id"), str):
        shaped["tool_call_id"] = message["tool_call_id"]
    return shaped


def chat_messages(messages: Any) -> list[dict[str, Any]] | None:
    """The `messages` of an OpenAI chat completions request in the shape the screen reads. None
    if it is not a list or any item is not a message, since a partial copy would differ from
    what was sent."""
    if not isinstance(messages, list):
        return None
    shaped = [chat_message(message) for message in messages]
    return None if any(message is None for message in shaped) else shaped  # type: ignore[return-value]


def new_messages(previous: list[Any] | None, current: list[Any]) -> tuple[list[Any], bool]:
    """(messages to carry, whether it continues) for this request against the previous request
    of the same conversation.

    When `previous` is non-empty and equal to the start of this request, returns the messages
    after it and true; otherwise all of them and false.
    """
    if previous and len(previous) <= len(current) and current[: len(previous)] == previous:
        return current[len(previous) :], True
    return current, False


def _content(content: Any) -> Any:
    """An array of only `text` parts becomes one string joined with blank lines; anything else
    is returned as is.

    The screen draws non-string `content` as JSON, and some runtimes wrap even a single text.
    """
    if (
        isinstance(content, list)
        and content
        and all(
            isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
            for part in content
        )
    ):
        return "\n\n".join(part["text"] for part in content)
    return content


def _tool_call(call: Any) -> dict[str, Any] | None:
    if not isinstance(call, dict):
        return None
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = function.get("name")
    if not isinstance(name, str):
        return None
    arguments = function.get("arguments")
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
    shaped: dict[str, Any] = {"function": {"name": name, "arguments": arguments}}
    if isinstance(call.get("id"), str):
        shaped["id"] = call["id"]
    return shaped
