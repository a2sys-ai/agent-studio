"""Replay entry point run by mini-swe-agent's own python inside the container.

It imports `minisweagent`, so the host never imports it. Commands run with the original
environment class, so shell, stderr merging and timeout kills match the original run.

Input JSON fields:

- `environment_type`, `environment`: the environment class path and settings from the original
  record's `info.config`.
- `command`: the command to run.

The environment's result dict goes to the path in the second argument, with `submitted` true when
the output would have finished the original run.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

from minisweagent.exceptions import Submitted


def _class(path: str) -> Any:
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


def main(payload_path: str, output_path: str) -> None:
    payload = json.loads(Path(payload_path).read_text())
    base = _class(payload["environment_type"])

    class Replayed(base):  # type: ignore[misc, valid-type]
        def _check_finished(self, output: dict) -> None:
            # Finishing is the agent loop's call; replay compares output and only notes it.
            try:
                super()._check_finished(output)
            except Submitted:
                output["submitted"] = True

    output = Replayed(**payload["environment"]).execute({"command": payload["command"]})
    Path(output_path).write_text(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
