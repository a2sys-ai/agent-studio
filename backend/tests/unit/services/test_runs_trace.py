"""Reading raw spans by trace prefix, through the bundle's `stream_trace_spans`.

`SPAN_ROWS` are real rows BigQuery returned (`providers/gcp/span_rows.json`), and `span_objects/`
holds the raw GCS objects of the same three traces. Together they check that the same trace yields
the same values without BigQuery.
"""

import asyncio
import gc
import json
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2
import pytest
from providers.gcp.pool_helpers import pool_of, pooled_gcs

from studio.api import runs as api_runs
from studio.core.errors import BadGateway
from studio.providers.gcp.gcs import GCSClient, GCSError
from studio.providers.gcp.span import parse_spans
from studio.services import runs
from studio.services.runs import TraceNotConfigured, stream_trace_spans

SOURCE_URI = "gs://example-agent-traces/spans"
LIST_PATH = "/storage/v1/b/example-agent-traces/o"
READ_PATH = "/storage/v1/b/example-agent-traces/o/"
SPAN_ROWS = json.loads(
    (Path(__file__).parents[1] / "providers" / "gcp" / "span_rows.json").read_text()
)
OBJECTS = {
    path.name: path.read_bytes()
    for path in sorted((Path(__file__).parent / "fixtures" / "span_objects").glob("*.jsonl"))
}
TRACES = sorted({row["trace_id"] for row in SPAN_ROWS})


class FakeCredentials:
    """Mimics only the surface of google-auth Credentials; no network."""

    def __init__(self) -> None:
        self.valid = True
        self.token = "t-1"

    def refresh(self, _request: object) -> None:
        self.valid = True


