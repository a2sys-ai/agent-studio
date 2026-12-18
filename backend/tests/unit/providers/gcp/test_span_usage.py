import asyncio
import json

import httpx2
import pytest

from studio.providers.gcp import span_usage
from studio.providers.gcp.gcs import GCSClient, GCSError
from studio.providers.gcp.span_usage import SpanUsageReader

BUCKET = "example-agent-traces"
SOURCE_URI = "gs://example-agent-traces/spans"
PREFIX = "spans/"
LIST_PATH = "/storage/v1/b/example-agent-traces/o"
READ_PATH = "/storage/v1/b/example-agent-traces/o/"

ONE = "626bcdd4d4c6495fb867f8dfb058e5fc"
TWO = "a3f2b1c4d5e6f7a8b9c0d1e2f3a4b5c6"


class FakeCredentials:
    """Mimics only the surface of google-auth Credentials; no network."""

    def __init__(self) -> None:
        self.valid = True
        self.token = "t-1"

    def refresh(self, _request: object) -> None:
        self.valid = True


def line(
    trace_id,
    span_id,
    kind="llm",
    usage=None,
    raw=None,
    name="z-ai/glm-5.2",
    served=None,
    start=1786366924.3,
):
    """One span line, filling only the fields the sum reads."""
    attrs = {}
    if usage is not None:
        attrs["usage"] = usage
    if raw is not None:
        attrs["usage_raw"] = raw
    if served is not None:
        attrs["served_model"] = served
    return json.dumps(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": None,
            "type": kind,
            "name": name,
            "start": start,
            "end": 1786366929.0,
            "ok": None,
            "input": json.dumps("prompt"),
            "output": json.dumps("answer"),
            "error": None,
            "attrs": json.dumps(attrs),
        }
    )


def reader_over(objects, reads=None, fail=()):
    """A reader serving `{object name: body}` and the record of requests it made."""
    seen = [] if reads is None else reads

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            prefix = request.url.params["prefix"]
            items = [
                {"name": PREFIX + name, "size": len(body)}
                for name, body in objects.items()
                if (PREFIX + name).startswith(prefix)
            ]
            return httpx2.Response(200, json={"items": items} if items else {})
        name = request.url.path.removeprefix(READ_PATH).removeprefix(PREFIX)
        seen.append(name)
        if name in fail:
            return httpx2.Response(503, json={"error": {"code": 503}})
        if name in objects:
            return httpx2.Response(200, text=objects[name])
        return httpx2.Response(404, json={"error": {"code": 404}})

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    return SpanUsageReader(gcs, SOURCE_URI), seen


async def test_only_llm_spans_carry_usage():
    """Usage on lines other than `llm` is not added to tokens or cost.

    Model calls are only `llm`, so adding usage from other kinds would count it twice. `tool`
    counts only as calls.
    """
    body = "\n".join(
        [
            line(ONE, "turn0001", kind="turn", usage={"input": 99, "output": 99, "cost": 9.0}),
            line(
                ONE,
                "tool0001",
                kind="tool",
                usage={"input": 99, "output": 99, "cost": 9.0},
                name="bash",
            ),
            line(ONE, "llm00001", usage={"input": 10, "output": 3, "cost": 0.5}),
        ]
    )
    reader, _ = reader_over({f"{ONE}-llm00001.jsonl": body})

    assert await reader.sum_usage([ONE]) == {
        ONE: {
            "tokens_input": 10,
            "tokens_output": 3,
            "tokens_cached": None,
            "tokens_reasoning": None,
            "cost_usd": 0.5,
            "tool_calls": 1,
            "llm_calls": 1,
            "tool_names": {"bash": 1},
            "model_calls": {None: 1},
            "model_order": [(1786366924.3, None)],
            "models": {
                None: {
                    "tokens_input": 10,
                    "tokens_output": 3,
                    "tokens_cached": None,
                    "cost_usd": 0.5,
                }
            },
        }
    }


