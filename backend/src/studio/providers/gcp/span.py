"""Converts raw JSONL spans into nodes the screen draws. No I/O.

Values may come as JSON strings (FLOAT as `"1.7863634665198421E9"`, BOOLEAN as `"true"`), and
`input`, `output` and `attrs` may be JSON strings or native values. No tree is built; the screen
builds it from `parent_span_id`.
"""

import json
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from studio.models.run import SpanNode, SpanStep, SpanUsage, TraceUsage
from studio.providers.gcp.jsonl_trim import Cut, cut_text, cut_value

# Without these, the node cannot be placed on the timeline or attached in the tree.
REQUIRED = ("span_id", "type", "name", "start", "end")

Row = Mapping[str, Any]

# Key in an `llm` span's `attrs` holding the id of the span whose messages precede this span's
# `input`. No import path links it to the writer.
INPUT_PREFIX_SPAN_ID = "input_prefix_span_id"

# Key in an `llm` span's `attrs` holding the model that served it. No import path links it to the
# writer, `SERVED_MODEL` in `harbor/spans.py`.
SERVED_MODEL = "served_model"


class SpanError(Exception):
    """The row's shape is unexpected. An upstream problem, so callers fold it into a 502."""


def parse_spans(rows: Iterable[Row]) -> list[SpanNode]:
    """Convert span rows to nodes, ordered by `start`, since GCS JSONL is not in time order even
    within one object."""
    return sorted((_node(row) for row in rows), key=lambda node: node.start)


def parse_jsonl_row(row: Row, cut: Mapping[str, Cut], body_limit: int) -> SpanNode:
    """Convert one raw GCS JSONL line to a node. The line was already trimmed by
    `jsonl_trim.trim_lines`.

    Values in `cut` carry their original length in `input_chars` and `output_chars`. Values with
    only the head and tail kept stay unparsed text (see `Cut.json`). Native values are serialized
    and fitted to `body_limit`.
    """
    row = dict(row)
    unparsed: set[str] = set()
    for field in ("input", "output"):
        value = row.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            row[field] = cut_text(text, body_limit)
            row[f"{field}_chars"] = len(text)
            if len(row[field]) < len(text):
                unparsed.add(field)
            continue
        one = cut.get(value)
        row[f"{field}_chars"] = one.chars if one is not None else len(value)
        if one is not None and not one.json:
            unparsed.add(field)
    if lost_attrs(row, cut):
        row["attrs"] = None
    return _node(row, unparsed)


class PrefixedInputs:
    """Restores an llm span's `input` to the full message list sent in the call.

    The writer records only new messages on a call that continues an earlier llm span
    (`INPUT_PREFIX_SPAN_ID` in `attrs`), so this prepends that span's full `input` and drops the
    key. Pass spans in start order. When the earlier span was not read or its `input` is not a
    message list, the key stays to show `input` is only the tail. With `wanted`, only those span
    ids are remembered, so a streaming bundle does not grow with the trace.
    """

    def __init__(
        self, limit: int | None = None, *, inner: bool = True, wanted: Collection[str] | None = None
    ) -> None:
        self._limit, self._inner, self._wanted = limit, inner, wanted
        # Per span id: (full message list, its length, whether a cut piece is mixed in).
        self._whole: dict[str, tuple[list[Any], int | None, bool]] = {}

    def join(self, node: SpanNode) -> SpanNode:
        if node.kind != "llm" or not isinstance(node.input, list):
            return node
        attrs = node.attrs or {}
        prefix_id = attrs.get(INPUT_PREFIX_SPAN_ID)
        if prefix_id is None:
            self._keep(node.span_id, node.input, node.input_chars, node.input_truncated)
            return node
        prefix = self._whole.get(prefix_id) if isinstance(prefix_id, str) else None
        if prefix is None:
            return node
        messages, prefix_chars, prefix_cut = prefix
        joined = messages + node.input
        chars = _joined_chars(messages, prefix_chars, node.input, node.input_chars)
        cut = prefix_cut or node.input_truncated
        self._keep(node.span_id, joined, chars, cut)
        rest = {key: value for key, value in attrs.items() if key != INPUT_PREFIX_SPAN_ID}
        update: dict[str, Any] = {"input": joined, "input_chars": chars, "attrs": rest or None}
        if self._limit is not None and (cut or chars is None or chars > self._limit):
            text, one = cut_value(joined, self._limit, inner=self._inner)
            if one is not None and not one.json:
                update["input"] = text
            elif one is not None:
                update["input"] = json.loads(text)
            update["input_truncated"] = cut or one is not None
        return node.model_copy(update=update)

    def _keep(self, span_id: str, messages: list[Any], chars: int | None, cut: bool) -> None:
        if self._wanted is None or span_id in self._wanted:
            self._whole[span_id] = (messages, chars, cut)