def trace_bucket(objects: dict[str, bytes], *, fail: bool = False) -> GCSClient:
    """A trace bucket serving `{name under spans/: body}`; with `fail`, reads return 5xx."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == LIST_PATH:
            prefix = request.url.params["prefix"]
            items = [
                {"name": f"spans/{name}", "size": len(body)}
                for name, body in objects.items()
                if f"spans/{name}".startswith(prefix)
            ]
            return httpx2.Response(200, json={"items": items} if items else {})
        if fail:
            return httpx2.Response(503)
        name = request.url.path.removeprefix(READ_PATH + "spans/")
        if name in objects:
            return httpx2.Response(200, content=objects[name])
        return httpx2.Response(404, json={"error": {"code": 404}})

    return GCSClient(
        "example-agent-traces",
        credentials=FakeCredentials(),
        transport=httpx2.MockTransport(handler),
    )


def line(span_id: str, start: float, **fields) -> str:
    return json.dumps(
        {
            "trace_id": "t1",
            "span_id": span_id,
            "parent_span_id": None,
            "type": "tool",
            "name": "bash",
            "start": start,
            "end": start + 1,
            "ok": True,
            "input": json.dumps({"cmd": "ls"}),
            "output": json.dumps("out"),
            "error": None,
            "attrs": "{}",
            **fields,
        }
    )


@pytest.mark.parametrize("trace_id", TRACES)
async def test_a_bundle_gives_what_bigquery_gave_for_the_same_trace(trace_id):
    """BigQuery returned the whole text by `ORDER BY start, span_id`; order and values must
    match."""
    rows = [row for row in SPAN_ROWS if row["trace_id"] == trace_id]
    before = sorted(parse_spans(rows), key=lambda node: (node.start, node.span_id))

    async with trace_bucket(OBJECTS) as gcs:
        after = [node async for node in stream_trace_spans(gcs, SOURCE_URI, trace_id)]

    assert [node.model_dump() for node in after] == [node.model_dump() for node in before]


async def test_a_bundle_orders_spans_across_objects_and_inside_one():
    """Lines within an object are not in time order either; equal times sort by span_id."""
    objects = {
        "t1-b.jsonl": (line("s3", 3.0) + "\n" + line("s1", 1.0) + "\n").encode(),
        "t1-a.jsonl": (line("s2b", 2.0) + "\n" + line("s2a", 2.0) + "\n").encode(),
    }

    async with trace_bucket(objects) as gcs:
        order = [node.span_id async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    assert order == ["s1", "s2a", "s2b", "s3"]


async def test_a_bundle_carries_bodies_whole():
    """The bundle is the raw text; bodies longer than the Trace screen's cap (`TRACE_BODY_LIMIT`)
    are not cut."""
    long = "x" * 200_000
    objects = {"t1-a.jsonl": (line("s1", 1.0, output=json.dumps(long)) + "\n").encode()}

    async with trace_bucket(objects) as gcs:
        (node,) = [node async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    assert node.output == long
    assert node.output_chars is None
    assert node.output_truncated is False


@pytest.fixture
def frozen_heap():
    """Keep gc.collect from scanning objects that existed before the test.

    gc.collect scans every object in the process, so each call gets longer the more tests ran
    before. Freezing only reduces what is collected, so assertions on live nodes stay strict.
    """
    gc.collect()
    gc.freeze()
    yield
    gc.unfreeze()


@pytest.mark.parametrize("spans", [stream_trace_spans, api_runs._bundle_spans])
async def test_a_bundle_holds_one_span_at_a_time(monkeypatch, spans, frozen_heap):
    """Holding every span to sort would grow memory with the trace size; only one node is live
    while yielding.

    It also covers `_bundle_spans` on the bundle route: if any link in the chain kept a yielded
    node, two would be live while the next is built, so nodes are counted when built, not only
    when received.

    Counting at build time runs on the worker thread. The loop holds the `to_thread` Future
    carrying the previous node until the step that received it ends (an argument of the
    `Task.task_wakeup` Handle), and handing the next line to the worker happens in that step, so
    counting could happen before it ends. Hence the count waits one loop turn for that step.

    The worker side holds the previous node too: the thread that produced it keeps the Future until
    it drops the `_WorkItem`, so with two or more threads another thread could count while building
    the next node. With one worker thread, the thread that dropped the previous `_WorkItem` builds
    the next node.
    """
    made: list[weakref.ref] = []
    before: list[int] = []
    whole_span = runs._whole_span
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))

    def tracked(text, trace_id):
        settled = threading.Event()
        loop.call_soon_threadsafe(settled.set)
        settled.wait()
        gc.collect()
        before.append(sum(1 for ref in made if ref() is not None))
        node = whole_span(text, trace_id)
        if node is not None:
            made.append(weakref.ref(node))
        return node

    monkeypatch.setattr(runs, "_whole_span", tracked)
    lines = [line(f"s{index:02d}", float(40 - index)) for index in range(40)]
    objects = {"t1-a.jsonl": ("\n".join(lines) + "\n").encode()}

    alive = []
    async with trace_bucket(objects) as gcs:
        async for span in spans(gcs, SOURCE_URI, "t1"):
            del span
            gc.collect()
            alive.append(sum(1 for ref in made if ref() is not None))

    assert len(alive) == 40
    assert max(alive) <= 1
    assert max(before) == 0


async def test_a_bundle_parses_lines_off_the_event_loop(monkeypatch):
    """Lines are not cut and can be tens of MB; parsing on the loop would stall other requests."""
    threads: list[threading.Thread] = []
    whole_span = runs._whole_span

    def recorded(text, trace_id):
        threads.append(threading.current_thread())
        return whole_span(text, trace_id)

    monkeypatch.setattr(runs, "_whole_span", recorded)
    objects = {"t1-a.jsonl": (line("s2", 2.0) + "\n" + line("s1", 1.0) + "\n").encode()}

    async with trace_bucket(objects) as gcs:
        _ = [node async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    assert len(threads) == 4
    assert threading.main_thread() not in threads


async def test_a_bundle_skips_lines_it_cannot_read_like_the_trace_screen():
    objects = {
        "t1-a.jsonl": (
            "not json\n" + line("s1", 1.0) + "\n" + json.dumps({"trace_id": "t1"}) + "\n"
        ).encode()
    }

    async with trace_bucket(objects) as gcs:
        order = [node.span_id async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    assert order == ["s1"]


async def test_a_bundle_read_failure_is_502():
    objects = {"t1-a.jsonl": (line("s1", 1.0) + "\n").encode()}

    async with trace_bucket(objects, fail=True) as gcs:
        with pytest.raises(BadGateway):
            _ = [node async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]


async def test_a_bundle_without_the_trace_bucket_is_not_configured():
    with pytest.raises(TraceNotConfigured):
        _ = [node async for node in stream_trace_spans(None, SOURCE_URI, "t1")]


SYSTEM = {"role": "system", "content": "s" * 300}
USER = {"role": "user", "content": "찾아라"}
FIRST = [{"role": "assistant", "content": "a1"}, {"role": "tool", "content": "r" * 40_000}]
SECOND = [{"role": "assistant", "content": "a2"}, {"role": "tool", "content": "t" * 40_000}]
# Each segment is within the screen cap (`TRACE_BODY_LIMIT`), while the last call's whole
# conversation exceeds it.
CALLS = [[SYSTEM, USER], [SYSTEM, USER, *FIRST], [SYSTEM, USER, *FIRST, *SECOND]]


def llm_lines(calls, prefixed: bool, *, drop: str | None = None) -> dict[str, bytes]:
    """llm span lines for `calls`. With `prefixed`, each carries only messages absent from the
    previous call.

    Objects are split per span, since the runner uploads an object per batch of lines pulled
    during the run.
    """
    objects = {}
    for index, messages in enumerate(calls):
        span_id = f"llm{index}"
        attrs: dict = {"usage": {"input": 10 * (index + 1), "output": 3, "cost": 0.01}}
        sent = messages
        if prefixed and index:
            sent = messages[len(calls[index - 1]) :]
            attrs["input_prefix_span_id"] = f"llm{index - 1}"
        if span_id == drop:
            continue
        body = line(
            span_id,
            float(index),
            type="llm",
            name="m",
            input=json.dumps(sent, ensure_ascii=False),
            attrs=json.dumps(attrs),
        )
        objects[f"t1-{span_id}.jsonl"] = (body + "\n").encode()
    return objects


async def read_both(read):
    async with trace_bucket(llm_lines(CALLS, False)) as gcs:
        whole = await read(gcs)
    async with trace_bucket(llm_lines(CALLS, True)) as gcs:
        joined = await read(gcs)
    return whole, joined


async def test_the_trace_list_joins_prefixed_inputs_into_what_whole_inputs_gave():
    """Spans with only new messages read with the same input, length and cut marker as spans with
    the whole conversation."""
    whole, joined = await read_both(
        lambda gcs: runs.read_trace_spans(gcs, SOURCE_URI, "t1", api_runs.TRACE_BODY_LIMIT)
    )

    assert joined[-1].input_truncated
    assert [node.model_dump() for node in joined] == [node.model_dump() for node in whole]


@pytest.mark.parametrize(
    ("limit", "search", "inner"),
    [(api_runs.TRACE_DETAIL_LIMIT, api_runs.TRACE_BODY_LIMIT, True), (60_000, 60_000, False)],
)
async def test_the_whole_span_lookup_joins_the_spans_before_it(limit, search, inner):
    """Full fetch (the screen) and the raw span (`inner=False`) match the span carrying the whole
    conversation."""
    whole, joined = await read_both(
        lambda gcs: runs.find_trace_span(
            gcs, SOURCE_URI, "t1", "llm2", limit, search_limit=search, inner=inner
        )
    )

    assert joined is not None and whole is not None
    assert joined.model_dump() == whole.model_dump()


async def test_a_bundle_joins_prefixed_inputs():
    async with trace_bucket(llm_lines(CALLS, True)) as gcs:
        nodes = [node async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    assert [node.input for node in nodes] == CALLS
    assert all("input_prefix_span_id" not in (node.attrs or {}) for node in nodes)


async def test_a_prefixed_input_whose_previous_span_is_missing_keeps_its_tail_and_the_key():
    """If an earlier span cannot be read, do not join; the key remains to show the input is only
    the latter part."""
    async with trace_bucket(llm_lines(CALLS, True, drop="llm1")) as gcs:
        nodes = await runs.read_trace_spans(gcs, SOURCE_URI, "t1", api_runs.TRACE_BODY_LIMIT)

    assert nodes[-1].input == SECOND
    assert nodes[-1].attrs["input_prefix_span_id"] == "llm1"


async def test_a_piece_over_the_limit_is_joined_as_it_was_cut():
    """A segment over the cap is cut in its line first, then joined. Message order, length and the
    cut marker match the span with the whole conversation; only the shrunk long strings differ."""
    long = [*CALLS[:2], [*CALLS[1], {"role": "tool", "content": "u" * 90_000}]]
    found = {}
    for prefixed in (False, True):
        async with trace_bucket(llm_lines(long, prefixed)) as gcs:
            found[prefixed] = await runs.read_trace_spans(
                gcs, SOURCE_URI, "t1", api_runs.TRACE_BODY_LIMIT
            )
    whole, joined = found[False][-1], found[True][-1]

    assert [m["role"] for m in joined.input] == [m["role"] for m in whole.input]
    assert (joined.input_chars, joined.input_truncated) == (whole.input_chars, True)


@pytest.mark.parametrize(("prefixed", "kept"), [(False, set()), (True, {"llm0", "llm1"})])
async def test_a_bundle_remembers_only_the_spans_another_span_continues(
    monkeypatch, prefixed, kept
):
    """The bundle yields nodes one by one and drops them; remembering the list of whole
    conversations from earlier spans would grow memory with the trace size."""
    made = []

    class Spy(runs.PrefixedInputs):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    monkeypatch.setattr(runs, "PrefixedInputs", Spy)
    async with trace_bucket(llm_lines(CALLS, prefixed)) as gcs:
        _ = [node async for node in stream_trace_spans(gcs, SOURCE_URI, "t1")]

    (joined,) = made
    assert set(joined._whole) == kept


async def test_the_whole_span_lookup_widens_only_objects_with_cut_pieces(monkeypatch):
    """Read segments with the search cap first, and reread with the wide cap only the objects whose
    segment was cut. Reading everything with the wide cap would hold several times the cap per
    long tool output line."""
    wide = []
    original = runs._read_trace_file

    async def spy(trace_gcs, source_uri, name, trace_id, body_limit, inner, kind=None):
        if body_limit == api_runs.TRACE_DETAIL_LIMIT:
            wide.append((name, kind))
        return await original(trace_gcs, source_uri, name, trace_id, body_limit, inner, kind)

    monkeypatch.setattr(runs, "_read_trace_file", spy)
    long = [*CALLS[:2], [*CALLS[1], {"role": "tool", "content": "u" * 90_000}]]
    objects = llm_lines(long, True)
    tool = line("tool1", 0.5, output=json.dumps("x" * 200_000))
    objects["t1-tool.jsonl"] = (tool + "\n").encode()
    async with trace_bucket(objects) as gcs:
        node = await runs.find_trace_span(
            gcs,
            SOURCE_URI,
            "t1",
            "llm2",
            api_runs.TRACE_DETAIL_LIMIT,
            search_limit=api_runs.TRACE_BODY_LIMIT,
        )

    assert node is not None and node.input == long[2]
    assert ("t1-llm2.jsonl", "llm") in wide
    assert all(name != "t1-tool.jsonl" for name, _ in wide)
    assert all(kind == "llm" for name, kind in wide if name != "t1-llm2.jsonl")


async def test_the_whole_span_lookup_fails_as_502_when_a_piece_cannot_be_read(monkeypatch):
    """GCS errors while reading segments are 502, as in the search."""
    original = runs._read_trace_file

    async def failing(trace_gcs, source_uri, name, trace_id, body_limit, inner, kind=None):
        if kind == "llm":
            raise GCSError("read failed")
        return await original(trace_gcs, source_uri, name, trace_id, body_limit, inner, kind)

    monkeypatch.setattr(runs, "_read_trace_file", failing)
    async with trace_bucket(llm_lines(CALLS, True)) as gcs:
        with pytest.raises(BadGateway):
            await runs.find_trace_span(
                gcs,
                SOURCE_URI,
                "t1",
                "llm2",
                api_runs.TRACE_DETAIL_LIMIT,
                search_limit=api_runs.TRACE_BODY_LIMIT,
            )


async def test_the_whole_span_lookup_keeps_the_found_span_when_the_previous_one_is_missing():
    """If an earlier span is not found, return it as found (read with the caller's `inner`)."""
    long = [*CALLS[:2], [*CALLS[1], {"role": "tool", "content": "u" * 90_000}]]
    async with trace_bucket(llm_lines(long, True, drop="llm1")) as gcs:
        node = await runs.find_trace_span(
            gcs, SOURCE_URI, "t1", "llm2", 60_000, search_limit=60_000, inner=False
        )

    assert node is not None
    assert isinstance(node.input, str)
    assert node.input.startswith('[{"role": "tool", "content": "uuuu')
    assert node.attrs["input_prefix_span_id"] == "llm1"


async def test_span_lookups_that_cancel_sibling_reads_leave_the_pool_usable():
    """Span lookups over the pool limit run concurrently and cancel their remaining reads once
    found, yet a whole trace read with the same client still finishes without a 502.
    """
    objects = {
        f"t1-{index}.jsonl": "".join(
            line(f"s{index}-{row}", index * 100 + row, output=json.dumps("o" * 2000)) + "\n"
            for row in range(20)
        ).encode()
        for index in range(runs.TRACE_READ_CONCURRENCY)
    }

    def respond(path: str, query: dict[str, str]) -> tuple[int, bytes]:
        if path == LIST_PATH:
            items = [{"name": f"spans/{name}", "size": len(body)} for name, body in objects.items()]
            return 200, json.dumps({"items": items}).encode()
        return 200, objects[path.removeprefix(READ_PATH + "spans/")]

    async def find(index: int) -> None:
        span_id = f"s{index % 2}-0"
        node = await runs.find_trace_span(
            gcs, SOURCE_URI, "t1", span_id, api_runs.TRACE_BODY_LIMIT, search_limit=4000
        )
        assert node is not None and node.span_id == span_id

    gcs = pooled_gcs("example-agent-traces", respond, max_connections=4)
    async with gcs:
        for _ in range(10):
            await asyncio.gather(*(find(index) for index in range(12)))
        # Finished requests do not stay in the pool; one left behind would hold its connection slot
        # forever.
        left = pool_of(gcs)._requests

        nodes = await runs.read_trace_spans(gcs, SOURCE_URI, "t1", api_runs.TRACE_BODY_LIMIT)

    assert left == []

    assert len(nodes) == 20 * runs.TRACE_READ_CONCURRENCY