async def test_each_trace_gets_its_own_total():
    """A run has several trials, and the caller splits values per trial."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
            f"{TWO}-a.jsonl": line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5}),
        }
    )

    sums = await reader.sum_usage([ONE, TWO])

    assert sums[ONE]["tokens_input"] == 10
    assert sums[TWO]["tokens_input"] == 20


async def test_spans_of_one_trace_are_added_across_objects():
    """One file holds several span lines, and one trace has several files."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": "\n".join(
                [
                    line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
                    line(ONE, "llm2", usage={"input": 5, "output": 2, "cost": 0.25}),
                ]
            ),
            f"{ONE}-b.jsonl": line(ONE, "llm3", usage={"input": 1, "output": 1, "cost": 0.25}),
        }
    )

    assert (await reader.sum_usage([ONE]))[ONE] == {
        "tokens_input": 16,
        "tokens_output": 4,
        "tokens_cached": None,
        "tokens_reasoning": None,
        "cost_usd": pytest.approx(1.0),
        "tool_calls": 0,
        "llm_calls": 3,
        "tool_names": {},
        "model_calls": {None: 3},
        "model_order": [(1786366924.3, None)] * 3,
        "models": {
            None: {
                "tokens_input": 16,
                "tokens_output": 4,
                "tokens_cached": None,
                "cost_usd": pytest.approx(1.0),
            }
        },
    }


async def test_tool_calls_are_split_by_tool_name_as_recorded():
    """Tool names count as written in the span, summed by name across objects."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": "\n".join(
                [
                    line(ONE, "tool1", kind="tool", name="bash"),
                    line(ONE, "tool2", kind="tool", name="str_replace_editor"),
                ]
            ),
            f"{ONE}-b.jsonl": line(ONE, "tool3", kind="tool", name="bash"),
        }
    )

    totals = (await reader.sum_usage([ONE]))[ONE]

    assert totals["tool_calls"] == 3
    assert totals["tool_names"] == {"bash": 2, "str_replace_editor": 1}


async def test_a_later_poll_does_not_change_an_earlier_tool_name_count():
    """Values returned earlier stay the same when the next poll adds new object names."""
    objects = {f"{ONE}-a.jsonl": line(ONE, "tool1", kind="tool", name="bash")}
    reader, _ = reader_over(objects)
    first = await reader.sum_usage([ONE])
    objects[f"{ONE}-b.jsonl"] = line(ONE, "tool2", kind="tool", name="bash")

    second = await reader.sum_usage([ONE])

    assert first[ONE]["tool_names"] == {"bash": 1}
    assert second[ONE]["tool_names"] == {"bash": 2}


async def test_usage_is_also_added_per_served_model():
    """Spans naming the serving model add to that model's entry, and others to the None entry.
    Later reads do not change sums already returned."""
    objects = {
        f"{ONE}-a.jsonl": "\n".join(
            [
                line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}, served="r/p0"),
                line(ONE, "llm2", usage={"input": 5, "output": 2, "cost": 0.25}, served="r/p50"),
                line(ONE, "llm3", usage={"input": 3, "output": 1, "cost": 0.25}, served="r/p0"),
                line(ONE, "llm4", usage={"input": 1, "output": 1}),
            ]
        )
    }
    reader, _ = reader_over(objects)

    first = (await reader.sum_usage([ONE]))[ONE]["models"]

    assert first == {
        "r/p0": {"tokens_input": 13, "tokens_output": 2, "tokens_cached": None, "cost_usd": 0.75},
        "r/p50": {"tokens_input": 5, "tokens_output": 2, "tokens_cached": None, "cost_usd": 0.25},
        None: {"tokens_input": 1, "tokens_output": 1, "tokens_cached": None, "cost_usd": None},
    }
    objects[f"{ONE}-b.jsonl"] = line(ONE, "llm5", usage={"input": 7, "output": 1}, served="r/p0")
    second = (await reader.sum_usage([ONE]))[ONE]["models"]

    assert second["r/p0"]["tokens_input"] == 20
    assert first["r/p0"]["tokens_input"] == 13


async def test_each_llm_call_keeps_its_start_and_served_model_across_objects():
    """Each `llm` line keeps its start time and serving model so finalization can rebuild call
    order. Objects are not read in time order, so nothing is sorted here. Lines with an unreadable
    start time count only as calls."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": "\n".join(
                [
                    line(ONE, "llm3", served="r/p50", start=30.0),
                    line(ONE, "tool1", kind="tool", start=31.0),
                    line(ONE, "llm4", served="r/p0", start="bad"),
                ]
            ),
            f"{ONE}-b.jsonl": line(ONE, "llm1", served="r/p0", start="1.0e1"),
        }
    )

    totals = (await reader.sum_usage([ONE]))[ONE]

    assert sorted(totals["model_order"]) == [(10.0, "r/p0"), (30.0, "r/p50")]
    assert totals["llm_calls"] == 3


