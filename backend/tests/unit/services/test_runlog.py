"""Rules for turning one run log line into a record. The line shape is what the agent writes to
`run.jsonl`."""

import json

from studio.services.runlog import FIELDS_LIMIT, parse_runlog_line

TRACE = "session-1"
SPANS = {"llm-1", "tool-1", "hook-1"}


def _line(kind="tool.end", span_id="tool-1", trace_id=TRACE, **fields):
    return json.dumps(
        {
            "ts": 12.5,
            "seq": 3,
            "pid": 7,
            "level": "info",
            "component": "ToolRegistry",
            "summary": "Tool 'read' finished",
            "kind": kind,
            "trace_id": trace_id,
            "span_id": span_id,
            **fields,
        },
        ensure_ascii=False,
    )


def test_a_record_lands_on_the_span_it_carries():
    record = parse_runlog_line(_line(outcome="ok"), TRACE, SPANS)

    assert record is not None
    assert record.span_id == "tool-1"
    assert (record.ts, record.level, record.kind) == (12.5, "info", "tool.end")
    assert record.fields == {"component": "ToolRegistry", "outcome": "ok"}
    assert record.fields_truncated is False


def test_a_record_without_a_span_is_outside_every_span():
    """Records left while no span is open, such as session start and run configuration."""
    record = parse_runlog_line(_line(kind="runtime.limits", span_id=None), TRACE, SPANS)

    assert record is not None
    assert record.span_id is None
    assert "span_id" not in record.fields


def test_a_record_on_a_span_the_trace_lacks_is_outside_and_keeps_that_id():
    """If the process ends inside a hook there is no hook span; only `hook.enter` carries its id.
    Keep it outside spans rather than attaching it to another span by time, but keep that id."""
    record = parse_runlog_line(_line(kind="hook.enter", span_id="hook-gone"), TRACE, SPANS)

    assert record is not None
    assert record.span_id is None
    assert record.fields["span_id"] == "hook-gone"


def test_records_of_other_sessions_and_broken_lines_are_skipped():
    assert parse_runlog_line(_line(trace_id="other"), TRACE, SPANS) is None
    cut = '{"ts": 1.0, "kind": "tool.end", "trace_id": "sess'
    assert parse_runlog_line(cut, TRACE, SPANS) is None
    assert parse_runlog_line(json.dumps({"kind": "tool.end"}), TRACE, SPANS) is None


def test_a_record_outside_any_session_belongs_to_the_trial():
    """One trial is one process, so startup records belong to this trial."""
    record = parse_runlog_line(_line(kind="acp.start", span_id=None, trace_id=None), TRACE, SPANS)

    assert record is not None
    assert record.span_id is None


def test_large_fields_are_cut_and_say_so():
    """`model.start` carries the whole request; above the limit it is sent with only its head and
    tail."""
    messages = [{"role": "user", "content": "가" * 2000} for _ in range(10)]
    record = parse_runlog_line(
        _line(kind="model.start", span_id="llm-1", request_messages=messages), TRACE, SPANS
    )

    assert record is not None
    assert record.fields_truncated is True
    assert isinstance(record.fields, str)
    assert record.fields_chars > FIELDS_LIMIT
    assert len(record.fields) < record.fields_chars
