#!/usr/bin/env python3
"""Offline test of runner memory growth when moving a large folder as tar.

Loads the patched copies the runner image uses and replaces only the websocket, so the stdout copy
`WSClient` keeps in `_all` is measured. Each arm moves a 320 MiB folder in a fresh process. The
download is rate-capped, since `WSClient.update` would otherwise read the whole stream at once.

Only values measured on Linux count; macOS RSS does not shrink right away after a free.

SKIP (exit 0) only when harbor[gke] is not installed.

Run: python3 patches/test_gke_tar_memory.py
"""

import asyncio
import functools
import importlib
import importlib.util
import io
import json
import logging
import os
import resource
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor[gke] not installed in the dev environment
    print(f"SKIP: harbor[gke] 가 없습니다 ({exc})")
    sys.exit(0)

from harbor.environments import gke
from kubernetes import client as k8s_client
from kubernetes.stream import ws_client
from websocket import ABNF

from patches import gke_binary_tar, gke_upload_wait, kubernetes_ws_buffer

MIB = 1 << 20
FILES = 4
FILE_BYTES = 80 * MIB
RATE = 64 * MIB
FRAME_BYTES = 64 * 1024


def _patched(source: str, *patches) -> str:
    for patch in patches:
        for released, replaced in patch.REGIONS.values():
            source = source.replace(released, replaced)
    return source


def _load(source: str, name: str):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
        handle.write(source)
    spec = importlib.util.spec_from_file_location(name, handle.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.unlink(handle.name)
    return module


class _UploadSocket:
    """Websocket stand-in that counts sent stdin frame lengths; a read returns success and close."""

    def __init__(self) -> None:
        # Keep one byte so update's poll always sees something to read.
        self.sock, self._peer = socket.socketpair()
        self._peer.send(b"x")
        self.connected = True
        self.subprotocol = ws_client.V4_CHANNEL_PROTOCOL
        self.sent = 0
        self._frames = [
            (ABNF.OPCODE_BINARY, SimpleNamespace(data=b'\x03{"status": "Success"}')),
            (ABNF.OPCODE_CLOSE, None),
        ]

    def send(self, payload, opcode=None) -> None:
        self.sent += len(payload) - 1

    def recv_data_frame(self, _control):
        return self._frames.pop(0)

    def close(self, **_kwargs) -> None:
        self.sock.close()
        self._peer.close()


class _DownloadSocket:
    """Websocket stand-in that streams `tar cf -` output at `RATE` as stdout channel frames."""

    def __init__(self, source_dir: Path) -> None:
        self.sock, self._peer = socket.socketpair()
        self.connected = True
        self.subprotocol = ws_client.V4_CHANNEL_PROTOCOL
        self._tar = subprocess.Popen(
            ["tar", "cf", "-", "."], cwd=source_dir, stdout=subprocess.PIPE
        )
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        start, sent = time.monotonic(), 0
        while chunk := self._tar.stdout.read1(FRAME_BYTES):
            self._peer.sendall(chunk)
            sent += len(chunk)
            ahead = start + sent / RATE - time.monotonic()
            if ahead > 0:
                time.sleep(ahead)
        self._tar.wait()
        self._peer.close()

    def recv_data_frame(self, _control):
        data = self.sock.recv(FRAME_BYTES)
        if not data:
            self.connected = False
            return ABNF.OPCODE_CLOSE, None
        return ABNF.OPCODE_BINARY, SimpleNamespace(data=b"\x01" + data)

    def close(self, **_kwargs) -> None:
        self.sock.close()


def _environment(module, socket_factory):
    """GKEEnvironment from the patched gke copy; `stream` takes the real kubernetes path."""
    ws = _load(
        _patched(Path(ws_client.__file__).read_text(), kubernetes_ws_buffer), "ws_client_patched"
    )
    ws.create_websocket = lambda *_args, **_kwargs: socket_factory()
    stream_module = importlib.import_module("kubernetes.stream.stream")
    module.stream = functools.partial(stream_module._websocket_request, ws.websocket_call, None)

    env = object.__new__(module.GKEEnvironment)
    env._compose_mode = False
    env._core_api = k8s_client.CoreV1Api(k8s_client.ApiClient(k8s_client.Configuration()))
    env.pod_name = "pod"
    env.namespace = "bench"
    env.logger = logging.getLogger("test_gke_tar_memory")

    async def nothing(*_args, **_kwargs):
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    env._ensure_client = nothing
    env._wait_for_container_exec_ready = nothing
    env.exec = nothing
    return env


def _status(field: str) -> int:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(f"{field}:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError(f"/proc/self/status 에 {field} 가 없다")


def _rss() -> int:
    if sys.platform == "linux":
        return _status("VmRSS")
    out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])
    return int(out) * 1024