async def test_calls_are_counted_per_served_model_apart_from_usage():
    """`llm` lines without usage still count as calls of the serving model; summing per model
    equals the trace's `llm_calls`. Such lines add no entry to `models`, whose keys decide the
    source of trial cost (`_routed` in `services/runs.py`)."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": "\n".join(
                [
                    line(ONE, "llm1", usage={"input": 10, "output": 1}, served="r/p0"),
                    line(ONE, "llm2", served="r/p0"),
                    line(ONE, "llm3", served="r/p50"),
                    line(ONE, "llm4", usage={"input": 1, "output": 1}),
                ]
            )
        }
    )

    totals = (await reader.sum_usage([ONE]))[ONE]

    assert totals["model_calls"] == {"r/p0": 2, "r/p50": 1, None: 1}
    assert sum(totals["model_calls"].values()) == totals["llm_calls"]
    assert set(totals["models"]) == {"r/p0", None}


async def test_reasoning_tokens_come_from_the_provider_payload():
    """Reasoning tokens are outside the spec, so they sit under `usage_raw`, not `usage`."""
    reader, _ = reader_over(
        {
            f"{ONE}-a.jsonl": line(
                ONE,
                "llm1",
                usage={"input": 1, "output": 1, "cost": 0.1},
                raw={"completion_tokens_details": {"reasoning_tokens": 900}},
            )
        }
    )

    assert (await reader.sum_usage([ONE]))[ONE]["tokens_reasoning"] == 900


async def test_an_axis_nobody_reported_stays_empty():
    """Folding to 0 would read calls from providers that report no value as free."""
    reader, _ = reader_over(
        {f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 1, "output": 1, "cost": 0.1})}
    )

    assert (await reader.sum_usage([ONE]))[ONE]["tokens_cached"] is None


async def test_no_trace_ids_reads_nothing():
    """Runs with no trace to ask about send no empty list request."""
    reader, reads = reader_over({})

    assert await reader.sum_usage([]) == {}
    assert reads == []


async def test_a_trace_with_neither_llm_nor_tool_spans_has_no_key():
    """A run of a runtime without instrumentation; empty fields would read as running for free."""
    reader, _ = reader_over({f"{ONE}-a.jsonl": line(ONE, "turn1", kind="turn")})

    assert await reader.sum_usage([ONE]) == {}


async def test_a_trace_with_only_tool_spans_still_gets_a_key():
    """With a trace holding only `tool`, tokens stay empty and calls are counted. Dropping the key
    would match a run without a trace and leave the screen's Tool calls empty."""
    body = "\n".join([line(ONE, "tool1", kind="tool"), line(ONE, "tool2", kind="tool")])
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    sums = await reader.sum_usage([ONE])

    assert sums[ONE]["tool_calls"] == 2
    assert sums[ONE]["llm_calls"] == 0
    assert sums[ONE]["cost_usd"] is None


