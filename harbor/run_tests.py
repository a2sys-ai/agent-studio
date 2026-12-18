#!/usr/bin/env python3
"""Run several harbor test scripts while importing litellm only once.

Usage:

    cd backend && uv run --with harbor==0.25.0 python ../harbor/run_tests.py <test script>...

The parent imports litellm, and a forked child runs each script as `python <script>` would, so
module state does not leak between scripts. On macOS each script runs in a fresh python instead,
since a forked child can crash in system libraries (bpo-33725). Every script runs even if one
fails; the exit code is then 1.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys

FORK = sys.platform == "linux"


def _run(path: str) -> int:
    script = os.path.abspath(path)
    if not FORK:
        return subprocess.call([sys.executable, script])  # noqa: S603
    # Otherwise output left in the parent's buffers is printed again when the child exits.
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        sys.argv = [script]
        sys.path[0] = os.path.dirname(script)
        runpy.run_path(script, run_name="__main__")
        # SystemExit ends the child normally, running atexit like `python <script>`.
        sys.exit(0)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def main() -> int:
    if FORK:
        # Imported for the forked children to share; the parent does not use it.
        import litellm  # noqa: F401, PLC0415

    failed = [path for path in sys.argv[1:] if _run(path) != 0]
    for path in failed:
        print(f"FAIL: {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
