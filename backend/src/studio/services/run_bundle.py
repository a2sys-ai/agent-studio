"""Packs a run's artifacts into one ZIP for offline analysis.

The caller passes GCS reads as lazy iterators, and entries are written to an on-disk ZIP one at a
time.
"""

import asyncio
import json
import time
import zipfile
from collections.abc import AsyncIterable, AsyncIterator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import BinaryIO

from studio.core.errors import NotFound
from studio.database.tables import Run
from studio.models.run import SpanNode

MANIFEST_FILE = "manifest.json"
SPANS_FILE = "spans.json"

# Trials one request may include; beyond this, download per task.
MAX_TRIALS = 50


@dataclass(frozen=True)
class TrialBundle:
    """What to include from one trial. `trace_id` None means no session opened, so no spans.

    `files` maps paths relative to the trial directory to raw chunks. Names are not fixed here:
    each trial leaves different files, so the listing is what gets included.

    `omitted` holds paths that were listed but could not be included: non-text objects and failed
    reads. Without it the receiver would read a missing file as one that never existed.
    """

    task: str
    trial: str
    trace_id: str | None
    files: Mapping[str, AsyncIterator[bytes]]
    omitted: Sequence[str]
    spans: AsyncIterator[SpanNode]


async def build_bundle(run: Run, trials: AsyncIterable[TrialBundle], output: BinaryIO) -> None:
    """Write trials, files and spans one at a time, then a manifest of the paths included."""
    with zipfile.ZipFile(output, "w") as archive:
        await _write_run(archive, run, trials, "")


async def build_variant_bundle(
    repeats: Sequence[tuple[Run, AsyncIterable[TrialBundle] | None]], output: BinaryIO
) -> None:
    """Each repeat goes under `repeat-<n>/`, laid out like a single run's ZIP so the same tools read
    it. A repeat without artifacts (None) is listed in the root manifest's `omitted`, so it is not
    read as a repeat with zero trials."""
    omitted = []
    with zipfile.ZipFile(output, "w") as archive:
        for number, (run, trials) in enumerate(repeats, start=1):
            prefix = f"repeat-{number}/"
            if trials is None:
                omitted.append(prefix)
            await _write_run(archive, run, _no_trials() if trials is None else trials, prefix)
        archive.writestr(
            _zip_info(MANIFEST_FILE), json.dumps({"omitted": omitted}, ensure_ascii=False, indent=2)
        )


async def _no_trials() -> AsyncIterator[TrialBundle]:
    return
    yield


async def _write_run(
    archive: zipfile.ZipFile, run: Run, trials: AsyncIterable[TrialBundle], prefix: str
) -> None:
    entries = []
    async for trial in trials:
        files = []
        omitted = list(trial.omitted)
        for path, chunks in trial.files.items():
            async with aclosing(chunks):
                try:
                    # Check for 404 before opening the ZIP entry. An empty file stays as a real
                    # entry.
                    first = await anext(chunks, b"")
                except NotFound:
                    omitted.append(path)
                    continue
                with archive.open(
                    _zip_info(f"{prefix}{trial.trial}/{path}"), "w", force_zip64=True
                ) as member:
                    member.write(first)
                    async for chunk in chunks:
                        member.write(chunk)
            files.append(path)
        # Without a session the file is left out; an empty array would look like zero spans.
        if trial.trace_id is not None:
            with archive.open(
                _zip_info(f"{prefix}{trial.trial}/{SPANS_FILE}"), "w", force_zip64=True
            ) as member:
                member.write(b"[")
                separator = b""
                async with aclosing(trial.spans):
                    async for span in trial.spans:
                        member.write(separator)
                        write = asyncio.create_task(asyncio.to_thread(_write_span, member, span))
                        try:
                            await asyncio.shield(write)
                        finally:
                            # Even when cancelled, do not close the ZIP member before the write
                            # ends.
                            while not write.done():
                                try:
                                    await asyncio.shield(write)
                                except asyncio.CancelledError:
                                    continue
                            write.result()
                        separator = b","
                        del span
                member.write(b"]")
        entries.append(
            {
                "task": trial.task,
                "trial": trial.trial,
                "trace_id": trial.trace_id,
                "files": sorted(files),
                "omitted": sorted(omitted),
            }
        )
    archive.writestr(_zip_info(f"{prefix}{MANIFEST_FILE}"), _manifest(run, entries))


def _zip_info(name: str) -> zipfile.ZipInfo:
    """Set the creation time and compression method on streamed entries too."""
    info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _write_span(member: BinaryIO, span: SpanNode) -> None:
    """Serialize and compress large spans off the event loop."""
    for part in json.JSONEncoder(ensure_ascii=False).iterencode(span.model_dump()):
        member.write(part.encode("utf-8"))


def bundle_name(run: Run, task: str | None) -> str:
    """File name shown to the receiver, starting with values that identify the run."""
    stem = run.run_name or run.run_id
    # task is `<org>/<task>`, so only the last part is used; the first would add a directory.
    return f"{stem}.zip" if task is None else f"{stem}-{task.rsplit('/', 1)[-1]}.zip"


def _manifest(run: Run, trials: list[dict]) -> str:
    return json.dumps(
        {
            "run": {
                "id": str(run.id),
                "run_name": run.run_name,
                "agent": run.agent,
                "agent_git_sha": run.agent_git_sha,
                "model": run.model,
                "benchmark": run.benchmark,
                "subset": run.subset,
                "started_at": run.started_at.isoformat() if run.started_at else None,
            },
            # Directories are named after trials, so this mapping is needed to group them by task.
            "trials": trials,
        },
        ensure_ascii=False,
        indent=2,
    )