async def test_a_trace_with_only_llm_spans_counts_llm_calls():
    """An `llm` line without usage is still one call; the tool call count stays 0."""
    body = "\n".join(
        [line(ONE, "llm1", usage={"input": 1, "output": 1, "cost": 0.1}), line(ONE, "llm2")]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    sums = await reader.sum_usage([ONE])

    assert sums[ONE]["llm_calls"] == 2
    assert sums[ONE]["tool_calls"] == 0


async def test_an_llm_span_with_malformed_usage_still_counts_as_a_call():
    """An `llm` line whose usage fails validation is still one call; only the cost is dropped."""
    body = "\n".join(
        [
            line(ONE, "llm1", usage={"input": 1, "output": 1, "cost": 0.1}),
            line(ONE, "llm2", usage={"input": "many"}),
            line(ONE, "llm3"),
        ]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    sums = await reader.sum_usage([ONE])

    assert sums[ONE]["llm_calls"] == 3
    assert sums[ONE]["cost_usd"] == 0.1


async def test_an_event_span_is_not_counted_as_a_tool_call():
    """The same prefix also holds `event` lines; without checking the kind they would count as
    tool calls."""
    body = "\n".join([line(ONE, "ev1", kind="event"), line(ONE, "tool1", kind="tool")])
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    assert (await reader.sum_usage([ONE]))[ONE]["tool_calls"] == 1


async def test_the_second_call_only_reads_what_appeared_since():
    """The screen asks again every 10 seconds; reading from the start each time would make polls
    heavier as the trace grows."""
    objects = {f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})}
    reads: list[str] = []
    reader, _ = reader_over(objects, reads=reads)

    first = await reader.sum_usage([ONE])
    objects[f"{ONE}-b.jsonl"] = line(ONE, "llm2", usage={"input": 5, "output": 1, "cost": 0.25})
    second = await reader.sum_usage([ONE])

    assert reads == [f"{ONE}-a.jsonl", f"{ONE}-b.jsonl"]
    assert first[ONE]["tokens_input"] == 10
    assert second[ONE]["tokens_input"] == 15


async def test_forgetting_a_trace_reads_it_again_to_the_same_total():
    """Freeing the slot does not change values, so replicas holding their own do not disagree."""
    objects = {f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})}
    reads: list[str] = []
    reader, _ = reader_over(objects, reads=reads)

    first = await reader.sum_usage([ONE])
    reader.forget([ONE])
    second = await reader.sum_usage([ONE])

    assert reads == [f"{ONE}-a.jsonl", f"{ONE}-a.jsonl"]
    assert first == second


async def test_an_object_that_failed_to_read_is_tried_again():
    """Marking a failed object as read would leave its spans out of the total for good."""
    objects = {f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})}
    reads: list[str] = []
    reader, _ = reader_over(objects, reads=reads, fail={f"{ONE}-a.jsonl"})

    with pytest.raises(GCSError):
        await reader.sum_usage([ONE])

    reader_two, reads_two = reader_over(objects)
    assert (await reader_two.sum_usage([ONE]))[ONE]["tokens_input"] == 10
    assert reads == [f"{ONE}-a.jsonl"]
    assert reads_two == [f"{ONE}-a.jsonl"]


