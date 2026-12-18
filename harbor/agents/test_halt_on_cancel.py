#!/usr/bin/env python3
"""Offline regression tests that a cancelled agent command stops.

A cleanup failure must raise something harbor does not swallow, or grading would start while
the agent may still be alive.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_halt_on_cancel.py
"""

import asyncio
import contextlib
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Only the install check is a SKIP; a path moved by a version bump fails at the import below.
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.environments.base import ExecResult
from harbor.trial.errors import AgentTimeoutError

from agents.halt_on_cancel import (
    DEFAULT_SIGNALS,
    PID_PATH,
    AgentHaltError,
    HaltOnCancel,
    halt_command,
    marked_command,
)

failures: list[str] = []

# Last line the cleanup command prints in the container; the log check looks for it.
_HALT_STDOUT = "halt: stopped"


class _StubEnv:
    """An environment that only observes where and how the cleanup command goes."""

    def __init__(self, return_code: int = 0) -> None:
        self.return_code = return_code
        self.execs: list[dict[str, object]] = []

    async def exec(self, command, user=None, timeout_sec=None, **_kw):
        self.execs.append({"command": command, "user": user, "timeout_sec": timeout_sec})
        return ExecResult(stdout=_HALT_STDOUT, stderr=None, return_code=self.return_code)


class _StubBase:
    """Upstream stand-in with `exec_as_agent` and a logger, raising the cancellation in place."""

    def __init__(self, cancel: bool) -> None:
        self._cancel = cancel
        self.commands: list[str] = []
        self.logger = logging.getLogger("halt-on-cancel-test")

    async def exec_as_agent(self, environment, command, env=None, cwd=None, timeout_sec=None):
        self.commands.append(command)
        if self._cancel:
            raise asyncio.CancelledError
        return "done"


class _Agent(HaltOnCancel, _StubBase):
    HALT_TREE_DEPTH = 2


def _check_normal_run() -> None:
    agent = _Agent(cancel=False)
    env = _StubEnv()
    result = asyncio.run(agent.exec_as_agent(env, command="run-me"))

    if result != "done":
        failures.append(f"정상 실행의 결과가 상류 것이 아님: {result!r}")
    if env.execs:
        failures.append(f"정상 실행에 정리 명령이 붙음: {env.execs}")
    if not agent.commands or PID_PATH not in agent.commands[0]:
        failures.append(f"명령에 PID 를 남기는 줄이 없음: {agent.commands}")
    if "\nrun-me" not in agent.commands[0]:
        failures.append(f"원래 명령이 보존되지 않음: {agent.commands[0]!r}")


