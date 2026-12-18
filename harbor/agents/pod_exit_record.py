"""Patch that records how a GKE task pod ended in the trial directory before the pod is deleted.

Exception messages cannot tell OOM from eviction: both leave exit 137, and a single-process OOM
kill leaves exit 1 with the pod Running. Only pod status (`Evicted`, `OOMKilled`, the eviction
message) and, for a Running pod, `oom_kill` in the container's `memory.events` tell them apart.
harbor deletes the pod at trial end, so this wraps `GKEEnvironment.stop`.

Only the agent environment is recorded, as `parse_pod_exit` in backend `results.py` reads only that.
Compose mode (DinD) records only a reason, since the pod stays Running whatever the inner
container did. A recording failure never stops cleanup.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from harbor.environments.gke import GKEEnvironment

# Uploaded with the trial directory, like `start-environment.json`.
FILE_NAME = "pod-exit.json"

_MAIN_CONTAINER = "main"

# On cgroup v2 containerd gives each container its own cgroup namespace, so this is its own.
_MEMORY_EVENTS_COMMAND = "cat /sys/fs/cgroup/memory.events"
_MEMORY_EVENTS_TIMEOUT_SEC = 30

_previous_stop = None


def _container_reason(pod) -> str | None:
    """Termination reason of the main container if it ended. None if running or no status."""
    for status in pod.status.container_statuses or []:
        if status.name == _MAIN_CONTAINER:
            terminated = status.state.terminated if status.state else None
            return terminated.reason if terminated else None
    return None


async def _entry(env) -> dict:
    """This environment's record. Unreadable fields are left empty with a reason."""
    entry: dict = {
        "phase": None,
        "reason": None,
        "container_reason": None,
        "message": None,
        "oom_kills": None,
        "error": None,
    }
    if env._compose_mode:
        entry["error"] = "compose 모드: pod 상태로 안쪽 task 컨테이너의 OOM 을 가를 수 없다"
        return entry
    try:
        pod = await asyncio.to_thread(
            env._api.read_namespaced_pod, name=env.pod_name, namespace=env.namespace
        )
        entry["phase"] = pod.status.phase
        entry["reason"] = pod.status.reason
        entry["message"] = pod.status.message
        entry["container_reason"] = _container_reason(pod)
    except Exception as exc:  # noqa: BLE001 - recording failure must not stop cleanup
        entry["error"] = f"{type(exc).__name__}: {exc}"
        if getattr(exc, "status", None) == 404:
            entry["error"] += (
                ". pod 이 정리 전에 지워진 것이다. 삭제 사유 판정은"
                " docs/architecture/flows/bench/triage.md"
            )
        return entry
    if entry["phase"] == "Running":
        entry["oom_kills"] = await _oom_kills(env)
    return entry


async def _oom_kills(env) -> int | None:
    """Number of processes OOM-killed in the main container's cgroup. None if unreadable, not 0."""
    try:
        result = await env.exec(_MEMORY_EVENTS_COMMAND, timeout_sec=_MEMORY_EVENTS_TIMEOUT_SEC)
    except Exception:  # noqa: BLE001 - recording failure must not stop cleanup
        return None
    if result.return_code != 0:
        return None
    for line in (result.stdout or "").splitlines():
        key, _, value = line.partition(" ")
        if key == "oom_kill" and value.strip().isdigit():
            return int(value)
    return None


def _write(trial_dir: Path, session_id: str, entry: dict) -> str:
    """Write the record file under the session_id key. Returns an empty string on success, else the
    reason. A temp file and rename keep a half-written file from being uploaded."""
    path = Path(trial_dir) / FILE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_name(f".{FILE_NAME}.tmp")
        staging.write_text(json.dumps({session_id: entry}, indent=2, ensure_ascii=False))
        os.replace(staging, path)
        return ""
    except Exception as exc:  # noqa: BLE001 - any failure leads to the same: don't stop cleanup
        return f"{type(exc).__name__}: {exc}"


def _is_agent_environment(env) -> bool:
    """Whether this is the trial's agent environment, whose session_id is `<trial>__env`."""
    return env.session_id == f"{Path(env.trial_paths.trial_dir).name}__env"


async def stop(self, delete: bool) -> None:
    """For the agent environment, record pod status, then delete the pod via the original `stop`."""
    if not _is_agent_environment(self):
        await _previous_stop(self, delete)
        return
    entry = await _entry(self)
    failure = _write(self.trial_paths.trial_dir, self.session_id, entry)
    if entry["error"]:
        self.logger.warning(f"pod 종료 기록이 비었다: {entry['error']}")
    if failure:
        self.logger.warning(f"pod 종료 기록을 쓰지 못했다: {failure}")
    await _previous_stop(self, delete)


def install() -> None:
    """Apply the patch once; a second layer would make `stop` call itself forever."""
    global _previous_stop
    if GKEEnvironment.stop is stop:
        return
    _previous_stop = GKEEnvironment.stop
    GKEEnvironment.stop = stop