async def test_a_broken_line_does_not_lose_the_rest_of_the_object():
    """One broken line does not discard the run's whole cost."""
    body = "\n".join(
        [
            "{not json",
            line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
        ]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    assert (await reader.sum_usage([ONE]))[ONE]["tokens_input"] == 10


async def test_a_line_from_another_trace_is_left_out():
    """The bucket holds one object without a suffix, so names alone cannot tell them apart."""
    body = "\n".join(
        [
            line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
            line(TWO, "llm2", usage={"input": 99, "output": 9, "cost": 9.0}),
        ]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    assert (await reader.sum_usage([ONE]))[ONE]["tokens_input"] == 10


async def test_the_oldest_trace_is_dropped_once_the_cap_is_passed(monkeypatch):
    """If the polling replica and the finalizing one differ, `forget` is never called; the cap
    covers that."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", 1)
    objects = {
        f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
        f"{TWO}-a.jsonl": line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5}),
    }
    reads: list[str] = []
    reader, _ = reader_over(objects, reads=reads)

    await reader.sum_usage([ONE])
    await reader.sum_usage([TWO])
    # ONE's slot was evicted, so asking again reads from the start.
    await reader.sum_usage([ONE])

    assert reads == [f"{ONE}-a.jsonl", f"{TWO}-a.jsonl", f"{ONE}-a.jsonl"]


@pytest.mark.parametrize("cap", [1, span_usage.MAX_TRACES])
async def test_a_list_larger_than_the_cap_only_reads_new_objects_on_repeat(monkeypatch, cap):
    """Lists larger than the cap still read only new objects on repeated queries and keep the
    total. A later small request shrinks the kept count, and duplicate traces do not raise the
    cap."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", cap)
    traces = [f"{index:032x}" for index in range(cap + 1)]
    objects = {
        f"{trace}-a.jsonl": line(trace, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})
        for trace in [*traces, ONE]
    }
    reader, reads = reader_over(objects)
    # Even if this list's first trace holds the oldest slot, traces outside the request go first.
    await reader.sum_usage([traces[0], ONE])
    first = await reader.sum_usage(traces)
    assert set(reader._seen) == set(traces)
    assert len(first) == len(traces)
    assert first[traces[0]] == {
        "tokens_input": 10,
        "tokens_output": 1,
        "tokens_cached": None,
        "tokens_reasoning": None,
        "cost_usd": 0.5,
        "tool_calls": 0,
        "llm_calls": 1,
        "tool_names": {},
        "model_calls": {None: 1},
        "model_order": [(1786366924.3, None)],
        "models": {
            None: {"tokens_input": 10, "tokens_output": 1, "tokens_cached": None, "cost_usd": 0.5}
        },
    }

    new_name = f"{traces[0]}-b.jsonl"
    objects[new_name] = line(traces[0], "llm2", usage={"input": 5, "output": 2, "cost": 0.25})
    reads.clear()
    second = await reader.sum_usage(traces)

    assert reads == [new_name]
    assert second == {
        **first,
        traces[0]: {
            **first[traces[0]],
            "tokens_input": 15,
            "tokens_output": 3,
            "cost_usd": 0.75,
            "llm_calls": 2,
            "model_calls": {None: 2},
            "model_order": [(1786366924.3, None)] * 2,
            "models": {
                None: {
                    "tokens_input": 15,
                    "tokens_output": 3,
                    "tokens_cached": None,
                    "cost_usd": 0.75,
                }
            },
        },
    }
    # After a large request, a small one applies the cap again, and duplicates do not raise it.
    await reader.sum_usage([ONE] * (cap + 2))
    assert len(reader._seen) == cap
    assert len(reader._totals) == cap
    assert len(reader._locks) == cap


