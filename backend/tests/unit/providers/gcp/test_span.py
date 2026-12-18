import json
from pathlib import Path

import pytest

from studio.providers.gcp.jsonl_trim import Cut
from studio.providers.gcp.span import SpanError, parse_jsonl_row, parse_spans

# Exactly what BigQuery REST returned, 20 spans captured with `bq query --format=json`. The point
# of this file: every value comes as a JSON string, FLOAT in exponent notation, BOOLEAN as "true",
# and null as null.
ROWS = json.loads((Path(__file__).parent / "span_rows.json").read_text())

# The trace with 2 turns, 4 llm and 2 tool spans.
MOCKUP_TRACE = "2540f577aa6340c48b44385b432d728b"


def _row(**overrides) -> dict[str, str | None]:
    """A row based on one real llm row; the shapes to withstand go on top of it."""
    base = next(row for row in ROWS if row["type"] == "llm")
    return {**base, **overrides}


def test_parses_every_loaded_span():
    nodes = parse_spans(ROWS)

    assert len(nodes) == len(ROWS) == 20
    assert [node.kind for node in nodes].count("turn") == 5
    assert [node.kind for node in nodes].count("llm") == 10
    assert [node.kind for node in nodes].count("tool") == 5


def test_casts_the_wire_strings():
    """FLOAT comes as an exponent-notation string and BOOLEAN as "true"; left as strings, the
    screen could not build a time axis."""
    row = _row(start="1.7863634665198421E9", end="1.786363470704316E9", ok="true")

    node = parse_spans([row])[0]

    assert node.start == pytest.approx(1786363466.5198421)
    assert node.end == pytest.approx(1786363470.704316)
    assert node.ok is True


def test_parses_native_jsonl_values_and_keeps_lengths_before_trimming():
    row = {
        **_row(),
        "ok": True,
        "input": "abcdefgh",
        "output": "result",
        "attrs": {"usage": {"input": 1, "output": 2, "cost": 0.1}},
    }

    node = parse_jsonl_row(row, {"abc": Cut(chars=8, json=False)}, body_limit=3)

    assert node.ok is True
    assert node.usage is not None and node.usage.input_tokens == 1
    assert (node.input_chars, node.output_chars) == (8, 6)


def test_limits_native_jsonl_objects_before_building_the_node():
    row = {**_row(), "input": {"text": "abcdefgh"}, "output": [1, 2, 3]}

    node = parse_jsonl_row(row, {}, body_limit=8)

    assert node.input_chars == len('{"text":"abcdefgh"}')
    assert node.input_truncated is True


def test_a_value_cut_to_head_and_tail_is_left_as_text():
    """Text with only head and tail kept may happen to be valid JSON; expanding it would draw a
    value missing its middle as whole."""
    cut = '[{"a": "x…[9,000 chars cut]…y"}]'
    row = {**_row(), "input": cut}

    node = parse_jsonl_row(row, {cut: Cut(chars=9_020, json=False)}, body_limit=65_536)

    assert node.input == cut
    assert node.input_chars == 9_020
    assert node.input_truncated is True


def test_a_value_whose_inner_json_was_cut_is_parsed():
    cut = '{"role": "user", "content": "x…[9,000 chars cut]…y"}'
    row = {**_row(), "input": cut}

    node = parse_jsonl_row(row, {cut: Cut(chars=9_040, json=True)}, body_limit=65_536)

    assert node.input == {"role": "user", "content": "x…[9,000 chars cut]…y"}
    assert node.input_truncated is True


def test_attrs_cut_to_head_and_tail_carry_no_usage():
    attrs = '{"usage": {"input": 1, "output": 2, "cost": 0.1}, "x": "…[9 chars cut]…"}'
    row = {**_row(), "attrs": attrs}

    node = parse_jsonl_row(row, {attrs: Cut(chars=90_000, json=False)}, body_limit=65_536)

    assert node.usage is None


def test_orders_by_start():
    """Sibling order and the waterfall must see the same order; BigQuery does not guarantee one."""
    starts = [node.start for node in parse_spans(reversed(ROWS))]

    assert starts == sorted(starts)


def test_parses_the_json_columns():
    node = next(node for node in parse_spans(ROWS) if node.kind == "llm")

    # An llm input is a message array and its output an object, starting with system.
    assert isinstance(node.input, list)
    assert node.input[0]["role"] == "system"
    assert isinstance(node.output, dict)
    assert node.output["role"] == "assistant"


