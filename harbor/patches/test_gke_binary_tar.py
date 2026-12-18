#!/usr/bin/env python3
"""Offline regression tests for the binary patch of harbor GKE tar downloads.

The stream mimics kubernetes `WSClient`, which decodes every text mode frame with "replace". The
same input must damage the unpatched copy, which shows it triggers the defect.

SKIP (exit 0) only when harbor[gke] is not installed.

Run: python3 patches/test_gke_binary_tar.py
"""

import asyncio
import importlib.util
import io
import os
import shutil
import sys
import tarfile
import tempfile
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

from patches import gke_binary_tar as patch

# Valid UTF-8 (€) split across a frame boundary, cut so the first frame ends with `41 e2`.
SPLIT = b"\x41\xe2\x82\xac\x42"
INVALID = b"\x41\xff\x80\x42"
AFTER = b"after\n"


class FakeResp:
    """Mimics `WSClient` stdout and stderr receiving; one `update` receives one frame.

    Like `WSClient.peek_channel`, `peek_*` calls `update` first, so the last frame can arrive
    inside `peek_stderr` with the stream closing at that moment.
    """

    def __init__(self, frames: list[tuple[int, bytes]], binary: bool) -> None:
        self._frames = list(frames)
        self._binary = binary
        self._data: dict[int, bytes | str] = {}
        self.closed = False

    def is_open(self) -> bool:
        return bool(self._frames)

    def update(self, timeout: float = 0) -> None:
        if not self._frames:
            return
        channel, data = self._frames.pop(0)
        if not self._binary:
            data = data.decode("utf-8", "replace")
        self._data[channel] = self._data.get(channel, data[:0]) + data

    def _read(self, channel: int) -> bytes | str:
        return self._data.pop(channel, b"" if self._binary else "")

    def peek_stdout(self) -> bool:
        self.update()
        return bool(self._data.get(1))

    def peek_stderr(self) -> bool:
        self.update()
        return bool(self._data.get(2))

    def read_stdout(self) -> bytes | str:
        return self._read(1)

    def read_stderr(self) -> bytes | str:
        return self._read(2)

    def close(self) -> None:
        self.closed = True