def _joined_chars(
    prefix: list[Any], prefix_chars: int | None, tail: list[Any], tail_chars: int | None
) -> int | None:
    """Length of the JSON text of two joined message lists, computed from each list's length.

    Joining `[a, b]` and `[c]` gives `[a, b, c]`: when neither is empty, two brackets go and one
    `", "` separator comes, so the length matches.
    """
    if prefix_chars is None or tail_chars is None:
        return None
    if not prefix:
        return tail_chars
    if not tail:
        return prefix_chars
    return prefix_chars + tail_chars


def lost_attrs(row: Row, cut: Mapping[str, Cut]) -> bool:
    """`attrs` kept only its head and tail and cannot be read, losing the line's usage and
    tool_call_id."""
    attrs = row.get("attrs")
    one = cut.get(attrs) if isinstance(attrs, str) else None
    return one is not None and not one.json


def _node(row: Row, unparsed: Collection[str] = ()) -> SpanNode:
    """Fields in `unparsed` stay as text instead of being parsed as JSON."""
    for column in REQUIRED:
        if row.get(column) is None:
            raise SpanError(f"span row has no {column}")
    attrs = _attrs(row.get("attrs"))
    input_chars = _chars(row.get("input_chars"))
    output_chars = _chars(row.get("output_chars"))
    input = row.get("input") if "input" in unparsed else _payload(row.get("input"))
    output = row.get("output") if "output" in unparsed else _payload(row.get("output"))
    return SpanNode(
        span_id=str(row["span_id"]),
        parent_span_id=row.get("parent_span_id"),
        # The kind is not narrowed: the loading side's column has no constraint and a fourth kind
        # may come, which the screen then decides how to show.
        kind=str(row["type"]),
        name=str(row["name"]),
        start=_seconds(row["start"], "start"),
        end=_seconds(row["end"], "end"),
        # null means unknown, not failed. Folding it into False would draw a failure mark.
        ok=_bool(row.get("ok")),
        error=row.get("error"),
        input=input,
        output=output,
        input_chars=input_chars,
        output_chars=output_chars,
        input_truncated=_truncated(row.get("input"), input_chars),
        output_truncated=_truncated(row.get("output"), output_chars),
        usage=_usage(attrs),
        tool_call_id=attrs.get("tool_call_id"),
        step=_step(attrs),
        served_model=_served_model(attrs),
        response_id=_response_id(attrs),
        attrs=attrs or None,
    )


def _response_id(attrs: dict[str, Any]) -> str | None:
    """Response id an llm span carries (`EXTRA_RESPONSE_ID` in harbor `spans.py`). Empty strings
    are ignored."""
    value = attrs.get("response_id")
    return value if isinstance(value, str) and value else None


def _step(attrs: dict[str, Any]) -> SpanStep | None:
    """Step position a span carries (`_fork_point` in harbor `spans.py`), read only when both are
    integers. Spans uploaded before these attrs, and sub-agents' spans, have none."""
    part, step_id = attrs.get("part"), attrs.get("step_id")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (part, step_id)):
        return None
    return SpanStep(part=part, step_id=step_id)


