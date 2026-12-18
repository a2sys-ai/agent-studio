"""Move the raw messages a harness exchanged with the model out of the trial `result.json`.

terminus-2's `store_all_messages` puts the whole conversation in the metadata harbor writes into
`result.json`, bloating its readers and the runner's memory. At AGENT_END, before harbor writes
that file, the messages move to a file under `agent/`, which fork reads.

Never raises: on failure the messages stay, since a large `result.json` beats lost messages.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Uploaded with the trial directory.
FILE_NAME = "agent/messages.json"
KEY = "all_messages"


def move_out(trial_dir: Path, metadata: dict[str, Any] | None) -> str:
    """Write the messages in `metadata` to a file and remove them from `metadata`. Returns an
    empty string on success or when there are no messages, and the reason on failure."""
    if not metadata or KEY not in metadata:
        return ""
    path = trial_dir / FILE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(metadata[KEY], ensure_ascii=False))
    except (OSError, TypeError, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    del metadata[KEY]
    return ""
