"""Converts one line of a run log (`run.jsonl`) into an API record.

No I/O here: `read_runlog` in `services/runs.py` streams the file and passes lines one by one.

A record is placed on a span only by the `span_id` it carries. It is not matched to a span by
time, because such a rule would silently break when the logging side changes what it calls where.
"""

import json
from collections.abc import Collection
from typing import Any

from studio.models.run import RunlogRecord
from studio.providers.gcp.jsonl_trim import cut_text

# Limit on a record's `fields` written as JSON. In `info` logs, `model.start` carries the request
# messages and `tool.end` the tool output, and the message list as a whole is not truncated.
FIELDS_LIMIT = 8_000

# Limit on records per response; a long trial picked at `debug` can have tens of thousands. The
# value is an estimate. Past it only the first records are sent and `truncated` is set.
RECORD_LIMIT = 5_000

# Fields every record has: sent separately (`ts`, `level`, `kind`, `summary`, `span_id`), the same
# for the whole trace (`trace_id`), or unused by the screen (`seq`, `pid`).
_COMMON = ("ts", "seq", "pid", "level", "kind", "summary", "trace_id", "span_id")


def parse_runlog_line(
    line: str, trace_id: str | None, span_ids: Collection[str]
) -> RunlogRecord | None:
    """Convert the record if it belongs to this trace, else None.

    Records outside a session (`trace_id` null) belong to the trial too, since one trial is one
    process; with `trace_id` None only those are converted. A cut last line is skipped.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict) or row.get("trace_id") not in (None, trace_id):
        return None
    ts, kind = row.get("ts"), row.get("kind")
    if not isinstance(ts, int | float) or isinstance(ts, bool) or not isinstance(kind, str):
        return None
    fields: dict[str, Any] = {key: value for key, value in row.items() if key not in _COMMON}
    recorded = row.get("span_id")
    span_id = recorded if isinstance(recorded, str) and recorded in span_ids else None
    if span_id is None and recorded is not None:
        fields["span_id"] = recorded
    text = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    over = len(text) > FIELDS_LIMIT
    return RunlogRecord(
        span_id=span_id,
        ts=float(ts),
        level=str(row.get("level") or ""),
        kind=kind,
        summary=str(row.get("summary") or ""),
        fields=cut_text(text, FIELDS_LIMIT) if over else fields,
        fields_chars=len(text),
        fields_truncated=over,
    )
