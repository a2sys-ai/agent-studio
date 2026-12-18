"""Convert the agent dump in a trial's output into span lines.

The Trace screen and bundles read raw spans under the `AGENT_TRACE_URI` prefix. Agents that write
their own spans put them there; for every other runtime this module is the producer. In per-task
cost, the span total is the last source, used only when the agent reported nothing
(`_trial_cost` in `services/runs.py`).

The agent is left untouched. `agent/trajectory.json` is already written for every trial and
uploaded to the results bucket, so only a reader is needed. Built-in baselines must keep their
execution path: instrumenting the agent would mean its score no longer comes from the same
implementation as the published baseline.

Three kinds of writers produce that file: harbor's converters for `mini-swe-agent`,
`openhands` and `terminus-2`, the registered repo for `openhands-sdk` (the contract section in
`agents/openhands_sdk_agent.py`), and our adapters for runtimes that leave their own dump (next
section). This module does not tell them apart; it reads ATIF, and who wrote it does not change
the shape. Whether the screen promises spans for a runtime is decided by
`Runtime.collects_trace` in `services/runs.py`.

## Only ATIF is read

`pi`, `deepseek-harness` and `prime-agent` leave dumps in their own formats instead of ATIF.
Their adapters convert the dump to ATIF after the run and write it to the same place
(`agents/atif_dump.py`). So this module knows nothing about dump formats, and a new agent needs no
change here. A parser per dump here would need the reading order revisited for every new dump,
and each change could alter other runtimes' spans.

Subagents also come only in the two ATIF-v1.7 shapes: embedded in the parent's
`subagent_trajectories`, or a separate file that an observation result's
`subagent_trajectory_ref` points to through `trajectory_path`. terminus-2's context
summarization calls use the latter (`trajectory.summarization-N-*.json`), and those files are
read by following the main trajectory's references (`_subagent`). The reference also names the
tool call that started the subagent, so its turns can sit under that tool span.

Values ATIF has no field for (success of model and tool calls, the error of a model call, the
end time of each call) come in fixed keys under `extra` (`ok`, `error`, `start`, `end` under
`extra.studio`). Their meaning is described in the `agents/atif_dump.py` module docstring.

Every read and write states its encoding. The default depends on the locale, which this repo
does not control, while prompts and tool output are routinely non-ASCII; without it such runs
fail with `UnicodeDecodeError` and lose all their spans.

Nothing is uploaded here. Functions read the trial directory and return object names and bodies;
the caller (`plugins/progress.py`) puts them in the bucket, which lets tests run without one.

## Line shape

Twelve fields per line, with `input`, `output`, `error` and `attrs` encoded as JSON strings: a
column cannot be an array in one row and a string in another without breaking the load. Spans
written by agents have the same shape, and a different shape here would make the same screen
look different from run to run.

The `attrs.usage` key names are shared with those spans too. They are read in one place, `_usage`
in `providers/gcp/span.py`, which both drawing and token and cost totals use; mismatched names
leave the screen drawn but the cost empty.

## `input` of `llm` spans

ATIF has no field for the request of a model call; `Step` holds only what the call produced
(`message`, `reasoning_content`). So adapters put the request messages read from the raw record
into the step's `extra.studio.input`, and this module moves them to the llm span's `input`. Steps
without that key get no `input`.

A call that continues the previous step's call carries only the messages added after it
(`extra.studio.input_continues` is true), and `attrs.input_prefix_span_id` points at the previous
step's llm span. Calls that do not continue a conversation (the first call, the first call after
compaction) carry every message sent. Studio joins those spans back into the full messages on read
(`PrefixedInputs` in `providers/gcp/span.py`). Carrying everything on every call would grow span
bodies with the square of the number of calls.

Messages use the OpenAI chat shape the Trace screen reads (`role`, `content`, `reasoning`,
`tool_calls`, `tool_call_id`). Shaping them is up to the adapter, which knows the source
(`studio/fork/harnesses/request_messages.py`).

## `ok` and `error` only when `extra.studio` has them

Neither ATIF `Step` nor `ToolCall` has a field for success or error (harbor 0.25.0
`models/trajectories/`). Only what our adapters put in `extra.studio` is carried over. Without
`ok` in a step's or result's `extra.studio`, it is left null rather than folded into 0 or True;
readers already treat null as unknown (`_node` in `span.py`). Folding into False would mark
healthy calls as failed on screen.

`error` is set on llm spans only, from the step's `extra.studio.error`. Tool spans keep `error`
empty and carry tool failures in their output.

Which `usage` fields are filled differs by producer. ATIF `Metrics` has no cache write or
reasoning token fields, so those come from `extra` (`_CACHE_WRITE_KEYS`), and deepseek-harness
dumps have no cost. Missing fields are not made up.

## Steps without timestamps

`Step.timestamp` is `str | None`, and some producers leave it empty: mini-swe-agent fills it only
when the upstream message has a timestamp (`_message_timestamp`).

`start` and `end` cannot be empty, though; readers require both and reject the whole row without
them (`REQUIRED` in `span.py`). So such steps are placed at the trial start with zero width. The
tree, instructions, model output, tool input and output and tokens all survive; only the
waterfall's time axis is lost.

The point is not to invent durations. Spreading steps evenly over the trial would draw
plausible durations that were never observed; zero width reads as unknown, invented numbers do
not.

## Metrics differ by producer

What `Step.metrics` holds depends on the converter. Checked against the harbor 0.25.0 source:

- `mini-swe-agent`, `terminus-2` and `openhands` record each step's own share, copied as is.
  Upstream `openhands` events carry running totals, but the converter turns them into per-step
  shares in the ATIF (`_convert_events_to_trajectory` in `agents/installed/openhands.py`);
  differencing again here would make tokens and cost negative.
- `openhands-sdk` records no token counts at all. The upstream runner's `build_trajectory` stores
  only `prompt_token_ids` and `completion_token_ids` and keeps totals in `final_metrics`. So that
  runtime's spans carry structure (turns, tools, instructions, output) with an empty
  `attrs.usage`. Run tokens and per-task cost come from the `agent_result` upstream fills from
  `final_metrics`, so they are unaffected (`_trial_cost` in `services/runs.py`).

Nothing is filled with 0 here: 0 would claim a free call, and putting the total on some step
would claim that call used it all. Both assert something never observed.

## Input tokens include cache reads

`usage.input` counts cache reads too. That is what ATIF's `prompt_tokens` means, and the screen
divides `cache_read` by it for the hit rate (`hitRate` in `frontend/src/routes/runs/format.ts`).
Adapters add cache reads when converting dumps that report input without them
(`_cached_input` in `agents/atif_dump.py`); otherwise the hit rate would exceed 100%.
"""