def _peak() -> int:
    # `ru_maxrss` inherits the parent's peak through vfork; VmHWM counts only after exec.
    if sys.platform == "linux":
        return _status("VmHWM")
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _child(arm: str, source_dir: Path, target_dir: Path) -> None:
    """Runs one arm and prints RSS and sent length as a JSON line. Call only in a fresh process."""
    source = _patched(Path(gke.__file__).read_text(), gke_binary_tar, gke_upload_wait)
    module = _load(source, "gke_patched")
    if arm == "upload":
        sockets: list[_UploadSocket] = []
        env = _environment(module, lambda: sockets.append(_UploadSocket()) or sockets[-1])
        run = module.GKEEnvironment.upload_dir.__wrapped__(env, source_dir, "/logs/agent")
    else:
        if arm == "download-keep-all":
            ws_client._IgnoredIO = io.BytesIO
        env = _environment(module, lambda: _DownloadSocket(source_dir))
        run = module.GKEEnvironment.download_dir.__wrapped__(env, "/logs/agent", target_dir)
    before = _rss()
    asyncio.run(run)
    sent = sockets[0].sent if arm == "upload" else 0
    print(json.dumps({"before": before, "peak": _peak(), "sent": sent}))


def _measure(arm: str, source_dir: Path, target_dir: Path) -> tuple[int, int]:
    """(RSS growth, length sent on upload)."""
    done = subprocess.run(
        [sys.executable, __file__, "--child", arm, str(source_dir), str(target_dir)],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise RuntimeError(f"{arm} 자식 프로세스가 {done.returncode} 로 끝났다:\n{done.stderr}")
    result = json.loads(done.stdout.strip().splitlines()[-1])
    return max(0, result["peak"] - result["before"]), result["sent"]


def _tar_size(source_dir: Path) -> int:
    tar = subprocess.Popen(["tar", "cf", "-", "."], cwd=source_dir, stdout=subprocess.PIPE)
    size = 0
    while chunk := tar.stdout.read1(MIB):
        size += len(chunk)
    tar.wait()
    return size


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        source_dir = Path(tmp) / "agent"
        source_dir.mkdir()
        block = os.urandom(MIB)
        for index in range(FILES):
            with open(source_dir / f"part-{index}.bin", "wb") as handle:
                for _ in range(FILE_BYTES // MIB):
                    handle.write(block)
        size = _tar_size(source_dir)

        target_dir = Path(tmp) / "downloaded"
        grown, _ = _measure("download", source_dir, target_dir)
        print(f"download_dir: tar {size / MIB:.1f} MiB, RSS 증가 {grown / MIB:.1f} MiB")
        if grown > size:
            failures.append(f"download_dir 의 RSS 증가 {grown} 가 tar 크기 {size} 를 넘었다")
        for index in range(FILES):
            name = f"part-{index}.bin"
            copied = target_dir / name
            if not copied.exists() or copied.stat().st_size != FILE_BYTES:
                failures.append(f"download_dir 가 {name} 를 온전히 풀지 못했다")
            elif (source_dir / name).read_bytes() != copied.read_bytes():
                failures.append(f"download_dir 가 {name} 의 내용을 바꿨다")

        kept, _ = _measure("download-keep-all", source_dir, Path(tmp) / "kept")
        print(f"download_dir (_all 을 남긴 대조군): RSS 증가 {kept / MIB:.1f} MiB")
        if kept < size * 0.9:
            failures.append(
                f"_all 을 남긴 대조군의 RSS 증가 {kept} 가 tar 크기 {size} 의 90% 보다 작다. "
                "이 시험이 WSClient 의 사본을 보지 못한다"
            )

        grown, sent = _measure("upload", source_dir, target_dir)
        print(f"upload_dir: 보낸 tar {sent / MIB:.1f} MiB, RSS 증가 {grown / MIB:.1f} MiB")
        if sent < FILES * FILE_BYTES:
            failures.append(f"upload_dir 가 {sent} 바이트만 보냈다")
        if grown > sent:
            failures.append(f"upload_dir 의 RSS 증가 {grown} 가 보낸 tar 크기 {sent} 를 넘었다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 320 MiB 폴더의 download_dir, upload_dir 에서 RSS 증가가 tar 크기 이하, "
        "받은 내용 같음, "
        "_all 을 남긴 대조군은 tar 크기만큼 증가"
    )
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        _child(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        sys.exit(0)
    sys.exit(main())
