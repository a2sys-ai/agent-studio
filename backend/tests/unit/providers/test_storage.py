import asyncio
import os
from contextlib import aclosing

import pytest

from studio.providers import storage
from studio.providers.gcp.gcs import GCSClient, GCSDenied, GCSError, GCSNotFound, GCSObject
from studio.providers.storage import LocalDirectory, open_store

SECRET = "outside the run directory"


@pytest.fixture
def layout(tmp_path):
    """A results root with one run directory and a file beside it."""
    root = tmp_path / "results"
    run = root / "run-1"
    (run / "jobs/run-1/trial-a/agent").mkdir(parents=True)
    (run / "jobs/run-1/result.json").write_text('{"ok": true}')
    (run / "jobs/run-1/trial-a/trial.log").write_text("hello")
    (run / "jobs/run-1/trial-a/agent/events.jsonl").write_text("{}\n{}\n")
    (root / "other-run").mkdir()
    (root / "other-run/secret.txt").write_text(SECRET)
    (tmp_path / "secret.txt").write_text(SECRET)
    return tmp_path, LocalDirectory(f"file://{root}"), f"file://{run}/"


async def test_read_text_reads_the_file_under_the_source_directory(layout):
    _, store, source = layout

    assert await store.read_text(source, "jobs/run-1/trial-a/trial.log") == "hello"


async def test_read_chunks_streams_the_file(layout):
    _, store, source = layout

    async with aclosing(store.read_chunks(source, "jobs/run-1/result.json")) as chunks:
        assert b"".join([chunk async for chunk in chunks]) == b'{"ok": true}'


async def test_list_objects_matches_a_name_prefix_like_gcs(layout):
    _, store, source = layout

    assert await store.list_objects(source, "jobs/run-1/trial-a/") == [
        GCSObject(name="jobs/run-1/trial-a/agent/events.jsonl", size=6),
        GCSObject(name="jobs/run-1/trial-a/trial.log", size=5),
    ]
    # Not a directory boundary: a prefix of a file name matches too, as span names use it.
    assert [item.name for item in await store.list_objects(source, "jobs/run-1/res")] == [
        "jobs/run-1/result.json"
    ]


async def test_a_missing_file_is_not_found_and_a_missing_directory_lists_empty(layout):
    _, store, source = layout

    with pytest.raises(GCSNotFound):
        await store.read_text(source, "jobs/run-1/missing.log")
    with pytest.raises(GCSNotFound):
        _ = [chunk async for chunk in store.read_chunks(source, "jobs/run-1/missing.log")]
    with pytest.raises(GCSNotFound):
        await store.read_text(source, "jobs/run-1/trial-a")
    assert await store.list_objects(source, "jobs/run-2/") == []
    assert await store.list_objects(f"file://{layout[0]}/results/run-9/", "") == []


@pytest.mark.parametrize(
    "name",
    [
        "../other-run/secret.txt",
        "jobs/../../../secret.txt",
        "/etc/hostname",
    ],
)
async def test_a_name_out_of_the_source_directory_is_denied(layout, name):
    _, store, source = layout

    with pytest.raises(GCSDenied) as raised:
        await store.read_text(source, name)
    assert not isinstance(raised.value, GCSNotFound)
    with pytest.raises(GCSDenied):
        _ = [chunk async for chunk in store.read_chunks(source, name)]


async def test_a_listing_out_of_the_source_directory_is_denied(layout):
    _, store, source = layout

    with pytest.raises(GCSDenied):
        await store.list_objects(source, "../other-run/")


async def test_a_symlink_out_of_the_source_directory_is_denied_and_not_listed(layout):
    tmp_path, store, source = layout
    trial = tmp_path / "results/run-1/jobs/run-1/trial-a"
    (trial / "leak.txt").symlink_to(tmp_path / "secret.txt")
    (trial / "leaked-dir").symlink_to(tmp_path / "results/other-run")

    with pytest.raises(GCSDenied):
        await store.read_text(source, "jobs/run-1/trial-a/leak.txt")
    with pytest.raises(GCSDenied):
        await store.read_text(source, "jobs/run-1/trial-a/leaked-dir/secret.txt")
    names = [item.name for item in await store.list_objects(source, "jobs/run-1/trial-a/")]
    assert names == ["jobs/run-1/trial-a/agent/events.jsonl", "jobs/run-1/trial-a/trial.log"]


async def test_a_symlink_that_stays_inside_is_read(layout):
    tmp_path, store, source = layout
    trial = tmp_path / "results/run-1/jobs/run-1/trial-a"
    (trial / "alias.log").symlink_to(trial / "trial.log")

    assert await store.read_text(source, "jobs/run-1/trial-a/alias.log") == "hello"


@pytest.mark.parametrize(
    "source_uri",
    [
        "gs://example-agent-studio-runs-dev/runs/run-1/",
        "file://relative/run-1/",
        "/absolute/without/scheme/",
    ],
)
async def test_a_source_uri_that_is_not_a_local_address_is_denied(layout, source_uri):
    _, store, _ = layout

    with pytest.raises(GCSDenied):
        await store.read_text(source_uri, "jobs/run-1/result.json")
    with pytest.raises(GCSDenied):
        await store.list_objects(source_uri, "")


