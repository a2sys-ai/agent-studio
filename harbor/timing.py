"""Write runner stage timings to stdout, including the final flush after the job logger closes."""

import asyncio
import json
import os
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from time import perf_counter


def record(stage: str, state: str, **fields: str | float) -> None:
    """Record measurements only, without commands, URLs or exception text. Write errors are
    swallowed so they never affect the run."""
    entry = {
        "event": "runner_timing",
        "timestamp": datetime.now(UTC).isoformat(),
        "run_id": os.environ.get("GCS_RESULT_PREFIX", "").rstrip("/").rpartition("/")[2],
        "stage": stage,
        "state": state,
        **fields,
    }
    # Result upload and the original exception handling must go on even if stdout is closed.
    with suppress(OSError, ValueError):
        print(json.dumps(entry, ensure_ascii=False), flush=True)


@contextmanager
def measure(stage: str, **fields: str | float):
    """Record a matching start and end, telling failure from cancellation, and re-raise."""
    started = perf_counter()
    record(stage, "started", **fields)
    state = "succeeded"
    try:
        yield
    except asyncio.CancelledError:
        state = "cancelled"
        raise
    except BaseException:
        state = "failed"
        raise
    finally:
        record(stage, state, elapsed_sec=perf_counter() - started, **fields)