def _tar(root: str) -> bytes:
    """A tar holding `a.bin` (the byte damage target) followed by `z.txt`."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, body in ((f"{root}a.bin", INVALID + SPLIT), (f"{root}z.txt", AFTER)):
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


def _frames(data: bytes) -> list[tuple[int, bytes]]:
    """Cuts once right after the `e2` of `SPLIT`."""
    cut = data.index(SPLIT) + 2
    return [(1, data[:cut]), (1, data[cut:])]


def _load(source: str, name: str):
    """Loads a gke.py copy as a module. The copy uses only harbor's absolute imports."""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
        handle.write(source)
    spec = importlib.util.spec_from_file_location(name, handle.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.unlink(handle.name)
    return module


def _stub(module, frames: list[tuple[int, bytes]]) -> None:
    module.stream = lambda *_args, **kwargs: FakeResp(frames, kwargs.get("binary", False))


def _environment(module):
    env = object.__new__(module.GKEEnvironment)
    env._compose_mode = False
    env._core_api = SimpleNamespace(connect_get_namespaced_pod_exec=None)
    env.pod_name = "pod"
    env.namespace = "bench"

    async def ready() -> None:
        return None

    env._ensure_client = ready
    return env


def _download_dir(module, target: Path) -> None:
    # Skip `@retry` so failing arms do not wait on retry backoff (up to 30 seconds).
    run = module.GKEEnvironment.download_dir.__wrapped__
    asyncio.run(run(_environment(module), "/logs/agent", target))


def _download_file(module, target: Path) -> None:
    run = module.GKEEnvironment.download_file
    asyncio.run(run(_environment(module), "/logs/a.bin", target))


def _dind(module):
    async def ready() -> None:
        return None

    dind = object.__new__(module._GKEDinDCompose)
    dind._env = SimpleNamespace(
        _api=SimpleNamespace(connect_get_namespaced_pod_exec=None),
        pod_name="pod",
        namespace="b",
        _ensure_client=ready,
    )
    return dind


def _dind_download_dir(module, target: Path) -> None:
    asyncio.run(_dind(module)._tar_download_dir("/logs/agent", target))


def _dind_download_file(module, target: Path) -> None:
    asyncio.run(_dind(module)._tar_download_file("/logs/a.bin", target))


def _check_applier(installed: Path, source: str, failures: list[str]) -> None:
    for name, (released, patched) in patch.REGIONS.items():
        if patched in source:
            failures.append(f"설치된 harbor 가 이미 {name} 수정을 담고 있다. 패치를 지울 때다")
        found = source.count(released)
        if found != 1:
            failures.append(f"{name} 앵커가 {found}회 나온다(1회여야 함): {installed}")
    if failures:
        return
    expected = source
    for released, patched in patch.REGIONS.values():
        expected = expected.replace(released, patched)

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / installed.name
        shutil.copyfile(installed, target)
        if patch.apply(target) != 0:
            failures.append("복사본에 적용이 실패했다")
        if target.read_text() != expected:
            failures.append("구간 밖이 바뀌었거나 구간이 교체 후 원문과 다르다")
        if patch.apply(target) != 0 or target.read_text() != expected:
            failures.append("두 번째 적용이 nonzero 를 냈거나 파일을 바꿨다")

        # With one anchor missing, the other two are not changed either.
        broken = Path(tmp) / "broken.py"
        partial = source.replace(patch.REGIONS["dind_download"][0], "", 1)
        broken.write_text(partial)
        if patch.apply(broken) == 0:
            failures.append("앵커 하나가 없는데 0 을 냈다")
        if broken.read_text() != partial:
            failures.append("앵커 하나가 없는데 나머지 구간을 바꿨다")


def _check_bytes(source: str, failures: list[str]) -> None:
    patched_source = source
    for released, patched in patch.REGIONS.values():
        patched_source = patched_source.replace(released, patched)
    before = _load(source, "gke_released")
    after = _load(patched_source, "gke_patched")
    body = INVALID + SPLIT

    with tempfile.TemporaryDirectory() as tmp:
        _stub(after, _frames(_tar("./")))
        _download_dir(after, Path(tmp) / "dir")
        if (Path(tmp) / "dir" / "a.bin").read_bytes() != body:
            failures.append("download_dir 가 바이트를 바꿨다")
        if not (Path(tmp) / "dir" / "z.txt").exists():
            failures.append("download_dir 가 손상 위치 뒤의 항목을 잃었다")

        # The same input is damaged before the patch, confirming it triggers the defect.
        _stub(before, _frames(_tar("./")))
        try:
            _download_dir(before, Path(tmp) / "old")
            lost = (Path(tmp) / "old" / "a.bin").read_bytes() != body
        except Exception:
            lost = True
        if not lost:
            failures.append("패치 전 download_dir 도 바이트를 지켰다. 입력이 결함을 못 일으킨다")

        _stub(after, _frames(_tar("logs/")))
        _download_file(after, Path(tmp) / "file" / "a.bin")
        if (Path(tmp) / "file" / "a.bin").read_bytes() != body:
            failures.append("download_file 이 바이트를 바꿨다")

        _stub(after, _frames(_tar("./")))
        _dind_download_dir(after, Path(tmp) / "dind")
        if (Path(tmp) / "dind" / "a.bin").read_bytes() != body:
            failures.append("compose _tar_download_dir 가 바이트를 바꿨다")
        if not (Path(tmp) / "dind" / "z.txt").exists():
            failures.append("compose _tar_download_dir 가 손상 위치 뒤의 항목을 잃었다")
        _stub(after, _frames(_tar("logs/")))
        _dind_download_file(after, Path(tmp) / "dind-file" / "a.bin")
        if (Path(tmp) / "dind-file" / "a.bin").read_bytes() != body:
            failures.append("compose _tar_download_file 이 바이트를 바꿨다")

        # stderr arriving as bytes ends in a path error without TypeError.
        _stub(after, [(2, b"sh: cd: /logs/agent: No such file or directory\n")])
        try:
            _download_dir(after, Path(tmp) / "missing")
            failures.append("없는 디렉터리가 오류 없이 지나갔다")
        except RuntimeError as exc:
            if "No such file or directory" not in str(exc):
                failures.append(f"경로 오류 문구가 다르다: {exc}")
        except Exception as exc:
            failures.append(f"stderr 처리에서 {type(exc).__name__}: {exc}")


def _ascii_tar() -> bytes:
    """A tar text mode leaves intact: two files around two entries the `data` filter rejects."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:

        def add(name: str, body: bytes = b"", **fields) -> None:
            info = tarfile.TarInfo(name)
            info.size = len(body)
            for key, value in fields.items():
                setattr(info, key, value)
            tar.addfile(info, io.BytesIO(body))

        add("./first.txt", b"first\n" * 300)
        add("./abs-link", type=tarfile.SYMTYPE, linkname="/etc/passwd")
        add("../escape.txt", b"escape\n")
        add("./sub/second.txt", b"second\n" * 300)
    return buffer.getvalue()


def _outcome(module, call, frames: list[tuple[int, bytes]], target: Path) -> tuple[str, dict]:
    """One receive's result: error message (empty if none) and the files and links under target."""
    _stub(module, frames)
    try:
        call(module, target)
        error = ""
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    files = {}
    for path in sorted(target.rglob("*")) if target.exists() else []:
        key = str(path.relative_to(target))
        if path.is_symlink():
            files[key] = f"-> {os.readlink(path)}"
        elif path.is_file():
            files[key] = path.read_bytes()
    return error, files


def _check_same_unpack(source: str, failures: list[str]) -> None:
    patched_source = source
    for released, patched in patch.REGIONS.values():
        patched_source = patched_source.replace(released, patched)
    before = _load(source, "gke_released_unpack")
    after = _load(patched_source, "gke_patched_unpack")

    data = _ascii_tar()
    second = data.index(b"second\n")
    cases = {
        "온전한 tar": data,
        "두 번째 파일 내용 중간에서 끊긴 tar": data[: second + 100],
        "두 번째 파일 헤더 중간에서 끊긴 tar": data[: second - 512 + 100],
        "빈 응답": b"",
    }
    calls = {"download_dir": _download_dir, "compose _tar_download_dir": _dind_download_dir}
    with tempfile.TemporaryDirectory() as tmp:
        for label, payload in cases.items():
            # The unpatched side gets one frame, avoiding the last-frame loss checked below.
            whole_frame = [(1, payload)] if payload else []
            frames = [(1, payload[i : i + 700]) for i in range(0, len(payload), 700)]
            old = _outcome(before, _download_dir, whole_frame, Path(tmp) / f"old-{label}")
            for name, call in calls.items():
                new = _outcome(after, call, frames, Path(tmp) / f"new-{name}-{label}")
                if old != new:
                    failures.append(
                        f"{name} 가 {label} 에서 패치 전과 다르다: "
                        f"전 {old[0]!r} {sorted(old[1])}, 후 {new[0]!r} {sorted(new[1])}"
                    )
        whole = _outcome(after, _download_dir, [(1, data)], Path(tmp) / "whole")
        if sorted(whole[1]) != ["first.txt", "sub/second.txt"] or whole[0]:
            failures.append(
                f"온전한 tar 에서 거절 항목만 건너뛰지 않았다: {whole[0]!r}, {sorted(whole[1])}"
            )
        # With three frames, the third comes in the `update` of `peek_stderr` and the stream closes.
        third = [(1, data[:1024]), (1, data[1024:2048]), (1, data[2048:])]
        lost = _outcome(before, _download_dir, third, Path(tmp) / "closing-old")
        if not lost[0].startswith("RuntimeError: Failed to extract directory"):
            failures.append(f"패치 전 루프가 닫힐 때 온 마지막 프레임을 읽었다: {lost[0]!r}")
        kept = _outcome(after, _download_dir, third, Path(tmp) / "closing-new")
        if kept != whole:
            failures.append(f"닫힐 때 온 마지막 프레임을 잃었다: {kept[0]!r} {sorted(kept[1])}")
        # A non-`TarError` error while extracting is raised and the stream is closed.
        opened: list[FakeResp] = []

        def failing_stream(*_args, **kwargs):
            opened.append(FakeResp([(1, data)], kwargs.get("binary", False)))
            return opened[-1]

        after.stream = failing_stream
        extract = after.GKEEnvironment._extract_tar_stream

        def full_disk(_tar, _target) -> None:
            raise OSError(28, "No space left on device")

        after.GKEEnvironment._extract_tar_stream = staticmethod(full_disk)
        try:
            _download_dir(after, Path(tmp) / "full")
            failures.append("풀다 난 OSError 가 올라오지 않았다")
        except OSError:
            pass
        finally:
            after.GKEEnvironment._extract_tar_stream = extract
        if not opened or not opened[0].closed:
            failures.append("풀다 OSError 가 난 download_dir 가 스트림을 닫지 않았다")
        cut = _outcome(after, _download_dir, [(1, data[: second + 100])], Path(tmp) / "cut")
        if not cut[0].startswith("RuntimeError: Failed to extract directory"):
            failures.append(f"내용 중간에서 끊긴 tar 가 풀기 실패로 끝나지 않았다: {cut[0]!r}")


def main() -> int:
    failures: list[str] = []
    installed = Path(gke.__file__)
    source = installed.read_text()
    _check_applier(installed, source, failures)
    if not failures:
        _check_bytes(source, failures)
        _check_same_unpack(source, failures)
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 앵커 1회, 구간 밖 불변, 멱등, 앵커 부재 시 무변경, "
        "download_file, download_dir, compose 내려받기의 바이트 보존과 뒤 항목 유지, stderr bytes, "
        "끊긴 tar, 거절 항목, 빈 응답에서 패치 전과 같은 결과"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