async def test_eviction_during_another_request_keeps_an_inflight_trace(monkeypatch):
    """Even when another request evicts it, a trace being read stays so earlier polls keep their
    total."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", 1)
    objects = {
        f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10}),
        f"{TWO}-a.jsonl": line(TWO, "llm1", usage={"input": 20}),
    }
    reader, reads = reader_over(objects)
    await reader.sum_usage([ONE])
    objects[f"{ONE}-b.jsonl"] = line(ONE, "llm2", usage={"input": 5})
    started = asyncio.Event()
    release = asyncio.Event()
    list_objects = reader._gcs.list_objects

    async def blocked_listing(source_uri, trace_id):
        if trace_id == ONE:
            started.set()
            await release.wait()
        return await list_objects(source_uri, trace_id)

    monkeypatch.setattr(reader._gcs, "list_objects", blocked_listing)
    task = asyncio.create_task(reader.sum_usage([ONE]))
    try:
        await started.wait()
        await reader.sum_usage([TWO])
        assert ONE in reader._seen
    finally:
        release.set()
        sums = await task

    assert sums[ONE]["tokens_input"] == 15
    assert reads.count(f"{ONE}-a.jsonl") == 1
    assert list(reader._seen) == [ONE]


async def test_two_requests_for_the_same_trace_do_not_count_it_twice():
    """All requests share one reader per lifespan. Two tabs on the same run overlap their polls, and
    there are two awaits between choosing what to read and marking it read."""
    objects = {f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})}
    reads: list[str] = []
    reader, _ = reader_over(objects, reads=reads)

    both = await asyncio.gather(reader.sum_usage([ONE]), reader.sum_usage([ONE]))

    assert reads == [f"{ONE}-a.jsonl"]
    assert [one[ONE]["tokens_input"] for one in both] == [10, 10]


async def test_a_trace_asked_for_is_in_the_response_even_at_the_cap(monkeypatch):
    """In a process over the cap, if a trace asked about now dropped out of the response, that poll
    alone would show empty usage."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", 1)
    objects = {
        f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
        f"{TWO}-a.jsonl": line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5}),
    }
    reader, _ = reader_over(objects)

    await reader.sum_usage([ONE])
    # ONE entered `_seen` first and is up for eviction, but it was asked about now.
    sums = await reader.sum_usage([ONE, TWO])

    assert sorted(sums) == sorted([ONE, TWO])


async def test_a_forget_while_reading_does_not_double_count():
    """Finalization's `forget` and cap eviction run outside the lock. Clearing the slot mid-read
    would keep the total but lose the read marks, so the next call would add the same objects
    again."""
    body = line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5})
    name = f"{ONE}-a.jsonl"
    holder: dict[str, SpanUsageReader] = {}
    fired: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            items = [{"name": PREFIX + name, "size": len(body)}]
            return httpx2.Response(200, json={"items": items})
        if not fired:
            fired.append(1)
            holder["reader"].forget([ONE])
        return httpx2.Response(200, text=body)

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    holder["reader"] = reader = SpanUsageReader(gcs, SOURCE_URI)

    first = await reader.sum_usage([ONE])
    second = await reader.sum_usage([ONE])

    assert first[ONE]["tokens_input"] == 10
    assert second[ONE]["tokens_input"] == 10


async def test_a_trace_whose_listing_failed_is_reclaimed_by_the_cap(monkeypatch):
    """Traces whose list query failed must also hold a slot for cap eviction to reach them;
    otherwise their locks stay for the process's life and pile up per poll while GCS is unstable."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", 1)
    body = line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5})
    name = f"{TWO}-a.jsonl"

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            if request.url.params["prefix"] == PREFIX + ONE:
                return httpx2.Response(503, json={"error": {"code": 503}})
            items = [{"name": PREFIX + name, "size": len(body)}]
            return httpx2.Response(200, json={"items": items})
        return httpx2.Response(200, text=body)

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    reader = SpanUsageReader(gcs, SOURCE_URI)

    with pytest.raises(GCSError):
        await reader.sum_usage([ONE])
    await reader.sum_usage([TWO])

    assert list(reader._locks) == [TWO]


async def test_a_forget_while_reading_keeps_what_earlier_polls_added():
    """Clearing the slot mid-read leaves that read with only this `fresh`. Objects already read are
    out of that list, so the share earlier polls built up has no way back in."""
    bodies = {
        f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
        f"{ONE}-b.jsonl": line(ONE, "llm2", usage={"input": 5, "output": 1, "cost": 0.25}),
    }
    listed = {f"{ONE}-a.jsonl"}
    holder: dict[str, SpanUsageReader] = {}
    fired: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            items = [
                {"name": PREFIX + one, "size": len(bodies[one])} for one in bodies if one in listed
            ]
            return httpx2.Response(200, json={"items": items} if items else {})
        name = request.url.path.removeprefix(READ_PATH).removeprefix(PREFIX)
        if name == f"{ONE}-b.jsonl" and not fired:
            fired.append(1)
            holder["reader"].forget([ONE])
        return httpx2.Response(200, text=bodies[name])

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    holder["reader"] = reader = SpanUsageReader(gcs, SOURCE_URI)

    await reader.sum_usage([ONE])
    listed.add(f"{ONE}-b.jsonl")
    # a's share must remain even if `forget` cuts in while b is read.
    second = await reader.sum_usage([ONE])

    assert second[ONE]["tokens_input"] == 15


async def test_a_usage_value_that_is_not_a_number_does_not_break_the_sum():
    """The three callers swallow only `GCSError`; raising validation failures would take
    finalization down with them."""
    body = "\n".join(
        [
            line(ONE, "llm1", usage={"input": "많이", "output": 1, "cost": 0.5}),
            line(ONE, "llm2", usage={"input": 10, "output": 1, "cost": 0.5}),
        ]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    assert (await reader.sum_usage([ONE]))[ONE]["tokens_input"] == 10


async def test_a_broken_field_the_sum_does_not_use_keeps_the_line():
    """A mismatch in fields the sum does not use still adds that line's tokens and cost."""
    body = "\n".join(
        [
            line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5, "cache_write": 1.5}),
            line(
                ONE,
                "llm2",
                usage={"input": 20, "output": 2, "cost": 1.5},
                raw={"cost_details": {"upstream_inference_prompt_cost": "n/a"}},
            ),
        ]
    )
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    sums = (await reader.sum_usage([ONE]))[ONE]

    assert (sums["tokens_input"], sums["cost_usd"]) == (30, 2.0)


