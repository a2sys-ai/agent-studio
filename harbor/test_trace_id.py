#!/usr/bin/env python3
"""Offline regression tests for the function that derives each trial's trace id.

The adapter, the plugin and the screen each compute it independently, so it must be
deterministic. The tracer parses it with `int(trace_id, 16)` as a 16-byte OTLP id.

Run: python3 harbor/test_trace_id.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from trace_id import session_id  # noqa: E402

# Shapes of `_new_run_id` in backend `services/runs.py` and harbor's `generate_trial_name`.
RUN = "run-20260817-041233-9a75a8"
TRIAL = "fix-git__aBcDeFg"

HEX = "0123456789abcdef"


def main() -> int:
    failures: list[str] = []

    value = session_id(RUN, TRIAL)

    # Length alone would let uppercase or dashes pass.
    if len(value) != 32:
        failures.append(f"32자가 아님: {len(value)}자 {value!r}")
    if not all(char in HEX for char in value):
        failures.append(f"hex 아닌 글자가 있음: {value!r}")
    try:
        int(value, 16)
    except ValueError as exc:
        failures.append(f"int(value, 16) 이 실패함: {exc}")

    # Catches randomness, though not per-process seeds.
    if session_id(RUN, TRIAL) != value:
        failures.append("같은 입력에 다른 값이 나옴")

    if session_id(RUN, "hello-world__zYxWvUt") == value:
        failures.append("다른 trial 이 같은 값을 냄")

    if session_id("run-20260817-120000-000000", TRIAL) == value:
        failures.append("다른 실행이 같은 값을 냄")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 32자 hex, 결정론, trial 분리, 실행 분리")
    return 0


if __name__ == "__main__":
    sys.exit(main())
