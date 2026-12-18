"""Where run artifacts and spans are read from: a GCS bucket or a local directory.

The deployment picks the store per setting by the URI scheme, so results and spans can
live in different stores.
"""

import asyncio
import errno
import logging
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import BinaryIO, Protocol

from studio.providers.gcp.gcs import GCSClient, GCSDenied, GCSError, GCSNotFound, GCSObject

logger = logging.getLogger(__name__)

LOCAL_SCHEME = "file://"
CHUNK_SIZE = 64 * 1024


class ObjectStore(Protocol):
    """Read-only access to the objects under one configured location.

    `source_uri` names a directory inside that location and `name` a path below it.
    Both stores raise the same errors: `GCSNotFound` when the object is missing,
    `GCSDenied` when the address falls outside the configured location, and `GCSError`
    when the store cannot be read.
    """

    async def read_text(self, source_uri: str, name: str) -> str: ...

    def read_chunks(self, source_uri: str, name: str) -> AsyncIterator[bytes]: ...

    async def list_objects(self, source_uri: str, name: str = "") -> list[GCSObject]: ...

    async def aclose(self) -> None: ...


def is_local(uri: str) -> bool:
    """Whether a storage setting names a local directory rather than a GCS location."""
    return uri.startswith(LOCAL_SCHEME)


def open_store(uri: str, bucket: str) -> "GCSClient | LocalDirectory":
    """The store a `HARBOR_RESULTS_URI` or `AGENT_TRACE_URI` value points at.

    A `file://` value reads that directory; any other value reads `bucket` on GCS.
    """
    if is_local(uri):
        return LocalDirectory(uri)
    return GCSClient(bucket)


class LocalDirectory:
    """Read-only access to the files under one directory, laid out like a GCS prefix.

    It never looks for Google credentials. Reads are confined twice: `source_uri` must lie
    inside the configured root, and the file read must lie inside `source_uri` after `..`,
    absolute names and symbolic links are resolved. Names come from requests, so without
    both checks a crafted name would read another run's artifacts or the server's files.
    """

    def __init__(self, root_uri: str) -> None:
        # A malformed value refuses every read instead of stopping the server from starting.
        try:
            self._root: Path | None = Path(os.path.realpath(_local_path(root_uri, ValueError)))
        except ValueError:
            logger.error("not a file:// uri with an absolute path, reading nothing: %s", root_uri)
            self._root = None

    async def __aenter__(self) -> "LocalDirectory":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        return None

    async def read_text(self, source_uri: str, name: str) -> str:
        data = await asyncio.to_thread(self._read_bytes, source_uri, name)
        return data.decode("utf-8", errors="replace")

    async def read_chunks(self, source_uri: str, name: str) -> AsyncIterator[bytes]:
        handle = await asyncio.to_thread(self._open, source_uri, name)
        path = Path(name)
        try:
            while chunk := await asyncio.to_thread(_read_chunk, handle, path):
                yield chunk
        finally:
            handle.close()

    async def list_objects(self, source_uri: str, name: str = "") -> list[GCSObject]:
        """Files whose path under `source_uri` starts with `name`, as GCS lists a prefix.

        A missing directory lists as empty, like a GCS prefix with no objects.
        """
        return await asyncio.to_thread(self._list, source_uri, name)

    # Path resolution touches the disk, so these run off the event loop.
    def _read_bytes(self, source_uri: str, name: str) -> bytes:
        directory, path = self._file(source_uri, name)
        return _read_bytes(path, directory)

    def _open(self, source_uri: str, name: str) -> BinaryIO:
        directory, path = self._file(source_uri, name)
        return _open(path, directory)

    def _list(self, source_uri: str, name: str) -> list[GCSObject]:
        directory = self._directory(source_uri)
        parent_name, _, _ = name.rpartition("/")
        try:
            parent = _inside(directory, directory / parent_name)
        except GCSNotFound:
            return []
        return _list(directory, parent, name)

    def _directory(self, source_uri: str) -> Path:
        if self._root is None:
            raise GCSDenied(f"no usable local directory is configured for {source_uri}")
        try:
            directory = Path(os.path.realpath(_local_path(source_uri, GCSDenied)))
        except ValueError as exc:
            raise GCSDenied(f"not a usable path: {source_uri!r}") from exc
        if not directory.is_relative_to(self._root):
            raise GCSDenied(f"{source_uri} is outside the results directory")
        return directory

    def _file(self, source_uri: str, name: str) -> tuple[Path, Path]:
        directory = self._directory(source_uri)
        return directory, _inside(directory, directory / name)


