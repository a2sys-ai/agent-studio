#!/usr/bin/env python3
"""Offline regression tests for the harbor GKE tar upload wait patch.

The exec stream stand-in runs the command in a local shell `DELAY` seconds late, as a slow pod
does, and keeps running it after the client closes, as a real cluster does. The unpatched upload
must return before the file exists, which shows the stand-in triggers the defect.

SKIP (exit 0) only when harbor[gke] is not installed.

Run: python3 patches/test_gke_upload_wait.py
"""

import asyncio
import importlib.util
import logging
import os
import shutil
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
from harbor.environments.tar_transfer import pack_dir_to_bytes

from patches import gke_upload_wait as patch

# How late the pod starts extracting; it must exceed the original 1 second wait to show the defect.
DELAY = 2.0
# Long enough to see the event loop run more than 5 times (0.1 second apart).
PATCHED_DELAY = 1.0


class PodExec:
    """One exec stream; runs the command locally `DELAY` seconds after the first `write_stdin`.

    Pieces of `write_stdin` are joined into stdin at `run_forever` or close.
    """

    def __init__(
        self,
        command: list[str],
        delay: float,
        status: bool,
        outcome: tuple[int, str] | None,
        write_error: Exception | None,
    ) -> None:
        self.command = command
        self._write_error = write_error
        self.waited = False
        self.chunks: list[bytes] = []
        self._sent = threading.Event()
        self._delay = delay
        self._status = status
        # Reproduces on macOS a non-root GNU tar that extracts but exits 2.
        self._outcome = outcome
        self._code: int | None = None
        self._proc: subprocess.Popen | None = None
        self._closed = False
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._stderr = ""
        self.thread: threading.Thread | None = None

    @property
    def written(self) -> int | None:
        return sum(len(chunk) for chunk in self.chunks) if self.chunks else None

    def write_stdin(self, data: bytes) -> None:
        if self._write_error is not None:
            raise self._write_error
        self.chunks.append(data)
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self) -> None:
        time.sleep(self._delay)
        self._sent.wait()
        data = b"".join(self.chunks)
        proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        with self._lock:
            self._proc = proc
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except BrokenPipeError:
            pass
        with self._lock:
            if self._closed:
                proc.stdin.close()
        proc.wait()
        self._code, self._stderr = self._outcome or (proc.returncode, proc.stderr.read().decode())
        self._done.set()

    def is_open(self) -> bool:
        return not self._closed and not self._done.is_set()

    def run_forever(self, timeout: float | None = None) -> None:
        self.waited = True
        self._sent.set()
        if self._write_error is not None:
            return
        if not self._closed:
            self._done.wait(timeout)

    @property
    def returncode(self) -> int:
        if not self._status:
            # With an empty error channel WSClient dies indexing the None of `yaml.safe_load("")`.
            raise TypeError("'NoneType' object is not subscriptable")
        return self._code

    def read_stderr(self, timeout: float | None = None) -> str:
        return self._stderr

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._sent.set()
        with self._lock:
            self._closed = True
            if self._proc is not None and not self._proc.stdin.closed:
                self._proc.stdin.close()


class Pod:
    """`stream` stand-in that collects its execs and waits for leftover commands at the end."""

    def __init__(
        self,
        delay: float = DELAY,
        status: bool = True,
        outcome: tuple[int, str] | None = None,
        write_error: Exception | None = None,
    ) -> None:
        self.delay = delay
        self.status = status
        self.outcome = outcome
        self.write_error = write_error
        self.execs: list[PodExec] = []

    def stream(self, *args, command: list[str], **kwargs) -> PodExec:
        exec_ = PodExec(command, self.delay, self.status, self.outcome, self.write_error)
        exec_.args = args
        exec_.kwargs = kwargs
        self.execs.append(exec_)
        return exec_

    def drain(self) -> None:
        for exec_ in self.execs:
            if exec_.thread is not None:
                exec_.thread.join(30)


