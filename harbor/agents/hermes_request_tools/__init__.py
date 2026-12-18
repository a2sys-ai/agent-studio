"""A plugin that records the tools hermes actually sent to the provider with each model call.

hermes's session records keep only the declared list. The sent `tools` are in the `request` the
execution middleware (`llm_execution`) receives (hermes-agent v2026.9.24). The `pre_api_request`
hook gets a copy with values below depth 8 and strings over 8000 characters replaced, so it is
not used.

One line per successful call is written in `post_api_request`; a retried call keeps the last
request's tools and the window of its last attempt. Lines carry `api_call_count`, the response
`id`, start and end, names, and definitions only when they change per session.

Messages sent go on the line as only those added since the session's previous written line
(`input_continues`), the same rule as `studio/fork/harnesses/request_messages.py`, copied since
the hermes Python cannot import it (`test_request_messages.py` checks they agree).

The manifest does not list middleware, since hermes's loader warns on `provides_middleware`. The
middleware passes `request` and the result through unchanged; a failed write does not raise.
"""

import json
import threading
import time

OUTPUT = "/logs/agent/hermes-request-tools.jsonl"

# hermes calls hooks and sub-agent middleware on other threads, so the dicts change only under it.
_lock = threading.Lock()
# (session id, call number) to (tools sent by the call's last request, its response id,
# (start, end), messages).
_sent = {}
# Session id to the JSON of the last written definitions.
_written = {}
# Session id to the messages sent by the call of the last written line (in the shape the UI reads).
_spoken = {}


def register(ctx):
    ctx.register_middleware("llm_execution", _hold)
    ctx.register_hook("post_api_request", _write)


def _hold(request=None, next_call=None, session_id="", api_call_count=None, **_):
    # No key means no tools were sent. Non-list tools have an unknown shape, and that response is
    # not written.
    tools = request.get("tools", []) if isinstance(request, dict) else None
    try:
        messages = _messages(request.get("messages")) if isinstance(request, dict) else None
    except Exception:
        messages = None
    started = time.time()
    response = next_call()
    ended = time.time()
    response_id = getattr(response, "id", None)
    with _lock:
        _sent[(session_id, api_call_count)] = (
            tools if isinstance(tools, list) else None,
            response_id if isinstance(response_id, str) and response_id else None,
            (started, ended),
            messages,
        )
    return response


def _write(session_id="", api_call_count=None, **_):
    with _lock:
        tools, response_id, window, messages = _sent.pop(
            (session_id, api_call_count), (None, None, None, None)
        )
        if tools is None:
            return
        line = {
            "session_id": session_id,
            "api_call_count": api_call_count,
            "tools": [_name(tool) for tool in tools],
        }
        if response_id is not None:
            line["response_id"] = response_id
        if window is not None:
            line["start"], line["end"] = window
        if messages is not None:
            line["input"], line["input_continues"] = _new(_spoken.get(session_id), messages)
        definitions = json.dumps(tools, ensure_ascii=False)
        if definitions != _written.get(session_id):
            line["definitions"] = tools
        # Counted as written only on success, so a failed line's definitions go on the next one.
        try:
            with open(OUTPUT, "a", encoding="utf-8") as out:
                out.write(json.dumps(line, ensure_ascii=False) + "\n")
            if "definitions" in line:
                _written[session_id] = definitions
            _spoken[session_id] = messages
        except Exception:
            pass


def _name(tool):
    """`function.name` for chat completions, the top-level `name` for Responses and Anthropic
    shapes."""
    if not isinstance(tool, dict):
        return None
    function = tool.get("function")
    if isinstance(function, dict) and "name" in function:
        return function["name"]
    return tool.get("name")


def _new(previous, current):
    """(the rest, True) when the previous line's messages prefix this call's, else (all, False)."""
    if previous and len(previous) <= len(current) and current[: len(previous)] == previous:
        return current[len(previous) :], True
    return current, False


def _messages(messages):
    """Chat completions messages in the shape the UI reads, or None if any cannot be converted."""
    if not isinstance(messages, list):
        return None
    shaped = [_message(message) for message in messages]
    return None if any(message is None for message in shaped) else shaped


def _message(message):
    if not isinstance(message, dict) or not isinstance(message.get("role"), str):
        return None
    shaped = {"role": message["role"]}
    if message.get("content") is not None:
        shaped["content"] = _content(message["content"])
    reasoning = message.get("reasoning_content")
    if reasoning is None:
        reasoning = message.get("reasoning")
    if isinstance(reasoning, str) and reasoning:
        shaped["reasoning"] = reasoning
    calls = [call for call in map(_call, message.get("tool_calls") or []) if call]
    if calls:
        shaped["tool_calls"] = calls
    if isinstance(message.get("tool_call_id"), str):
        shaped["tool_call_id"] = message["tool_call_id"]
    return shaped


def _content(content):
    """An array of only `text` parts becomes text joined with blank lines; anything else is kept."""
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


def _call(call):
    if not isinstance(call, dict):
        return None
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = function.get("name")
    if not isinstance(name, str):
        return None
    arguments = function.get("arguments")
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
    shaped = {"function": {"name": name, "arguments": arguments}}
    if isinstance(call.get("id"), str):
        shaped["id"] = call["id"]
    return shaped