async def test_a_trace_that_finished_first_stays_in_the_response():
    """When one call asks about several traces, those finished first are unprotected while waiting
    for the slow one. Even if their slots are freed meanwhile, they must stay in this response."""
    bodies = {
        f"{ONE}-a.jsonl": line(ONE, "llm1", usage={"input": 10, "output": 1, "cost": 0.5}),
        f"{TWO}-a.jsonl": line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5}),
    }
    holder: dict[str, SpanUsageReader] = {}
    fired: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            prefix = request.url.params["prefix"]
            items = [
                {"name": PREFIX + one, "size": len(body)}
                for one, body in bodies.items()
                if (PREFIX + one).startswith(prefix)
            ]
            return httpx2.Response(200, json={"items": items} if items else {})
        name = request.url.path.removeprefix(READ_PATH).removeprefix(PREFIX)
        # While TWO is read, the slot of ONE, already finished, is freed.
        if name == f"{TWO}-a.jsonl" and not fired:
            fired.append(1)
            holder["reader"].forget([ONE])
        return httpx2.Response(200, text=bodies[name])

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    holder["reader"] = reader = SpanUsageReader(gcs, SOURCE_URI)

    # Fill ONE first; on the next call ONE has nothing to read and finishes before TWO.
    await reader.sum_usage([ONE])
    sums = await reader.sum_usage([ONE, TWO])

    assert sums[ONE]["tokens_input"] == 10
    assert sums[TWO]["tokens_input"] == 20


async def test_a_failed_object_cancels_the_other_reads_of_the_same_trace():
    """By default `asyncio.gather` does not stop the rest. Downloads about to be discarded holding
    read slots to the end would keep other runs' polls waiting."""
    release = asyncio.Event()
    cancelled: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            return httpx2.Response(
                200,
                json={
                    "items": [
                        {"name": f"{PREFIX}{ONE}-a.jsonl", "size": 10},
                        {"name": f"{PREFIX}{ONE}-b.jsonl", "size": 10},
                    ]
                },
            )
        name = request.url.path.removeprefix(READ_PATH).removeprefix(PREFIX)
        if name == f"{ONE}-a.jsonl":
            return httpx2.Response(503, json={"error": {"code": 503}})
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(name)
            raise
        return httpx2.Response(200, text=line(ONE, "llm1", usage={"input": 1, "output": 1}))

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    reader = SpanUsageReader(gcs, SOURCE_URI)

    try:
        with pytest.raises(GCSError):
            await reader.sum_usage([ONE])
        # The remaining reads are cancelled and release their slots before the failure reaches the
        # caller.
        assert cancelled == [f"{ONE}-b.jsonl"]
    finally:
        release.set()


