import asyncio
from contextlib import aclosing
from urllib.parse import quote

import httpx2
import pytest

from providers.gcp.pool_helpers import pool_of, pooled_gcs
from studio.providers.gcp.gcs import GCSClient, GCSDenied, GCSError, GCSNotFound, GCSObject

SOURCE_URI = "gs://swe-bench-results/bench/runs/20260723T153547__x__7c72540f/"
PREFIX = "bench/runs/20260723T153547__x__7c72540f/"
OBJECT_PATH = "/storage/v1/b/swe-bench-results/o/" + quote(PREFIX + "results.jsonl", safe="")


class FakeCredentials:
    """Mimics only the surface of google-auth Credentials; no network."""

    def __init__(self, *, valid: bool = True) -> None:
        self.valid = valid
        self.token = "t-1" if valid else None
        self.refreshed = False

    def refresh(self, _request: object) -> None:
        self.refreshed = True
        self.valid = True
        self.token = "t-refreshed"


BUCKET = "swe-bench-results"


async def test_bundle_reads_lazily_and_closes_the_response_when_stopped():
    consumed = []
    closed = []

    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            for index in range(3):
                consumed.append(index)
                yield bytes([index]) * (64 * 1024)

        async def aclose(self):
            closed.append(True)

    async with _client(lambda _: httpx2.Response(200, stream=Stream())) as gcs:
        async with aclosing(gcs.read_chunks(SOURCE_URI, "large.log")) as chunks:
            assert consumed == []
            assert len(await anext(chunks)) == 64 * 1024
            assert consumed == [0]
        assert closed == [True]


@pytest.mark.parametrize("status, error", [(404, GCSNotFound), (503, GCSError)])
async def test_bundle_stream_preserves_storage_errors(status, error):
    async with _client(lambda _: httpx2.Response(status)) as gcs:
        with pytest.raises(error):
            _ = [part async for part in gcs.read_chunks(SOURCE_URI, "missing.log")]


async def test_bundle_stream_refuses_other_buckets_before_a_request():
    def refuse(_):
        raise AssertionError("request must not be made")

    async with _client(refuse) as gcs:
        with pytest.raises(GCSDenied):
            _ = [part async for part in gcs.read_chunks("gs://other-bucket/root", "file")]


def _client(handler, credentials: FakeCredentials | None = None) -> GCSClient:
    return GCSClient(
        BUCKET,
        credentials=credentials or FakeCredentials(),
        transport=httpx2.MockTransport(handler),
    )


async def test_read_text_requests_the_object_under_source_uri():
    def handler(request: httpx2.Request) -> httpx2.Response:
        # The GCS JSON API takes / in object names as %2F. Pin the wire form (raw_path), since
        # request.url.path shows the value httpx decoded again.
        assert request.url.raw_path.split(b"?")[0] == OBJECT_PATH.encode()
        assert request.url.params["alt"] == "media"
        assert request.headers["Authorization"] == "Bearer t-1"
        return httpx2.Response(200, text='{"task": "t"}\n')

    async with _client(handler) as gcs:
        content = await gcs.read_text(SOURCE_URI, "results.jsonl")

    assert content == '{"task": "t"}\n'


async def test_source_uri_without_trailing_slash_reads_the_same_object():
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.raw_path.split(b"?")[0] == OBJECT_PATH.encode()
        return httpx2.Response(200, text="ok")

    async with _client(handler) as gcs:
        assert await gcs.read_text(SOURCE_URI.rstrip("/"), "results.jsonl") == "ok"


async def test_missing_object_raises_not_found():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"error": {"code": 404}})

    async with _client(handler) as gcs:
        with pytest.raises(GCSNotFound):
            await gcs.read_text(SOURCE_URI, "run.log")


async def test_non_ok_response_raises_gcs_error():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500)

    async with _client(handler) as gcs:
        with pytest.raises(GCSError):
            await gcs.read_text(SOURCE_URI, "run.log")


async def test_network_failure_raises_gcs_error():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom")

    async with _client(handler) as gcs:
        with pytest.raises(GCSError):
            await gcs.read_text(SOURCE_URI, "run.log")


