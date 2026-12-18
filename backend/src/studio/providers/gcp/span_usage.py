"""Per-trace tokens and cost, summed from raw span objects.

Object names start with the trace id, so only that trace's files are read. `parse_usage` in
`span.py` extracts usage and this file only adds it up. Callers read the result with
`.get(trace, {})`.
"""

import asyncio
import json
import logging
from contextlib import aclosing
from typing import Any

from pydantic import ValidationError

from studio.models.run import add_reported
from studio.providers.gcp.gcs import GCSObject
from studio.providers.gcp.jsonl_trim import trim_lines
from studio.providers.gcp.span import lost_attrs, parse_served_model, parse_usage
from studio.providers.storage import ObjectStore

# Characters kept per string value (`jsonl_trim`); a longer `attrs` is cut and its usage left out.
# Inner JSON trimming is off, since scanning `input`, which the sum never reads, is slow.
STRING_CHARS = 65_536
# Concurrent GCS reads by this reader. Bounded per reader, not per trace, so polling does not
# open one read per trial at once.
READ_CONCURRENCY = 8
# Cap applied when evicting; traces of the current request and those being read are never evicted.
# `forget` frees finalized runs, but another replica may have polled them, hence the cap.
MAX_TRACES = 256

# Summed fields, named as in `TraceUsage`. Tokens and cost stay empty when unreported; call counts
# start at 0, since no tool spans means no tool use, not a missing trace.
_USAGE_FIELDS = ("tokens_input", "tokens_output", "tokens_cached", "tokens_reasoning", "cost_usd")

# Fields summed per serving model. `models` maps model name to these fields. `llm` rows with no
# model collect under the None key (`parse_served_model` in `span.py`).
_MODEL_FIELDS = ("tokens_input", "tokens_output", "tokens_cached", "cost_usd")

# `model_calls` counts `llm` rows per serving model, with or without usage. It stays apart from
# `models`, whose keys `_routed` in `services/runs.py` reads to pick the cost source. `model_order`
# lists (start time, serving model) per `llm` row, unsorted; rows without a start are left out.

logger = logging.getLogger(__name__)