def _seconds(value: Any, column: str) -> float:
    """Epoch seconds. Exponent-notation strings are accepted as is."""
    try:
        return float(str(value))
    except ValueError as exc:
        raise SpanError(f"span row has an unreadable {column}: {value!r}") from exc


def _bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return value == "true"


def _payload(value: Any) -> Any:
    """One `input` or `output` field: parsed when JSON, otherwise kept as a string.

    A `tool` span's input is `'{"path": "probe.txt"}'` but its output is plain text. Treating plain
    text as an error would hide every tool result.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _attrs(value: Any) -> dict[str, Any]:
    """Per-kind extras: `{}` for `turn`, tool_call_id for `tool`, usage for `llm`."""
    parsed = _payload(value)
    return parsed if isinstance(parsed, dict) else {}


def _chars(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise SpanError(f"span row has an unreadable body length: {value!r}") from exc


def _truncated(value: Any, chars: int | None) -> bool:
    return chars is not None and value is not None and len(str(value)) < chars


def _usage(attrs: Mapping[str, Any]) -> SpanUsage | None:
    """Tokens and cost an `llm` span used, or None without that field.

    Not filled with 0: `turn` and `tool` spans carry no usage, and zeros would read as free calls.
    """
    summed = _summed_usage(attrs)
    if summed is None:
        return None
    usage = attrs["usage"]
    raw = usage_raw if isinstance(usage_raw := attrs.get("usage_raw"), dict) else {}
    details = raw.get("cost_details") if isinstance(raw.get("cost_details"), dict) else {}
    return SpanUsage(
        input_tokens=summed.tokens_input,
        output_tokens=summed.tokens_output,
        cached_tokens=summed.tokens_cached,
        cache_write_tokens=usage.get("cache_write"),
        reasoning_tokens=summed.tokens_reasoning,
        cost_usd=summed.cost_usd,
        # Calls that did not go through a provider lack these two fields.
        prompt_cost_usd=details.get("upstream_inference_prompt_cost"),
        completion_cost_usd=details.get("upstream_inference_completions_cost"),
    )


def _summed_usage(attrs: Mapping[str, Any]) -> TraceUsage | None:
    """Only the five fields used for totals, or None without usage.

    Other fields are not validated here; one mismatched field unused in totals must not drop the
    line's tokens and cost entirely.
    """
    usage = attrs.get("usage")
    if not isinstance(usage, dict):
        return None
    raw = usage_raw if isinstance(usage_raw := attrs.get("usage_raw"), dict) else {}
    completion = (
        raw.get("completion_tokens_details")
        if isinstance(raw.get("completion_tokens_details"), dict)
        else {}
    )
    return TraceUsage(
        tokens_input=usage.get("input"),
        tokens_output=usage.get("output"),
        tokens_cached=usage.get("cache_read"),
        tokens_reasoning=completion.get("reasoning_tokens"),
        cost_usd=usage.get("cost"),
    )


def parse_served_model(row: Row) -> str | None:
    """Gateway name of the model that actually served one `llm` span's call, or None.

    The Job pod's plugin writes it (`priced` and `SERVED_MODEL` in `harbor/spans.py`). A call
    without it is one whose serving model is unknown.
    """
    return _served_model(_attrs(row.get("attrs")))


def _served_model(attrs: dict[str, Any]) -> str | None:
    """The serving model from parsed `attrs`. Totals (`parse_served_model`) and nodes (`_node`) use
    the same rule."""
    model = attrs.get(SERVED_MODEL)
    return model if isinstance(model, str) and model else None


def parse_usage(row: Row) -> TraceUsage | None:
    """Tokens and cost one `llm` span line used, without building a node, so totals do not parse
    multi-MB bodies."""
    return _summed_usage(_attrs(row.get("attrs")))