import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

# Where swallowed failures are logged: a descendant of harbor's job logger ends up in `job.log`,
# which the screen's Log panel reads. Looked up by name for the reason given in
# `plugins/progress.py`.
logger = logging.getLogger("harbor.utils.logger").getChild("spans")

# Where trajectories sit in a trial's output; harbor mounts `EnvironmentPaths.agent_dir` at this
# name in the trial directory.
AGENT_DIR = "agent"

# Files to read. After a context summarization `terminus-2` writes the rest to a separate file
# (`_dump_trajectory_with_continuation_index` in harbor 0.25.0
# `agents/terminus_2/terminus_2.py`); without it every step after the summarization is lost.
# `from_atif` drops the earlier steps a part repeats as context. Summarization call records
# (`trajectory.summarization-N-*.json`) are not listed here; they are read by following the
# parts' references (`_subagent`).
TRAJECTORY_FILE = "trajectory.json"
CONTINUATION_GLOB = "trajectory.cont-*.json"

# Spans an agent wrote to the file passed as `AGENT_TRACE`; the name must match
# `AGENT_TRACE_FILE` in backend `services/bench.py`. The lines have the same shape as the spans
# built here ("Line shape" above), so they are uploaded as is (`sdk_objects`).
SDK_SPANS_FILE = "spans.jsonl"

# Source of the trial start time, where steps without timestamps are placed.
RESULT_FILE = "result.json"

# ATIF `Metrics` fields and our `attrs.usage` keys, read pairwise, so the order must match.
_AXES = ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd")
_USAGE_KEYS = ("input", "output", "cache_read", "cost")

# Cache write tokens are outside ATIF, so producers put them under different `Metrics.extra`
# names, and only some include them in `prompt_tokens`; the second value says whether they do.
# Input stays as the producer reported it, because harbor fills the run header's input tokens
# with the same value. Producers that include them get `CACHE_WRITE_IN_INPUT` in `usage`, and
# `priced` takes them out of the input-priced share so they are not charged twice.
# - claude-code: input is `input + cache read + cache creation` (harbor 0.25.0 `claude_code.py`,
#   "Align with Anthropic session totals"). Our hermes adapter means the same and uses this name.
# - codex: input is the response's `input_tokens` as is, and writes are
#   `extra["cache_write_input_tokens"]` (`_metrics_from_token_count_payload` in harbor 0.25.0
#   `codex.py`). That `input_tokens` includes cache reads and writes.
# - openclaw: input is `input + cacheRead`, writes are separate (`_usage_metrics` in harbor
#   0.25.0 `openclaw.py`).
# - pi: our dump's input is `input + cacheRead + cacheWrite` and writes are
#   `extra["cache_write_input_tokens"]` (`_pi_metrics` in `agents/atif_dump.py`), matching how
#   upstream `Pi._metrics_from_usage` counts run input tokens.
_CACHE_WRITE_KEYS = (
    ("cache_creation_input_tokens", True),
    ("cache_write_input_tokens", True),
    ("cache_write_tokens", False),
)
CACHE_WRITE_IN_INPUT = "cache_write_in_input"

# Keys under `extra` for values ATIF has no field for, named like the span fields (`ok`,
# `error`, `start`, `end`). Their meaning is in the `agents/atif_dump.py` module docstring; they
# are read by `from_atif` and `_tools`.
#
# They live under `EXTRA_NAMESPACE`, not directly in `extra`: every producer puts its own values
# in `extra`, these names are common, and another producer's meaning would otherwise change the
# runtime's windows and success flags.
EXTRA_NAMESPACE = "studio"
EXTRA_OK = "ok"
EXTRA_ERROR = "error"
EXTRA_START = "start"
EXTRA_END = "end"

# The request messages of a model call and whether they continue the previous step's request.
# Moved from the step's `extra.studio` to the llm span's `input` and
# `attrs.input_prefix_span_id`; see "`input` of `llm` spans" in the module docstring.
EXTRA_INPUT = "input"
EXTRA_INPUT_CONTINUES = "input_continues"

# attrs key through which a span points at the llm span it continues. Must match
# `INPUT_PREFIX_SPAN_ID` in `backend/src/studio/providers/gcp/span.py`; nothing imports one from
# the other.
INPUT_PREFIX_SPAN_ID = "input_prefix_span_id"

# How a model call sent tools to the provider and which tool names it sent, moved from the
# step's `extra.studio` to the same `llm` span `attrs` keys. Names are listed only for `native`,
# where `[]` means no tools were sent. Neither key means unknown.
EXTRA_REQUEST_TOOL_FORMAT = "request_tool_format"
EXTRA_REQUEST_TOOLS = "request_tools"
REQUEST_TOOL_FORMAT_NATIVE = "native"
REQUEST_TOOL_FORMAT_TEXT = "text"

# The provider response `id` of the model call behind the step, moved from the step's
# `extra.studio` to the same `llm` span `attrs` key. Serving-side vLLM spans can only be found by
# this value (`gen_ai.request.id`). Skipped unless it is a non-empty string, so that an empty
# value is not mistaken for a collected one.
EXTRA_RESPONSE_ID = "response_id"

# The full tool definitions, in the `extra.studio` of the first step after they change during a
# session. Definitions at session start are in the ATIF field `agent.tool_definitions`; those at
# step k are that field overlaid with each of these up to k. Not copied to spans: definitions
# are large and would hit the readers' attrs limit.
EXTRA_TOOL_DEFINITIONS = "tool_definitions"

# The `agent.extra` key where terminus-2 records its action format
# (`_dump_trajectory_with_continuation_index` in harbor 0.25.0 `agents/terminus_2/terminus_2.py`).
# terminus-2 sends no tools to the provider and parses the reply text with this parser. Its
# adapter records only the response id per step, so `from_atif` reads this key.
TERMINUS_PARSER = "parser"
# Values that key can take (`Terminus2._get_parser`). Other values from other producers are not
# treated as a prompt format.
TERMINUS_PARSERS = ("json", "xml")

# `llm` span `attrs` key for the gateway name of the model that actually served the call. Written
# by `priced`, read by `parse_served_model` in backend `providers/gcp/span.py`.
SERVED_MODEL = "served_model"