class SpanUsageReader:
    """Reads span objects and keeps a running total per trace.

    Objects are uploaded under unique names and never overwritten, so an object read once is not
    read again. Each call relists and adds only unseen names, so replicas and cleared state reach
    the same sum.
    """

    def __init__(self, gcs: ObjectStore, source_uri: str) -> None:
        self._gcs = gcs
        self._source_uri = source_uri
        self._semaphore = asyncio.Semaphore(READ_CONCURRENCY)
        self._locks: dict[str, asyncio.Lock] = {}
        # Requests holding or waiting on the lock. The two places that clear state skip these.
        self._inflight: dict[str, int] = {}
        self._seen: dict[str, set[str]] = {}
        self._totals: dict[str, dict[str, Any]] = {}

    async def sum_usage(self, trace_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Per-trace token and cost sums plus tool and LLM call counts.

        Tokens, cost and `llm_calls` count `llm` spans; `tool_calls` and `tool_names` count `tool`
        spans. Traces with neither get no key. The response is built from copies taken under each
        trace's lock, so eviction by another request cannot drop a trace from it.
        """
        if not trace_ids:
            return {}
        # One failure cancels the other reads: callers swallow the failure, and unstopped downloads
        # would hold read slots to the end.
        tasks = [asyncio.create_task(self._accumulate(one)) for one in trace_ids]
        try:
            read = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Runs on failed calls too. Otherwise the cap does not hold while GCS is flaky, and
            # traces whose listing failed also leave entries that pile up.
            self._evict(trace_ids)
        return {
            one: totals for one, totals in zip(trace_ids, read, strict=True) if totals is not None
        }

    def forget(self, trace_ids: list[str]) -> None:
        """Drop the totals for these traces once their run is finalized, so seen traces do not stay
        for the life of the process."""
        for one in trace_ids:
            # Skip traces being read or waited on: clearing would lose what earlier polls added,
            # and dropping the lock would let a waiter and a newcomer enter the same entry together.
            if one in self._inflight:
                continue
            self._seen.pop(one, None)
            self._totals.pop(one, None)
            self._locks.pop(one, None)

    async def _accumulate(self, trace_id: str) -> dict[str, Any] | None:
        """Read this trace's unread objects into its total and return a copy taken inside the lock,
        or None without a countable span.

        Locked per trace, since two requests would otherwise add the same objects twice and the
        doubled cost could be finalized.
        """
        self._inflight[trace_id] = self._inflight.get(trace_id, 0) + 1
        try:
            async with self._locks.setdefault(trace_id, asyncio.Lock()):
                await self._accumulate_locked(trace_id)
                totals = self._totals.get(trace_id)
                return None if totals is None else _copied(totals)
        finally:
            if (left := self._inflight[trace_id] - 1) > 0:
                self._inflight[trace_id] = left
            else:
                del self._inflight[trace_id]

    async def _accumulate_locked(self, trace_id: str) -> None:
        # Create the entry before listing. If listing fails and no entry exists, neither
        # `_evict` nor `forget` reaches this trace and the lock above stays for the process life.
        self._seen.setdefault(trace_id, set())
        # Listing shares the semaphore, so starting every trial at once does not flood the client.
        # It is released before the reads below take it.
        async with self._semaphore:
            objects = await self._gcs.list_objects(self._source_uri, trace_id)
        fresh = [item for item in objects if item.name not in self._seen[trace_id]]
        if not fresh:
            return
        # One failure cancels the rest; `asyncio.gather` would leave abandoned downloads holding
        # read slots.
        tasks = [asyncio.create_task(self._read(item, trace_id)) for item in fresh]
        try:
            read = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        # While reading, `_inflight` protects this entry. `forget` and `_evict` both skip that
        # key, so the entry created above is still here.
        seen = self._seen[trace_id]
        for item, totals in zip(fresh, read, strict=True):
            # Mark only fully read objects. Marking a failed one would make the next call skip it,
            # losing that file's spans for good. `asyncio.gather` raises the failure.
            seen.add(item.name)
            if totals is None:
                continue
            into = self._totals.setdefault(trace_id, _empty_totals())
            for field in _USAGE_FIELDS:
                into[field] = add_reported(into[field], totals[field])
            into["tool_calls"] += totals["tool_calls"]
            into["llm_calls"] += totals["llm_calls"]
            for name, count in totals["tool_names"].items():
                into["tool_names"][name] = into["tool_names"].get(name, 0) + count
            _add_models(into["models"], totals["models"])
            for model, count in totals["model_calls"].items():
                into["model_calls"][model] = into["model_calls"].get(model, 0) + count
            into["model_order"].extend(totals["model_order"])

    async def _read(self, item: GCSObject, trace_id: str) -> dict[str, Any] | None:
        """One object's totals, or None if it has no countable span.

        Returns only after reading the whole object. Touching the total mid-read would leave the
        first part added if the read failed, and a retry would count it twice.
        """
        totals: dict[str, Any] | None = None
        async with (
            self._semaphore,
            aclosing(
                trim_lines(
                    self._gcs.read_chunks(self._source_uri, item.name), STRING_CHARS, inner=False
                )
            ) as lines,
        ):
            async for line in lines:
                try:
                    row = json.loads(line.text)
                except json.JSONDecodeError as exc:
                    # One broken row does not discard the whole run's cost. The trace lookup for
                    # the screen does the same (`_read_trace_file` in `services/runs.py`).
                    logger.warning(
                        "skipping malformed span line: trace_id=%s object=%s: %s",
                        trace_id,
                        item.name,
                        exc,
                    )
                    continue
                kind = _counted_kind(row, trace_id)
                if kind is None:
                    continue
                # Create the entry on the first countable row. A trace with only usage-less `llm`
                # rows needs a key too, so its 0 `tool_calls` differs from a run without a trace.
                totals = _empty_totals() if totals is None else totals
                if kind == "tool":
                    totals["tool_calls"] += 1
                    name = str(row.get("name"))
                    totals["tool_names"][name] = totals["tool_names"].get(name, 0) + 1
                    continue
                totals["llm_calls"] += 1
                lost = lost_attrs(row, line.cut)
                # Truncated `attrs` are not parsed, so the model is unknown; count under None.
                served = None if lost else parse_served_model(row)
                totals["model_calls"][served] = totals["model_calls"].get(served, 0) + 1
                if (start := _start_of(row)) is not None:
                    totals["model_order"].append((start, served))
                if lost:
                    # Only head and tail remain over the cap (`jsonl_trim.Cut`), so this row's cost
                    # drops out; logged so a low total is not silent.
                    logger.warning(
                        "span usage lost to an oversized attrs: trace_id=%s object=%s",
                        trace_id,
                        item.name,
                    )
                    continue
                try:
                    usage = parse_usage(row)
                except ValidationError as exc:
                    # The call is already counted; only the cost is dropped. Raising would break
                    # finalization too, since all three callers swallow only `GCSError`.
                    logger.warning(
                        "skipping malformed span usage: trace_id=%s object=%s: %s",
                        trace_id,
                        item.name,
                        exc,
                    )
                    continue
                if usage is None:
                    continue
                for field in _USAGE_FIELDS:
                    totals[field] = add_reported(totals[field], getattr(usage, field))
                _add_models(
                    totals["models"],
                    {served: {field: getattr(usage, field) for field in _MODEL_FIELDS}},
                )
        return totals

    def _evict(self, trace_ids: list[str]) -> None:
        """Over the cap, drop the oldest entries first, by dict insertion order.

        Traces in this request and traces being read stay, so asking the same list again does not
        reread objects.
        """
        requested = set(trace_ids)
        while len(self._seen) > MAX_TRACES:
            victim = next(
                (one for one in self._seen if one not in requested and one not in self._inflight),
                None,
            )
            if victim is None:
                return
            self.forget([victim])


def _empty_totals() -> dict[str, Any]:
    return {
        **dict.fromkeys(_USAGE_FIELDS),
        "tool_calls": 0,
        "llm_calls": 0,
        "tool_names": {},
        "models": {},
        "model_calls": {},
        "model_order": [],
    }


def _add_models(
    into: dict[str | None, dict[str, Any]], more: dict[str | None, dict[str, Any]]
) -> None:
    for model, axes in more.items():
        target = into.setdefault(model, dict.fromkeys(_MODEL_FIELDS))
        for field in _MODEL_FIELDS:
            target[field] = add_reported(target[field], axes[field])


def _copied(totals: dict[str, Any]) -> dict[str, Any]:
    """A copy for the response, including per-tool counts and per-model maps. Handing out the same
    maps would leak the next poll's additions into an earlier response."""
    return {
        **totals,
        "tool_names": dict(totals["tool_names"]),
        "models": {model: dict(axes) for model, axes in totals["models"].items()},
        "model_calls": dict(totals["model_calls"]),
        "model_order": list(totals["model_order"]),
    }


def _start_of(row: dict[str, Any]) -> float | None:
    """The row's start time (epoch seconds), or None if unreadable. Strings are accepted, as in the
    screen's trace lookup (`_seconds` in `span.py`)."""
    try:
        return float(str(row.get("start")))
    except ValueError:
        return None


def _counted_kind(row: Any, trace_id: str) -> str | None:
    """The kind of this row if it is a countable `llm` or `tool` span of this trace, otherwise
    None. The trace id is checked again, since a name prefix cannot rule out other objects."""
    if not isinstance(row, dict) or row.get("type") not in ("llm", "tool"):
        return None
    if row.get("trace_id") not in (None, trace_id):
        return None
    return str(row["type"])