def _load(source: str, name: str):
    """Loads a gke.py copy as a module. The copy uses only harbor's absolute imports."""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
        handle.write(source)
    spec = importlib.util.spec_from_file_location(name, handle.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.unlink(handle.name)
    return module


async def _noop(*_args, **_kwargs) -> SimpleNamespace:
    return SimpleNamespace(return_code=0, stdout="", stderr="")


def _environment(module, pod: Pod):
    module.stream = pod.stream
    env = object.__new__(module.GKEEnvironment)
    env._compose_mode = False
    env._core_api = SimpleNamespace(connect_get_namespaced_pod_exec=None)
    env.pod_name = "pod"
    env.namespace = "bench"
    env.logger = logging.getLogger("test_gke_upload_wait")
    env._ensure_client = _noop
    env._wait_for_container_exec_ready = _noop
    # The test creates directories; leaving one out is the tar failure arm.
    env.exec = _noop
    return env


def _dind(module, pod: Pod):
    dind = object.__new__(module._GKEDinDCompose)
    dind._env = _environment(module, pod)
    dind._pod_exec = _noop
    return dind


async def _with_ticks(coroutine) -> int:
    """Counts how many times the event loop ran while `coroutine` runs."""
    ticks = 0
    task = asyncio.ensure_future(coroutine)
    while not task.done():
        await asyncio.sleep(0.1)
        ticks += 1
    await task
    return ticks


def _check_applier(installed: Path, source: str, failures: list[str]) -> None:
    # The `.` warning uses gke.py's module-level `logger`, which is outside the anchors.
    if not callable(getattr(getattr(gke, "logger", None), "warning", None)):
        failures.append("설치된 gke.py 에 모듈 전역 logger 가 없다. `.` 판정 경고가 깨진다")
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

        broken = Path(tmp) / "broken.py"
        partial = source.replace(patch.REGIONS["tar_extract_to_pod"][0], "", 1)
        broken.write_text(partial)
        if patch.apply(broken) == 0:
            failures.append("앵커 하나가 없는데 0 을 냈다")
        if broken.read_text() != partial:
            failures.append("앵커 하나가 없는데 나머지 구간을 바꿨다")

        mixed_states = {
            "한 구간만 교체된": source.replace(*patch.REGIONS["upload_file"], 1),
            "교체본에 교체 전 구간이 다시 섞인": expected + "\n" + patch.REGIONS["upload_dir"][0],
            "앵커가 두 번 나오는": source + "\n" + patch.REGIONS["tar_extract_to_pod"][0],
        }
        for label, text in mixed_states.items():
            path = Path(tmp) / "mixed.py"
            path.write_text(text)
            if patch.apply(path) == 0:
                failures.append(f"{label} 파일에 0 을 냈다")
            if path.read_text() != text:
                failures.append(f"{label} 파일을 바꿨다")


# Arguments the upload exec must pass as the original does: tar over stdin, a WSClient back.
STREAM_KWARGS = {
    "stdin": True,
    "stdout": True,
    "stderr": True,
    "tty": False,
    "_preload_content": False,
}


def _expect_stream_args(
    pod: Pod, label: str, failures: list[str], container: str | None = None
) -> None:
    """The upload exec opens on the target pod and container with the original stream arguments."""
    for exec_ in pod.execs:
        if exec_.args[1:3] != ("pod", "bench"):
            failures.append(f"{label}: exec 대상이 다르다: {exec_.args[1:3]}")
        got = {key: exec_.kwargs.get(key) for key in STREAM_KWARGS}
        if got != STREAM_KWARGS:
            failures.append(f"{label}: 스트림 인자가 원본과 다르다: {got}")
        if exec_.kwargs.get("container") != container:
            failures.append(f"{label}: 컨테이너가 {exec_.kwargs.get('container')!r} 다")


def _expect_bounded_command(pod: Pod, label: str, failures: list[str]) -> None:
    """The command bounds stdin with `head -c` at exactly the bytes sent before tar reads it."""
    for exec_ in pod.execs:
        command = exec_.command
        expected = f"head -c {exec_.written} | tar xf - -C "
        if command[:2] != ["sh", "-c"] or not command[2].startswith(expected):
            failures.append(f"{label}: 명령이 보낸 크기로 stdin 을 묶지 않는다: {command}")


def _expect_chunks(pod: Pod, limit: int, label: str, failures: list[str]) -> None:
    """Without bytes, `WSClient.write_channel` does not send a binary frame."""
    for exec_ in pod.execs:
        kinds = {type(chunk).__name__ for chunk in exec_.chunks}
        if kinds != {"bytes"}:
            failures.append(f"{label}: stdin 조각이 bytes 가 아니다: {kinds}")
        largest = max((len(chunk) for chunk in exec_.chunks), default=0)
        if largest > limit:
            failures.append(f"{label}: stdin 조각이 {largest} 바이트로 {limit} 를 넘는다")


def _expect_closed(pod: Pod, label: str, failures: list[str]) -> None:
    if not pod.execs or not all(exec_.closed for exec_ in pod.execs):
        failures.append(f"{label}: exec 스트림을 닫지 않았다")


def _expect_error(run, needle: str, label: str, failures: list[str]) -> None:
    try:
        asyncio.run(run())
        failures.append(f"{label}: 예외 없이 돌아왔다")
    except RuntimeError as exc:
        if needle not in str(exc):
            failures.append(f"{label}: 문구에 {needle!r} 가 없다: {exc}")


def _check_uploads(source: str, failures: list[str]) -> None:
    patched_source = source
    for released, patched in patch.REGIONS.values():
        patched_source = patched_source.replace(released, patched)
    before = _load(source, "gke_released")
    after = _load(patched_source, "gke_patched")
    upload_file = after.GKEEnvironment.upload_file.__wrapped__
    upload_dir = after.GKEEnvironment.upload_dir.__wrapped__

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source_file = root / "src" / "acp_runner.py"
        source_file.parent.mkdir()
        source_file.write_text("print('runner')\n")
        (root / "src" / "sub").mkdir()
        (root / "src" / "sub" / "test.sh").write_text("exit 0\n")

        pod = Pod()
        target = root / "released"
        target.mkdir()
        env = _environment(before, pod)
        released_upload = before.GKEEnvironment.upload_file.__wrapped__
        asyncio.run(released_upload(env, source_file, f"{target}/a.py"))
        if (target / "a.py").exists():
            failures.append("패치 전 upload_file 도 파일이 생긴 뒤 돌아왔다. 대역이 결함을 못 낸다")
        pod.drain()

        pod = Pod(delay=PATCHED_DELAY)
        target = root / "file"
        target.mkdir()
        env = _environment(after, pod)
        started = time.monotonic()
        ticks = asyncio.run(_with_ticks(upload_file(env, source_file, f"{target}/acp_runner.py")))
        if not (target / "acp_runner.py").is_file():
            failures.append("upload_file 이 파일이 생기기 전에 돌아왔다")
        if time.monotonic() - started < PATCHED_DELAY:
            failures.append("upload_file 이 압축 해제를 기다리지 않았다")
        if ticks < 5:
            failures.append(f"upload_file 이 기다리는 동안 이벤트 루프가 멈췄다(tick {ticks})")
        _expect_bounded_command(pod, "upload_file", failures)
        _expect_chunks(pod, after.GKEEnvironment._STDIN_CHUNK_BYTES, "upload_file", failures)
        _expect_stream_args(pod, "upload_file", failures)
        _expect_closed(pod, "upload_file 성공", failures)
        pod.drain()

        pod = Pod(delay=PATCHED_DELAY)
        target = root / "dir"
        target.mkdir()
        env = _environment(after, pod)
        ticks = asyncio.run(_with_ticks(upload_dir(env, root / "src", str(target))))
        if not (target / "sub" / "test.sh").is_file():
            failures.append("upload_dir 가 압축 해제가 끝나기 전에 돌아왔다")
        if ticks < 5:
            failures.append(f"upload_dir 가 기다리는 동안 이벤트 루프가 멈췄다(tick {ticks})")
        _expect_bounded_command(pod, "upload_dir", failures)
        _expect_chunks(pod, after.GKEEnvironment._STDIN_CHUNK_BYTES, "upload_dir", failures)
        _expect_stream_args(pod, "upload_dir", failures)
        _expect_closed(pod, "upload_dir 성공", failures)
        pod.drain()

        pod = Pod(delay=PATCHED_DELAY)
        target = root / "compose"
        (target / "tree").mkdir(parents=True)
        dind = _dind(after, pod)
        for name, upload in (
            ("_tar_upload_file", dind._tar_upload_file(source_file, f"{target}/acp_runner.py")),
            ("_tar_upload_dir", dind._tar_upload_dir(root / "src", str(target / "tree"))),
        ):
            ticks = asyncio.run(_with_ticks(upload))
            if ticks < 5:
                failures.append(f"compose {name} 의 기다림이 이벤트 루프를 멈췄다(tick {ticks})")
        if not (target / "acp_runner.py").is_file():
            failures.append("compose _tar_upload_file 이 압축 해제가 끝나기 전에 돌아왔다")
        if not (target / "tree" / "sub" / "test.sh").is_file():
            failures.append("compose _tar_upload_dir 가 압축 해제가 끝나기 전에 돌아왔다")
        _expect_bounded_command(pod, "compose 업로드", failures)
        _expect_chunks(pod, after.GKEEnvironment._STDIN_CHUNK_BYTES, "compose 업로드", failures)
        _expect_stream_args(
            pod, "compose 업로드", failures, container=after._GKEDinDCompose._DIND_CONTAINER
        )
        _expect_closed(pod, "compose 업로드 성공", failures)
        pod.drain()

        # Unquoted, a path with spaces would fail tar while `echo` still returns 0.
        pod = Pod(delay=0)
        target = root / "my dir ; echo x"
        target.mkdir()
        try:
            asyncio.run(upload_file(_environment(after, pod), source_file, f"{target}/a.py"))
        except RuntimeError as exc:
            failures.append(f"공백과 메타문자가 든 대상 경로에서 예외: {exc}")
        if not (target / "a.py").is_file():
            failures.append("공백과 메타문자가 든 대상 경로에 파일이 풀리지 않았다")
        pod.drain()

        missing = root / "missing"
        failing = (
            (
                "upload_file 의 tar 실패",
                lambda p: upload_file(_environment(after, p), source_file, f"{missing}/a.py"),
            ),
            (
                "upload_dir 의 tar 실패",
                lambda p: upload_dir(_environment(after, p), root / "src", str(missing)),
            ),
            (
                "compose _tar_upload_dir 의 tar 실패",
                lambda p: _dind(after, p)._tar_upload_dir(root / "src", str(missing)),
            ),
        )
        for label, run in failing:
            pod = Pod(delay=0)
            _expect_error(lambda r=run, p=pod: r(p), "exited with", label, failures)
            _expect_closed(pod, label, failures)

        target = root / "nostatus"
        target.mkdir()
        pod = Pod(delay=0, status=False)
        _expect_error(
            lambda: upload_file(_environment(after, pod), source_file, f"{target}/a.py"),
            "no status",
            "종료 상태 없는 스트림",
            failures,
        )
        _expect_closed(pod, "종료 상태 없는 스트림", failures)

        # GNU tar as a non-root user: only `.`'s time and mode fail, exit 2.
        root_dir_only = (
            2,
            "tar: .: Cannot utime: Operation not permitted\n"
            "tar: .: Cannot change mode to rwxr-xr-x: Operation not permitted\n"
            "tar: Exiting with failure status due to previous errors\n",
        )
        target = root / "nonroot"
        target.mkdir()
        warnings: list[str] = []
        after.logger = SimpleNamespace(warning=warnings.append)
        pod = Pod(delay=0, outcome=root_dir_only)
        e = None
        try:
            asyncio.run(upload_dir(_environment(after, pod), root / "src", str(target)))
        except RuntimeError as exc:
            e = exc
        if e is not None:
            failures.append(f"`.` 의 시각과 권한만 못 바꾼 tar 를 실패로 봤다: {e}")
        if not (target / "sub" / "test.sh").is_file():
            failures.append("`.` 오류 갈래에서 파일이 풀리지 않았다")
        if not any("could not set the time or mode" in w for w in warnings):
            failures.append(f"`.` 오류 갈래가 경고를 남기지 않았다: {warnings}")
        _expect_closed(pod, "`.` 오류 갈래", failures)
        pod.drain()

        summary = "tar: Exiting with failure status due to previous errors\n"
        rofs = "tar: .: Cannot change mode to rwxr-xr-x: Read-only file system\n"
        cases = (
            (
                "mixed",
                (2, "tar: ./sub: Cannot mkdir: Permission denied\n" + root_dir_only[1]),
                "exited with 2: tar: ./sub: Cannot mkdir",
            ),
            ("rofs", (2, rofs + summary), "Read-only file system"),
            ("summary", (2, summary), "exited with 2: tar: Exiting with failure status"),
            ("code1", (1, root_dir_only[1]), "exited with 1"),
        )
        for name, outcome, needle in cases:
            target = root / name
            target.mkdir()
            _expect_error(
                lambda o=outcome, t=target: upload_dir(
                    _environment(after, Pod(delay=0, outcome=o)), root / "src", str(t)
                ),
                needle,
                f"`.` 오류 판정의 {name} 갈래",
                failures,
            )

        target = root / "writefail"
        target.mkdir()
        pod = Pod(delay=0, write_error=BrokenPipeError("pipe closed"))
        _expect_error(
            lambda: upload_file(_environment(after, pod), source_file, f"{target}/a.py"),
            "Failed to write tar data",
            "stdin 쓰기 실패",
            failures,
        )
        _expect_closed(pod, "stdin 쓰기 실패", failures)
        if any(exec_.waited for exec_ in pod.execs):
            failures.append("stdin 쓰기 실패 뒤에도 압축 해제를 기다렸다")

        big = root / "big"
        (big / "sub").mkdir(parents=True)
        payload = os.urandom(20_000)
        (big / "sub" / "blob").write_bytes(payload)
        default_chunk = after.GKEEnvironment._STDIN_CHUNK_BYTES
        after.GKEEnvironment._STDIN_CHUNK_BYTES = 4096
        pod = Pod(delay=0)
        target = root / "chunked"
        target.mkdir()
        try:
            asyncio.run(upload_dir(_environment(after, pod), big, str(target)))
        except RuntimeError as exc:
            failures.append(f"조각으로 나눠 보낸 upload_dir 가 실패했다: {exc}")
        blob = target / "sub" / "blob"
        if not blob.is_file() or blob.read_bytes() != payload:
            failures.append("조각으로 보낸 tar 가 원본과 같은 파일로 풀리지 않았다")
        if len(pod.execs[0].chunks) < 2:
            failures.append(f"조각보다 큰 tar 를 조각 {len(pod.execs[0].chunks)}개로 보냈다")
        _expect_chunks(pod, 4096, "조각 업로드", failures)
        _expect_bounded_command(pod, "조각 업로드", failures)
        _expect_closed(pod, "조각 업로드", failures)
        pod.drain()

        after.GKEEnvironment._STDIN_CHUNK_BYTES = default_chunk

        after.GKEEnvironment._TAR_EXTRACT_TIMEOUT_SEC = 0.5
        pod = Pod()
        target = root / "slow"
        target.mkdir()
        _expect_error(
            lambda: upload_file(_environment(after, pod), source_file, f"{target}/a.py"),
            "did not finish",
            "상한을 넘긴 압축 해제",
            failures,
        )
        _expect_closed(pod, "상한을 넘긴 압축 해제", failures)
        pod.drain()


def _check_dir_tar(source: str, failures: list[str]) -> None:
    patched_source = source
    for released, patched in patch.REGIONS.values():
        patched_source = patched_source.replace(released, patched)
    dir_tar = _load(patched_source, "gke_patched_dir_tar").GKEEnvironment._DirTar
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "src"
        (root / "sub" / "empty").mkdir(parents=True)
        (root / "a.txt").write_bytes(os.urandom(3 * 1024 * 1024 + 17))
        (root / "sub" / "b.bin").write_bytes(b"b" * 5)
        (root / "run.sh").write_text("#!/bin/sh\n")
        (root / "run.sh").chmod(0o755)
        (root / "sub" / "link").symlink_to("../a.txt")
        expected = pack_dir_to_bytes(root).getvalue()

        tar = dir_tar(root)
        chunks: list[bytes] = []
        tar.send(chunks.append)
        if tar.size != len(expected):
            failures.append(f"_DirTar 크기 {tar.size} 와 pack_dir 묶음 {len(expected)} 가 다르다")
        if b"".join(chunks) != expected:
            failures.append("_DirTar 가 보낸 바이트가 pack_dir 묶음과 다르다")

        # A different length, or the second pack would be a whole tar hidden in record padding.
        (root / "sub" / "b.bin").write_bytes(b"b" * 30_000)
        try:
            tar.send(lambda _chunk: None)
            failures.append("크기를 센 뒤 바뀐 폴더를 예외 없이 보냈다")
        except RuntimeError as exc:
            if "changed while uploading" not in str(exc):
                failures.append(f"바뀐 폴더의 예외 문구가 다르다: {exc}")


def main() -> int:
    failures: list[str] = []
    installed = Path(gke.__file__)
    source = installed.read_text()
    _check_applier(installed, source, failures)
    if not failures:
        _check_uploads(source, failures)
        _check_dir_tar(source, failures)
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 모듈 전역 logger, 앵커 1회, 구간 밖 불변, 멱등, 앵커 부재, 일부 교체, "
        "교체 전 구간 섞임, 앵커 중복 시 "
        "무변경, 패치 전 결함 재현, upload_file, upload_dir, compose 업로드의 완료 대기와 "
        "이벤트 루프 진행과 길이를 묶은 명령과 exec 인자, "
        "공백과 메타문자가 든 대상 경로, "
        "bytes 조각 크기, 여러 조각으로 보낸 tar 의 원본 복원, "
        "tar 실패(종료 코드와 stderr 문구), 종료 상태 없음, 상한 초과, stdin 쓰기 실패의 예외, "
        "모든 갈래의 스트림 닫기, "
        "`.` 의 시각과 권한만 못 바꾼 tar 는 경고 뒤 성공, 권한 거부가 아닌 `.` 줄은 실패, "
        "_DirTar 의 크기와 바이트가 pack_dir 와 같음, 크기를 센 뒤 바뀐 폴더는 예외"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