# OTLP span ids are 8 bytes, which is 16 hex characters (compare `_LENGTH` in `trace_id.py`).
_SPAN_ID_LENGTH = 16


def build(
    trial_dir: Path,
    trace_id: str,
    *,
    pricing: dict[str, float] | None = None,
    served: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str] | None:
    """Name and body of this trial's span file, or None when there is nothing to convert.

    With `pricing` or `served`, each `llm` span gets the model that served it and its cost is
    repriced (`priced`).

    The name is `{trace_id}-{last span id}.jsonl`, the same rule as spans written by agents under
    the same prefix, so both match the readers' pattern. It derives from the last span id, so
    uploading the same trial again targets the same name.
    """
    spans = _convert(trial_dir, trace_id, floor=_trial_start(trial_dir))
    if not spans:
        return None
    if pricing or served:
        spans = priced(spans, pricing, served)
    body = "".join(json.dumps(span, ensure_ascii=False, default=str) + "\n" for span in spans)
    return f"{trace_id}-{spans[-1]['span_id']}.jsonl", body


def sdk_objects(trial_dir: Path, trace_id: str, *, skip: int = 0) -> list[tuple[str, str]] | None:
    """Objects for the spans an agent wrote to a file, or None when there is no file.

    The first `skip` bytes were already uploaded during the run (`_pull_spans` in `progress.py`)
    and are not even read: the file can reach hundreds of MB (every llm span carries the whole
    conversation), and reading it all before slicing would hold both in the runner's memory.
    """
    try:
        with (trial_dir / AGENT_DIR / SDK_SPANS_FILE).open("rb") as handle:
            handle.seek(skip)
            data = handle.read()
    except FileNotFoundError:
        return None
    return sdk_chunk_objects(data, trace_id)


def sdk_chunk_objects(data: bytes, trace_id: str) -> list[tuple[str, str]]:
    """An object holding SDK span lines unchanged, named by the same rule as `build`.

    Lines are uploaded as written, so their span ids stay the ones the agent recorded, and
    costs are not repriced as in `build`.

    Lines that are not UTF-8 JSON or lack ids are dropped; a process killed on timeout can
    leave a half-written last line. Lines whose trace id is not `trace_id` are dropped too: the
    file is written in the same container as the model, and trusting that value would attach
    spans to another trial's trace.
    """
    rows: list[tuple[str, str]] = []
    foreign = 0
    # Split only on `\n`. `splitlines` also splits on U+2028 and U+0085, which can appear
    # unescaped in span bodies and would cut such a span in two.
    for raw in data.split(b"\n"):
        try:
            line = raw.decode("utf-8")
            span = json.loads(line)
        except ValueError:
            continue
        if not isinstance(span, dict):
            continue
        trace, span_id = span.get("trace_id"), span.get("span_id")
        if not (isinstance(trace, str) and trace and isinstance(span_id, str) and span_id):
            continue
        if trace != trace_id:
            foreign += 1
            continue
        rows.append((span_id, line))
    if foreign:
        logger.warning(f"[spans] trace {trace_id} 가 아닌 줄 {foreign}개를 올리지 않는다")
    if not rows:
        return []
    return [(f"{trace_id}-{rows[-1][0]}.jsonl", "".join(line + "\n" for _, line in rows))]


def priced(
    spans: list[dict[str, Any]],
    pricing: dict[str, float] | None,
    served: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Record on `llm` spans the model that served the call, and reprice cost with gateway
    token prices.

    The serving model is looked up in the `served` table by span name (the ATIF step's
    `model_name`, see `_served_entry`), and its gateway name goes into `attrs[SERVED_MODEL]`. The
    table is built by `_served_models` and `_backend_model_infos` in backend `services/runs.py`.
    This prices runs where different models serve different calls, such as routers. Spans with
    no match get no model, since it is unknown.

    The price is the matched model's; if that price is unknown the span's cost is cleared, since
    a cost computed at another model's price would make per-model costs incomparable. Without a
    match the run model's price (`pricing`) is used, and without that the agent's cost is kept.

    The agent's own cost is overwritten: agents either do not know gateway prices (and report no
    cost) or use their own price lists. Spans in a run must share one basis to compare tasks and
    runtimes.

    Input tokens include cache reads (every dump is converted that way, see `_cached_input`).
    Cache reads are charged at their price and the rest of the input at the input price; cache
    writes are added at their price. Spans marked as including cache writes in input
    (`CACHE_WRITE_IN_INPUT`: claude-code, codex and hermes ATIF and pi dumps) have them taken out
    of the input share. Spans with no tokens are left alone, since 0 would claim a free call.

    This is still an estimate: the gateway may charge tiered prices per call, while this uses one
    base price.
    """
    out: list[dict[str, Any]] = []
    for span in spans:
        attrs = (
            json.loads(span["attrs"]) if span.get("type") == "llm" and span.get("attrs") else None
        )
        usage = attrs.get("usage") if isinstance(attrs, dict) else None
        if not isinstance(usage, dict):
            out.append(span)
            continue
        prompt = _number(usage.get("input"))
        completion = _number(usage.get("output"))
        if prompt is None and completion is None:
            out.append(span)
            continue
        entry = _served_entry(str(span.get("name") or ""), served or {})
        if isinstance(entry, dict):
            attrs[SERVED_MODEL] = entry.get("model")
            if not entry.get("pricing") and pricing:
                usage["cost"] = None
                out.append({**span, "attrs": _encoded(attrs)})
                continue
        rate = (entry.get("pricing") if isinstance(entry, dict) else None) or pricing
        if not rate:
            out.append({**span, "attrs": _encoded(attrs)})
            continue
        cache_read = min(_number(usage.get("cache_read")) or 0, prompt or 0)
        # Whether cache writes are part of input differs by producer; `_usage` records it as
        # `CACHE_WRITE_IN_INPUT` (`_CACHE_WRITE_KEYS`). deepseek-harness reports cache writes as a
        # separate field outside input; pi dumps include them, so they are subtracted below.
        cache_write = _number(usage.get("cache_write")) or 0
        uncached = (prompt or 0) - cache_read
        if usage.get(CACHE_WRITE_IN_INPUT):
            uncached = max(uncached - cache_write, 0)
        usage["cost"] = (
            uncached * rate["input"]
            + cache_read * rate["cache_read"]
            + cache_write * rate.get("cache_write", rate["input"])
            + (completion or 0) * rate["output"]
        )
        out.append({**span, "attrs": _encoded(attrs)})
    return out


def _served_entry(name: str, served: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The serving model entry for a span name, trying the full name and then dropping leading
    segments one at a time.

    Span names start with the provider prefix the harness added (`litellm_proxy/my-model`). A
    backend name without prefix matches on the last segment, a gateway name
    (`litellm_proxy/gateway/glm-5.3-flash`) on a longer one. Looking only at the last segment
    would confuse different models with the same tail, such as `gateway/glm-5.3-flash` and
    `z-ai/glm-5.3-flash`.
    """
    parts = name.split("/")
    for start in range(len(parts)):
        entry = served.get("/".join(parts[start:]))
        if isinstance(entry, dict):
            return entry
    return None