@pytest.mark.parametrize("call", ["read_text", "read_chunks", "list_objects"])
async def test_empty_message_failure_keeps_the_cause_type_in_the_gcs_error(call):
    """Some exceptions, like timeouts, have an empty str(); the type must stay in the message."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("")

    async with _client(handler) as gcs:
        result = getattr(gcs, call)(SOURCE_URI, "run.log")
        with pytest.raises(GCSError, match="gcs unreachable: ReadTimeout:"):
            if call == "read_chunks":
                async for _ in result:
                    pass
            else:
                await result


async def test_non_gs_uri_is_denied_not_reported_as_a_gcs_failure():
    """A different scheme is also a request value problem; reporting a GCS outage would mislead."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("called GCS for a non-gs:// uri")

    async with _client(handler) as gcs:
        with pytest.raises(GCSDenied):
            await gcs.read_text("https://example.com/x/", "run.log")


async def test_expired_credentials_are_refreshed_before_the_call():
    credentials = FakeCredentials(valid=False)

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == "Bearer t-refreshed"
        return httpx2.Response(200, text="ok")

    async with _client(handler, credentials) as gcs:
        assert await gcs.read_text(SOURCE_URI, "run.log") == "ok"

    assert credentials.refreshed


async def test_a_source_uri_outside_the_results_bucket_is_denied():
    """source_uri comes from the request, so another bucket is never called."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("called GCS for a bucket outside the results bucket")

    async with _client(handler) as gcs:
        with pytest.raises(GCSDenied):
            await gcs.read_text("gs://someone-elses-bucket/x/", "run.log")


async def test_list_objects_returns_names_relative_to_the_source_uri():
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/storage/v1/b/swe-bench-results/o"
        assert request.url.params["prefix"] == PREFIX + "trial-1/"
        assert request.headers["Authorization"] == "Bearer t-1"
        return httpx2.Response(
            200,
            json={
                "items": [
                    {"name": PREFIX + "trial-1/trial.log", "size": "3769"},
                    {"name": PREFIX + "trial-1/verifier/ctrf.json", "size": "1115"},
                ]
            },
        )

    async with _client(handler) as gcs:
        found = await gcs.list_objects(SOURCE_URI, "trial-1/")

    assert found == [
        GCSObject(name="trial-1/trial.log", size=3769),
        GCSObject(name="trial-1/verifier/ctrf.json", size=1115),
    ]


async def test_list_objects_on_an_empty_prefix_returns_nothing():
    """Handle a list response without an items key, as for no matches."""

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={})

    async with _client(handler) as gcs:
        assert await gcs.list_objects(SOURCE_URI, "missing/") == []


async def test_list_objects_follows_all_pages():
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx2.Response(
                200,
                json={
                    "items": [{"name": PREFIX + "one.jsonl", "size": "1"}],
                    "nextPageToken": "more",
                },
            )
        assert request.url.params["pageToken"] == "more"
        return httpx2.Response(200, json={"items": [{"name": PREFIX + "two.jsonl", "size": "2"}]})

    async with _client(handler) as gcs:
        assert await gcs.list_objects(SOURCE_URI) == [
            GCSObject(name="one.jsonl", size=1),
            GCSObject(name="two.jsonl", size=2),
        ]


async def test_list_objects_rejects_a_repeated_page_token():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"items": [], "nextPageToken": "same"})

    async with _client(handler) as gcs:
        with pytest.raises(GCSError):
            await gcs.list_objects(SOURCE_URI)


async def test_list_objects_outside_the_results_bucket_is_denied():
    def handler(_request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("listed a bucket outside the results bucket")

    async with _client(handler) as gcs:
        with pytest.raises(GCSDenied):
            await gcs.list_objects("gs://someone-elses-bucket/x/")


async def test_a_waiter_cancelled_after_getting_a_new_connection_does_not_keep_the_slot():
    """The pool has one slot. Closing a partly read stream closes its connection and a waiting
    request gets a new one; even if that request is cancelled before waking, the next gets a slot.
    """
    body = b"x" * (256 * 1024)
    gcs = pooled_gcs(BUCKET, lambda _path, _query: (200, body), max_connections=1)
    pool = pool_of(gcs)
    async with gcs:
        held = gcs.read_chunks(SOURCE_URI, "results.jsonl")
        await anext(held)
        waiter = asyncio.create_task(gcs.read_text(SOURCE_URI, "results.jsonl"))
        while not any(request.is_queued() for request in pool._requests):
            await asyncio.sleep(0)

        await held.aclose()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        assert await gcs.read_text(SOURCE_URI, "results.jsonl") == body.decode()