async def test_a_failed_call_still_trims_what_it_left_behind(monkeypatch):
    """If eviction ran only on successful calls, the cap would not hold while GCS is unstable.
    Slots remain even when the list query fails, so they pile up per poll."""
    monkeypatch.setattr(span_usage, "MAX_TRACES", 1)
    body = line(TWO, "llm2", usage={"input": 20, "output": 2, "cost": 1.5})

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            if request.url.params["prefix"] == PREFIX + ONE:
                return httpx2.Response(503, json={"error": {"code": 503}})
            return httpx2.Response(
                200, json={"items": [{"name": f"{PREFIX}{TWO}-a.jsonl", "size": len(body)}]}
            )
        return httpx2.Response(200, text=body)

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    reader = SpanUsageReader(gcs, SOURCE_URI)

    await reader.sum_usage([TWO])
    # A failing call also clears the slots it left, without relying on a later successful call.
    with pytest.raises(GCSError):
        await reader.sum_usage([ONE])

    assert list(reader._seen) == [ONE]


async def test_a_failed_trace_cancels_the_reads_of_the_other_traces():
    """The three callers swallow failures and return at once. Without stopping the remaining trace
    reads, downloads nobody waits for would hold read slots to the end."""
    release = asyncio.Event()
    cancelled: list[str] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            prefix = request.url.params["prefix"]
            if prefix == PREFIX + ONE:
                return httpx2.Response(503, json={"error": {"code": 503}})
            return httpx2.Response(
                200, json={"items": [{"name": f"{PREFIX}{TWO}-a.jsonl", "size": 10}]}
            )
        name = request.url.path.removeprefix(READ_PATH).removeprefix(PREFIX)
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(name)
            raise
        return httpx2.Response(200, text=line(TWO, "llm1", usage={"input": 1, "output": 1}))

    gcs = GCSClient(BUCKET, credentials=FakeCredentials(), transport=httpx2.MockTransport(handler))
    reader = SpanUsageReader(gcs, SOURCE_URI)

    try:
        with pytest.raises(GCSError):
            await reader.sum_usage([ONE, TWO])
        assert cancelled == [f"{TWO}-a.jsonl"]
    finally:
        release.set()


async def test_an_llm_line_over_16mb_still_adds_its_usage():
    """Lines over 16MB are not skipped, so their call cost stays in the total."""
    big = json.loads(line(ONE, "llm00001", usage={"input": 7, "output": 2, "cost": 0.25}))
    big["input"] = json.dumps([{"role": "user", "content": "p" * 17_000_000}])
    reader, _ = reader_over({f"{ONE}-llm00001.jsonl": json.dumps(big)})

    totals = (await reader.sum_usage([ONE]))[ONE]

    assert (totals["tokens_input"], totals["cost_usd"], totals["llm_calls"]) == (7, 0.25, 1)


async def test_usage_lost_to_an_oversized_attrs_is_logged(monkeypatch, caplog):
    """An `attrs` over the cap drops that cost, and the drop is logged."""
    monkeypatch.setattr(span_usage, "STRING_CHARS", 200)
    lost = json.loads(line(ONE, "llm00001"))
    lost["attrs"] = json.dumps({"usage": {"input": 7, "cost": 0.25}, "note": "n" * 500})
    body = "\n".join([json.dumps(lost), line(ONE, "llm2", usage={"input": 1, "cost": 0.5})])
    reader, _ = reader_over({f"{ONE}-a.jsonl": body})

    with caplog.at_level("WARNING", logger=span_usage.__name__):
        totals = (await reader.sum_usage([ONE]))[ONE]

    assert (totals["tokens_input"], totals["llm_calls"]) == (1, 2)
    assert f"trace_id={ONE} object={ONE}-a.jsonl" in caplog.text