def _convert(trial_dir: Path, trace_id: str, *, floor: float) -> list[dict[str, Any]]:
    """Spans from this trial's ATIF files.

    The parts share one `seen`, so a subagent file two parts point to is included once
    (`_subagent`).
    """
    spans: list[dict[str, Any]] = []
    base = trial_dir / AGENT_DIR
    seen: set[Path] = set()
    for index, trajectory in enumerate(read_trajectories(trial_dir)):
        spans.extend(from_atif(trajectory, trace_id, floor=floor, part=index, base=base, seen=seen))
    return spans


def read_trajectories(trial_dir: Path) -> list[dict[str, Any]]:
    """All ATIF files of this trial: the main one first, then the continuation parts in order.

    Unreadable files are skipped with a logged reason, so one broken part does not cost the
    others and missing spans can be explained. A missing file is normal and not logged: the
    runtime writes no ATIF, or the trial ended with an exception.
    """
    agent_dir = trial_dir / AGENT_DIR
    found = []
    for path in [
        agent_dir / TRAJECTORY_FILE,
        *sorted(agent_dir.glob(CONTINUATION_GLOB), key=_part),
    ]:
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
            logger.warning(f"[spans] {path.name} 을 읽지 못해 건너뛴다: {reason}")
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
    return found


def _part(path: Path) -> int:
    """Number of a continuation part; sorted as text, `cont-10` would come before `cont-2`."""
    digits = path.stem.rpartition("-")[2]
    return int(digits) if digits.isdigit() else 0


