"""Regression tests for upload paths, overwrites, concurrency and cancellation. No network calls."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plugins import gcs_upload  # noqa: E402
from plugins.gcs_upload import GcsUploader, main  # noqa: E402


class UploadTest(unittest.IsolatedAsyncioTestCase):
    async def test_paths_contents_and_create_only_spans(self):
        uploaded = []
        client = Mock()

        def bucket(name):
            def blob(key):
                def send(filename, **kwargs):
                    uploaded.append((name, key, Path(filename).read_bytes(), kwargs))

                return Mock(upload_from_filename=send)

            return Mock(blob=blob)

        client.bucket.side_effect = bucket
        upload = GcsUploader(client=client, create_only_prefix="gs://traces/spans")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            trial = root / "trial-a"
            (trial / "agent").mkdir(parents=True)
            (trial / "agent" / "log.txt").write_text("agent log")
            (trial / "result.json").write_text("result")
            progress = root / "progress.json"
            progress.write_text("first")
            await upload(trial, "gs://results/runs/run-x/jobs/run-x/")
            await upload(progress, "gs://results/runs/run-x/jobs/run-x/")
            progress.write_text("final")
            await upload(progress, "gs://results/runs/run-x/jobs/run-x/")
            span = root / "trace.jsonl"
            span.write_text("span")
            await upload(span, "gs://traces/spans/")
        self.assertEqual(len(uploaded), 5)
        self.assertIn(
            (
                "results",
                "runs/run-x/jobs/run-x/trial-a/agent/log.txt",
                b"agent log",
                {"if_generation_match": None},
            ),
            uploaded,
        )
        self.assertEqual(uploaded[-2][2], b"final")
        self.assertEqual(
            uploaded[-1], ("traces", "spans/trace.jsonl", b"span", {"if_generation_match": 0})
        )
        self.assertFalse(client.get_bucket.called)
        self.assertFalse(client.list_blobs.called)

    async def test_lazy_sdk_client_is_created_once_and_reused(self):
        from google.cloud import storage

        client = Mock()
        upload = GcsUploader()
        with (
            TemporaryDirectory() as tmp,
            patch.object(storage, "Client", return_value=client) as create,
        ):
            path = Path(tmp) / "progress.json"
            path.write_text("{}")
            await upload(path, "gs://results/jobs/")
            await upload(path, "gs://results/jobs/")
        create.assert_called_once_with()
        self.assertIs(upload._client, client)
        self.assertEqual(
            client.bucket.return_value.blob.return_value.upload_from_filename.call_count, 2
        )

    async def test_blank_target_does_not_create_client_and_invalid_target_fails(self):
        upload = GcsUploader()
        await upload(Path("missing"), "")
        self.assertIsNone(upload._client)
        with self.assertRaises(ValueError):
            await upload(Path("missing"), "https://example.com")
        self.assertIsNone(upload._client)

    async def test_cancellation_waits_for_bounded_inflight_uploads(self):
        lock = threading.Lock()
        entered = threading.Event()
        release = threading.Event()
        active = 0
        maximum = 0
        completed = 0

        def send(filename, **kwargs):
            nonlocal active, maximum, completed
            with lock:
                active += 1
                maximum = max(maximum, active)
                if active == 4:
                    entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release uploads")
            Path(filename).read_bytes()
            with lock:
                active -= 1
                completed += 1

        client = Mock()
        client.bucket.return_value.blob.return_value.upload_from_filename.side_effect = send
        upload = GcsUploader(client=client)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(8):
                (root / f"{index}.txt").write_text("body")
            task = asyncio.create_task(upload(root, "gs://results/jobs/"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(maximum, 4)
        self.assertEqual(completed, 8)

    async def test_upload_failure_reaches_retry_owner(self):
        client = Mock()
        original = RuntimeError("upload failed")
        client.bucket.return_value.blob.return_value.upload_from_filename.side_effect = original
        upload = GcsUploader(client=client)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            path.write_text("result")
            with self.assertRaises(RuntimeError) as caught:
                await upload(path, "gs://results/jobs/")
        self.assertIs(caught.exception, original)


TRACE = "0f3c9a6e2b7d4e1fa5c8b9d0e1f2a3b4"


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


class LocalDirectoryTest(unittest.IsolatedAsyncioTestCase):
    """`file://` targets: the layout, create-only spans, modes, and what a reader sees mid-write."""

    def setUp(self):
        # A runner whose umask keeps others out must still leave files the server can read.
        self._umask = os.umask(0o077)
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.results = self.root / "results" / "run-x"
        self.spans = self.root / "spans"
        self.upload = GcsUploader(create_only_prefix=f"file://{self.spans}")

    def tearDown(self):
        os.umask(self._umask)
        self._tmp.cleanup()

    def _job(self) -> tuple[Path, Path]:
        job = self.root / "workspace" / "jobs" / "run-x"
        trial = job / "trial-a"
        (trial / "agent").mkdir(parents=True)
        (trial / "agent" / "log.txt").write_text("agent log")
        (trial / "result.json").write_text("result")
        progress = job / "progress.json"
        progress.write_text("first")
        return progress, trial

    async def test_results_land_under_jobs_run_id_and_are_replaced(self):
        progress, trial = self._job()
        target = f"file://{self.results}/jobs/run-x/"
        await self.upload(progress, target)
        await self.upload(trial, target)
        progress.write_text("final")
        await self.upload(progress, target)
        written = self.results / "jobs" / "run-x"
        self.assertEqual((written / "progress.json").read_text(), "final")
        self.assertEqual((written / "trial-a" / "agent" / "log.txt").read_text(), "agent log")
        self.assertEqual((written / "trial-a" / "result.json").read_text(), "result")
        self.assertEqual(
            sorted(p.relative_to(written).as_posix() for p in written.rglob("*")),
            [
                "progress.json",
                "trial-a",
                "trial-a/agent",
                "trial-a/agent/log.txt",
                "trial-a/result.json",
            ],
        )

    async def test_spans_land_flat_and_never_overwrite(self):
        span = self.root / f"{TRACE}.jsonl"
        span.write_text("first chunk")
        await self.upload(span, f"file://{self.spans}/")
        span.write_text("different body")
        with self.assertRaises(FileExistsError):
            await self.upload(span, f"file://{self.spans}/")
        self.assertEqual((self.spans / f"{TRACE}.jsonl").read_text(), "first chunk")
        self.assertEqual([p.name for p in self.spans.iterdir()], [f"{TRACE}.jsonl"])

    async def test_others_can_read_files_and_enter_directories(self):
        progress, trial = self._job()
        await self.upload(trial, f"file://{self.results}/jobs/run-x/")
        await self.upload(progress, f"file://{self.results}/jobs/run-x/")
        span = self.root / f"{TRACE}.jsonl"
        span.write_text("span")
        await self.upload(span, f"file://{self.spans}/")
        written = [
            *self.results.parent.rglob("*"),
            self.results.parent,
            *self.spans.rglob("*"),
            self.spans,
        ]
        self.assertGreater(len(written), 8)
        for path in written:
            wanted = 0o005 if path.is_dir() else 0o004
            self.assertEqual(_mode(path) & wanted, wanted, f"{path}: {oct(_mode(path))}")

    async def test_a_reader_sees_only_whole_files_under_final_names(self):
        bodies = [json.dumps({"turn": turn, "pad": str(turn) * 400_000}) for turn in range(6)]
        span_bodies = {f"{TRACE}-{i}.jsonl": f"{i}" * 600_000 for i in range(6)}
        staged = self.root / "staged"
        staged.mkdir()
        progress = staged / "progress.json"
        results = self.results / "jobs" / "run-x"
        stop = threading.Event()
        seen: list[str] = []
        problems: list[str] = []

        def read_forever():
            while not stop.is_set():
                if results.is_dir():
                    for path in results.iterdir():
                        if path.name == "progress.json":
                            try:
                                json.loads(path.read_text())
                                seen.append(path.name)
                            except ValueError as exc:
                                problems.append(f"progress.json half written: {exc}")
                if self.spans.is_dir():
                    for path in self.spans.iterdir():
                        if not path.name.startswith(TRACE):
                            continue
                        if path.name not in span_bodies:
                            problems.append(f"{path.name} starts with the trace id")
                        elif path.read_text() != span_bodies[path.name]:
                            problems.append(f"{path.name} half written")
                        else:
                            seen.append(path.name)

        def slow_copy(source, destination):
            # Hold every file half written for a while, so a reader running beside it gets there.
            while chunk := source.read(64 * 1024):
                destination.write(chunk)
                destination.flush()
                time.sleep(0.002)

        reader = threading.Thread(target=read_forever)
        reader.start()
        try:
            with patch("plugins.gcs_upload.shutil.copyfileobj", slow_copy):
                for body, (name, span_body) in zip(bodies, span_bodies.items(), strict=True):
                    progress.write_text(body)
                    await self.upload(progress, f"file://{results}/")
                    span = staged / name
                    span.write_text(span_body)
                    await self.upload(span, f"file://{self.spans}/")
        finally:
            stop.set()
            reader.join()
        self.assertEqual(problems, [])
        self.assertIn("progress.json", seen)
        self.assertTrue(any(name.startswith(TRACE) for name in seen))
        self.assertEqual(json.loads((results / "progress.json").read_text())["turn"], 5)

    async def test_a_failed_or_vanished_file_does_not_stop_the_rest(self):
        jobs = self.root / "jobs" / "run-x"
        jobs.mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt"):
            (jobs / name).write_text(name)
        real_place = gcs_upload.place

        def flaky(source, destination, *, create_only):
            if source.name == "a.txt":
                source.unlink()  # gone between the listing and the copy
            if source.name == "b.txt":
                raise PermissionError("unreadable")
            if source.name == "e.txt":
                # The source is still there; the destination side went missing.
                raise FileNotFoundError("destination directory removed")
            real_place(source, destination, create_only=create_only)

        target = f"file://{self.results}/"
        with patch.object(gcs_upload, "place", flaky), self.assertRaises(OSError) as caught:
            await self.upload(jobs.parent, target)
        self.assertIsInstance(caught.exception, PermissionError | FileNotFoundError)
        written = self.results / "jobs" / "run-x"
        self.assertEqual(sorted(p.name for p in written.iterdir()), ["c.txt", "d.txt"])

    async def test_a_missing_destination_does_not_stop_the_rest(self):
        jobs = self.root / "jobs" / "run-x"
        jobs.mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt"):
            (jobs / name).write_text(name)
        real_place = gcs_upload.place
        failed = []

        def first_fails(source, destination, *, create_only):
            # The first file visited, whichever it is, fails while its source is still there.
            if not failed:
                failed.append(source.name)
                raise FileNotFoundError("destination directory removed")
            real_place(source, destination, create_only=create_only)

        with patch.object(gcs_upload, "place", first_fails), self.assertRaises(FileNotFoundError):
            await self.upload(jobs.parent, f"file://{self.results}/")
        written = sorted(p.name for p in (self.results / "jobs" / "run-x").iterdir())
        self.assertEqual(written, sorted({"a.txt", "b.txt", "c.txt"} - set(failed)))

    async def test_a_relative_or_host_file_uri_is_refused(self):
        path = self.root / "progress.json"
        path.write_text("{}")
        for target in ("file://relative/jobs/", "file:relative"):
            with self.assertRaises(ValueError):
                await self.upload(path, target)

    def test_command_line_checks_and_uploads(self):
        progress, _ = self._job()
        self.assertEqual(main(["check", f"file://{self.results}"]), 0)
        self.assertEqual(_mode(self.results) & 0o005, 0o005)
        self.assertEqual(list(self.results.iterdir()), [])
        blocker = self.root / "blocker"
        blocker.write_text("")
        self.assertEqual(main(["check", f"file://{blocker}/results"]), 1)
        self.assertEqual(main(["upload", str(progress.parent), f"file://{self.results}/"]), 0)
        self.assertEqual((self.results / "run-x" / "progress.json").read_text(), "first")
        self.assertEqual(main(["upload", str(progress.parent), "file://relative/"]), 1)
        self.assertEqual(main(["unknown"]), 2)

    def test_term_during_a_local_write_leaves_no_staged_file(self):
        jobs = self.root / "jobs"
        (jobs / "run-x").mkdir(parents=True)
        for index in range(20):
            (jobs / "run-x" / f"{index}.txt").write_bytes(b"x" * (1024 * 1024))
        harbor_dir = Path(__file__).resolve().parent.parent
        # The copy sleeps per chunk so TERM lands mid-file, as it does for a large JOBS_DIR.
        script = (
            "import shutil, sys, time\n"
            "from plugins import gcs_upload\n"
            "def slow(source, destination):\n"
            "    while chunk := source.read(64 * 1024):\n"
            "        destination.write(chunk)\n"
            "        destination.flush()\n"
            "        time.sleep(0.01)\n"
            "gcs_upload.shutil.copyfileobj = slow\n"
            "sys.exit(gcs_upload.main(sys.argv[1:]))\n"
        )
        # entrypoint.sh runs the uploader with TERM ignored; the child starts the same way.
        process = subprocess.Popen(
            [sys.executable, "-c", script, "upload", str(jobs), f"file://{self.results}/"],
            env={**os.environ, "PYTHONPATH": str(harbor_dir)},
            preexec_fn=lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN),
        )
        deadline = time.monotonic() + 30
        while not (
            any(self.results.rglob("*.txt"))
            and any(p.name.endswith(".tmp") for p in self.results.rglob(".*"))
        ):
            self.assertLess(time.monotonic(), deadline, "the write never started")
            time.sleep(0.01)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=30), 143)
        self.assertEqual([p.name for p in self.results.rglob(".*")], [])
        self.assertTrue(any(self.results.rglob("*.txt")))

    def test_check_fails_where_files_cannot_be_linked(self):
        with patch("plugins.gcs_upload.os.link", side_effect=PermissionError("no links here")):
            self.assertEqual(main(["check", f"file://{self.spans}"]), 1)
        self.assertEqual(list(self.spans.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