def _local_path(uri: str, error: type[Exception]) -> str:
    path = uri.removeprefix(LOCAL_SCHEME)
    if not is_local(uri) or not path.startswith("/"):
        raise error(f"not a file:// uri with an absolute path: {uri}")
    return path


def _inside(directory: Path, path: Path) -> Path:
    try:
        resolved = Path(os.path.realpath(path))
    except ValueError as exc:
        # A name with a NUL byte names no file, as GCS has no object by that name.
        raise GCSNotFound(repr(str(path))) from exc
    if not resolved.is_relative_to(directory):
        raise GCSDenied(f"{path} is outside {directory}")
    return resolved


def _missing(exc: OSError) -> bool:
    return isinstance(exc, FileNotFoundError | IsADirectoryError | NotADirectoryError) or (
        exc.errno in (errno.ENAMETOOLONG, errno.ENXIO)
    )


def _open(path: Path, directory: Path) -> BinaryIO:
    """Open a regular file that is still inside `directory` once open.

    The path was checked before this call, so a writer could have swapped a part of it for
    a link since. The opened file is checked again where the system can tell its real path.
    Non-blocking, so a named pipe left in the directory does not hold the read forever.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if _missing(exc):
            raise GCSNotFound(str(path)) from exc
        if exc.errno == errno.ELOOP:
            raise GCSDenied(f"{path} became a symbolic link") from exc
        raise GCSError(f"cannot read {path}: {exc}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise GCSNotFound(f"{path} is not a file")
        opened = _opened_path(fd)
        if opened is not None and not opened.is_relative_to(directory):
            raise GCSDenied(f"{path} resolved outside {directory} when opened")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _opened_path(fd: int) -> Path | None:
    link = Path(f"/proc/self/fd/{fd}")
    try:
        return Path(os.readlink(link))
    except OSError:
        return None


def _read_bytes(path: Path, directory: Path) -> bytes:
    with _open(path, directory) as handle:
        try:
            return handle.read()
        except OSError as exc:
            if _missing(exc):
                raise GCSNotFound(str(path)) from exc
            raise GCSError(f"cannot read {path}: {exc}") from exc


def _read_chunk(handle: BinaryIO, path: Path) -> bytes:
    try:
        return handle.read(CHUNK_SIZE)
    except OSError as exc:
        if _missing(exc):
            raise GCSNotFound(str(path)) from exc
        raise GCSError(f"cannot read {path}: {exc}") from exc


def _list(directory: Path, parent: Path, name: str) -> list[GCSObject]:
    """Look only at the entries of `parent` that match, then everything below those.

    Span files sit flat in one directory that grows with every run, so a full walk per
    trace would cost more as history grows.
    """
    _, _, base = name.rpartition("/")
    found: list[GCSObject] = []
    try:
        with os.scandir(parent) as entries:
            matched = [entry for entry in entries if entry.name.startswith(base)]
        for entry in matched:
            if entry.is_dir(follow_symlinks=False):
                for current, _dirs, files in os.walk(entry.path, onerror=_skip):
                    for file in files:
                        _add(found, directory, Path(current) / file, name)
            else:
                _add(found, directory, Path(entry.path), name)
    except OSError as exc:
        if _missing(exc):
            return []
        raise GCSError(f"cannot list {parent}: {exc}") from exc
    return sorted(found, key=lambda item: item.name)


def _add(found: list[GCSObject], directory: Path, path: Path, name: str) -> None:
    relative = path.relative_to(directory).as_posix()
    if not relative.startswith(name):
        return
    resolved = Path(os.path.realpath(path))
    if not resolved.is_relative_to(directory) or not resolved.is_file():
        return
    try:
        size = resolved.stat().st_size
    except FileNotFoundError:
        return
    found.append(GCSObject(name=relative, size=size))


def _skip(exc: OSError) -> None:
    # A subdirectory removed mid-walk, or one the server may not open, leaves the readable
    # files listed rather than failing the whole listing.
    if not isinstance(exc, FileNotFoundError):
        logger.warning("skipping a directory that cannot be listed: %s", exc)