def from_atif(
    trajectory: dict[str, Any],
    trace_id: str,
    *,
    floor: float,
    part: int = 0,
    scope: str = "",
    base: Path | None = None,
    seen: set[Path] | None = None,
) -> list[dict[str, Any]]:
    """Convert one ATIF trajectory to spans: one turn with a step span per agent step, and that
    step's llm and tool spans under it.

    Tools sit under the step, not under the llm span, matching spans written by agents: tools run
    after the model call returns, so their parent is the step, and `attrs.tool_call_id` links a
    tool to the call that requested it. Different trees from different producers would show the
    same screen at different depths. Steps carry no usage: the Trace totals add the usage of every
    node, so a step with usage would count tokens and cost twice. `_fit_steps` sets each step's
    window.

    User and system steps become `user` and `system` spans under the turn, with the message as
    `input` (#1849). They are named `step <step_id>` like steps, so the tree numbers match the
    trajectory's `step_id` with no gaps, the same numbers the fork screens and the evaluation tab
    use. They carry the step position (`_fork_point`): the message a fork added after its point is
    found by it (backend `fork_point_spans`, screen `stepsOf`), and the inherited trace cuts at the
    point by it (backend `api/runs.py` `_inherited_spans`). They carry no usage, which would raise
    the trace totals, and no window of their own: they sit with zero width at the step start of the
    next agent step, or at the last step's end when no agent step follows. Placed at the step's
    timestamp, the turn's window would grow past its llm and tool windows, and a fork instruction
    without a timestamp (`studio.fork.plan`) would move to the front of the turn. A
    trajectory without agent steps still builds no turn, and its user and system steps no spans.

    `part` is the continuation part number. `step_id` restarts at 1 in every part, so ids built
    from step numbers alone would collide across parts.

    With the step's `extra.studio.end` (`EXTRA_END`), the step's window runs from `timestamp` to
    that value; otherwise to the next step's timestamp (`_stamps`). A present but empty value
    gives zero width: the producer observes ends but missed this one, and borrowing the next
    step's time would invent an unobserved width. Our adapters set this key
    (`agents/atif_dump.py`).

    With `extra.studio.start` (`EXTRA_START`), that value replaces `timestamp` as the start.
    Several upstream converters put the response arrival time in the step timestamp, which would
    shift windows by one call. Adapters leave upstream's `timestamp` alone and put the call
    interval from the raw record in these two fields. Tool spans use them the same way (`_tools`).

    `ok` and `error` in the step's `extra.studio` (`EXTRA_OK`, `EXTRA_ERROR`) are the model call's
    success and error; both stay empty without the keys. `response_id` (`EXTRA_RESPONSE_ID`) is
    the call's response id, copied to the attrs key of the same name.

    `subagent_trajectories` are subagents (ATIF-v1.7). When a step's observation result points to
    one through `subagent_trajectory_ref`, the subagent's turn goes under the tool span that got
    the result. A result without a paired tool call (terminus-2's summarization system step)
    puts it under the step of the agent step right before it, or under this turn when no agent
    step came before; subagents no result points to also go under this turn. `_subagent` resolves
    the references. `scope` is the id prefix of a subagent trajectory; the root's is empty. When
    this trajectory has no steps to convert, subagent turns become roots, since there is no turn
    to hang them on.

    `base` is the directory for subagents stored as files (the reference's `trajectory_path`);
    without it such references are not followed. `seen` holds the subagent files already
    included; the caller passes one per trial.
    """
    steps = trajectory.get("steps") or []
    if not isinstance(steps, list):
        steps = []
    agent = trajectory.get("agent") or {}
    stamps = _stamps(steps, floor=floor)
    nexts = _next_agents(steps)

    turn_id = _span_id(trace_id, f"{scope}turn::{part}")
    spans: list[dict[str, Any]] = []
    # llm span id of the previous agent step, for steps whose request continues it (`_input`).
    previous_call: str | None = None
    # step span id of the previous agent step; subagents a later system step points to hang here.
    previous_step: str | None = None
    # (step span, that step's llm and tool spans). `_fit_steps` sets the windows at the end.
    groups: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    # (id of the span to hang a subagent turn on, reference), in step order.
    nested: list[tuple[str, dict[str, Any]]] = []
    # (user or system span, the step span it sits at). Times are set after `_fit_steps`.
    messages: list[tuple[dict[str, Any], dict[str, Any]]] = []
    # User and system spans waiting for the next agent step's step span.
    waiting: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        # Continuation parts repeat earlier steps as context and mark them so
        # (`_split_trajectory_on_summarization` in harbor 0.25.0 `agents/terminus_2/terminus_2.py`
        # passes `mark_as_copied=True`). Converting them would duplicate calls and inflate tokens
        # and cost by the number of summarizations. Subagents a copied step points to belong to an
        # earlier part or the original trial, so they are not followed either. A forked trial
        # brings the summarization system steps up to the fork point as copied steps (`resume` in
        # `studio.fork.harnesses.terminus_2`).
        if step.get("is_copied_context"):
            continue
        key = f"{scope}{part}::{step.get('step_id', index)}"
        if step.get("source") != "agent":
            nested.extend(
                (previous_step or turn_id, ref)
                for result in _results(step)
                for ref in _refs(result)
            )
            source = step.get("source")
            if source not in ("user", "system"):
                continue
            message = _span(
                trace_id=trace_id,
                span_id=_span_id(trace_id, f"{source}::{key}"),
                parent_span_id=turn_id,
                kind=source,
                name=f"step {step.get('step_id', index)}",
                start=floor,
                end=floor,
                input=step.get("message"),
                attrs=_fork_point(step, part=part, scope=scope),
            )
            spans.append(message)
            waiting.append(message)
            continue
        metrics = step.get("metrics") if isinstance(step.get("metrics"), dict) else {}
        extra = _ours(step)
        start, end = stamps[index]
        if EXTRA_START in extra or EXTRA_END in extra:
            opened = (
                _number(extra.get(EXTRA_START))
                if EXTRA_START in extra
                else epoch(step.get("timestamp"))
            )
            start, end = _bounds(opened, _number(extra.get(EXTRA_END)), floor=floor)
        usage = _usage(metrics)
        ok = extra.get(EXTRA_OK)
        call_id = _span_id(trace_id, f"llm::{key}")
        step_span_id = _span_id(trace_id, f"step::{key}")
        point = _fork_point(step, part=part, scope=scope)
        sent, prefix = _input(extra, previous_call)
        holder = _span(
            trace_id=trace_id,
            span_id=step_span_id,
            parent_span_id=turn_id,
            kind="step",
            name=f"step {step.get('step_id', index)}",
            start=start,
            end=end,
            attrs={},
        )
        spans.append(holder)
        messages.extend((message, holder) for message in waiting)
        waiting.clear()
        first = len(spans)
        spans.append(
            _span(
                trace_id=trace_id,
                span_id=call_id,
                parent_span_id=step_span_id,
                kind="llm",
                name=str(step.get("model_name") or agent.get("model_name") or "unknown"),
                start=start,
                end=end,
                input=sent,
                output=_reply(step),
                ok=ok if isinstance(ok, bool) else None,
                error=extra.get(EXTRA_ERROR),
                attrs={
                    **usage,
                    **point,
                    **_requested(extra, agent),
                    **_responded(extra),
                    **prefix,
                },
            )
        )
        previous_call = call_id
        previous_step = step_span_id
        spans.extend(
            _tools(
                step,
                trace_id=trace_id,
                parent=step_span_id,
                key=key,
                point=point,
                # `_tool_window` sets the tools' window; passing the call interval would draw them
                # during the call.
                window=_tool_window(steps, index, stamps, nexts[index]),
                floor=floor,
                nested=nested,
            )
        )
        groups.append((holder, spans[first:]))
    _fit_steps(groups)
    if not groups:
        # No turn to hang them under, so user and system spans are not built either.
        spans = []
    for message, holder in messages:
        message["start"] = message["end"] = holder["start"]
    for message in waiting if groups else []:
        message["start"] = message["end"] = groups[-1][0]["end"]

    seen = set() if seen is None else seen
    subagents = trajectory.get("subagent_trajectories")
    embedded = list(enumerate(subagents if isinstance(subagents, list) else []))
    placed: set[int] = set()
    # (id of the span to hang it on, subagent trajectory, id prefix segment). Referenced subagents
    # come first in step order, then unreferenced ones in array order.
    subs: list[tuple[str, dict[str, Any], Any]] = []
    for parent, ref in nested:
        found = _subagent(ref, embedded, placed=placed, base=base, seen=seen)
        if found is not None:
            subs.append((parent, *found))
    subs.extend(
        (turn_id, sub, sub.get("trajectory_id", index))
        for index, sub in embedded
        if index not in placed and isinstance(sub, dict)
    )
    children: list[dict[str, Any]] = []
    for parent, sub, name in subs:
        made = from_atif(
            sub, trace_id, floor=floor, part=part, scope=f"{scope}{name}::", base=base, seen=seen
        )
        # Only the subagent's roots are reparented. With no steps in this trajectory there is
        # nothing to hang them on, so they stay roots.
        if spans:
            for span in made:
                if span["parent_span_id"] is None:
                    span["parent_span_id"] = parent
        children.extend(made)
    if not spans:
        return children
    spans.insert(
        0,
        _span(
            trace_id=trace_id,
            span_id=turn_id,
            parent_span_id=None,
            kind="turn",
            name=str(agent.get("name") or "agent"),
            start=min(span["start"] for span in spans),
            end=max(span["end"] for span in spans),
            input=_instruction(steps),
            attrs={},
        ),
    )
    return spans + children


def _fit_steps(groups: list[tuple[dict[str, Any], list[dict[str, Any]]]]) -> None:
    """Set each step span's window: the span of its children (the step's llm and tools), cut so
    it does not overlap its neighbors.

    ATIF does not order a tool's end against the next call's start, so one step's tool window can
    overlap the next step's call window (terminus-2). Using the children's span as is would make
    neighboring steps overlap and the steps' total time exceed the turn's. So steps are ordered by
    their children's earliest start. A step starts at the later of its children's earliest start
    and the previous step's end, and ends at the earlier of its children's latest end and the next
    step's children's earliest start (zero width at the start if that comes first). Every step
    stays within its children's span, so the turn's `start` and `end` do not change.
    """
    # Cut in time order, not step order. A step without timestamps sits at `floor` with zero
    # width, earlier than the steps before it; cutting in step order would shrink the step before
    # it to zero width and lose that call's time.
    ordered = sorted(
        (min(c["start"] for c in kids), max(c["end"] for c in kids), index, holder)
        for index, (holder, kids) in enumerate(groups)
    )
    previous: float | None = None
    for at, (low, high, _, holder) in enumerate(ordered):
        start = low if previous is None else max(low, previous)
        if at + 1 < len(ordered):
            high = min(high, ordered[at + 1][0])
        holder["start"], holder["end"] = start, max(start, high)
        previous = holder["end"]


