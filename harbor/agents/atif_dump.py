"""Convert the records of agents that write no ATIF into an ATIF trajectory.

The Job pod plugin builds trace spans from `agent/trajectory.json` (ATIF) (`from_atif` in
`spans.py`). Runtimes whose harbor converter writes that file need nothing; for the others the
adapter converts its agent's record to ATIF after the run and writes it to the same place. The
conversions for the `deepseek-harness` and `pi` event dumps and the `prime-agent` session files
live here, called from each adapter's `populate_context_post_run`.

`write` is also used by adapters that rewrite the ATIF upstream wrote, to add values from the
agent's own record: tool result success (`with_ok`), tools sent with each model call and the
response id (`with_requested`), values gathered per model call and matched to agent steps in
order (`with_ordered_calls`), and request lines written by the in-container capture script
(`with_called_requests`).

Keeping a single reader means a new agent needs no change to `spans.py`. A parser per dump in
`spans.py` would have to reorder its reads with every new dump, and that could change other
runtimes' spans.

## Values ATIF has no field for go in `extra`

ATIF's standard fields have no tool call success, error, or per-call end time. The records do,
and with only standard fields a failed call would look successful in traces and observed times
would become step gaps. So they go under the keys below in `extra.studio`, which `from_atif`
reads. They sit under `studio` (`spans.EXTRA_NAMESPACE`) rather than directly in `extra` because
`extra` is shared by all producers. Missing values are null, which the reader treats as unknown.

- `ObservationResult.extra.studio.ok`: whether the tool call succeeded.
- `ToolCall.extra.studio.start`, `ToolCall.extra.studio.end`: tool call start and end, in epoch
  seconds. When present, the reader uses them instead of the step's window.
- `Step.extra.studio.start`, `Step.extra.studio.end`: model call start and end, in epoch seconds.
  If either is present, the window runs from `start` (or `Step.timestamp`) to `end`; otherwise
  from `Step.timestamp` to the next step's time. Several upstreams stamp steps after the
  response, so a new runtime should record the start from the agent's record too, not only the end.
- `Step.extra.studio.ok`, `Step.extra.studio.error`: whether the model call succeeded, and the
  error as recorded: an `errorMessage` string for pi and prime-agent, an `LlmFailure` object for
  dsh. `ok` is left empty when the record has no success field for the call.
- `Step.extra.studio.request_tool_format`, `Step.extra.studio.request_tools`: the format the model
  call sent tools in (`native`, `text`), and the names sent when `native`. Both are empty when the
  record lacks them. The reader copies them to span attrs of the same names.
- `Step.extra.studio.tool_definitions`: the full tool definitions at the first step after they
  changed mid-session. The definitions at session start go in the standard
  `Agent.tool_definitions`.
- `Step.extra.studio.response_id`: the provider response id of the model call behind the step.
  Empty when the step cannot be matched to a call; another call's value would attach the wrong
  serving time.
- `Step.extra.studio.input`, `Step.extra.studio.input_continues`: the request messages the model
  call sent, and whether they are only the new messages after the previous agent step's request.
  The shape and the rule for new messages are in `studio/fork/harnesses/request_messages.py`.
  Both are empty for steps whose request is unknown.

Cache write and reasoning tokens use no new keys; they use the `Metrics.extra` names other ATIF
producers already use (`cache_write_tokens`, `completion_tokens_details`; see `_usage` in
`spans.py`).

## dicts instead of model objects

harbor's ATIF models reject missing fields. Dumps do contain tool calls without ids or with broken
JSON arguments (`_malformed` in `test_spans.py`), and building a model would drop such a call from
the trace. So fields use ATIF names in plain dicts, and required fields that are missing stay
empty. `test_spans.py` checks that output from well-formed dumps passes the ATIF models.

## Input tokens include cache reads

ATIF's `prompt_tokens` counts tokens read from cache. The three dumps exclude cache reads from
input, so they are added here (`_cached_input`); otherwise the cache hit rate could exceed 100%.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from spans import (
    EXTRA_END,
    EXTRA_ERROR,
    EXTRA_INPUT,
    EXTRA_INPUT_CONTINUES,
    EXTRA_NAMESPACE,
    EXTRA_OK,
    EXTRA_REQUEST_TOOL_FORMAT,
    EXTRA_REQUEST_TOOLS,
    EXTRA_RESPONSE_ID,
    EXTRA_START,
    EXTRA_TOOL_DEFINITIONS,
    REQUEST_TOOL_FORMAT_NATIVE,
    TRAJECTORY_FILE,
    _number,
    _pairable,
    _take,
    epoch,
)

from studio.fork.harnesses.request_messages import new_messages

# Key in `with_requested`'s `requests` values holding all messages the call sent. It is not stored
# on the step; only the new messages go to `input`.
SENT = "sent"

# Field of the pi record extension's compaction line holding that compaction's `firstKeptEntryId`
# (`pi_request_tools/index.js`).
COMPACTION = "compaction"

# Where swallowed failures are logged; under harbor's job logger for the same reason as `logger` in
# `spans.py`.
logger = logging.getLogger("harbor.utils.logger").getChild("atif_dump")

SCHEMA_VERSION = "ATIF-v1.7"

# Dumps carry no version, but ATIF `Agent.version` is required and cannot be empty.
UNKNOWN_VERSION = "unknown"

# Event types read from dsh dumps. Items are `SessionEvent`s with `type` and `data` on the outside
# and `time` in epoch milliseconds. Types and payloads come from upstream's generated
# `docs/persistence-catalog.md` (deepseek-harness dsh-v0.1.2-rc.1); that the envelope reaches the
# SDK unchanged is stated by `SessionEventNotification` in `packages/sdk/protocol/src/types.ts`
# ("The full session-log event envelope").
#
# Other types are skipped; the catalog lists more than 50, and these are the ones converted.
_DSH_STEP_START = "step/start"
_DSH_ASSISTANT = "assistant/message"
_DSH_TOOL_CALL = "tool/call"
_DSH_TOOL_RESULT = "tool/result"
_DSH_USER = "user/message"
_DSH_RETRY = "llm/retry"
_DSH_RETRY_STARTED = "llm/retry-started"
_DSH_TURN_END = "turn/end"
_DSH_STEP_END = "step/end"
_DSH_REQUEST_HEADER = "request/header"

# pi `AssistantMessage.stopReason` values (`StopReason` in pi-ai 0.85.1 `dist/types.d.ts`). Two mean
# failure, with the error in `errorMessage`, and upstream's loop ends the turn on both
# (pi-agent-core 0.85.1 `dist/agent-loop.js`). The other two (`pending`, `deferred`) are not values
# of a finished call and go in neither group.
_PI_FAILED = ("error", "aborted")
_PI_REPLIED = ("stop", "length", "toolUse")

# Event type read from pi dumps. `message_end` carries the whole final message: for assistant, the
# model output, usage and tool call arguments; for toolResult, the call's result and success
# (pi-coding-agent 0.85.1 `docs/json.md`). `tool_execution_start` and `tool_execution_end` are not
# read because they carry nothing beyond `message_end` and have no timestamps.
PI_MESSAGE_END = "message_end"

# Line types in prime-agent session files. The first line is a `session` header, and messages are
# `message` lines shaped like pi's `message_end` (prime-agent TS 0.9.8 `docs/session-format.md`).
_PRIME_SESSION = "session"
PRIME_MESSAGE = "message"

# Entry types in pi and prime-agent session files for summaries the harness made by calling the
# model outside the conversation. Both carry the summary text (`summary`) and the call's `usage`
# (`CompactionEntry`, `BranchSummaryEntry` in pi 1.5.2 `docs/session-format.md`).
PI_SUMMARIES = ("compaction", "branch_summary")
# A line where the session model changed. Summary entries carry no model, and both summaries run
# on the session model at that point (pi 1.5.2 `dist/core/agent-session.js` passes `this.model` in
# `_runDefaultCompaction` and the branch summary path).
_PI_MODEL_CHANGE = "model_change"
# Entry type of compaction entries, the only ones matched to the record extension's compaction
# lines (`session_summaries`).
_PI_COMPACTION = "compaction"


def write(logs_dir: Path, convert: Callable[[], dict[str, Any] | None]) -> None:
    """Write the ATIF `convert` builds to this trial's ATIF path. Does nothing for None.

    Reading and converting are passed in as `convert` so they run inside the same guard as the
    write. This is called from `populate_context_post_run`, so an exception here would fail a
    trial that was already graded. Passing the result as an argument would evaluate it in the
    caller, outside the guard.
    """
    path = logs_dir / TRAJECTORY_FILE
    try:
        trajectory = convert()
        if trajectory is None:
            return
        path.write_text(json.dumps(trajectory, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception as exc:  # observability must not block grading
        logger.warning(f"[atif_dump] {path} 을 쓰지 못했다: {type(exc).__name__}: {exc}")


def with_ok(path: Path, oks: list[tuple[Any, bool | None]]) -> dict[str, Any] | None:
    """Attach the record's (call id, success) pairs to `path`'s ATIF results in record order
    (`spans._take`).

    Pairs whose success is None leave that result empty. Returns None when nothing changes.
    """
    if not oks or not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    return trajectory if put_ok(trajectory, oks) else None


def put_ok(trajectory: dict[str, Any], oks: list[tuple[Any, bool | None]]) -> bool:
    """`with_ok` on an in-memory trajectory. Returns true when anything was attached.

    Used for trajectories not yet written to a file, such as hermes sub-sessions embedded in the
    parent file.
    """
    queued: dict[Any, list[bool | None]] = {}
    for call_id, ok in oks:
        if _pairable(call_id):
            queued.setdefault(call_id, []).append(ok)
    changed = False
    for step in trajectory.get("steps") or []:
        observation = step.get("observation") if isinstance(step, dict) else None
        results = observation.get("results") if isinstance(observation, dict) else None
        for result in results if isinstance(results, list) else []:
            if not isinstance(result, dict):
                continue
            ok = _take(queued, result.get("source_call_id"))
            if ok is None:
                continue
            extra = result.get("extra")
            if not isinstance(extra, dict):
                extra = result["extra"] = {}
            ours = extra.get(EXTRA_NAMESPACE)
            if not isinstance(ours, dict):
                ours = extra[EXTRA_NAMESPACE] = {}
            ours[EXTRA_OK] = ok
            changed = True
    return changed


def with_requested(
    path: Path,
    responses: dict[str, str],
    requests: dict[str, dict[str, Any]],
    replies: dict[str, str] | None = None,
    reasonings: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Attach to each agent step the response id of the model call behind it, plus the tools
    format and names that call sent.

    The response id is found from the step's tool call ids (`responses`), and the request from that
    id's completion log (`requests`). When one response calls several tools, the ATIF converter
    splits it into steps that all get the same values. A step whose response id is ambiguous gets
    neither value; a step without a log gets no tools. A step without tool calls is matched by its
    `message` text (`replies`); when several steps share that text, or the adapter passes no
    `replies`, it gets neither value. Returns None when nothing changes.

    `reasonings` maps response ids to that response's reasoning, attached only to the first step
    matched to the id, so one call's reasoning is not repeated per tool. Steps upstream already
    filled are not overwritten.

    When a `requests` value has `SENT` (all messages the call sent, in the shape the UI reads), only
    the messages new since the previous agent step go to `input`. "Previous" follows step order
    rather than log order: the log also holds calls that make no step (condenser summaries), while
    traces link to the previous step's span. A later step split from the same response has the same
    request and so links with no new messages. After a step with an unknown request, the next step
    gets the full request.
    """
    if not (responses or requests or replies) or not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    # A text shared by two or more steps cannot identify a step. Even if one response's log is
    # missing and `replies` holds only the other id, that id is not attached to both steps.
    bodies = Counter(
        step["message"]
        for step in trajectory.get("steps") or []
        if isinstance(step, dict)
        and step.get("source") == "agent"
        and not step.get("tool_calls")
        and isinstance(step.get("message"), str)
    )
    changed = False
    reasoned: set[str] = set()
    # Messages sent by the previous agent step's call, used to find the next step's new messages.
    previous: list[Any] | None = None
    for step in trajectory.get("steps") or []:
        if not isinstance(step, dict) or step.get("source") != "agent":
            continue
        # Non-string ids have no match, and looking up an unhashable value would fail the trial.
        found = {
            responses.get(call_id) if isinstance(call_id, str) else None
            for call in step.get("tool_calls") or []
            if isinstance(call, dict)
            for call_id in [call.get("tool_call_id")]
        }
        response_id = found.pop() if len(found) == 1 else None
        if not step.get("tool_calls") and isinstance(step.get("message"), str):
            body = step["message"]
            response_id = (replies or {}).get(body) if bodies[body] == 1 else None
        if response_id is None:
            previous = None
            continue
        ours = studio_extra(step)
        ours[EXTRA_RESPONSE_ID] = response_id
        request = dict(requests.get(response_id) or {})
        sent = request.pop(SENT, None)
        ours.update(request)
        if isinstance(sent, list):
            ours[EXTRA_INPUT], ours[EXTRA_INPUT_CONTINUES] = new_messages(previous, sent)
        previous = sent if isinstance(sent, list) else None
        reasoning = (reasonings or {}).get(response_id)
        if reasoning and response_id not in reasoned and not step.get("reasoning_content"):
            step["reasoning_content"] = reasoning
        reasoned.add(response_id)
        changed = True
    return trajectory if changed else None