class _Catcher(logging.Handler):
    """Captures the lines `_halt` logs."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _check_cancelled_run() -> None:
    agent = _Agent(cancel=True)
    env = _StubEnv()
    catcher = _Catcher()
    agent.logger.addHandler(catcher)
    agent.logger.setLevel(logging.INFO)
    caught = catcher.records

    try:
        asyncio.run(agent.exec_as_agent(env, command="run-me"))
    except asyncio.CancelledError:
        pass
    except BaseException as exc:  # noqa: BLE001 - report exactly what was raised
        failures.append(f"취소가 {type(exc).__name__} 으로 바뀜: {exc}")
    else:
        failures.append("취소가 삼켜짐")

    if len(env.execs) != 1:
        failures.append(f"정리 명령이 한 번 돌지 않음: {env.execs}")
        return
    call = env.execs[0]
    if call["user"] != "root":
        failures.append(f"정리가 root 로 돌지 않음: {call['user']!r}")
    if not call["timeout_sec"]:
        failures.append("정리 명령에 상한이 없음")
    # The only check of the `exec_as_agent` to `_halt` wiring.
    marked = re.search(r'^echo "\$\$ (\S+)"', agent.commands[0])
    if marked is None:
        failures.append(f"감싼 명령에 표가 없음: {agent.commands[0]!r}")
    elif marked.group(1) not in str(call["command"]):
        failures.append(f"정리 명령이 감싼 명령의 표({marked.group(1)}) 를 보지 않음")
    if f"-lt {agent.HALT_TREE_DEPTH}" not in str(call["command"]):
        failures.append(f"정리 명령이 어댑터의 깊이({agent.HALT_TREE_DEPTH}) 를 쓰지 않음")
    if not any(_HALT_STDOUT in record.getMessage() for record in caught):
        failures.append(f"정리 명령의 출력이 기록되지 않음: {[r.getMessage() for r in caught]}")


def _check_halt_failure() -> None:
    agent = _Agent(cancel=True)
    env = _StubEnv(return_code=1)

    try:
        asyncio.run(agent.exec_as_agent(env, command="run-me"))
    except AgentHaltError as exc:
        if isinstance(exc, NonZeroAgentExitCodeError | AgentTimeoutError):
            failures.append("정리 실패가 harbor 가 삼키는 예외 종류로 오름")
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"정리 실패가 {type(exc).__name__} 으로 오름: {exc}")
    else:
        failures.append("정리 실패가 조용히 지나감")


def _children(pid: int) -> list[int]:
    """Direct child PIDs read from `/proc`."""
    out: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8")
        except OSError:
            continue
        for line in status.splitlines():
            if line.startswith("PPid:") and line.split()[1] == str(pid):
                out.append(int(entry.name))
    return out


def _alive(pid: int) -> bool:
    """Same verdict as the cleanup command: zombies count as stopped (`alive` in `halt_command`).

    Orphaned children can stay zombies on runners without a reaping init.
    """
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    except OSError:
        return False
    for line in status.splitlines():
        if line.startswith("State:"):
            return line.split()[1] != "Z"
    return False


def _spawn_tree(token: str) -> tuple[subprocess.Popen, int, int]:
    """Builds a shell with a child and a grandchild; returns (shell, child shell, grandchild).

    `true` after `sleep` keeps the child from `exec`ing into the grandchild.
    """
    root = subprocess.Popen(  # noqa: S603
        ["/bin/sh", "-c", marked_command("sh -c 'sleep 60; true'", token)],
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        kids = _children(root.pid)
        if kids and _children(kids[0]):
            return root, kids[0], _children(kids[0])[0]
        time.sleep(0.1)
    raise AssertionError("시험용 프로세스 나무를 만들지 못했다")


def _run_halt(
    depth: int, token: str, signals: tuple[str, ...] = DEFAULT_SIGNALS
) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        ["/bin/sh", "-c", halt_command(depth, token, signals)],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _check_depth(depth: int, *, grandchild_survives: bool) -> None:
    token = uuid.uuid4().hex
    root, child, grandchild = _spawn_tree(token)
    try:
        done = _run_halt(depth, token)
        if done.returncode != 0:
            failures.append(f"깊이 {depth}: 정리가 실패로 끝남 ({done.returncode}) {done.stderr}")
        root.wait(timeout=10)
        for name, pid in (("셸", root.pid), ("자식", child)):
            if _alive(pid):
                failures.append(f"깊이 {depth}: {name}({pid}) 이 살아 있음")
        if _alive(grandchild) is not grandchild_survives:
            state = "죽었다" if grandchild_survives else "살아 있다"
            failures.append(f"깊이 {depth}: 손자({grandchild}) 가 {state}")
    finally:
        for pid in (grandchild, child, root.pid):
            with contextlib.suppress(OSError):
                os.kill(pid, 9)
        root.wait(timeout=10)


def _shells() -> list[str]:
    """Shells on this machine; they differ in replacing themselves with their last command."""
    return [path for path in ("/bin/sh", "/bin/bash") if Path(path).exists()]


def _check_marker_is_shell() -> None:
    """The recorded PID must be the shell; the agent itself would have no children."""
    for shell in _shells():
        for label, command in (("단일 명령", "sleep 30"), ("파이프라인", "sleep 30 | cat")):
            Path(PID_PATH).unlink(missing_ok=True)
            proc = subprocess.Popen(  # noqa: S603
                [shell, "-c", marked_command(command, uuid.uuid4().hex)]
            )
            try:
                deadline = time.monotonic() + 10
                marked = 0
                while time.monotonic() < deadline:
                    if Path(PID_PATH).exists():
                        marked = int((Path(PID_PATH).read_text().split() or ["0"])[0])
                        if marked and _children(marked):
                            break
                    time.sleep(0.1)
                if not marked:
                    failures.append(f"{shell} {label}: PID 가 기록되지 않음")
                elif not _children(marked):
                    failures.append(
                        f"{shell} {label}: 기록된 PID({marked}) 에 자식이 없다 "
                        "— 셸이 마지막 명령으로 갈아탔다"
                    )
            finally:
                for pid in (*_children(proc.pid), proc.pid):
                    with contextlib.suppress(OSError):
                        os.kill(pid, 9)
                proc.wait(timeout=10)


def _check_status_passthrough() -> None:
    """The wrapper passes the exit code through. Pipelines are checked in bash with pipefail."""
    for shell in _shells():
        script = marked_command("exit 42", uuid.uuid4().hex)
        done = subprocess.run([shell, "-c", script], timeout=30)  # noqa: S603
        if done.returncode != 42:
            failures.append(f"{shell}: 종료 코드가 42 가 아니라 {done.returncode}")

    if Path("/bin/bash").exists():
        # Include the prefix harbor really adds (`BaseInstalledAgent._exec`).
        script = "set -o pipefail; " + marked_command("(exit 7) | cat", uuid.uuid4().hex)
        done = subprocess.run(["/bin/bash", "-c", script], timeout=30)  # noqa: S603
        if done.returncode != 7:
            failures.append(f"파이프라인 종료 코드가 7 이 아니라 {done.returncode}")


def _check_stale_marker() -> None:
    """Cleanup does not succeed on a marker left by an install stage command."""
    root, child, grandchild = _spawn_tree(uuid.uuid4().hex)
    try:
        done = _run_halt(1, uuid.uuid4().hex)
        if done.returncode == 0:
            failures.append(f"낡은 표로 정리가 성공했다: {done.stdout}")
        if not _alive(root.pid):
            failures.append("낡은 표인데 셸을 멈췄다")
    finally:
        for pid in (grandchild, child, root.pid):
            with contextlib.suppress(OSError):
                os.kill(pid, 9)
        root.wait(timeout=10)


class _StopAgent(HaltOnCancel, _StubBase):
    HALT_SIGNALS = ("STOP", "KILL")


def _check_signals_wiring() -> None:
    """Signals the adapter picks go on the cleanup command in
    that order; others get TERM then KILL."""
    for agent, expected in (
        (_StopAgent(cancel=True), "STOP KILL"),
        (_Agent(cancel=True), "TERM KILL"),
    ):
        env = _StubEnv()
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(agent.exec_as_agent(env, command="run-me"))
        if not env.execs or f"for sig in {expected};" not in str(env.execs[0]["command"]):
            failures.append(f"{type(agent).__name__}: 정리 명령의 신호가 {expected} 가 아님")


# Tears down its service on TERM, like the prime-agent kernel; the service is out of depth.
_CLEANS_UP_ON_TERM = """
import os, signal, subprocess, sys, time
service = subprocess.Popen(["sleep", "60"], start_new_session=True)
with open(sys.argv[1], "w") as out:
    out.write(str(service.pid))