def test_keeps_plain_text_as_it_came():
    """Fields that do not parse as JSON stay strings; folding them into an error would show
    nothing."""
    node = parse_spans([_row(input='{"path": "probe.txt"}', output="wrote 12 bytes")])[0]

    assert node.input == {"path": "probe.txt"}
    assert node.output == "wrote 12 bytes"


def test_a_real_tool_row_leaves_its_arguments_as_a_string():
    """A real tool row is a JSON string wrapped in JSON again, so decoding once leaves a string.

    Decoding once is this parser's contract; a screen that expects an object decodes it there.
    """
    row = next(row for row in ROWS if row["type"] == "tool")

    node = parse_spans([row])[0]

    # Pin both fields by value. Checking only the type would pass without parsing, since both the
    # wrapped and the decoded strings are str.
    assert node.input == '{"path": "probe.txt"}'
    assert node.output == "이 파일의 숫자는 70412 입니다.\n"
    assert node.usage is None
    assert node.tool_call_id is not None


def test_fills_usage_from_attrs():
    node = next(node for node in parse_spans(ROWS) if node.kind == "llm")

    assert node.usage is not None
    # The six usage fields come from attrs.usage, and reasoning and the two cost shares from
    # usage_raw.
    assert node.usage.input_tokens is not None
    assert node.usage.cost_usd is not None
    assert node.usage.reasoning_tokens is not None
    assert node.usage.prompt_cost_usd is not None
    assert node.usage.completion_cost_usd is not None


def test_the_two_cost_shares_add_up_to_the_total():
    """The screen's cost breakdown line relies on this identity, which holds for every llm span."""
    for node in parse_spans(ROWS):
        if node.usage is None or node.usage.prompt_cost_usd is None:
            continue
        assert node.usage.prompt_cost_usd + node.usage.completion_cost_usd == pytest.approx(
            node.usage.cost_usd
        )


def test_reads_the_tool_call_id():
    """The key that links a tool to the preceding llm call."""
    node = next(node for node in parse_spans(ROWS) if node.kind == "tool")

    assert node.tool_call_id is not None
    assert node.usage is None


@pytest.mark.parametrize(
    ("attrs", "step"),
    [
        ({"part": 1, "step_id": 7}, (1, 7)),
        # Spans uploaded before this field, and subagent spans, have no position.
        ({}, None),
        # A non-integer is not used as a fork point.
        ({"part": "1", "step_id": 7}, None),
        ({"part": True, "step_id": 7}, None),
    ],
    ids=["both", "none", "text", "bool"],
)
def test_reads_the_step_the_span_came_from(attrs, step):
    """Where the screen forks at that step; span ids are hashes and cannot be reversed."""
    node = parse_spans([_row(attrs=json.dumps(attrs))])[0]

    assert (None if node.step is None else (node.step.part, node.step.step_id)) == step


@pytest.mark.parametrize(
    ("attrs", "served"),
    [
        ({"served_model": "router-lab/slimwise-p0"}, "router-lab/slimwise-p0"),
        # A span the plugin did not annotate.
        ({}, None),
        ({"served_model": ""}, None),
        ({"served_model": 3}, None),
    ],
    ids=["named", "none", "empty", "number"],
)
def test_reads_the_model_that_served_the_call(attrs, served):
    """The trace screen splits llm spans by serving model, the same value as the total
    (`parse_served_model`)."""
    node = parse_spans([_row(attrs=json.dumps(attrs))])[0]

    assert node.served_model == served


def test_an_unknown_kind_passes_through():
    """The loading side does not constrain this column; unknown kinds are drawn without color."""
    node = parse_spans([_row(type="sandbox", attrs="{}")])[0]

    assert node.kind == "sandbox"


def test_a_step_row_carries_no_usage():
    """A step's attrs are only `{"index": n}`; inventing usage would count costs twice."""
    row = _row(type="step", name="step 1", attrs='{"index": 1}', input=None, output=None)

    node = parse_spans([row])[0]

    assert node.kind == "step"
    assert node.usage is None
    assert (node.input, node.output) == (None, None)


