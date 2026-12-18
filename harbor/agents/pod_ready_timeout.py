"""Patch that raises the task pod readiness wait to at least the task's `build_timeout_sec`.

harbor waits a constant 300 seconds for pods without accelerators, so a slow image pull fails the
trial; the outer `wait_for` on `build_timeout_sec` still bounds a pod that never starts. harbor's
own value is never lowered (1200 seconds with accelerators). Wraps `_wait_for_pod_ready`, which
the compose path calls too.
"""

from __future__ import annotations

import math

from harbor.environments.gke import GKEEnvironment

_ORIGINAL_WAIT_FOR_POD_READY = GKEEnvironment._wait_for_pod_ready


async def wait_for_pod_ready(self, timeout_sec: int = 300) -> None:
    """Wait for the longer of harbor's limit and the task's `build_timeout_sec`, rounded up to the
    int the original's `range` needs."""
    declared = math.ceil(self.task_env_config.build_timeout_sec)
    await _ORIGINAL_WAIT_FOR_POD_READY(self, timeout_sec=max(timeout_sec, declared))


def install() -> None:
    """Install the patch. Called when the progress plugin (`plugins/progress.py`) is imported."""
    GKEEnvironment._wait_for_pod_ready = wait_for_pod_ready
