"""Input rules of `RunCreate`. It holds a finished run; no HTTP route accepts it."""

import pytest
from pydantic import ValidationError

from studio.models.run import RunCreate, normalize_tags

RECORD = {
    "run_id": "20260712T142804__agent-prototype__custom-solar-pro3__bench-all__deadbeef",
    "agent": "agent-prototype",
    "agent_ref": "main",
    "model": "custom/solar-pro3",
    "benchmark": "bench",
    "subset": "all",
    "resolved": 3,
    "done": 10,
    "cost_usd": 1.25,
    "started_at": "2026-07-12T14:28:04",
    "finished_at": "2026-07-12T15:10:11",
    "source_uri": "gs://swe-bench-results/bench/runs/20260712T142804__x/",
}


def test_offset_datetimes_fold_to_utc_naive():
    # The DB convention is naive UTC; passing the offset through would split sqlite and Postgres.
    record = RunCreate.model_validate(
        {
            **RECORD,
            "started_at": "2026-07-12T14:28:04+09:00",
            "finished_at": "2026-07-12T15:10:11+09:00",
        }
    )

    assert record.started_at.isoformat() == "2026-07-12T05:28:04"
    assert record.finished_at.isoformat() == "2026-07-12T06:10:11"


def test_values_beyond_the_column_limits_are_rejected():
    # The model must enforce column width (String(200)) and lower bounds, or sqlite would store
    # what Postgres rejects with DataError.
    for bad in ({"run_id": "x" * 201}, {"resolved": -1}):
        with pytest.raises(ValidationError):
            RunCreate.model_validate({**RECORD, **bad})


def test_a_source_uri_that_is_not_a_gs_directory_is_rejected():
    """Readers split the bucket out of this value, so arbitrary strings must not be stored."""
    for bad in ("https://example.com/x/", "gs://", "gs://bucket", "swe-bench-results/x/"):
        with pytest.raises(ValidationError):
            RunCreate.model_validate({**RECORD, "source_uri": bad})


def test_tags_keep_the_order_they_were_written_in():
    """Normalize the stored form so the same tag never shows as two on screen."""
    assert normalize_tags(["  Rate Limit ", "", "  ", "baseline", "RATE-LIMIT"]) == [
        "rate-limit",
        "baseline",
    ]