def test_a_parent_outside_the_list_stays_as_it_came():
    """Objects pile up per turn, so at some moment only one turn may be readable. The parser builds
    no tree and passes the value as is; the screen draws a node without a parent as a root."""
    node = parse_spans([_row(parent_span_id="ffffffffffffffff")])[0]

    assert node.parent_span_id == "ffffffffffffffff"


def test_usage_without_usage_raw_leaves_reasoning_and_the_cost_split_unset():
    """Calls that skip the provider have no `usage_raw`: the total is there, only the breakdown is
    empty."""
    node = parse_spans([_row(attrs='{"usage": {"input": 1, "output": 1, "cost": 0.5}}')])[0]

    assert node.usage is not None
    assert (node.usage.input_tokens, node.usage.output_tokens) == (1, 1)
    assert node.usage.cost_usd == 0.5
    assert node.usage.reasoning_tokens is None
    assert node.usage.prompt_cost_usd is None
    assert node.usage.completion_cost_usd is None


def test_an_empty_attrs_leaves_usage_unset():
    """A turn's attrs are `{}`; filling 0 would read as a free call."""
    for attrs in ("{}", None):
        node = parse_spans([_row(type="turn", attrs=attrs)])[0]

        assert node.usage is None
        assert node.tool_call_id is None


def test_a_null_ok_is_not_a_failure():
    """`ok` and `error` are both nullable; something unknown must not be drawn as a failure."""
    node = parse_spans([_row(ok=None, error=None)])[0]

    assert node.ok is None
    assert node.error is None


def test_a_failed_span_carries_its_reason():
    node = parse_spans([_row(ok="false", error="upstream 429")])[0]

    assert node.ok is False
    assert node.error == "upstream 429"


@pytest.mark.parametrize("missing", ["span_id", "type", "name", "start", "end"])
def test_a_row_without_a_required_column_is_refused(missing):
    """Without it the screen cannot place the node. It is an upstream problem, so raise here to
    fold into 502 (the same place as `_parsed` in services/runs.py)."""
    with pytest.raises(SpanError):
        parse_spans([_row(**{missing: None})])


def test_a_start_that_is_not_a_number_is_refused():
    with pytest.raises(SpanError):
        parse_spans([_row(start="어제")])


def test_the_mockup_trace_matches_what_the_screen_drew():
    """The 8 spans the mockup used; a wrong total would leave the screen's metric tiles without a
    basis."""
    nodes = [node for node in parse_spans(ROWS) if node.span_id in _mockup_span_ids()]

    assert len(nodes) == 8
    assert [node.kind for node in nodes].count("turn") == 2
    assert [node.kind for node in nodes].count("llm") == 4
    assert [node.kind for node in nodes].count("tool") == 2
    total = max(node.end for node in nodes) - min(node.start for node in nodes)
    assert total == pytest.approx(13.568, abs=0.001)
    usage = [node.usage for node in nodes if node.usage is not None]
    assert sum(u.input_tokens for u in usage) == 2554
    assert sum(u.output_tokens for u in usage) == 183
    assert sum(u.cost_usd for u in usage) == pytest.approx(0.002404, abs=0.000001)


def _mockup_span_ids() -> set[str]:
    return {row["span_id"] for row in ROWS if row["trace_id"] == MOCKUP_TRACE}


def test_a_cut_body_keeps_its_full_length_and_says_it_was_cut():
    """The heads query cuts the body in BigQuery and carries the original length in a side column.
    Cut JSON does not parse, so it stays a string, and the screen offers a full fetch by that
    marker."""
    row = _row(
        input='[{"role": "user", "content": "abc', input_chars="120", output="ok", output_chars="2"
    )

    node = parse_spans([row])[0]

    assert node.input == '[{"role": "user", "content": "abc'
    assert node.input_chars == 120
    assert node.input_truncated is True
    assert node.output == "ok"
    assert node.output_chars == 2
    assert node.output_truncated is False


def test_rows_without_length_columns_are_whole_bodies():
    node = parse_spans([_row()])[0]

    assert node.input_chars is None
    assert node.output_chars is None
    assert node.input_truncated is False
    assert node.output_truncated is False


def test_a_null_body_with_a_null_length_is_not_cut():
    node = parse_spans([_row(input=None, input_chars=None)])[0]

    assert node.input is None
    assert node.input_chars is None
    assert node.input_truncated is False
