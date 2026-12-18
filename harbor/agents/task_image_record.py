"""Patch that records the digest of the image a GKE task pod actually pulled in the start
environment record.

A fork needs the digest to reopen the same image, while a tag can move. The digest comes from the
pod's container status (`imageID`), which is what kubelet pulled, with no registry auth.

Wraps `GKEEnvironment.start`, captured in `install` rather than at import, since
`bullseye_apt_snapshot` wraps it too. A recording failure leaves a reason and never stops the
trial; compose mode (DinD) records only a reason.
"""

from __future__ import annotations

import asyncio

import start_environment
from harbor.environments.gke import GKEEnvironment

_MAIN_CONTAINER = "main"

_previous_start = None


def _image_id(pod) -> str | None:
    """The task container's imageID from pod status. None if absent."""
    for status in pod.status.container_statuses or []:
        if status.name == _MAIN_CONTAINER:
            return status.image_id or None
    return None


async def _environment_entry(env) -> dict:
    """This environment's record. Unreadable fields are left empty with a reason."""
    entry: dict = {"image": None, "image_id": None, "digest": None, "reason": None}
    if env._compose_mode:
        entry["reason"] = "compose 모드: task 이미지가 pod 안의 docker 에서 돈다"
        return entry
    try:
        entry["image"] = env._get_image_url()
        pod = await asyncio.to_thread(
            env._api.read_namespaced_pod, name=env.pod_name, namespace=env.namespace
        )
        image_id = _image_id(pod)
        entry["image_id"] = image_id
        entry["digest"] = start_environment.digest_of(image_id or "")
        if entry["digest"] is None:
            entry["reason"] = f"imageID 에서 digest 를 꺼내지 못했다: {image_id!r}"
    except Exception as exc:  # noqa: BLE001 - recording failure must not stop the trial
        entry["reason"] = f"{type(exc).__name__}: {exc}"
    return entry


async def start(self, force_build: bool) -> None:
    """Start the environment, then record its image digest."""
    await _previous_start(self, force_build)
    entry = await _environment_entry(self)
    failure = start_environment.update(
        self.trial_paths.trial_dir, {start_environment.ENVIRONMENTS: {self.session_id: entry}}
    )
    if entry["reason"]:
        self.logger.warning(f"시작 환경 기록에 이미지 digest 가 비었다: {entry['reason']}")
    if failure:
        self.logger.warning(f"시작 환경 기록을 쓰지 못했다: {failure}")


def install() -> None:
    """Apply the patch once; a second layer would make `start` call itself forever."""
    global _previous_start
    if GKEEnvironment.start is start:
        return
    _previous_start = GKEEnvironment.start
    GKEEnvironment.start = start
