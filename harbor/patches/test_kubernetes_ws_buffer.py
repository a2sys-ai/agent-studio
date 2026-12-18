#!/usr/bin/env python3
"""Offline regression test for the kubernetes WSClient binary channel buffer patch.

The same stand-in also runs against the unpatched copy and sees the buffer object change on every
frame, which shows the stand-in really exposes the defect.
"""

import importlib.util
import os
import shutil
import socket
import sys
import tempfile
from contextlib import closing
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from kubernetes.stream import ws_client
except ImportError as exc:  # pragma: no cover
    print(f"SKIP: kubernetes 가 없습니다 ({exc})")
    sys.exit(0)

from websocket import ABNF

from patches import kubernetes_ws_buffer as patch

STDOUT = ws_client.STDOUT_CHANNEL


def _patched(source: str) -> str:
    for released, patched in patch.REGIONS.values():
        source = source.replace(released, patched)
    return source


def _check_applier(installed: Path, source: str, failures: list[str]) -> None:
    for name, (released, patched) in patch.REGIONS.items():
        if patched in source:
            failures.append(f"설치된 kubernetes 에 {name} 교체본이 이미 있다. 지울 때인지 본다")
        found = source.count(released)
        if found != 1:
            failures.append(f"{name} 앵커가 {found}회 나온다(1회여야 함): {installed}")
            return
    expected = _patched(source)

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / installed.name
        shutil.copyfile(installed, target)
        if patch.apply(target) != 0:
            failures.append("복사본에 적용이 실패했다")
        if target.read_text() != expected:
            failures.append("구간 밖이 바뀌었거나 구간이 교체본과 다르다")
        if patch.apply(target) != 0 or target.read_text() != expected:
            failures.append("두 번째 적용이 nonzero 를 냈거나 파일을 바꿨다")

        broken = {}
        for name, (released, _) in patch.REGIONS.items():
            broken[f"{name} 앵커가 없는"] = source.replace(released, "")
            broken[f"{name} 앵커가 두 번 나오는"] = source + "\n" + released
        for label, text in broken.items():
            path = Path(tmp) / "broken.py"
            path.write_text(text)
            if patch.apply(path) == 0:
                failures.append(f"{label} 파일에 0 을 냈다")
            if path.read_text() != text:
                failures.append(f"{label} 파일을 바꿨다")


def _load(text: str, name: str):
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
        handle.write(text)
    spec = importlib.util.spec_from_file_location(name, handle.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.unlink(handle.name)
    return module


class _Client:
    """Runs `WSClient.update` without a connection, reading all queued frames in one update."""

    def __init__(self, module, binary: bool):
        # Keep one byte on the socket while frames remain so update's poll sees something to read.
        self.ready, self.peer = socket.socketpair()
        self.frames: list[bytes] = []
        client = object.__new__(module.WSClient)
        client._connected = True
        client._channels = {}
        client._closed_channels = set()
        client.binary = binary
        client.newline = b"\n" if binary else "\n"
        client._all = BytesIO() if binary else StringIO()
        client.subprotocol = module.V4_CHANNEL_PROTOCOL
        client.sock = SimpleNamespace(
            connected=True,
            sock=self.ready,
            recv_data_frame=self._recv,
        )
        client._frames_immediately_available = lambda: bool(self.frames)
        self.client = client

    def _recv(self, _control):
        data = self.frames.pop(0)
        if not self.frames:
            self.ready.recv(1)
        return ABNF.OPCODE_BINARY, SimpleNamespace(data=data)

    def feed(self, *payloads: bytes) -> None:
        self.frames.extend(bytes([STDOUT]) + p for p in payloads)
        self.peer.send(b"x")
        self.client.update(timeout=0)

    def close(self) -> None:
        self.ready.close()
        self.peer.close()


def _check_buffer(module, failures: list[str]) -> None:
    with closing(_Client(module, binary=True)) as c:
        c.feed(b"ab", b"cd")
        first = c.client._channels[STDOUT]
        c.feed(b"ef")
        if c.client._channels[STDOUT] is not first:
            failures.append("binary 채널 버퍼가 프레임을 붙일 때 새 객체로 바뀌었다")
        peeked = c.client.peek_channel(STDOUT)
        if type(peeked) is not bytes or peeked != b"abcdef":
            failures.append(f"peek_channel 이 {type(peeked).__name__} {peeked!r} 를 돌려줬다")
        read = c.client.read_channel(STDOUT)
        if type(read) is not bytes or read != b"abcdef" or STDOUT in c.client._channels:
            failures.append(f"read_channel 이 {type(read).__name__} {read!r} 를 돌려줬거나 남겼다")

        c.feed(b"l1\nre", b"st")
        line = c.client.readline_channel(STDOUT, timeout=1)
        if type(line) is not bytes or line != b"l1":
            failures.append(f"readline_channel 이 {type(line).__name__} {line!r} 를 돌려줬다")
        c.feed(b"!")
        c.client._closed_channels.add(STDOUT)
        rest = c.client.readline_channel(STDOUT, timeout=1)
        if type(rest) is not bytes or rest != b"rest!":
            failures.append(f"닫힌 채널 readline_channel 이 {type(rest).__name__} {rest!r} 를 냈다")

    with closing(_Client(module, binary=False)) as c:
        c.feed("가".encode(), b"b")
        read = c.client.read_channel(STDOUT)
        if type(read) is not str or read != "가b":
            failures.append(f"text 채널 read_channel 이 {type(read).__name__} {read!r} 를 돌려줬다")


def _check_released_copies(module, failures: list[str]) -> None:
    with closing(_Client(module, binary=True)) as c:
        c.feed(b"ab")
        first = c.client._channels[STDOUT]
        c.feed(b"cd")
        if c.client._channels[STDOUT] is first:
            failures.append("패치 전 사본도 버퍼가 제자리로 붙었다. 대역이 결함을 드러내지 못한다")


def main() -> int:
    installed = Path(ws_client.__file__)
    source = installed.read_text()
    failures: list[str] = []
    _check_applier(installed, source, failures)
    if not failures:
        _check_buffer(_load(_patched(source), "ws_client_patched"), failures)
        _check_released_copies(_load(source, "ws_client_released"), failures)
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("OK: 적용기와 binary 채널 버퍼")
    return 0


if __name__ == "__main__":
    sys.exit(main())
