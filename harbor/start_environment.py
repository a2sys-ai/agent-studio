"""Record the start environment a trial ran in, as one file in the trial directory.

A fork reopens it; harbor records only the task image tag, and harness versions vary by runtime.

- `environments`: the task image and digest actually pulled, per environment (session_id).
- `agent`: the harness version, as `kind` and `ref`. A fork with a newer harness replaces only this.

Several writers merge per key. All trials share one event loop with no await between read and
write, so writes never interleave. Never raises: the trial must run even if recording fails.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Uploaded with the trial directory; read by `parse_start_environment` in backend `results.py`.
FILE_NAME = "start-environment.json"

RUNNER_IMAGE_ENV = "HARBOR_RUNNER_IMAGE"

# Set from `Runtime.agent_ref_kind` in backend `services/runs.py`.
AGENT_REF_KIND_ENV = "HARBOR_AGENT_REF_KIND"
# Written at install time by `record_commit` in `agents/agent_repo.py`.
COMMIT = "commit"
# harbor skips its version check when given a version, so `agents/installed_version.py` adds it.
PACKAGE = "package"
RUNNER_IMAGE = "runner_image"

# Merged per environment, since agent and verifier write to the same trial directory.
ENVIRONMENTS = "environments"
AGENT = "agent"


def update(trial_dir: Path, values: dict[str, Any]) -> str:
    """Merge `values` into the record file. Returns an empty string on success, the reason on
    failure. `ENVIRONMENTS` is merged one level deeper; other keys are overwritten."""
    path = Path(trial_dir) / FILE_NAME
    try:
        current = json.loads(path.read_text()) if path.exists() else {}
        for key, value in values.items():
            if key == ENVIRONMENTS:
                current.setdefault(ENVIRONMENTS, {}).update(value)
            else:
                current[key] = value
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_name(f".{FILE_NAME}.tmp")
        staging.write_text(json.dumps(current, indent=2, ensure_ascii=False))
        os.replace(staging, path)
        return ""
    except Exception as exc:  # noqa: BLE001 - no failure here may stop the trial
        return f"{type(exc).__name__}: {exc}"


def digest_of(image_id: str) -> str | None:
    """Extract the manifest digest from a container status imageID, or None.

    Only `<repository>@sha256:<hex>`: a bare `sha256:<hex>` may be an unpullable config id.
    """
    _, sep, digest = image_id.rpartition("@")
    if sep and digest.startswith("sha256:") and len(digest) == len("sha256:") + 64:
        return digest
    return None


def agent_entry(kind: str, ref: str | None, reason: str | None) -> dict[str, Any]:
    """One `agent` layer entry, with the reason when `ref` is empty."""
    return {"kind": kind, "ref": ref, "reason": None if ref else reason}


def record_agent(trial_dir: Path, agent_version: str | None) -> str:
    """Record a non-commit harness version when the agent starts; returns the reason on failure.

    Writes nothing when the Job gave no kind (a run that did not go through studio).
    """
    kind = os.environ.get(AGENT_REF_KIND_ENV, "")
    if kind == PACKAGE:
        entry = agent_entry(PACKAGE, agent_version, "harbor 가 설치된 판을 확인하지 못했다")
    elif kind == RUNNER_IMAGE:
        image = os.environ.get(RUNNER_IMAGE_ENV) or None
        entry = agent_entry(RUNNER_IMAGE, image, f"Job 이 {RUNNER_IMAGE_ENV} 를 주지 않았다")
    else:
        return ""
    return update(trial_dir, {AGENT: entry})