async def test_a_source_uri_outside_the_configured_directory_is_denied(layout):
    tmp_path, store, _ = layout

    with pytest.raises(GCSDenied) as raised:
        await store.read_text(f"file://{tmp_path}/", "secret.txt")
    assert not isinstance(raised.value, GCSNotFound)
    with pytest.raises(GCSDenied):
        await store.read_text(f"file://{tmp_path}/results/../", "secret.txt")
    with pytest.raises(GCSDenied):
        await store.list_objects(f"file://{tmp_path}/", "")


async def test_a_source_uri_reached_through_a_symlink_out_of_the_root_is_denied(layout):
    tmp_path, store, _ = layout
    (tmp_path / "results/escape").symlink_to(tmp_path)

    with pytest.raises(GCSDenied):
        await store.read_text(f"file://{tmp_path}/results/escape/", "secret.txt")


async def test_an_unreadable_file_is_a_storage_error_not_an_absence(layout):
    tmp_path, store, source = layout
    log = tmp_path / "results/run-1/jobs/run-1/trial-a/trial.log"
    log.chmod(0)
    try:
        if log.exists() and _readable(log):
            pytest.skip("running as a user that reads any file")
        with pytest.raises(GCSError) as raised:
            await store.read_text(source, "jobs/run-1/trial-a/trial.log")
        assert not isinstance(raised.value, GCSNotFound | GCSDenied)
    finally:
        log.chmod(0o644)


def _readable(path) -> bool:
    try:
        path.read_bytes()
    except PermissionError:
        return False
    return True


async def test_the_store_follows_the_scheme_of_the_setting(tmp_path):
    assert isinstance(open_store(f"file://{tmp_path}", ""), LocalDirectory)
    for uri in ("gs://example-agent-studio-runs-dev/runs", "gcs://example-agent-traces/spans"):
        async with open_store(uri, "example-bucket") as store:
            assert isinstance(store, GCSClient)


@pytest.mark.parametrize("trial", ["a\x00b", "a" * 300])
async def test_a_name_no_file_can_have_is_not_found(layout, trial):
    """`Trial` takes a NUL byte and up to 300 characters; GCS answers both as no object."""
    _, store, source = layout

    with pytest.raises(GCSNotFound):
        await store.read_text(source, f"jobs/run-1/{trial}/agent/acp-summary.json")
    with pytest.raises(GCSNotFound):
        _ = [chunk async for chunk in store.read_chunks(source, f"jobs/run-1/{trial}/x")]
    assert await store.list_objects(source, f"jobs/run-1/{trial}/") == []


async def test_a_directory_read_as_a_file_is_not_found(layout):
    _, store, source = layout

    with pytest.raises(GCSNotFound):
        _ = [chunk async for chunk in store.read_chunks(source, "jobs/run-1/trial-a")]


async def test_a_flat_prefix_lists_only_the_matching_entries(tmp_path):
    """Span files sit flat under the span directory and are found by trace id."""
    (tmp_path / "abc-0001.jsonl").write_text("1")
    (tmp_path / "abc-0002.jsonl").write_text("22")
    (tmp_path / "abd-0001.jsonl").write_text("3")
    (tmp_path / "abc-dir").mkdir()
    (tmp_path / "abc-dir/inner.jsonl").write_text("4444")
    store = LocalDirectory(f"file://{tmp_path}")

    assert await store.list_objects(f"file://{tmp_path}", "abc") == [
        GCSObject(name="abc-0001.jsonl", size=1),
        GCSObject(name="abc-0002.jsonl", size=2),
        GCSObject(name="abc-dir/inner.jsonl", size=4),
    ]


async def test_a_named_pipe_is_not_found_instead_of_holding_the_read(layout):
    tmp_path, store, source = layout
    os.mkfifo(tmp_path / "results/run-1/jobs/run-1/job.log")

    with pytest.raises(GCSNotFound):
        await asyncio.wait_for(store.read_text(source, "jobs/run-1/job.log"), timeout=5)


async def test_a_listing_keeps_the_readable_files_beside_a_locked_directory(layout):
    tmp_path, store, source = layout
    locked = tmp_path / "results/run-1/jobs/run-1/trial-a/locked"
    locked.mkdir()
    (locked / "hidden.txt").write_text("x")
    locked.chmod(0)
    try:
        names = [item.name for item in await store.list_objects(source, "jobs/run-1/trial-a/")]
    finally:
        locked.chmod(0o755)

    assert "jobs/run-1/trial-a/trial.log" in names


@pytest.mark.parametrize("swap", ["file", "directory"])
async def test_a_link_swapped_in_after_the_check_is_refused_when_opened(layout, monkeypatch, swap):
    """A writer may replace a checked path with a link before the open; the open re-checks."""
    tmp_path, store, source = layout
    trial = tmp_path / "results/run-1/jobs/run-1/trial-a"
    if swap == "file":
        (trial / "swapped.txt").symlink_to(tmp_path / "secret.txt")
        name = "jobs/run-1/trial-a/swapped.txt"
    else:
        (trial / "swapped").symlink_to(tmp_path / "results/other-run")
        name = "jobs/run-1/trial-a/swapped/secret.txt"
    # Stand in for a check that ran before the swap: it passes the path through unresolved.
    monkeypatch.setattr(storage, "_inside", lambda _directory, path: path)

    with pytest.raises(GCSDenied):
        await store.read_text(source, name)
    with pytest.raises(GCSDenied):
        _ = [chunk async for chunk in store.read_chunks(source, name)]


async def test_a_malformed_root_refuses_reads_instead_of_failing_to_start():
    store = open_store("file://relative/spans", "")

    with pytest.raises(GCSDenied):
        await store.list_objects("file://relative/spans", "abc")