def stop(*_):
    os.killpg(service.pid, signal.SIGKILL)
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
while True:
    time.sleep(1)
"""


def _check_stop_skips_cleanup() -> None:
    """KILL after TERM kills the service, KILL after STOP leaves
    it; depth 1 reaches that process."""
    for signals, service_survives in ((DEFAULT_SIGNALS, False), (("STOP", "KILL"), True)):
        token = uuid.uuid4().hex
        script = Path(f"/tmp/.halt-cleanup-{token}.py")
        pidfile = Path(f"/tmp/.halt-service-{token}.pid")
        script.write_text(_CLEANS_UP_ON_TERM)
        root = subprocess.Popen(  # noqa: S603
            ["/bin/sh", "-c", marked_command(f"{sys.executable} {script} {pidfile}", token)]
        )
        service = 0
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not service:
                if pidfile.exists() and pidfile.read_text():
                    service = int(pidfile.read_text())
                time.sleep(0.1)
            if not service:
                failures.append(f"{signals}: 시험용 서비스를 띄우지 못했다")
                continue
            done = _run_halt(1, token, signals)
            if done.returncode != 0:
                failures.append(f"{signals}: 정리가 실패로 끝남 ({done.returncode}) {done.stderr}")
            if _alive(service) is not service_survives:
                state = "죽었다" if service_survives else "살아 있다"
                failures.append(f"{signals}: 서비스({service}) 가 {state}")
        finally:
            for pid in (service, root.pid):
                with contextlib.suppress(OSError):
                    if pid:
                        os.kill(pid, 9)
            root.wait(timeout=10)
            script.unlink(missing_ok=True)
            pidfile.unlink(missing_ok=True)


# Each adapter's comment explains its depth. `prime-agent` is checked only for depth and signals.
_RUNTIMES = (
    ("claude_code_agent", "ClaudeCodeAgent", 1, DEFAULT_SIGNALS, "claude", "ANTHROPIC_API_KEY"),
    (
        "mini_swe_agent_agent",
        "MiniSweAgentAgent",
        1,
        DEFAULT_SIGNALS,
        "mini-swe-agent",
        "OPENAI_API_KEY",
    ),
    (
        "openhands_agent",
        "OpenHandsAgent",
        1,
        DEFAULT_SIGNALS,
        "/opt/openhands-venv/bin/python -m openhands.core.main",
        "LLM_API_KEY",
    ),
    ("codex_agent", "CodexAgent", 2, DEFAULT_SIGNALS, "codex exec", "OPENAI_API_KEY"),
    ("hermes_agent", "HermesAgent", 1, DEFAULT_SIGNALS, "hermes --yolo chat", "OPENAI_API_KEY"),
    ("openclaw_agent", "OpenClawAgent", 1, DEFAULT_SIGNALS, "openclaw agent", "OPENAI_API_KEY"),
    ("prime_agent", "PrimeAgent", 5, ("STOP", "KILL"), None, None),
)


class _RecordingEnv:
    """Records the commands and env upstream `run` sends."""

    default_user = None

    class capabilities:  # noqa: N801 - attribute name upstream reads
        mounted = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def exec(self, command=None, env=None, **_kw):
        self.calls.append((command or "", dict(env or {})))
        # Upstream codex stops before the run command without the agent's uid and gid.
        if "CODEX_RUNTIME_ID" in (command or ""):
            return ExecResult(stdout="\nCODEX_RUNTIME_ID 0 0\n", stderr="", return_code=0)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def upload_file(self, *_a, **_kw):
        return None

    async def upload_dir(self, *_a, **_kw):
        return None


def _agent_segment(command: str, executable: str) -> bool:
    """The marked shell calls `executable` directly as a pipeline
    segment; only env assignments may precede it."""
    body = "\n".join(
        line
        for line in command.splitlines()[1:]
        if line and not line.startswith(("__studio_status=", "exit $"))
    )
    # A backtick assignment with spaces in its value (openhands'
    # USER=`id -un`) counts as an assignment too.
    head = r"(?:^|\||;|&&)\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:`[^`]*`|\S*)\s+)*"
    return re.search(head + re.escape(executable) + r"(?:\s|$)", body, re.MULTILINE) is not None


def _check_runtimes() -> None:
    """Task container runtimes go through cleanup with their set depth and signals, and run in the
    shape the depth assumes."""
    import importlib
    import tempfile

    from harbor.models.agent.context import AgentContext

    for module, name, depth, signals, executable, key in _RUNTIMES:
        cls = getattr(importlib.import_module(f"agents.{module}"), name)
        if cls.__mro__[1] is not HaltOnCancel:
            failures.append(f"{name}: HaltOnCancel 이 상속 목록 맨 앞이 아님 {cls.__mro__[:3]}")
        if getattr(cls, "HALT_TREE_DEPTH", None) != depth:
            failures.append(
                f"{name}: 깊이가 {depth} 가 아니라 {getattr(cls, 'HALT_TREE_DEPTH', None)}"
            )
        if tuple(getattr(cls, "HALT_SIGNALS", ())) != signals:
            failures.append(
                f"{name}: 신호가 {signals} 가 아니라 {getattr(cls, 'HALT_SIGNALS', None)}"
            )
        if executable is None:
            continue

        had_key = os.environ.get(key)
        os.environ.setdefault(key, "not-a-real-key")
        env = _RecordingEnv()
        # claude-code rejects a non-Anthropic provider name without an Anthropic-compatible URL.
        model = "claude-sonnet-4-5" if name == "ClaudeCodeAgent" else "openai/gpt-5"
        try:
            agent = cls(logs_dir=Path(tempfile.mkdtemp()), model_name=model, version="1.0.0")
            asyncio.run(agent.run("x", env, AgentContext()))
        except Exception as exc:  # noqa: BLE001 - report exactly what blocked it
            failures.append(f"{name}: 상류 run 을 돌리지 못했다: {type(exc).__name__}: {exc}")
            continue
        finally:
            if had_key is None:
                os.environ.pop(key, None)

        runs = [e for c, e in env.calls if PID_PATH in c and _agent_segment(c, executable)]
        if not runs:
            failures.append(
                f"{name}: 표시한 셸이 `{executable}` 을 파이프라인 구간으로 바로 부르지 않는다"
            )
            continue
        if module == "openclaw_agent" and runs[0].get("OPENCLAW_NO_RESPAWN") != "1":
            failures.append(f"{name}: 실행 명령에 OPENCLAW_NO_RESPAWN=1 이 없다")


def main() -> int:
    _check_normal_run()
    _check_cancelled_run()
    _check_halt_failure()
    _check_signals_wiring()
    _check_runtimes()

    previous = Path(PID_PATH).read_text() if Path(PID_PATH).exists() else None
    try:
        _check_status_passthrough()
        _check_marker_is_shell()
        _check_stale_marker()
        _check_depth(1, grandchild_survives=True)
        _check_depth(2, grandchild_survives=False)
        _check_stop_skips_cleanup()
    finally:
        if previous is None:
            Path(PID_PATH).unlink(missing_ok=True)
        else:
            Path(PID_PATH).write_text(previous)

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 정상 실행 무개입, PID 기록, 취소 시 정리 후 재발생, 표·깊이 배선, 정리 결과 기록, "
        "정리 실패의 예외 종류, 기록된 PID 가 셸, 종료 코드 보존, 낡은 표 거부, "
        "깊이 1·2 의 멈춤 범위, 어댑터가 고른 신호, STOP 이 정리 코드를 건너뜀, "
        "task 컨테이너 runtime 의 상속·깊이·신호·실행 모양"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