def with_calls(path: Path, calls: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    """Apply `with_ordered_calls` to `path`'s ATIF. Returns None when nothing changes."""
    if not calls or not path.exists():
        return None
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    steps = [
        step
        for step in trajectory.get("steps") or []
        if isinstance(step, dict) and step.get("source") == "agent"
    ]
    return trajectory if with_ordered_calls(trajectory, steps, calls) else None


def with_ordered_calls(
    trajectory: dict[str, Any],
    steps: list[dict[str, Any]],
    calls: list[dict[str, Any] | None],
    session: list[Any] | None = None,
) -> bool:
    """Match agent steps to the record's model calls one to one, in order, and attach each call's
    values.

    For runtimes where one model call in the record becomes one agent step (openclaw, codex,
    mini-swe-agent, hermes, automationbench-parity-agent, and claude-code through
    `with_called_requests`). Each `calls` item holds that call's values, keyed like the responses
    `_trajectory` takes (`_put_calls`); calls without a match are None.

    If the counts differ, upstream built steps by a different rule, so nothing is attached and a
    warning is logged: one slot off would give every later step another call's values, including
    the wrong serving time. Returns false when nothing was attached. `session` goes to `_put_calls`.
    """
    if len(steps) != len(calls):
        logger.warning(
            f"[atif_dump] agent 스텝 {len(steps)}개와 모델 호출 {len(calls)}개가 맞지 않아"
            " 호출별 값을 싣지 않는다"
        )
        return False
    changed, session = _put_calls(steps, calls, session)
    if session is not None:
        agent = trajectory.get("agent")
        if not isinstance(agent, dict):
            agent = trajectory["agent"] = {}
        agent["tool_definitions"] = session
        changed = True
    return changed


def _put_calls(
    steps: list[dict[str, Any]],
    calls: list[dict[str, Any] | None],
    session: list[Any] | None = None,
) -> tuple[bool, list[Any] | None]:
    """Attach each matched call's values to its step's `extra.studio`. Returns (anything attached,
    session definitions).

    A call has six values. `response_id` is the call's response id, attached only when a non-empty
    string. `reasoning` is the call's reasoning text, put in the standard `reasoning_content` only
    when non-empty and upstream left that step's reasoning empty. `requested` is the tools format
    and names sent (`recorded_call`). `window` is the call's (start, end) in epoch seconds from the
    record: a numeric end goes to `extra.studio.end`, and a numeric start no later than the end to
    `extra.studio.start`. With an unknown start only the end is attached, and the reader draws from
    the step time to that end. `definitions` exists only when the definitions at that point are
    known: the first becomes the session definitions (`agent.tool_definitions`), and steps where
    they changed get the definitions at that point. `session` is the first definitions sent by an
    earlier call that matched no step; when given, it is the session definitions and the first
    matched step is compared with it (`with_called_requests`). `input` is all messages the call
    sent (in the shape the UI reads); only the messages new since the previous step go to
    `extra.studio.input` (`new_messages`). "Previous" follows step order rather than record order,
    because traces link to the previous step's span. So a later step split from the same call links
    with no new messages, and the step after one without a value gets the full request.
    """
    changed = False
    current: list[Any] | None = session
    # All messages the previous step's call sent, or None when unknown.
    previous: list[Any] | None = None
    for step, call in zip(steps, calls, strict=True):
        sent = call.get("input") if call else None
        if not isinstance(sent, list):
            previous = None
        if not call:
            continue
        reasoning = call.get("reasoning")
        if isinstance(reasoning, str) and reasoning and not step.get("reasoning_content"):
            step["reasoning_content"] = reasoning
            changed = True
        ours: dict[str, Any] = {}
        if isinstance(call.get("response_id"), str) and call["response_id"]:
            ours[EXTRA_RESPONSE_ID] = call["response_id"]
        if call.get("requested"):
            ours.update(call["requested"])
        window = call.get("window")
        if isinstance(window, tuple) and len(window) == 2 and _number(window[1]) is not None:
            opened, closed = window
            ours[EXTRA_END] = closed
            if _number(opened) is not None and opened <= closed:
                ours[EXTRA_START] = opened
        if isinstance(sent, list):
            ours[EXTRA_INPUT], ours[EXTRA_INPUT_CONTINUES] = new_messages(previous, sent)
            previous = sent
        if "definitions" in call:
            if session is None:
                session = current = call["definitions"]
            elif call["definitions"] != current:
                ours[EXTRA_TOOL_DEFINITIONS] = current = call["definitions"]
        if ours:
            studio_extra(step).update(ours)
            changed = True
    return changed, session


def studio_extra(item: dict[str, Any]) -> dict[str, Any]:
    """An ATIF item's `extra.studio`, created when missing. Changes to the dict stay on the item."""
    extra = item.get("extra")
    if not isinstance(extra, dict):
        extra = item["extra"] = {}
    namespace = extra.get(EXTRA_NAMESPACE)
    if not isinstance(namespace, dict):
        namespace = extra[EXTRA_NAMESPACE] = {}
    return namespace


def exited_ok(code: Any) -> bool | None:
    """True for exit code 0, false for any other int, None for a non-int.

    Same rule as mini-swe-agent and pi, so failure rates mean the same across runtimes.
    """
    if not isinstance(code, int) or isinstance(code, bool):
        return None
    return code == 0


def read_events(path: Path) -> list[dict[str, Any]]:
    """Events from one JSONL dump file, skipping lines that cannot be read.

    Filtering per line is required: `pi.txt` tees a pipe that merges stderr with `2>&1`
    (`Pi.run` in harbor 0.25.0 `agents/installed/pi.py`), so non-JSON lines are normal, and
    stopping at the first one would empty the run's whole trace.

    Decoding errors are also confined to one line (`errors="replace"`). Tool output from the task
    container flows through the same pipe and may hold non-UTF-8 bytes; decoding the whole file
    would lose the trace over one byte.

    A missing file is normal (a repo that does not follow the contract, or a trial that ended
    before starting) and is not logged; only a file that exists but cannot be read is.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning(
            f"[atif_dump] {path.name} 을 읽지 못해 건너뛴다: {type(exc).__name__}: {exc}"
        )
        return []
    events = []
    for line in text.splitlines():
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
    return events


def from_deepseek_harness(events: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """Convert a dsh event dump to ATIF. None when there are no responses.

    The input is lines of `RunResult.events` written unchanged; that contract is in
    `agents/deepseek_harness_agent.py`. Lines that break it are dropped silently here and show up
    as missing spans.

    No times are invented: the envelope's `time` is in epoch milliseconds, so a model call runs
    from the `step/start` that opened its step to the response, and a tool from its call to its
    result. Each step gets `extra.end`, and each tool `extra.start` and `extra.end`.

    A tool call goes on the step of the last response before it, since dsh emits a response and
    then the `tool/call`s it made. Calls before any response go on the first response; with no
    responses they are dropped, as ATIF tool calls exist only inside steps.

    All turns of one dsh session form one trajectory, ordered by step time.

    A failed model call leaves no `assistant/message` (`step` in dsh-v0.1.2-rc.1
    `packages/core/agent-loop/src/agent.ts`), so failure events make their own steps. A retryable
    failure is `llm/retry`, with `turn`, `step` and `failure`. A non-retryable failure closes the
    turn with `turn/end` where `reason.kind == "error"` and `reason.error` holds the error, but
    there is no `step`; the last step of that turn still open without a response is taken as the
    call. With no open step it is a failure outside a model call and is not converted. A failed
    call starts when its attempt opened: `step/start` for the first attempt, `llm/retry-started`
    for later ones. The last failure ends at the step's `step/end`, which upstream writes before
    `turn/end` when a step ends in an exception (same `agent.ts`); using `turn/end` would draw time
    after the step closed as part of the call. Without `step/end`, `turn/end`'s time is used.

    `llm/retry` is written before the backoff wait and `llm/retry-started` after it (`backoff` in
    dsh-v0.1.2-rc.1 `packages/llm/llm-retry/src/index.ts`). If the plugin's lifetime ends during
    the wait, the turn may close with a `turn/end` error without a retry. That `turn/end` is the
    attempt already converted from `llm/retry`, so it is skipped; converting it would make one
    call into two failed spans.

    `ok` is left empty for calls that returned a response, since `assistant/message` has no success
    field.

    The tools a call sent are in the last `request/header` before it. Upstream writes that event
    only when the header is new or changed, and the request's tools are the header's `tools`
    (`buildRequest` in deepseek-harness `ce7073d512` `packages/core/agent-loop/src/agent.ts`). The
    event has no `turn` or `step`, so it is matched by order; calls before the first header get no
    tools. If any header's definitions cannot be read, no definitions are attached anywhere: the
    definitions at step k are built by applying changes on top of the starting ones, and the
    reader treats a step without definitions as carrying the previous ones, so an unknown stretch
    cannot be marked. A broken first header would invent the starting definitions, and a broken
    later one the ones after it. The same holds for a dump with calls before the first header:
    promoting a later header's definitions to the start would claim those calls sent them.
    """
    header: dict[str, Any] = {}
    # Whether every header so far had readable definitions; see the docstring for why one failure
    # drops them all.
    readable = True
    opened: dict[tuple[Any, Any], list[float | None]] = {}
    resumed: dict[tuple[Any, Any], float | None] = {}
    # Steps with an `llm/retry` but no `llm/retry-started` yet.
    waiting: set[tuple[Any, Any]] = set()
    ended: dict[tuple[Any, Any], float | None] = {}
    settled: dict[Any, list[tuple[float | None, dict[str, Any]]]] = {}
    replies: list[dict[str, Any]] = []
    calls: list[tuple[int, float | None, dict[str, Any]]] = []
    instruction: Any = None
    for event in events:
        kind = event.get("type")
        data = event.get("data")
        if kind == _DSH_REQUEST_HEADER:
            # A malformed header still clears the previous one. Skipping it would attach the
            # previous header's tools to later calls, showing tools that may not have been sent.
            header = _dsh_requested(data.get("header") if isinstance(data, dict) else None)
            readable = readable and "definitions" in header
            continue
        if not isinstance(data, dict):
            continue
        stamp = millis(event.get("time"))
        if kind == _DSH_STEP_START:
            # Kept only when both parts can be matched. Keys with missing parts would pile up in
            # one slot, and responses missing the same parts would take a start time never observed
            # for them.
            #
            # Queued like tool results (`spans._take`): when the same key comes twice, nothing is
            # overwritten and the earlier response takes the earlier start.
            key = (data.get("turn"), data.get("step"))
            if all(_pairable(part) for part in key):
                opened.setdefault(key, []).append(stamp)
        elif kind == _DSH_ASSISTANT:
            message = data.get("message") if isinstance(data.get("message"), dict) else {}
            source = message.get("source") if isinstance(message.get("source"), dict) else {}
            content = message.get("content")
            key = (data.get("turn"), data.get("step"))
            start = _take(opened, key)
            # A response after retries starts when that attempt opened. The step's start would draw
            # the earlier failed attempts as part of this call.
            if all(_pairable(part) for part in key):
                start = resumed.pop(key, start)
            replies.append(
                {
                    "start": start,
                    "end": stamp,
                    # The model name is only in the message's source (`ModelMessageSource.model`):
                    # neither the envelope nor usage has it, and `model/selection` is the session's
                    # choice, which may differ from this call's model after a mid-session change.
                    "model": source.get("model"),
                    "message": joined(content, "text", "text"),
                    "reasoning": joined(content, "reasoning", "text"),
                    "metrics": _dsh_metrics(data.get("usage")),
                    "tool_calls": [],
                    "ok": None,
                    "error": None,
                    **header,
                }
            )
        elif kind == _DSH_RETRY:
            # The same step calls again, so its start is read without taking it. Taking it would
            # leave the response that follows without a start time.
            key = (data.get("turn"), data.get("step"))
            start = None
            if all(_pairable(part) for part in key):
                start = resumed[key] if key in resumed else (opened.get(key) or [None])[0]
                waiting.add(key)
            replies.append({**_dsh_failed(start, stamp, data.get("failure")), **header})
        elif kind == _DSH_RETRY_STARTED:
            key = (data.get("turn"), data.get("step"))
            if all(_pairable(part) for part in key):
                resumed[key] = stamp
                waiting.discard(key)
        elif kind == _DSH_STEP_END:
            key = (data.get("turn"), data.get("step"))
            if all(_pairable(part) for part in key):
                ended[key] = stamp
        elif kind == _DSH_TURN_END:
            reason = data.get("reason") if isinstance(data.get("reason"), dict) else {}
            turn = data.get("turn")
            if reason.get("kind") != "error" or not _pairable(turn):
                continue
            key = next((key for key in reversed(opened) if key[0] == turn and opened[key]), None)
            if key is None:
                continue
            start = _take(opened, key)
            if key not in waiting:
                end = ended.get(key, stamp)
                failed = _dsh_failed(resumed.get(key, start), end, reason.get("error"))
                replies.append({**failed, **header})
        elif kind == _DSH_TOOL_CALL:
            calls.append((len(replies), stamp, data))
        elif kind == _DSH_TOOL_RESULT:
            block = _dsh_result(data)
            # Results without a match are dropped. A `None` key would be picked up by a call that
            # lacks `callId`.
            if _pairable(block.get("toolCallId")):
                settled.setdefault(block["toolCallId"], []).append((stamp, block))
        elif kind == _DSH_USER and instruction is None and _dsh_kind(data) == "user":
            # Only this type has `data` one level shallower: the others wrap it as
            # `{turn, step, ...}`, while `user/message`'s `data` is the `UserMessage` itself
            # (`'user/message': UserMessage` in upstream's catalog).
            instruction = joined(data.get("content"), "text", "text")

    if not replies:
        return None
    # A first response without definitions came before the first header or after a broken one, so
    # the starting definitions are unknown.
    if not readable or "definitions" not in replies[0]:
        for reply in replies:
            reply.pop("definitions", None)
    for seen, stamp, data in calls:
        call_id = data.get("callId")
        closed, block = _take(settled, call_id) or (None, {})
        replies[max(seen - 1, 0)]["tool_calls"].append(
            {
                "id": call_id,
                "name": data.get("name"),
                "arguments": _arguments(data.get("arguments")),
                "start": stamp,
                "end": closed,
                "output": joined(block.get("content"), "text", "text"),
                "ok": _settled(block.get("isError")),
            }
        )
    return _trajectory(name, instruction, replies, observed_end=True)


def _dsh_requested(header: Any) -> dict[str, Any]:
    """The tools that later calls sent, from a dsh `request/header`'s `header`. Empty if malformed.

    Without `tools` the request was sent with no tools and the names are `[]` (`EpochHeader.tools`:
    "absent for a tool-less request"). Items are `ToolSchema`s (`name`, `description`,
    `parameters`) sent in the request's tools field, so the format is `native`.
    """
    if not isinstance(header, dict):
        return {}
    tools = header.get("tools", [])
    if not isinstance(tools, list):
        return {}
    names = [tool.get("name") if isinstance(tool, dict) else None for tool in tools]
    found: dict[str, Any] = {}
    if all(isinstance(name, str) for name in names):
        found["requested"] = {
            EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE,
            EXTRA_REQUEST_TOOLS: names,
        }
    definitions = function_tools(tools)
    if definitions is not None:
        found["definitions"] = definitions
    return found


def from_pi(
    events: list[dict[str, Any]],
    name: str,
    *,
    kind: str = PI_MESSAGE_END,
    trajectory_id: str | None = None,
    requests: list[dict[str, Any]] | None = None,
    ends: dict[Any, list[float]] | None = None,
    summaries: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Convert a pi event dump to ATIF. None when there are no responses.

    Only `message_end` is read: it carries the whole final message, with model output, usage and
    tool call arguments for assistant, and the call's result and success for toolResult.
    `message_start` repeats the same message and would duplicate steps.

    The run command filters out `message_update` (`Pi.run` in harbor 0.25.0
    `agents/installed/pi.py`), which loses nothing: those are deltas, and every value used here is
    in `message_end`'s final message.

    Lines mixed into the tee cannot be told apart from pi's events: upstream merges both streams
    with `2>&1` into one teed file with no marker of origin. An agent printing pi-event-shaped tool
    output would be read as a real call. Separating them would need upstream to emit events on
    their own, and this runtime does not override that command (`agents/pi_package_agent.py`). This
    widens no trust boundary: upstream's `populate_context_post_run` already reads tokens and cost
    from the same file.

    The dump has no model call end time: a message's `timestamp` is stamped once when the stream
    opens (`stream` in pi-ai 0.85.1 `dist/api/openai-completions.js`). The end is the session
    file's line time, so `ends` (message `timestamp` to end epoch seconds, `pi_session_ends`) is
    attached when given. For responses without one, the reader uses the window up to the next
    response. For tools only the end is observed; the start is the response's end (`_pi_tools`).

    prime-agent session files are read here too (`from_prime_agent`); the message shape is the
    same and only the line type (`kind`) differs.

    The response id is the response message's `responseId`; pi-ai 0.87.1 sets it from the first
    chat completions stream chunk with an `id` (`dist/api/openai-completions.js`). Messages without
    one leave it empty.

    `requests` are the lines pi's record extension wrote per response (`pi_request_tools/index.js`),
    matched by the response message's `timestamp` (`_take`) to attach the tool names that call
    sent. Unmatched responses stay empty: runs without the extension, or calls that ended before it
    ran.

    The extension writes definitions only when they change, so each line carries the definitions
    at that point (`carried`). The first step's definitions are the session definitions
    (`agent.tool_definitions`), and steps where they changed get the definitions at that point
    (`_trajectory`).

    `summaries` are steps for summary calls the harness made outside the conversation
    (`session_summaries`). Those calls leave no response message and are not in the dump; they are
    placed between response steps by end time (`_interleaved`).
    """
    queued: dict[Any, list[tuple[dict[str, Any], list[Any] | None]]] = {}
    # Compaction lines do not continue the conversation; `session_summaries` reads them.
    for line, current in carried([line for line in requests or [] if COMPACTION not in line]):
        if _pairable(line.get("timestamp")):
            queued.setdefault(line["timestamp"], []).append((line, current))
    replies: list[dict[str, Any]] = []
    settled: dict[Any, list[dict[str, Any]]] = {}
    instruction: Any = None
    for event in events:
        if event.get("type") != kind:
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "assistant":
            replies.append(message)
        elif role == "toolResult" and _pairable(message.get("toolCallId")):
            settled.setdefault(message["toolCallId"], []).append(message)
        elif role == "user" and instruction is None:
            # Unlike dsh, context is not filtered out, because there is no field to filter on:
            # pi's `UserMessage` has only `role`, `content` and `timestamp`, with nothing saying who
            # added it (pi-ai 0.85.1 `dist/types.d.ts`); dsh's `source.kind` serves that purpose.
            #
            # The first one is the instruction because upstream's loop emits the prompt harbor
            # passed first, and later user messages are steering (pi-agent-core 0.85.1
            # `dist/agent-loop.js`).
            instruction = joined(message.get("content"), "text", "text")

    if not replies:
        return None
    steps = []
    for message in replies:
        content = message.get("content")
        mark = millis(message.get("timestamp"))
        end = _take(ends or {}, message.get("timestamp"))
        steps.append(
            {
                "start": mark,
                "model": message.get("model"),
                "message": joined(content, "text", "text"),
                "reasoning": joined(content, "thinking", "thinking"),
                "metrics": _pi_metrics(message.get("usage")),
                "tool_calls": _pi_tools(content, settled=settled, mark=_after(mark, end)),
                **_pi_outcome(message),
                **recorded_call(_take(queued, message.get("timestamp"))),
                "response_id": message.get("responseId"),
                "end": end,
            }
        )
    steps = _interleaved(steps, summaries or [])
    trajectory = _trajectory(name, instruction, steps, observed_end=False)
    if trajectory_id is not None:
        trajectory["trajectory_id"] = trajectory_id
    return trajectory


def pi_session_ends(directory: Path) -> dict[Any, list[float]]:
    """For each assistant message in pi session files: `timestamp` (stream open, in ms) to that
    line's times (epoch seconds).

    pi writes a message to the session file as one line after the response ends, and the line's
    `timestamp` is the write time. `message_end` in `pi.txt` has no wall clock, so this is the
    call's end. Values of the same key are queued in line order and the earlier response takes
    the earlier value (`spans._take`). Messages whose line time cannot be read are skipped.
    """
    ends: dict[Any, list[float]] = {}
    for path in sorted(directory.glob("*.jsonl")) if directory.is_dir() else []:
        for row in read_events(path):
            message = row.get("message")
            if row.get("type") != "message" or not isinstance(message, dict):
                continue
            if message.get("role") != "assistant" or not _pairable(message.get("timestamp")):
                continue
            closed = epoch(row.get("timestamp"))
            if closed is not None:
                ends.setdefault(message["timestamp"], []).append(closed)
    return ends


def pi_session_summaries(
    directory: Path, requests: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """`session_summaries` for each file in a pi session directory, in file name order. `requests`
    are the record extension's lines, whose compaction lines are attached to summary steps."""
    return [
        summary
        for path in (sorted(directory.glob("*.jsonl")) if directory.is_dir() else [])
        for summary in session_summaries(read_events(path), requests)
    ]


def session_summaries(
    rows: list[dict[str, Any]], requests: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Steps for the harness's summary calls, from the rows of one session file. Shaped like
    `from_pi`'s response steps.

    Compaction and branch summary are model calls the harness makes outside the conversation, so
    they leave no response message; only the session file's summary entries (`PI_SUMMARIES`) hold
    the summary text and usage. Each entry becomes one step. When pi cuts the conversation mid-turn,
    one compaction calls the model twice and the entry's usage is the sum (`compact` in pi 1.5.2
    `dist/core/compaction/compaction.js`), so that step covers both calls.

    The end is the entry's line time, stamped when the harness writes the entry after receiving the
    summary (`appendCompaction`, `branchWithSummary` in pi 1.5.2 `dist/core/session-manager.js`).
    The start stays empty because no record has the time the summary call opened; the reader places
    it at the end with zero width (`spans._bounds`). The model is the `modelId` of the last
    `model_change` row before it, the same text as a response message's `model`.

    Summaries made by an extension (`fromHook: true`) are skipped: the harness did not call the
    model, and if the extension did, that is user code's call. Success is left empty because the
    entry has no such field.

    The messages a compaction summarized are in the record extension's compaction line
    (`requests`). When the line's `COMPACTION` equals the entry's `firstKeptEntryId`, those messages
    become the step's `input`, always in full since a summary call does not continue the
    conversation.
    """
    compacted = {
        line[COMPACTION]: line[SENT]
        for line, _ in carried([line for line in requests or [] if COMPACTION in line])
        if _pairable(line.get(COMPACTION)) and isinstance(line.get(SENT), list)
    }
    summaries: list[dict[str, Any]] = []
    model: Any = None
    for row in rows:
        if row.get("type") == _PI_MODEL_CHANGE:
            model = row.get("modelId")
            continue
        if row.get("type") not in PI_SUMMARIES or row.get("fromHook") is True:
            continue
        summaries.append(
            {
                "start": None,
                "model": model,
                "message": row["summary"] if isinstance(row.get("summary"), str) else None,
                "reasoning": None,
                "metrics": _pi_metrics(row.get("usage")),
                "tool_calls": [],
                "ok": None,
                "error": None,
                "end": epoch(row.get("timestamp")),
                **(
                    {"input": compacted[row["firstKeptEntryId"]]}
                    if row.get("type") == _PI_COMPACTION
                    and _pairable(row.get("firstKeptEntryId"))
                    and row["firstKeptEntryId"] in compacted
                    else {}
                ),
            }
        )
    return summaries


def _interleaved(
    replies: list[dict[str, Any]], summaries: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Place summary steps between response steps: each summary goes before the first response
    whose start is not earlier than the summary's end.

    A summary runs between two responses, starting after the previous one ends; the next response
    opens its stream after the summary ends. Comparing the summary's end with a response's start
    (`timestamp`), both from the same process's wall clock, fixes its place. Summaries without an
    end and responses without a start cannot be compared, so such summaries are pushed back, and
    the remaining ones follow the last response.
    """
    waiting = sorted(
        (summary for summary in summaries if summary["end"] is not None),
        key=lambda summary: summary["end"],
    )
    merged: list[dict[str, Any]] = []
    for reply in replies:
        while waiting and reply["start"] is not None and waiting[0]["end"] <= reply["start"]:
            merged.append(waiting.pop(0))
        merged.append(reply)
    return merged + waiting + [summary for summary in summaries if summary["end"] is None]


def carried(lines: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[Any] | None]]:
    """Each record extension line paired with the definitions at that point, or None if unknown.

    The extensions write definitions only when they change (`pi_request_tools/index.js`,
    `hermes_request_tools`), so the lines are read in write order and the current definitions
    carried forward. A later line keeps the definitions even if the line that carried them loses
    its match.

    Sent messages are rebuilt the same way. The recorder writes to `input` only the messages added
    after the previous line of the same conversation (session, thread), and marks that in
    `input_continues` (`request_tools/messages.mjs`); writing everything would grow the record with
    the square of the call count. Per conversation, the full messages the call sent are put in a
    copy of the line as `SENT`. A continuing line whose previous line is unknown gets none.
    """
    entries = []
    current: list[Any] | None = None
    whole: dict[tuple[Any, ...], list[Any] | None] = {}
    for line in lines:
        if isinstance(line.get("definitions"), list):
            current = function_tools(line["definitions"])
        chain = (line.get("session"), line.get("session_id"), line.get("thread"))
        sent = line.get("input")
        if not isinstance(sent, list):
            whole[chain] = None
        elif line.get("input_continues") is True:
            before = whole.get(chain)
            whole[chain] = None if before is None else before + sent
        else:
            whole[chain] = sent
        if whole[chain] is not None:
            line = {**line, SENT: whole[chain]}
        entries.append((line, current))
    return entries


def with_called_requests(path: Path, lines: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Attach to each agent step in `path`'s ATIF the tools sent, from the line of the model call
    that made the step's tool calls. Returns None when nothing changes.

    Lines are written per call by the in-container capture script (`request_tools/`). `calls` are
    the tool call ids that call's response made, equal to the steps' `tool_call_id`. When one
    response calls several tools, the upstream converter splits it into steps that all get the
    same line. A line is attached when the step's matched call ids all point to one line; steps
    spanning two lines or matching none, such as steps without tool calls, stay empty. Definitions
    follow the same rule as `_put_calls`.

    The session definitions are the first line's. If the first line could not read tools (no
    `tools`) or its definitions cannot be converted (`function_tools` returns None), the first
    call's definitions are unknown, so any `agent.tool_definitions` already in the ATIF is kept,
    and otherwise none are written. Promoting a later call's definitions would claim they were used
    from the first call.
    """
    if not lines or not path.exists():
        return None
    entries = carried(lines)
    by_call: dict[str, int] = {}
    for index, (line, _) in enumerate(entries):
        calls = line.get("calls")
        for call_id in calls if isinstance(calls, list) else []:
            if isinstance(call_id, str):
                by_call.setdefault(call_id, index)
    trajectory = json.loads(path.read_text(encoding="utf-8"))
    steps = [
        step
        for step in trajectory.get("steps") or []
        if isinstance(step, dict) and step.get("source") == "agent"
    ]
    paired: list[dict[str, Any] | None] = []
    for step in steps:
        # Non-string ids have no match, and looking up an unhashable value would fail the trial.
        found = {
            by_call[call_id]
            for call in step.get("tool_calls") or []
            if isinstance(call, dict)
            for call_id in [call.get("tool_call_id")]
            if isinstance(call_id, str) and call_id in by_call
        }
        index = found.pop() if len(found) == 1 else None
        paired.append(recorded_call(entries[index]) if index is not None else None)
    # A first call without tool calls has no matched step, but the session definitions must be the
    # ones it sent.
    first = entries[0][1]
    if first is not None:
        return trajectory if with_ordered_calls(trajectory, steps, paired, first) else None
    agent = trajectory.get("agent")
    known = agent.get("tool_definitions") if isinstance(agent, dict) else None
    if isinstance(known, list):
        return trajectory if with_ordered_calls(trajectory, steps, paired, known) else None
    changed = with_ordered_calls(trajectory, steps, paired)
    # The first call's definitions are unknown and not in the ATIF either. Definitions first read
    # from a later call are not the session definitions.
    agent = trajectory.get("agent")
    if isinstance(agent, dict):
        agent.pop("tool_definitions", None)
    return trajectory if changed else None


def function_tools(tools: list[Any]) -> list[dict[str, Any]] | None:
    """Convert provider payload tools to the shape of ATIF `Agent.tool_definitions` (OpenAI chat
    function calling). None if any tool cannot be converted, since partial definitions would be
    wrong for that point.

    pi sends tools in each provider API's shape. Chat completions tools pass through; shapes with
    `name` at the top level (OpenAI Responses `parameters`, Anthropic `input_schema`) are moved
    under `function`. A run's provider does not change, so a run that cannot be converted stays
    that way throughout.
    """
    converted = []
    for tool in tools:
        if not isinstance(tool, dict):
            return None
        if isinstance(tool.get("function"), dict) and isinstance(tool["function"].get("name"), str):
            converted.append(tool)
            continue
        if not isinstance(tool.get("name"), str):
            return None
        function = {"name": tool["name"]}
        if "description" in tool:
            function["description"] = tool["description"]
        schema = tool.get("parameters", tool.get("input_schema"))
        if schema is not None:
            function["parameters"] = schema
        converted.append({"type": "function", "function": function})
    return converted


def recorded_call(entry: tuple[dict[str, Any], list[Any] | None] | None) -> dict[str, Any]:
    """A call's values (`_put_calls`) from one record extension line (an item of `carried`). Lines
    with malformed names get no names.

    `requested` is the format and names for the step's `extra.studio`, and `definitions` is present
    only when the definitions at that point are known. The extensions read the request body's tools
    field, so the format is `native`. A line with a response id gives `response_id`, and one with
    `start` and `end` gives the call's `window` (the hermes record plugin). The call's full messages
    rebuilt by `carried` (`SENT`) give `input`.
    """
    if entry is None:
        return {}
    line, current = entry
    found: dict[str, Any] = {}
    names = line.get("tools")
    if isinstance(names, list) and all(isinstance(name, str) for name in names):
        found["requested"] = {
            EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE,
            EXTRA_REQUEST_TOOLS: names,
        }
    if current is not None:
        found["definitions"] = current
    if "response_id" in line:
        found["response_id"] = line["response_id"]
    if "end" in line:
        found["window"] = (line.get("start"), line["end"])
    if isinstance(line.get(SENT), list):
        found["input"] = line[SENT]
    return found


def from_prime_agent(
    root: Path, name: str, *, requests: list[dict[str, Any]] | None = None
) -> dict[str, Any] | None:
    """Convert prime-agent session files into one ATIF, one trajectory per session.

    Sub-agent sessions go in the parent session's `subagent_trajectories` (ATIF-v1.7). The path
    names the parent: `session-artifacts/<parent session id>/sub-*/<child session id>.jsonl`. All
    sessions are converted first and attached afterwards; relying on read order would leave no
    place to attach a session that a sub-agent started if it is read before its parent.

    With more than one root, such as a session whose parent was not found, the rest go under the
    first root. Dropping them would remove those calls' tokens from the trace, and one ATIF file
    has room for only one root.

    Other JSONL files in the directory (such as `semantic-edges.jsonl`) are skipped because their
    first row is not a session header. The root is named after the runtime and sub-agents after
    their directory. Order is (path depth, path), so converting the same output again yields the
    same file.

    `requests` are the lines pi's record extension wrote (`pi_request_tools/index.js`). Sub-agent
    sessions write to the same file, so lines are split by their `session` into session files
    (named by session id) before going to `from_pi`. Matching by response `timestamp` alone could
    swap lines of two sessions that responded in the same millisecond.

    Compaction entries in a session file also become that session's steps (`session_summaries`).
    """
    if not root.is_dir():
        return None
    by_session: dict[Any, list[dict[str, Any]]] = {}
    for line in requests or []:
        if _pairable(line.get("session")):
            by_session.setdefault(line["session"], []).append(line)
    made: list[tuple[str | None, dict[str, Any]]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for path in sorted(root.rglob("*.jsonl"), key=lambda p: (len(p.parts), str(p))):
        rows = read_events(path)
        if not rows or rows[0].get("type") != _PRIME_SESSION:
            continue
        parts = path.relative_to(root).parts
        child = parts[0] == "session-artifacts" and len(parts) > 2
        trajectory = from_pi(
            rows,
            path.parent.name if child else name,
            kind=PRIME_MESSAGE,
            trajectory_id=path.stem,
            requests=by_session.get(path.stem),
            summaries=session_summaries(rows, by_session.get(path.stem)),
        )
        if trajectory is None:
            continue
        by_id[path.stem] = trajectory
        made.append((parts[1] if child else None, trajectory))
    roots = []
    for parent, trajectory in made:
        if parent in by_id:
            by_id[parent].setdefault("subagent_trajectories", []).append(trajectory)
        else:
            roots.append(trajectory)
    if not roots:
        return None
    main, *rest = roots
    if rest:
        main.setdefault("subagent_trajectories", []).extend(rest)
    return main


def _trajectory(
    name: str, instruction: Any, replies: list[dict[str, Any]], *, observed_end: bool
) -> dict[str, Any]:
    """Build one ATIF from the converted responses, with the instruction as the first step if any.

    `observed_end` says whether the dump observed model call ends. When true, the `extra.end` key
    is set even if empty, so the reader does not borrow the next step's time as the end. When
    false, a response's end is still set if it has one (pi session line times, `from_pi`'s `ends`).
    """
    steps: list[dict[str, Any]] = []
    if instruction is not None:
        steps.append({"step_id": 1, "source": "user", "message": instruction})
    for reply in replies:
        step: dict[str, Any] = {
            "step_id": len(steps) + 1,
            "source": "agent",
            # Required by ATIF and cannot be omitted, as for a response that only called tools. The
            # reader treats an empty string as absent (`spans._reply`).
            "message": reply["message"] or "",
        }
        if reply["start"] is not None:
            step["timestamp"] = _iso(reply["start"])
        if reply["model"] is not None:
            step["model_name"] = reply["model"]
        if reply["reasoning"] is not None:
            step["reasoning_content"] = reply["reasoning"]
        if reply["metrics"]:
            step["metrics"] = reply["metrics"]
        ours: dict[str, Any] = {}
        if observed_end or reply.get("end") is not None:
            ours[EXTRA_END] = reply.get("end")
        if reply["ok"] is not None:
            ours[EXTRA_OK] = reply["ok"]
        if reply["error"] is not None:
            ours[EXTRA_ERROR] = reply["error"]
        if ours:
            step["extra"] = {EXTRA_NAMESPACE: ours}
        calls = reply["tool_calls"]
        if calls:
            step["tool_calls"] = [
                {
                    "tool_call_id": call["id"],
                    "function_name": call["name"],
                    "arguments": call["arguments"],
                    "extra": {
                        EXTRA_NAMESPACE: {EXTRA_START: call["start"], EXTRA_END: call["end"]}
                    },
                }
                for call in calls
            ]
            results = [
                {
                    "source_call_id": call["id"],
                    "content": call["output"],
                    "extra": {EXTRA_NAMESPACE: {EXTRA_OK: call["ok"]}},
                }
                for call in calls
                if _pairable(call["id"])
            ]
            if results:
                step["observation"] = {"results": results}
        steps.append(step)
    # One response is one agent step, so they match in order. Response ids, sent tools and
    # definitions are attached by the same function `with_ordered_calls` uses on existing ATIF.
    _, definitions = _put_calls([step for step in steps if step["source"] == "agent"], replies)
    agent: dict[str, Any] = {"name": name, "version": UNKNOWN_VERSION}
    if definitions is not None:
        agent["tool_definitions"] = definitions
    return {"schema_version": SCHEMA_VERSION, "agent": agent, "steps": steps}


def _after(mark: float | None, end: float | None) -> float | None:
    """When the response ended: the line time `end`, or `mark` (stream open) when `end` is missing
    or earlier than `mark`."""
    return end if end is not None and (mark is None or end >= mark) else mark


def _pi_tools(
    content: Any, *, settled: dict[Any, list[dict[str, Any]]], mark: float | None
) -> list[dict[str, Any]]:
    """The tools this response called: arguments from the response's `toolCall` blocks, results
    from the toolResults that follow.

    The start is `mark`: the caller passes the response's end (`ends` in `from_pi`), or the response
    time without one. The response time is when the stream opened, so using it would draw the tool
    over the whole model call. `tool_execution_start` has no timestamp (`AgentEvent` in
    pi-coding-agent 0.85.1 `docs/json.md`) and nothing in the dump records when the call started.
    Tools from one response share the same start, which beats inventing an order.

    Without a response time the start stays empty, and the reader places the call at its result
    time with zero width (`spans._bounds`). Borrowing the trial start or another time would draw a
    duration never observed.
    """
    if not isinstance(content, list):
        return []
    calls = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "toolCall":
            continue
        call_id = block.get("id")
        result = _take(settled, call_id) or {}
        end = millis(result.get("timestamp"))
        calls.append(
            {
                "id": call_id,
                "name": block.get("name"),
                "arguments": block.get("arguments"),
                # A start later than the observed result time folds to zero width at the result.
                "start": mark if mark is None or end is None else min(mark, end),
                "end": end,
                "output": joined(result.get("content"), "text", "text"),
                "ok": _settled(result.get("isError")),
            }
        )
    return calls


def _pi_outcome(message: dict[str, Any]) -> dict[str, Any]:
    """Success and error of a pi response. Both empty for an unknown `stopReason`.

    Failed calls also arrive as `message_end`: upstream's loop turns a stream error into the call's
    final message and emits it as `message_end` (pi-agent-core 0.85.1 `dist/agent-loop.js`).
    """
    stop = message.get("stopReason")
    if stop in _PI_FAILED:
        return {"ok": False, "error": message.get("errorMessage")}
    if stop in _PI_REPLIED:
        return {"ok": True, "error": None}
    return {"ok": None, "error": None}


def _dsh_failed(start: float | None, end: float | None, failure: Any) -> dict[str, Any]:
    """A step for one failed dsh model call. No model name: neither failure event carries one."""
    return {
        "start": start,
        "end": end,
        "model": None,
        "message": None,
        "reasoning": None,
        "metrics": {},
        "tool_calls": [],
        "ok": False,
        "error": failure,
    }


def _dsh_kind(data: dict[str, Any]) -> Any:
    """Who produced this message, used to pick the instruction.

    `user/message` is not only the human's prompt. Context added by plugins (file change notices,
    skill bodies and so on) has the same type with a `source.kind` other than `user`; without this
    check that context would become the instruction.
    """
    source = data.get("source")
    return source.get("kind") if isinstance(source, dict) else None


def _dsh_result(data: dict[str, Any]) -> dict[str, Any]:
    """The result block a `tool/result` carries, or an empty dict.

    `ToolResultMessage.content` is a single `[ToolResultBlock]` holding what the model saw,
    `isError` and the `toolCallId` to match (dsh-v0.1.2-rc.1 `packages/llm/llm/src/message.ts`).
    """
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    content = message.get("content")
    if not isinstance(content, list):
        return {}
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool-result":
            return block
    return {}


def _arguments(value: Any) -> Any:
    """Tool call arguments. dsh puts the model's JSON string here as is (`tool/call`'s
    `arguments`).

    It is parsed because ATIF and pi already hold a dict here, and a string would make the same
    view look different per runtime. Unparseable values are kept as is, so the broken JSON the
    model produced stays visible; the reader also shows strings as is (`_payload` in
    `providers/gcp/span.py`).
    """
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _dsh_metrics(usage: Any) -> dict[str, Any]:
    """dsh `TokenUsage` to ATIF `Metrics`.

    `cost_usd` is not filled: that `TokenUsage` has no currency amount (dsh-v0.1.2-rc.1
    `packages/llm/llm/src/types.ts`) and no dump event carries one. Why tokens are not multiplied
    by a price table is in `populate_context_post_run` of `agents/deepseek_harness_agent.py`: the
    history would hold numbers that are not actual charges.

    `cacheReadTokens` is added to `prompt_tokens`. The dsh-v0.1.2-rc.1 spec does not say whether
    `inputTokens` includes cache hits, but `cacheReadTokens` exceeding `inputTokens` has been
    observed, which could not happen if it did.
    """
    if not isinstance(usage, dict):
        return {}
    return _metrics(
        prompt=_cached_input(usage.get("inputTokens"), usage.get("cacheReadTokens")),
        completion=usage.get("outputTokens"),
        cache_read=usage.get("cacheReadTokens"),
        cache_write=usage.get("cacheWriteTokens"),
        reasoning=usage.get("reasoningTokens"),
        cost=None,
    )


def _pi_metrics(usage: Any) -> dict[str, Any]:
    """pi `Usage` to ATIF `Metrics`.

    All five measures are present. Upstream reads tokens and cost from the same place to fill
    harbor (`Pi._metrics_from_usage` in harbor 0.25.0 `agents/installed/pi.py`); here the values
    are attached per call to each step.

    The values are per call, not running totals: pi-ai 0.85.1 `dist/api/openai-completions.js`
    assigns the response's usage chunk to `output.usage` without adding, and upstream sums the
    value of each `message_end` to get the run's tokens. If they became totals, a run's tokens
    would grow with its response count.

    `cacheRead` and `cacheWrite` are added to `prompt_tokens`, because upstream builds a step's
    `prompt_tokens` from the same three values and fills harbor's `n_input_tokens` with that sum
    (`Pi._metrics_from_usage`, `Pi.populate_context_post_run`); pi's `input` excludes cache reads
    and writes. A different formula would make run tokens disagree with the span sum. Since cache
    writes are counted in input, they are recorded under the in-input name
    (`cache_write_in_input` in `_metrics`).
    """
    if not isinstance(usage, dict):
        return {}
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    prompt = _cached_input(usage.get("input"), usage.get("cacheRead"))
    if prompt is not None:
        prompt += _number(usage.get("cacheWrite")) or 0
    return _metrics(
        prompt=prompt,
        completion=usage.get("output"),
        cache_read=usage.get("cacheRead"),
        cache_write=usage.get("cacheWrite"),
        cache_write_in_input=True,
        reasoning=usage.get("reasoning"),
        cost=cost.get("total"),
    )


def _metrics(
    *,
    prompt: Any,
    completion: Any,
    cache_read: Any,
    cache_write: Any,
    reasoning: Any,
    cost: Any,
    cache_write_in_input: bool = False,
) -> dict[str, Any]:
    """One ATIF `Metrics`. Measures without a value are left out; 0 would claim a free call.

    Cache write and reasoning tokens are outside the spec and go in `extra`, under names the reader
    already looks for (`_CACHE_WRITE_KEYS` and `_usage` in `spans.py`). The cache write name depends
    on whether `prompt` includes those tokens (`cache_write_in_input`); naming them as outside input
    when they are included would make `spans.priced` count them twice, at the input price and the
    cache write price. dsh excludes them and pi includes them (`_pi_metrics`).
    """
    metrics: dict[str, Any] = {}
    for key, value in (
        ("prompt_tokens", prompt),
        ("completion_tokens", _number(completion)),
        ("cached_tokens", _number(cache_read)),
        ("cost_usd", _number(cost)),
    ):
        if value is not None:
            metrics[key] = value
    extra: dict[str, Any] = {}
    if _number(cache_write) is not None:
        key = "cache_write_input_tokens" if cache_write_in_input else "cache_write_tokens"
        extra[key] = cache_write
    if _number(reasoning) is not None:
        extra["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    if extra:
        metrics["extra"] = extra
    return metrics


def _cached_input(uncached: Any, cache_read: Any) -> int | float | None:
    """Input without cache reads to input with cache reads.

    None without an input: filling it from cache reads alone would claim uncached input was 0. A
    missing cache read counts as 0, since dsh's `cacheReadTokens` is optional and the adapter also
    counts it as 0 (`_count` in `agents/deepseek_harness_agent.py`).
    """
    value = _number(uncached)
    if value is None:
        return None
    return value + (_number(cache_read) or 0)


def _settled(is_error: Any) -> bool | None:
    """Whether the tool call succeeded, or None when the dump does not say."""
    if not isinstance(is_error, bool):
        return None
    return not is_error


def joined(content: Any, kind: str, field: str) -> Any:
    """Join the text of one block type from a content block array. None when there is none.

    A plain string is returned as is: pi's `UserMessage.content` is `string | block array` (pi-ai
    0.85.1 `dist/types.d.ts`), and the instruction comes as the former.

    Absent and empty are kept apart: returning an empty string for no blocks would make the reader
    draw a value there.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts = [
        block[field]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == kind
        and isinstance(block.get(field), str)
    ]
    return "".join(parts) if parts else None


def millis(value: Any) -> float | None:
    """Epoch milliseconds to epoch seconds, which the reader expects (`epoch` in `spans.py`).

    All three dumps use milliseconds: dsh's envelope `time` is "Unix epoch milliseconds"
    (dsh-v0.1.2-rc.1 `docs/persistence-catalog.md`), and pi's message `timestamp` is `Date.now()`
    (pi-ai 0.85.1 `dist/api/openai-completions.js`). Undivided, the time axis would land some
    50,000 years out instead of near 1970.
    """
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return value / 1000


def _iso(seconds: float) -> str | None:
    """Epoch seconds to the ISO 8601 of ATIF `Step.timestamp`, which the reader converts back with
    `spans.epoch`.

    Millisecond values are not truncated at microsecond precision, so the round trip is exact.
    Out-of-range values are left empty: dumps are JSON and may hold absurd numbers, and one field
    must not cost the whole trajectory.
    """
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat()
    except (OverflowError, OSError, ValueError):
        return None
