"""Upload progress artifacts, reusing one process, credentials and connections."""

import asyncio
import os
import shutil
import signal
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from timing import measure

LOCAL_SCHEME = "file://"
# The server reads these as another uid, so the bits are set explicitly instead of left to umask.
FILE_MODE = 0o644
DIRECTORY_MODE = 0o755


class GcsUploader:
    def __init__(self, *, client=None, create_only_prefix: str = "") -> None:
        # Created on the first upload thread so the ADC lookup never blocks the event loop.
        self._client = client
        self._create_only_prefix = create_only_prefix.rstrip("/")

    async def __call__(self, path: Path, target: str) -> None:
        if not target:
            return
        with measure("gcs_upload", artifact=path.name):
            task = asyncio.create_task(asyncio.to_thread(self._upload, path, target))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # A thread cannot be cancelled, so wait for the upload before the temporary span
                # file is deleted, without letting its failure hide the cancellation.
                with suppress(Exception):
                    await task
                raise

    def _upload(self, path: Path, target: str) -> None:
        if target.startswith(LOCAL_SCHEME):
            self._write_local(path, target)
            return
        parsed = urlsplit(target)
        if parsed.scheme != "gs" or not parsed.netloc:
            raise ValueError(
                "the destination must be gs://bucket/prefix or file:// and an absolute path"
            )
        if self._client is None:
            from google.cloud import storage

            self._client = storage.Client()
        bucket = self._client.bucket(parsed.netloc)
        prefix = parsed.path.lstrip("/").rstrip("/")
        create_only = target.rstrip("/") == self._create_only_prefix
        files = [file for file in path.rglob("*") if file.is_file()] if path.is_dir() else [path]

        def upload(file: Path) -> None:
            relative = file.relative_to(path.parent).as_posix()
            name = f"{prefix}/{relative}" if prefix else relative
            # bucket()/blob() are local references; no exists/get/list calls, which would need
            # more than the objectCreator role.
            bucket.blob(name).upload_from_filename(
                str(file), if_generation_match=0 if create_only else None
            )

        # Parallel like gcloud, but with a bounded number of runner threads and connections. If
        # one fails, the executor still waits for the rest before the failure propagates.
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(upload, files))

    def _write_local(self, path: Path, target: str) -> None:
        """Write under a `file://` directory with the same names an upload to GCS would get."""
        root = local_directory(target)
        create_only = target.rstrip("/") == self._create_only_prefix
        files = [file for file in path.rglob("*") if file.is_file()] if path.is_dir() else [path]

        # One file at a time in the calling thread, so a SIGTERM raised there (`main`) unwinds
        # through `place` and removes its staged file. A failed file does not stop the rest:
        # on SIGTERM harbor still runs beside this, and the files after it are what is left.
        first_error: Exception | None = None
        for file in files:
            destination = root / file.relative_to(path.parent)
            try:
                make_directories(destination.parent)
                place(file, destination, create_only=create_only)
            except FileNotFoundError as exc:
                # A source renamed or removed since the listing, like a staged progress.json,
                # has nothing left to write; any other missing path is a failure.
                if file.exists():
                    first_error = first_error or exc
            except Exception as exc:
                first_error = first_error or exc
        if first_error is not None:
            raise first_error


def local_directory(uri: str) -> Path:
    """The directory a `file://` uri names. Only an absolute path is accepted."""
    path = uri.removeprefix(LOCAL_SCHEME)
    if not uri.startswith(LOCAL_SCHEME) or not path.startswith("/"):
        raise ValueError(f"not a file:// uri with an absolute path: {uri}")
    return Path(path)


def make_directories(directory: Path) -> None:
    """Create the missing part of `directory`, each new level readable and enterable by others."""
    missing = []
    current = directory
    while not current.is_dir():
        missing.append(current)
        current = current.parent
    for level in reversed(missing):
        try:
            level.mkdir()
        except FileExistsError:
            # Another writer made it and sets its mode.
            continue
        os.chmod(level, DIRECTORY_MODE)


def place(source: Path, destination: Path, *, create_only: bool) -> None:
    """Make `destination` appear only once its whole body and mode are in place.

    The server reads while the runner writes, and looks spans up by names that start with the
    trace id, so the staged file starts with a dot. With `create_only` an existing file is kept
    and `FileExistsError` is raised, like the GCS precondition on the span prefix.
    """
    fd, staged = tempfile.mkstemp(dir=destination.parent, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out, source.open("rb") as body:
            shutil.copyfileobj(body, out)
            os.fchmod(out.fileno(), FILE_MODE)
        if create_only:
            os.link(staged, destination)
        else:
            os.replace(staged, destination)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(staged)


def check_writable(uri: str) -> None:
    """Create the `file://` directory and prove files can be placed in it as `place` does.

    The hard link is tried too: span files appear through one, and some network or FUSE
    volumes refuse links while plain writes succeed.
    """
    directory = local_directory(uri)
    make_directories(directory)
    fd, probe = tempfile.mkstemp(dir=directory, prefix=".write-check-")
    os.close(fd)
    linked = f"{probe}.link"
    try:
        os.link(probe, linked)
        os.unlink(linked)
    finally:
        os.unlink(probe)


def _exit_on_term(signum, frame) -> None:
    raise SystemExit(128 + signum)


def main(argv: list[str]) -> int:
    """Command line for `entrypoint.sh`, which runs before and after harbor.

    `check URI` fails when a `file://` directory cannot be written. `upload SOURCE TARGET` sends
    a file or directory the way the progress plugin does, without the gcloud executable.
    """
    if len(argv) == 2 and argv[0] == "check":
        try:
            check_writable(argv[1])
        except (OSError, ValueError) as exc:
            print(f"cannot write to {argv[1]}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        return 0
    if len(argv) == 3 and argv[0] == "upload":
        # entrypoint.sh ignores TERM while it uploads and this process inherits that. Taking
        # TERM back lets the upload budget's `timeout` stop a local write before its KILL, with
        # no staged file left in a directory the server lists.
        signal.signal(signal.SIGTERM, _exit_on_term)
        try:
            GcsUploader()._upload(Path(argv[1]), argv[2])
        except Exception as exc:
            print(f"upload to {argv[2]} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        return 0
    print("usage: gcs_upload.py check URI | upload SOURCE TARGET", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