def _tools(
    step: dict[str, Any],
    *,
    trace_id: str,
    parent: str,
    key: str,
    point: dict[str, int],
    window: tuple[float, float],
    floor: float,
    nested: list[tuple[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """The tools this step called, paired with results through the observation's
    `source_call_id`.

    When several results share an id, earlier ones go to earlier calls (`_take`). Overwriting a
    dict would let a later result take an earlier call's place, swapping output and success.

    With `start` and `end` in the tool's `extra.studio` (`EXTRA_START`, `EXTRA_END`) those form
    the interval; otherwise the step's window is used. The result's `extra.studio.ok`
    (`EXTRA_OK`) is success. ATIF has no such field, so producers that do not set it get an empty
    `ok`; folding unknown into success would draw failed calls as successful.

    Subagent references in results (`_refs`) are added to `nested` as (span id to hang on,
    reference): under the tool span for paired results, under `parent` otherwise, since pairing
    is the only record of which call started the subagent.
    """
    calls = step.get("tool_calls")
    results = _results(step)
    # Queue result positions in `results`; the position records which call each result went to.
    settled: dict[Any, list[int]] = {}
    for position, item in enumerate(results):
        if _pairable(item.get("source_call_id")):
            settled.setdefault(item["source_call_id"], []).append(position)
    taken: dict[int, str] = {}
    spans = []
    for index, call in enumerate(calls if isinstance(calls, list) else []):
        if not isinstance(call, dict):
            continue
        call_id = call.get("tool_call_id")
        span_id = _span_id(trace_id, f"tool::{key}::{index}")
        position = _take(settled, call_id)
        result = results[position] if position is not None else {}
        if position is not None:
            taken[position] = span_id
        extra = _ours(call)
        # Tools run after the model call returns, but ATIF has no time for that. Without `extra`
        # values the step's window is used; order within the step is kept by the span order.
        start, end = window
        if EXTRA_START in extra or EXTRA_END in extra:
            start, end = _bounds(
                _number(extra.get(EXTRA_START)), _number(extra.get(EXTRA_END)), floor=floor
            )
        ok = _ours(result).get(EXTRA_OK)
        spans.append(
            _span(
                trace_id=trace_id,
                span_id=span_id,
                parent_span_id=parent,
                kind="tool",
                name=str(call.get("function_name") or "unknown"),
                start=start,
                end=end,
                input=call.get("arguments"),
                output=result.get("content"),
                ok=ok if isinstance(ok, bool) else None,
                attrs={**_pair_attrs(call_id), **point},
            )
        )
    nested.extend(
        (taken.get(position, parent), ref)
        for position, result in enumerate(results)
        for ref in _refs(result)
    )
    return spans


def _results(step: dict[str, Any]) -> list[dict[str, Any]]:
    """The step's observation results that are objects; empty if missing or malformed."""
    observation = step.get("observation")
    results = observation.get("results") if isinstance(observation, dict) else None
    return [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []


def _refs(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Subagent trajectory references in one observation result (`subagent_trajectory_ref`).

    Non-object entries are dropped; `_subagent` checks the keys (`trajectory_id`,
    `trajectory_path`).
    """
    refs = result.get("subagent_trajectory_ref")
    return [ref for ref in refs if isinstance(ref, dict)] if isinstance(refs, list) else []


def _subagent(
    ref: dict[str, Any],
    embedded: list[tuple[int, Any]],
    *,
    placed: set[int],
    base: Path | None,
    seen: set[Path],
) -> tuple[dict[str, Any], Any] | None:
    """The subagent trajectory a reference points to and its id prefix segment, or None.

    ATIF defines two keys (`SubagentTrajectoryRef` in harbor 0.25.0
    `models/trajectories/subagent_trajectory_ref.py`): `trajectory_id` matches an entry in the
    parent's `subagent_trajectories`, and `trajectory_path` points to a separate file. With both,
    `trajectory_id` is tried first, as the spec recommends. `session_id` is not used because the
    spec says siblings may share it.

    The same subagent is never included twice, which would count its tokens and cost twice:
    embedded ones are recorded in `placed`, files by real path in `seen`. `seen` also breaks
    cycles where a file points back to itself.

    File paths are relative to `base` (the trial's agent directory) and are not followed outside
    it; terminus-2 writes bare file names (harbor 0.25.0 `Terminus2._save_subagent_trajectory`).
    ATIF is built from records the model touched while this runs in the Job pod, so following an
    outside path would put the pod's files into spans. Unreadable files are skipped with a logged
    reason, as in `read_trajectories`, and so are missing ones: terminus-2 returns the reference
    even when saving failed.
    """
    wanted = ref.get("trajectory_id")
    if isinstance(wanted, str):
        for index, sub in embedded:
            if index not in placed and isinstance(sub, dict) and sub.get("trajectory_id") == wanted:
                placed.add(index)
                return sub, wanted
    path = ref.get("trajectory_path")
    if base is None or not isinstance(path, str) or not path:
        return None
    root = base.resolve()
    # Resolving can fail too: `ValueError` for a NUL in the path, `RuntimeError` on Python 3.12
    # for a symlink loop. Escaping through `build` would lose all of the trial's spans
    # (`_push_spans` in `plugins/progress.py`), as explained in `_pairable`.
    try:
        target = (root / path).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(f"[spans] 하위 trajectory {path!r} 의 경로를 풀지 못해 건너뛴다: {exc!r}")
        return None
    if not target.is_relative_to(root):
        logger.warning(f"[spans] agent 디렉터리 밖을 가리키는 하위 trajectory {path} 를 건너뛴다")
        return None
    if target in seen:
        return None
    seen.add(target)
    try:
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        logger.warning(f"[spans] 하위 trajectory {path} 를 읽지 못해 건너뛴다: {reason}")
        return None
    return (parsed, path) if isinstance(parsed, dict) else None


def _requested(extra: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
    """The tool format and tool names of a model call span; an empty dict when unknown.

    The format comes from the step's `extra.studio`. Names are copied only for `native` with a
    list of strings. A list without a format, or a malformed list, drops the format too: a bare
    `native` would read as "no tools sent", which was never observed.

    Without a format on the step, terminus-2's parser in the trajectory's `agent.extra` means
    `text`.
    """
    form = extra.get(EXTRA_REQUEST_TOOL_FORMAT)
    if form == REQUEST_TOOL_FORMAT_TEXT:
        return {EXTRA_REQUEST_TOOL_FORMAT: form}
    if form == REQUEST_TOOL_FORMAT_NATIVE:
        names = extra.get(EXTRA_REQUEST_TOOLS)
        if isinstance(names, list) and all(isinstance(name, str) for name in names):
            return {EXTRA_REQUEST_TOOL_FORMAT: form, EXTRA_REQUEST_TOOLS: names}
        return {}
    agent_extra = agent.get("extra")
    if (
        form is None
        and isinstance(agent_extra, dict)
        and agent_extra.get(TERMINUS_PARSER) in TERMINUS_PARSERS
    ):
        return {EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_TEXT}
    return {}


def _responded(extra: dict[str, Any]) -> dict[str, Any]:
    """The response id of a model call span; empty unless `extra.studio` has a non-empty string."""
    response_id = extra.get(EXTRA_RESPONSE_ID)
    if isinstance(response_id, str) and response_id:
        return {EXTRA_RESPONSE_ID: response_id}
    return {}


def _input(extra: dict[str, Any], previous: str | None) -> tuple[Any, dict[str, Any]]:
    """The `input` of a model call span, plus attrs pointing at the previous step's span when it
    continues that request.

    A message list in the step's `extra.studio.input` becomes `input`. With `input_continues`
    true and a previous agent step, `INPUT_PREFIX_SPAN_ID` points at that step's llm span. ATIF
    has no request field, so this key is the only source of requests on this path.

    It points even when the previous step carried no request. A reader that cannot resolve the
    previous span's messages keeps the key to show that `input` is only the tail
    (`PrefixedInputs`); without it, the tail would read as everything that was sent.
    """
    sent = extra.get(EXTRA_INPUT)
    if not isinstance(sent, list):
        return None, {}
    if extra.get(EXTRA_INPUT_CONTINUES) is True and previous is not None:
        return sent, {INPUT_PREFIX_SPAN_ID: previous}
    return sent, {}


def _ours(item: dict[str, Any]) -> dict[str, Any]:
    """The values our adapters put in an ATIF item's `extra`; an empty dict if none."""
    extra = item.get("extra")
    ours = extra.get(EXTRA_NAMESPACE) if isinstance(extra, dict) else None
    return ours if isinstance(ours, dict) else {}


def _span(
    *,
    trace_id: str,
    span_id: str,
    parent_span_id: str | None,
    kind: str,
    name: str,
    start: float,
    end: float,
    attrs: dict[str, Any],
    input: Any = None,
    output: Any = None,
    ok: bool | None = None,
    error: Any = None,
) -> dict[str, Any]:
    """One line. The four fields whose shape varies are encoded as JSON strings (see the module
    docstring).

    `ok` and `error` default to None because ATIF has no fields for them; only what our adapters
    put in `extra.studio` is available.
    """
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": parent_span_id,
        "type": kind,
        "name": name,
        "start": start,
        "end": end,
        "ok": ok,
        "input": _encoded(input),
        "output": _encoded(output),
        "error": _encoded(error),
        "attrs": _encoded(attrs),
    }


def _encoded(value: Any) -> str | None:
    """One field value. None is not encoded: the string "null" could not be told apart from a
    missing value."""
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _usage(metrics: dict[str, Any]) -> dict[str, Any]:
    """`Step.metrics` to `attrs`, with provider-neutral usage key names.

    No `usage` at all when there are no values: zeros would claim a free call, and an empty dict
    would make readers treat usage as present and draw four nulls.
    """
    if not metrics:
        return {}
    axes = {name: _number(metrics.get(axis)) for name, axis in zip(_USAGE_KEYS, _AXES, strict=True)}
    if all(value is None for value in axes.values()):
        return {}
    extra = metrics.get("extra")
    for key, in_prompt in _CACHE_WRITE_KEYS:
        written = _number(extra.get(key)) if isinstance(extra, dict) else None
        if written:
            axes["cache_write"] = written
            if in_prompt:
                axes[CACHE_WRITE_IN_INPUT] = True
            break
    attrs: dict[str, Any] = {"usage": axes}
    # Reasoning tokens are outside ATIF and live in `Metrics.extra`. Only mini-swe-agent puts them
    # under `completion_tokens_details` (harbor 0.25.0 `agents/installed/mini_swe_agent.py`), and
    # readers look for them under the raw provider usage (`_usage` in `providers/gcp/span.py`).
    details = extra.get("completion_tokens_details") if isinstance(extra, dict) else None
    if isinstance(details, dict):
        attrs["usage_raw"] = {"completion_tokens_details": details}
    return attrs


def _reply(step: dict[str, Any]) -> Any:
    """What the model produced in an ATIF step: text and reasoning, which are separate fields.

    Empty text counts as none. ATIF does not allow a missing `message`, so steps that only called
    tools come with an empty string, which readers would draw as a value.
    """
    return _output(step.get("message") or None, step.get("reasoning_content"))


def _output(message: Any, reasoning: Any) -> Any:
    """The `llm` output field, in the same shape for every dump.

    Without reasoning only the text is returned. An empty reasoning field would be drawn as a
    value, hiding the difference from dumps that carry no reasoning at all.
    """
    if not reasoning:
        return message
    return {"message": message, "reasoning": reasoning}


def _instruction(steps: list[Any]) -> Any:
    """The turn's input: the first `user` step is the instruction. Some producers have none."""
    for step in steps:
        if isinstance(step, dict) and step.get("source") == "user":
            return step.get("message")
    return None


def _stamps(steps: list[Any], *, floor: float) -> list[tuple[float, float]]:
    """(start, end) per step: the end is the next step's start, and the last step's is its own.

    ATIF has one timestamp per step, so this window is the interval between steps, including
    tool execution and overhead, not the model call's duration.

    Steps without a timestamp are placed at `floor` with zero width (see the module docstring).
    """
    marks = [epoch(step.get("timestamp")) if isinstance(step, dict) else None for step in steps]
    return _windows(marks, floor=floor)


def _next_agents(steps: list[Any]) -> list[dict[str, Any] | None]:
    """For each step, the first agent step after it (`after` of `_tool_window`), in one backward
    pass."""
    found: list[dict[str, Any] | None] = []
    following: dict[str, Any] | None = None
    for step in reversed(steps):
        found.append(following)
        if isinstance(step, dict) and step.get("source") == "agent":
            following = step
    found.reverse()
    return found


def _tool_window(
    steps: list[Any],
    index: int,
    stamps: list[tuple[float, float]],
    after: dict[str, Any] | None,
) -> tuple[float, float]:
    """The window for the tools of step `index`. With a step timestamp it is the step's window, cut
    at the next agent step's call start (`EXTRA_START`); between step timestamps lies the whole next
    model call.

    A step without a timestamp has a zero-width window at the trial start (`_windows`), which
    would pile its tools there, ahead of every model call on the start-ordered Trace screen. If
    the step recorded the end of its model call (`EXTRA_END`), its tools ran between that end and
    the next agent step's call start, so that interval is used; with the next start unknown, zero
    width at the call's end.
    """
    step = steps[index]
    called = _number(_ours(step).get(EXTRA_END))
    if epoch(step.get("timestamp")) is not None or called is None:
        start, end = stamps[index]
        # Steps split from one reply (openhands) repeat this call's start, before the window.
        upcoming = None if after is None else _number(_ours(after).get(EXTRA_START))
        return start, upcoming if upcoming is not None and start <= upcoming < end else end
    following = None if after is None else _opened(after)
    return called, following if following is not None and following >= called else called


def _opened(step: dict[str, Any]) -> float | None:
    """When the step's model call started: `EXTRA_START` if present, else the step timestamp."""
    opened = _number(_ours(step).get(EXTRA_START))
    return opened if opened is not None else epoch(step.get("timestamp"))


def _windows(marks: list[float | None], *, floor: float) -> list[tuple[float, float]]:
    """Timestamps to windows, applying the rules of `_stamps` to bare timestamps."""
    windows = []
    for index, mark in enumerate(marks):
        if mark is None:
            windows.append((floor, floor))
            continue
        following = next((later for later in marks[index + 1 :] if later is not None), None)
        windows.append((mark, following if following is not None and following >= mark else mark))
    return windows


def epoch(value: Any) -> float | None:
    """ISO 8601 to epoch seconds, the unit readers expect (`_seconds` in `span.py`)."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _trial_start(trial_dir: Path) -> float:
    """When this trial started, where steps without timestamps are placed.

    0 when unreadable: the waterfall then sits at 1970, but the tree and values survive.
    """
    try:
        payload = json.loads((trial_dir / RESULT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0
    return epoch(payload.get("started_at")) or 0.0


def _first(mark: float | None, fallback: float | None, *, floor: float) -> float:
    """`mark` if present, else `fallback`, else `floor`.

    Used when one of the start and end in `extra` is empty (a call without a result, a step
    without a start). The span is kept because the remaining side shows the call happened; zero
    width means its extent is unknown.
    """
    if mark is not None:
        return mark
    return fallback if fallback is not None else floor


def _pairable(value: Any) -> bool:
    """Whether a value can serve as a pairing key.

    Dumps are JSON, so a list or object can show up here. Used as a dict key it would raise
    `TypeError` out of the parser, and the caller's catch-all would drop all of the trial's spans
    (`_push_spans` in `plugins/progress.py`). One bad line must not do that, which is also why
    `read_events` in `agents/atif_dump.py` filters line by line.

    `None` is false too: there is nothing to pair.
    """
    return isinstance(value, str | int | float)


def _fork_point(step: dict[str, Any], *, part: int, scope: str) -> dict[str, int]:
    """The step's position (ATIF part, step id), which the screen uses to fork from that step.

    Span ids are hashes of these values and cannot be reversed, so they are carried separately.
    Subagent steps (with a `scope`) cannot be fork points and non-integer step ids are skipped.
    """
    step_id = step.get("step_id")
    if scope or isinstance(step_id, bool) or not isinstance(step_id, int):
        return {}
    return {"part": part, "step_id": step_id}


def _pair_attrs(call_id: Any) -> dict[str, Any]:
    """Extra attrs of a tool span; an empty dict if the value cannot be paired.

    Stored as a string: readers type `SpanNode.tool_call_id` as `str | None`, and a number or
    list would break parsing of that row (`_node` in `providers/gcp/span.py`). The upload would
    succeed but opening the trace would return 500.
    """
    if not _pairable(call_id):
        return {}
    return {"tool_call_id": str(call_id)}


def _take(queued: dict[Any, list[Any]], key: Any) -> Any:
    """The next value queued for this key, or None when none is left.

    Every pairing uses this rule: here ATIF tool calls and results (`source_call_id`), and in the
    adapters' dump conversion deepseek-harness tool calls and results (`callId`), its step starts
    and responses (`(turn, step)`), and pi and prime-agent tool calls and results (`toolCallId`)
    (`agents/atif_dump.py`).

    Values with the same key are queued and earlier ones pair first. Overwriting a dict would let
    a later value take an earlier span's place, swapping its output, success and times. Duplicate
    keys within a run are not expected, but splitting them in log order beats silently drawing
    wrong values.

    None for keys never queued; unpaired results and step starts with missing fields are never
    added. None also for unhashable keys: the queuing side filters with `_pairable`, but lookups
    pass values through, and a lookup must not raise `TypeError`.
    """
    try:
        queue = queued.get(key)
    except TypeError:
        return None
    return queue.pop(0) if queue else None


def _bounds(opened: float | None, closed: float | None, *, floor: float) -> tuple[float, float]:
    """A span interval from two times; with one missing, zero width at the other.

    An end before the start folds to zero width at the start. Dump times are wall-clock, and a
    clock adjustment during the run can give a later event an earlier time, which would show a
    row with negative width. `_windows` guards ATIF steps the same way.
    """
    start = _first(opened, closed, floor=floor)
    return start, max(start, _first(closed, opened, floor=floor))


def _number(value: Any) -> int | float | None:
    """A numeric field, or None when missing or not a number; never folded into 0."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    return value


def _span_id(trace_id: str, key: str) -> str:
    """Span id for this (trace, position) pair; converting the same output again gives the same id.

    Not random because of retries: a failed progress upload can be uploaded again
    (`_push_settled` in `plugins/progress.py`), and random ids would add the same call as another
    span and count its tokens twice.
    """
    return hashlib.sha256(f"{trace_id}::{key}".encode()).hexdigest()[:_SPAN_ID_LENGTH]
