#!/usr/bin/env python3
"""Regression tests that task container commands are awaited to the end across exec disconnects.

A disconnected exec also returns 0, so only the end marker means the command finished; grading
must not start while the agent is still working.

Real shell tests need `/proc` (Linux).

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_detached_exec.py
"""

import asyncio
import base64
import logging
import os
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.agents.terminus_2.tmux_session import TmuxSession
from harbor.environments.base import ExecResult
from harbor.environments.gke import GKEEnvironment, GKEExecStreamClosedError, GKEPodNotFoundError

from agents import detached_exec
from agents.detached_exec import ExecLostError, detached_command, finished
from agents.halt_on_cancel import PID_PATH, halt_command, marked_command

failures: list[str] = []


def _done(stdout: str, code: int, token: str, stderr: str | None = None) -> ExecResult:
    """Result of an exec that ran to the end. Appends the marker the wrapped command prints last."""
    return ExecResult(
        stdout=f"{stdout}\n{detached_exec._DONE} {token} {code}\n", stderr=stderr, return_code=0
    )


class _Env:
    """A GKE environment stand-in with only the attributes `exec_detached` reads."""

    def __init__(self, compose: bool = False) -> None:
        self._compose_mode = compose
        self.pod_name = "task--env"
        self.logger = logging.getLogger("detached-exec-test")
        self.logger.addHandler(logging.NullHandler())
        self.logger.propagate = False


class _Catcher(logging.Handler):
    """Captures the warnings `exec_detached` leaves."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _Original:
    """Stand-in for the original `GKEEnvironment.exec`. Gives preset answers in order and records
    the commands received.

    A function answer gets the command's token; a float is an exec open that long that closed with
    0 and no marker; a (seconds, result) pair waits first. Exception results are raised.
    """

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, object]] = []

    async def __call__(self, environment, command, cwd=None, env=None, timeout_sec=None, user=None):
        self.calls.append(
            {"command": command, "timeout_sec": timeout_sec, "user": user, "cwd": cwd, "env": env}
        )
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(answer):
            answer = answer(_token(command))
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, float):
            await asyncio.sleep(answer)
            return ExecResult(stdout=None, stderr="slow", return_code=0)
        if isinstance(answer, tuple):
            delay, result = answer
            await asyncio.sleep(delay)
            if isinstance(result, BaseException):
                raise result
            return result
        return answer


def _token(command: str) -> str:
    """Extracts the token from the wrapped command's directory name."""
    return command.split(detached_exec._DIR_PREFIX, 1)[1].split()[0].strip("'")


def _run(original: _Original, environment: _Env | None = None, **kwargs) -> ExecResult:
    detached_exec._ORIGINAL_EXEC = original
    return asyncio.run(detached_exec.exec_detached(environment or _Env(), "run-me", **kwargs))


def _check_normal() -> None:
    original = _Original(lambda t: _done("out\nlast", 3, t, stderr="err"))
    result = _run(original, user="agent")
    if (result.stdout, result.stderr, result.return_code) != ("out\nlast", "err", 3):
        failures.append(f"정상 결과가 명령이 낸 그대로가 아님: {result}")
    if len(original.calls) != 1:
        failures.append(f"끊김 없는 명령에 exec 가 {len(original.calls)}개")
    call = original.calls[0]
    if call["env"] != {detached_exec._COMMAND_ENV: "run-me"} or call["user"] != "agent":
        failures.append(f"원래 명령이나 사용자가 넘어가지 않음: {call}")
    if "run-me" in str(call["command"]):
        failures.append("명령이 감싼 스크립트 안에도 들어감 (exec URL 에서 한 번 더 인용된다)")


def _check_cleanup_large_output() -> None:
    big = "x" * (detached_exec.CLEANUP_BYTES + 1)
    original = _Original(
        lambda t: _done(big, 0, t), ExecResult(stdout="", stderr=None, return_code=0)
    )
    result = _run(original)
    if result.stdout != big:
        failures.append("큰 출력이 그대로 돌아오지 않음")
    if len(original.calls) != 2:
        failures.append(f"큰 출력 뒤 지우는 exec 가 하나가 아님: {len(original.calls)}")
        return
    token = _token(str(original.calls[0]["command"]))
    if original.calls[1]["command"] != f"rm -rf {detached_exec._DIR_PREFIX}{token}":
        failures.append(f"지우는 exec 가 그 명령의 디렉터리를 겨누지 않음: {original.calls[1]}")


def _check_cleanup_multibyte() -> None:
    # 90,000 bytes but 30,000 characters, so counting characters would miss the threshold.
    text = "가" * 30000
    original = _Original(lambda t: _done(text, 0, t), ExecResult(stdout="", return_code=0))
    _run(original)
    if len(original.calls) != 2:
        failures.append(f"문턱을 넘는 다국어 출력 뒤 지우는 exec 가 없음: {len(original.calls)}")


def _check_cleanup_stderr_only() -> None:
    err = "e" * (detached_exec.CLEANUP_BYTES + 1)
    original = _Original(
        lambda t: _done("", 0, t, stderr=err), ExecResult(stdout="", return_code=0)
    )
    result = _run(original)
    if result.stderr != err:
        failures.append("큰 stderr 가 그대로 돌아오지 않음")
    if len(original.calls) != 2 or not str(original.calls[-1]["command"]).startswith("rm -rf "):
        failures.append(f"stderr 만 큰 출력 뒤 지우는 exec 가 없음: {len(original.calls)}")


def _check_cleanup_sum() -> None:
    # Each stream is under the threshold (65,536 bytes), but the sum exceeds it.
    half = "x" * 40000
    original = _Original(
        lambda t: _done(half, 0, t, stderr=half), ExecResult(stdout="", return_code=0)
    )
    result = _run(original)
    if (result.stdout, result.stderr) != (half, half):
        failures.append("두 스트림 합이 큰 출력이 그대로 돌아오지 않음")
    if len(original.calls) != 2:
        failures.append(f"두 스트림 합이 문턱을 넘는데 지우는 exec 가 없음: {len(original.calls)}")


def _check_cleanup_user() -> None:
    big = "x" * (detached_exec.CLEANUP_BYTES + 1)
    original = _Original(lambda t: _done(big, 0, t), ExecResult(stdout="", return_code=0))
    _run(original, user="root")
    users = [c["user"] for c in original.calls]
    if users != ["root", "root"]:
        failures.append(f"지우는 exec 가 명령과 같은 사용자로 돌지 않음: {users}")


def _check_cleanup_failure_keeps_result() -> None:
    big = "x" * (detached_exec.CLEANUP_BYTES + 1)
    original = _Original(lambda t: _done(big, 7, t, stderr="e"), GKEExecStreamClosedError("closed"))
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"지우기의 연결 오류가 결과를 덮음: {type(exc).__name__}: {exc}")
        return
    if (result.stdout, result.stderr, result.return_code) != (big, "e", 7):
        failures.append("지우기가 실패한 뒤 명령의 결과가 그대로가 아님")


def _check_cwd_env_passthrough() -> None:
    original = _Original(ExecResult(stdout="", return_code=0), lambda t: _done("whole", 0, t))
    _run(original, cwd="/workspace/task", env={"MODE": "eval"})
    got = [(c["cwd"], c["env"]) for c in original.calls]
    expected = ("/workspace/task", {"MODE": "eval", detached_exec._COMMAND_ENV: "run-me"})
    if got != [expected] * 2:
        failures.append(f"cwd 나 env 가 처음 exec 또는 다시 붙는 exec 에 그대로 가지 않음: {got}")


def _check_partial_after_marker() -> None:
    original = _Original(
        lambda t: ExecResult(stdout=f"prefix\n{detached_exec._DONE} {t} 7\npartial", return_code=0),
        lambda t: _done("whole", 0, t),
    )
    result = _run(original)
    if result.stdout != "whole" or len(original.calls) != 2:
        failures.append(f"표지 뒤에 글자가 붙은 응답을 끝으로 봄: {result}, {len(original.calls)}")


def _check_reattach_warning() -> None:
    env = _Env()
    catcher = _Catcher()
    env.logger.addHandler(catcher)
    try:
        _run(
            _Original(ExecResult(stdout="", return_code=0), lambda t: _done("w", 0, t)),
            environment=env,
        )
        cut = [r.getMessage() for r in catcher.records]
        catcher.records.clear()
        _run(_Original(lambda t: _done("w", 0, t)), environment=env)
        clean = [r.getMessage() for r in catcher.records]
    finally:
        env.logger.removeHandler(catcher)
    if len(cut) != 1 or not cut[0].startswith("exec reattach"):
        failures.append(f"끊긴 뒤 exec reattach 경고가 한 줄이 아님: {cut}")
    if clean:
        failures.append(f"끊김 없는 명령에 경고가 남음: {clean}")


def _check_outside_script_failure() -> None:
    # The `cd` before the script fails: no marker, but a real exit code and string stdout.
    failed = ExecResult(stdout="", stderr="sh: 1: cd: can't cd to /nope", return_code=2)
    original = _Original(failed)
    try:
        result = _run(original, cwd="/nope")
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"스크립트 밖 실패를 끊김으로 다시 보냄: {type(exc).__name__}: {exc}")
        return
    if result != failed or len(original.calls) != 1:
        failures.append(
            f"스크립트 밖 실패를 원본처럼 돌려주지 않음: {result}, {len(original.calls)}"
        )


def _check_cut_then_reattach() -> None:
    original = _Original(
        ExecResult(stdout="partial", stderr=None, return_code=0),
        lambda t: _done("whole", 0, t),
    )
    result = _run(original)
    if result.stdout != "whole" or len(original.calls) != 2:
        failures.append(f"표지 없는 exit 0 을 끊김으로 보지 않음: {result}, {len(original.calls)}")
    elif original.calls[0]["command"] != original.calls[1]["command"]:
        failures.append("다시 붙는 exec 가 같은 명령을 보내지 않음 (같은 디렉터리를 기다려야 한다)")


def _check_failed_reattach_continues() -> None:
    original = _Original(
        ExecResult(stdout="", stderr=None, return_code=0),
        GKEExecStreamClosedError("closed"),
        ExecResult(stdout=None, stderr="Pod unavailable: No agent available.", return_code=1),
        lambda t: _done("whole", 0, t),
    )
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001 - record what was raised as is
        failures.append(f"다시 붙는 exec 의 실패에서 멈춤: {type(exc).__name__}: {exc}")
        return
    if result.stdout != "whole" or len(original.calls) != 4:
        failures.append(f"실패한 시도 뒤 이어지지 않음: {result}, {len(original.calls)}")


def _check_cleanup_pod_gone_keeps_result() -> None:
    big = "x" * (detached_exec.CLEANUP_BYTES + 1)
    original = _Original(lambda t: _done(big, 7, t, stderr="e"), GKEPodNotFoundError("gone"))
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"지우기 중 pod 소멸이 결과를 덮음: {type(exc).__name__}: {exc}")
        return
    if (result.stdout, result.stderr, result.return_code) != (big, "e", 7):
        failures.append("지우기 중 pod 이 사라진 뒤 명령의 결과가 그대로가 아님")


def _check_pod_gone() -> None:
    """When the original judges the pod gone, it does not reattach and that exception propagates as
    is."""
    original = _Original(GKEPodNotFoundError("Pod task--env no longer exists"))
    try:
        _run(original)
    except GKEPodNotFoundError:
        pass
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"pod 소멸이 {type(exc).__name__} 으로 오름: {exc}")
    else:
        failures.append("사라진 pod 에서 결과를 돌려줌")
    if len(original.calls) != 1:
        failures.append(f"사라진 pod 에 다시 붙음: exec {len(original.calls)}개")


def _check_unreachable() -> None:
    original = _Original(ExecResult(stdout=None, stderr="Pod not found (404).", return_code=1))
    window = detached_exec.RETRY_SEC
    detached_exec.RETRY_SEC = 0.05
    try:
        _run(original)
    except ExecLostError as exc:
        if isinstance(exc, NonZeroAgentExitCodeError):
            failures.append("닿지 않음이 harbor 가 삼키는 예외 종류로 오름")
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"닿지 않음이 {type(exc).__name__} 으로 오름: {exc}")
    else:
        failures.append("닿지 않는 pod 에서 결과를 돌려줌")
    finally:
        detached_exec.RETRY_SEC = window
    if len(original.calls) < 2:
        failures.append(f"한도 안에서 다시 시도하지 않음: {len(original.calls)}")


def _check_lost() -> None:
    original = _Original(
        lambda t: ExecResult(stdout=f"{detached_exec._LOST} {t}\n", stderr=None, return_code=0)
    )
    try:
        _run(original)
    except ExecLostError:
        pass
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"사라진 명령이 {type(exc).__name__} 으로 오름: {exc}")
    else:
        failures.append("종료 코드 없이 사라진 명령을 끝난 것으로 봄")
    if len(original.calls) != 1:
        failures.append(f"사라진 명령을 다시 기다림: {len(original.calls)}")


def _check_nowrite() -> None:
    original = _Original(
        lambda t: ExecResult(
            stdout=f"{detached_exec._NOWRITE} {t}\n",
            stderr="mkdir: cannot create directory: No space left on device",
            return_code=1,
        )
    )
    try:
        _run(original)
    except ExecLostError as exc:
        if "No space left" not in str(exc):
            failures.append(f"쓰기 실패의 원인이 예외 글에 없음: {exc}")
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"쓰기 실패가 {type(exc).__name__} 으로 오름: {exc}")
    else:
        failures.append("쓰기 실패를 끝난 명령으로 봄")
    if len(original.calls) != 1:
        failures.append(f"쓰기 실패를 다시 보냄: {len(original.calls)}")


def _check_lost_text_in_partial_output() -> None:
    """Even if script text mixes into cut-off partial output, it is not taken as a vanished command
    and reattaches."""
    original = _Original(
        lambda t: ExecResult(
            stdout=f'root 7 bash -c D=... echo "{detached_exec._LOST} {t}" exit 0\npart',
            stderr=None,
            return_code=0,
        ),
        lambda t: _done("whole", 0, t),
    )
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"부분 출력의 표지 글자를 사라진 명령으로 읽음: {type(exc).__name__}")
        return
    if result.stdout != "whole" or len(original.calls) != 2:
        failures.append(f"부분 출력 뒤 다시 붙지 않음: {result}, {len(original.calls)}")


def _check_timeout() -> None:
    original = _Original(0.4)
    started = time.monotonic()
    result = _run(original, timeout_sec=1)
    if result.return_code != 124 or "timed out after 1 seconds" not in (result.stderr or ""):
        failures.append(f"시간 초과 결과가 원본과 다름: {result}")
    if time.monotonic() - started > 5:
        failures.append("시간 초과가 시한을 크게 넘겨 돌아옴")
    if any(call["timeout_sec"] is None for call in original.calls):
        failures.append("남은 시간이 원본 exec 에 넘어가지 않음")


def _check_timeout_zero() -> None:
    original = _Original(lambda t: _done("ok", 0, t))
    result = _run(original, timeout_sec=0)
    if result.stdout != "ok" or [c["timeout_sec"] for c in original.calls] != [None]:
        failures.append(f"시한 0 을 시한 없음으로 돌리지 않음: {result}, {original.calls}")


def _check_timeout_from_original() -> None:
    original = _Original(
        ExecResult(stdout=None, stderr="Command timed out after 1 seconds", return_code=124)
    )
    result = _run(original, timeout_sec=30)
    if result.return_code != 124 or "timed out after 30 seconds" not in (result.stderr or ""):
        failures.append(f"원본의 시간 초과가 이 호출의 시간 초과로 오지 않음: {result}")
    if len(original.calls) != 1:
        failures.append(f"원본의 시간 초과 뒤 다시 붙음: {len(original.calls)}")


def _check_repeated_short_cuts() -> None:
    # Six 0.03-second connections closing with 0 and no marker exceed the 0.05-second limit.
    original = _Original(*([0.03] * 6), lambda t: _done("whole", 0, t))
    window = detached_exec.RETRY_SEC
    detached_exec.RETRY_SEC = 0.05
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"짧은 끊김이 이어져 포기함: {type(exc).__name__}: {exc}")
        return
    finally:
        detached_exec.RETRY_SEC = window
    if result.stdout != "whole" or len(original.calls) != 7:
        failures.append(f"짧은 끊김 뒤 끝을 받지 못함: {result}, {len(original.calls)}")


def _check_quick_cuts_reset() -> None:
    # 6 short disconnects, a long connection, then 6 more: the long one must restart the count.
    quick = ExecResult(stdout="", return_code=0)
    original = _Original(*([quick] * 6), 0.06, *([quick] * 6), lambda t: _done("whole", 0, t))
    window = detached_exec.RETRY_SEC
    detached_exec.RETRY_SEC = 0.05
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"긴 연결 뒤에도 짧은 끊김의 셈이 이어짐: {type(exc).__name__}: {exc}")
        return
    finally:
        detached_exec.RETRY_SEC = window
    if result.stdout != "whole":
        failures.append(f"짧은 끊김 셈을 다시 시작한 뒤 끝을 받지 못함: {result}")


def _check_slow_unreachable() -> None:
    # Slow failing connections; restarting the window on elapsed time alone would resend forever.
    slow = (0.06, ExecResult(stdout=None, stderr="API error (500)", return_code=1))
    original = _Original(slow)
    detached_exec._ORIGINAL_EXEC = original
    window = detached_exec.RETRY_SEC
    detached_exec.RETRY_SEC = 0.05
    try:
        asyncio.run(asyncio.wait_for(detached_exec.exec_detached(_Env(), "run-me"), 5))
    except ExecLostError:
        pass
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"오래 걸린 연결 실패가 이어져도 포기하지 않음: {type(exc).__name__}")
    else:
        failures.append("오래 걸린 연결 실패 뒤 결과를 돌려줌")
    finally:
        detached_exec.RETRY_SEC = window
    if len(original.calls) > 3:
        failures.append(f"오래 걸린 연결 실패를 {len(original.calls)}번 다시 보냄")


def _check_long_stream_closed() -> None:
    # A stream that stood past the limit before `GKEExecStreamClosedError` restarts the window.
    original = _Original(
        ExecResult(stdout=None, stderr="API error (500)", return_code=1),
        (0.06, GKEExecStreamClosedError("Kubernetes exec stream receive failed")),
        lambda t: _done("whole", 7, t),
    )
    window = detached_exec.RETRY_SEC
    detached_exec.RETRY_SEC = 0.05
    try:
        result = _run(original)
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"오래 서 있다 끊긴 스트림을 연결 실패로 셈: {type(exc).__name__}: {exc}")
        return
    finally:
        detached_exec.RETRY_SEC = window
    if (result.stdout, result.return_code) != ("whole", 7):
        failures.append(f"오래 서 있다 끊긴 스트림 뒤 끝을 받지 못함: {result}")


def _check_remaining_timeout() -> None:
    # A disconnect at 1.2 of 3 seconds leaves about 1.8, rounded up to 2.
    original = _Original(1.2, lambda t: _done("whole", 0, t))
    result = _run(original, timeout_sec=3)
    got = [c["timeout_sec"] for c in original.calls]
    if result.stdout != "whole" or got != [3, 2]:
        failures.append(f"다시 붙는 exec 에 남은 시한이 가지 않음: {got}, {result}")


def _check_endless_short_cuts() -> None:
    original = _Original(ExecResult(stdout="", stderr=None, return_code=0))
    detached_exec._ORIGINAL_EXEC = original
    try:
        asyncio.run(asyncio.wait_for(detached_exec.exec_detached(_Env(), "run-me"), 10))
    except ExecLostError:
        pass
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"끝없는 짧은 끊김이 {type(exc).__name__} 으로 끝남: {exc}")
    else:
        failures.append("끝없는 짧은 끊김에서 결과를 돌려줌")
    if len(original.calls) != detached_exec.QUICK_CUT_LIMIT + 1:
        failures.append(f"짧은 끊김을 {len(original.calls)}번 받음")


def _check_cancel() -> None:
    original = _Original(asyncio.CancelledError())
    try:
        _run(original)
    except asyncio.CancelledError:
        pass
    except BaseException as exc:  # noqa: BLE001
        failures.append(f"취소가 {type(exc).__name__} 으로 바뀜: {exc}")
    else:
        failures.append("취소가 삼켜짐")


def _check_compose_untouched() -> None:
    original = _Original(ExecResult(stdout="x", stderr=None, return_code=0))
    result = _run(
        original,
        environment=_Env(compose=True),
        cwd="/workspace/task",
        env={"MODE": "eval"},
        user="agent",
        timeout_sec=30,
    )
    call = original.calls[0]
    if call["command"] != "run-me" or result.stdout != "x":
        failures.append(f"compose task 의 명령을 감쌈: {call}")
    want = {"cwd": "/workspace/task", "env": {"MODE": "eval"}, "user": "agent", "timeout_sec": 30}
    if {k: call[k] for k in want} != want:
        failures.append(f"compose task 의 실행 인자가 원본에 그대로 가지 않음: {call}")


def _check_installed() -> None:
    detached_exec.install()
    if GKEEnvironment.exec is not detached_exec.exec_detached:
        failures.append("install 이 GKEEnvironment.exec 를 바꾸지 않음")


def _check_paste_chunk_url() -> None:
    """The URL of the exec wrapping the chunk command harbor's paste path builds is below the
    smallest size observed to get 413. Random bytes give the most URL-escaped `+` and `/`."""
    detached_exec.install()
    chunk_len = TmuxSession._PASTE_BASE64_CHUNK_LEN
    chunk = base64.b64encode(os.urandom(chunk_len)).decode()[:chunk_len]
    paste = f"printf %s {chunk} | base64 -d >> /tmp/.harbor-tmux-paste-{uuid.uuid4().hex}"
    value = (
        f"cd /app && {detached_exec._COMMAND_ENV}={shlex.quote(paste)} "
        f"bash -c {shlex.quote(detached_command(uuid.uuid4().hex))}"
    )
    size = len(urlencode([("command", "sh"), ("command", "-c"), ("command", value)]))
    if size >= 58_047:
        failures.append(f"paste 조각({chunk_len}자)을 감싼 exec 의 URL 이 {size} 바이트")


# Keystrokes that got 413: 6,190 characters with 1,082 single quotes, base64 for line length.
_TRIAL_KEYSTROKES = base64.b64decode(
    "cHl0aG9uMyAtIDw8J1BZJwppbXBvcnQgbmgzCnM9JycnPCFkb2N0eXBlIGh0bWw+CjxodG1sIGxh"
    "bmc9ImVuIiBtYW5pZmVzdD0ieC5tYW5pZmVzdCI+CjxoZWFkPjxtZXRhIGNoYXJzZXQ9dXRmLTg+"
    "PHRpdGxlPlQ8L3RpdGxlPjxiYXNlIGhyZWY9L3gvPjxsaW5rIHJlbD1zdHlsZXNoZWV0IGhyZWY9"
    "c3R5bGUuY3NzPjxzdHlsZT5we2NvbG9yOnJlZH08L3N0eWxlPjwvaGVhZD4KPGJvZHkgY2xhc3M9"
    "eD4gIDwhLS0gYyAtLT4gPHAgb25jbGljaz14IHN0eWxlPSJjb2xvcjpyZWQ7YmFja2dyb3VuZDp1"
    "cmwoeC5wbmcpIj5vazwvcD4KPHRhYmxlPjxjYXB0aW9uPmM8L2NhcHRpb24+PGNvbGdyb3VwPjxj"
    "b2w+PC9jb2xncm91cD48dGhlYWQ+PHRyPjx0aD5oPC90aD48L3RyPjwvdGhlYWQ+PHRib2R5Pjx0"
    "cj48dGQ+ZDwvdGQ+PC90cj48L3Rib2R5PjwvdGFibGU+Cjxmb3JtIGFjdGlvbj0veCBtZXRob2Q9"
    "cG9zdD48aW5wdXQgbmFtZT1hIHJlcXVpcmVkPjx0ZXh0YXJlYT48L3RleHRhcmVhPjxzZWxlY3Q+"
    "PG9wdGlvbj4xPC9vcHRpb24+PC9zZWxlY3Q+PGJ1dHRvbiB0eXBlPWJ1dHRvbj5iPC9idXR0b24+"
    "PC9mb3JtPgo8YSBocmVmPS94IHRhcmdldD1fYmxhbmsgZG93bmxvYWQgcmVsPWV4dGVybmFsPng8"
    "L2E+PGltZyBzcmM9L3gucG5nIGFsdD14IHdpZHRoPTEgaGVpZ2h0PTEgdXNlbWFwPSNtIGxvYWRp"
    "bmc9bGF6eT4KPGlmcmFtZSBzcmM9L2ZyYW1lIHRpdGxlPXQgc2FuZGJveCBhbGxvd2Z1bGxzY3Jl"
    "ZW4+PC9pZnJhbWU+PG9iamVjdCBkYXRhPS94LnBkZiB0eXBlPWFwcGxpY2F0aW9uL3BkZj48L29i"
    "amVjdD48ZW1iZWQgc3JjPS94LnN2ZyB0eXBlPWltYWdlL3N2Zyt4bWw+Cjxzdmcgdmlld0JveD0i"
    "MCAwIDEgMSIgcm9sZT1pbWcgYXJpYS1sYWJlbD14PjxzdHlsZT4uYXtmaWxsOnJlZH08L3N0eWxl"
    "PjxhIGhyZWY9L3g+PHBhdGggZD0iTTAgMCIgZmlsbD1yZWQ+PC9wYXRoPjwvYT48L3N2Zz4KPG1h"
    "dGggZGlzcGxheT1ibG9jaz48bWk+eDwvbWk+PC9tYXRoPgo8dGVtcGxhdGU+PHA+dDwvcD48L3Rl"
    "bXBsYXRlPjxkZXRhaWxzIG9wZW4+PHN1bW1hcnk+czwvc3VtbWFyeT54PC9kZXRhaWxzPjxkaWFs"
    "b2cgb3Blbj54PC9kaWFsb2c+CjwvYm9keT48L2h0bWw+JycnCnRhZ3MgPSB7J2h0bWwnLCdoZWFk"
    "JywnYm9keScsJ3RpdGxlJywnYmFzZScsJ2xpbmsnLCdtZXRhJywnc3R5bGUnLCdhJywnYWJicics"
    "J2Fjcm9ueW0nLCdhZGRyZXNzJywnYXJlYScsJ2FydGljbGUnLCdhc2lkZScsJ2F1ZGlvJywnYics"
    "J2Jhc2Vmb250JywnYmRpJywnYmRvJywnYmlnJywnYmxvY2txdW90ZScsJ2JvZHknLCdicicsJ2J1"
    "dHRvbicsJ2NhbnZhcycsJ2NhcHRpb24nLCdjZW50ZXInLCdjaXRlJywnY29kZScsJ2NvbCcsJ2Nv"
    "bGdyb3VwJywnZGF0YScsJ2RhdGFsaXN0JywnZGQnLCdkZWwnLCdkZXRhaWxzJywnZGZuJywnZGlh"
    "bG9nJywnZGlyJywnZGl2JywnZGwnLCdkdCcsJ2VtJywnZmllbGRzZXQnLCdmaWdjYXB0aW9uJywn"
    "ZmlndXJlJywnZm9udCcsJ2Zvb3RlcicsJ2Zvcm0nLCdoMScsJ2gyJywnaDMnLCdoNCcsJ2g1Jywn"
    "aDYnLCdoZWFkZXInLCdoZ3JvdXAnLCdocicsJ2knLCdpbWcnLCdpbnB1dCcsJ2lucycsJ2tiZCcs"
    "J2xhYmVsJywnbGVnZW5kJywnbGknLCdtYWluJywnbWFwJywnbWFyaycsJ21lbnUnLCdtZXRlcics"
    "J25hdicsJ29sJywnb3B0Z3JvdXAnLCdvcHRpb24nLCdvdXRwdXQnLCdwJywncGljdHVyZScsJ3By"
    "ZScsJ3Byb2dyZXNzJywncScsJ3JwJywncnQnLCdydWJ5JywncycsJ3NhbXAnLCdzZWFyY2gnLCdz"
    "ZWN0aW9uJywnc2VsZWN0Jywnc21hbGwnLCdzb3VyY2UnLCdzcGFuJywnc3RyaWtlJywnc3Ryb25n"
    "Jywnc3ViJywnc3VtbWFyeScsJ3N1cCcsJ3RhYmxlJywndGJvZHknLCd0ZCcsJ3RlbXBsYXRlJywn"
    "dGV4dGFyZWEnLCd0Zm9vdCcsJ3RoJywndGhlYWQnLCd0aW1lJywndHInLCd0cmFjaycsJ3R0Jywn"
    "dScsJ3VsJywndmFyJywndmlkZW8nLCd3YnInLCdzdmcnLCdtYXRoJywnYWx0R2x5cGgnLCdhbHRH"
    "bHlwaERlZicsJ2FsdEdseXBoSXRlbScsJ2FuaW1hdGUnLCdhbmltYXRlTW90aW9uJywnYW5pbWF0"
    "ZVRyYW5zZm9ybScsJ2NpcmNsZScsJ2NsaXBQYXRoJywnZGVmcycsJ2Rlc2MnLCdlbGxpcHNlJywn"
    "ZmVCbGVuZCcsJ2ZlQ29sb3JNYXRyaXgnLCdmZUNvbXBvbmVudFRyYW5zZmVyJywnZmVDb21wb3Np"
    "dGUnLCdmZUNvbnZvbHZlTWF0cml4JywnZmVEaWZmdXNlTGlnaHRpbmcnLCdmZURpc3BsYWNlbWVu"
    "dE1hcCcsJ2ZlRGlzdGFudExpZ2h0JywnZmVEcm9wU2hhZG93JywnZmVGbG9vZCcsJ2ZlRnVuY0En"
    "LCdmZUZ1bmNCJywnZmVGdW5jRycsJ2ZlRnVuY1InLCdmZUdhdXNzaWFuQmx1cicsJ2ZlSW1hZ2Un"
    "LCdmZU1lcmdlJywnZmVNZXJnZU5vZGUnLCdmZU1vcnBob2xvZ3knLCdmZU9mZnNldCcsJ2ZlUG9p"
    "bnRMaWdodCcsJ2ZlU3BlY3VsYXJMaWdodGluZycsJ2ZlU3BvdExpZ2h0JywnZmlsdGVyJywnZm9y"
    "ZWlnbk9iamVjdCcsJ2dseXBoJywnZ2x5cGhSZWYnLCdoa2VybicsJ2ltYWdlJywnbGluZScsJ2xp"
    "bmVhckdyYWRpZW50JywnbWFya2VyJywnbWFzaycsJ21ldGFkYXRhJywnbXBhdGgnLCdwYXRoJywn"
    "cGF0dGVybicsJ3BvbHlnb24nLCdwb2x5bGluZScsJ3JhZGlhbEdyYWRpZW50JywncmVjdCcsJ3Nl"
    "dCcsJ3N0b3AnLCdzd2l0Y2gnLCdzeW1ib2wnLCd0ZXh0JywndGV4dFBhdGgnLCd0cmVmJywndHNw"
    "YW4nLCd1c2UnLCd2aWV3Jywndmtlcm4nLCdtaScsJ21vJywnbW4nLCdtcycsJ210ZXh0JywnYW5u"
    "b3RhdGlvbi14bWwnLCdtYWN0aW9uJywnc2VtYW50aWNzJ30KcHJpbnQocmVwcihuaDMuY2xlYW4o"
    "cywgdGFncz10YWdzLCBzdHJpcF9jb21tZW50cz1GYWxzZSwgbGlua19yZWw9Tm9uZSwgdXJsX3Nj"
    "aGVtZXM9eydodHRwJywnaHR0cHMnLCdtYWlsdG8nLCd0ZWwnLCdmdHAnLCdmdHBzJywnZGF0YScs"
    "J2Jsb2InLCdmaWxlJywncmVsYXRpdmUnLCdtYWduZXQnLCdiaXRjb2luJ30sIGF0dHJpYnV0ZXM9"
    "eycqJzogeydzdHlsZScsJ2lkJywnY2xhc3MnLCd0aXRsZScsJ2xhbmcnLCdkaXInLCdyb2xlJywn"
    "YXJpYS1sYWJlbCcsJ2FyaWEtbGFiZWxsZWRieScsJ2FyaWEtZGVzY3JpYmVkYnknLCdhcmlhLWhp"
    "ZGRlbicsJ2FyaWEtZXhwYW5kZWQnLCdhcmlhLWNvbnRyb2xzJywnYXJpYS1jdXJyZW50JywnYXJp"
    "YS1kZXNjcmliZWRieScsJ2RhdGEtKid9LCAnaHRtbCc6eydsYW5nJywnbWFuaWZlc3QnfSwgJ2Jh"
    "c2UnOnsnaHJlZicsJ3RhcmdldCd9LCAnbGluayc6eydyZWwnLCdocmVmJywndHlwZScsJ21lZGlh"
    "Jywnc2l6ZXMnLCdpbnRlZ3JpdHknLCdjcm9zc29yaWdpbicsJ2FzJywnaHJlZmxhbmcnfSwgJ21l"
    "dGEnOnsnY2hhcnNldCcsJ25hbWUnLCdjb250ZW50JywnaHR0cC1lcXVpdicsJ3Byb3BlcnR5J30s"
    "ICdmb3JtJzp7J2FjdGlvbicsJ21ldGhvZCcsJ2VuY3R5cGUnLCd0YXJnZXQnLCduYW1lJywnYXV0"
    "b2NvbXBsZXRlJywnbm92YWxpZGF0ZSd9LCAnaW5wdXQnOnsndHlwZScsJ25hbWUnLCd2YWx1ZScs"
    "J3BsYWNlaG9sZGVyJywncmVxdWlyZWQnLCdkaXNhYmxlZCcsJ3JlYWRvbmx5JywnY2hlY2tlZCcs"
    "J21pbicsJ21heCcsJ3N0ZXAnLCdwYXR0ZXJuJywnYXV0b2NvbXBsZXRlJywnaW5wdXRtb2RlJywn"
    "bGlzdCcsJ211bHRpcGxlJywnYWNjZXB0Jywnc3JjJywnYWx0Jywnc2l6ZSd9LCAnYnV0dG9uJzp7"
    "J3R5cGUnLCduYW1lJywndmFsdWUnLCdmb3JtJywnZm9ybWFjdGlvbicsJ2Zvcm1lbmN0eXBlJywn"
    "Zm9ybW1ldGhvZCcsJ2Zvcm1ub3ZhbGlkYXRlJywnZm9ybXRhcmdldCcsJ2Rpc2FibGVkJ30sICdh"
    "Jzp7J2hyZWYnLCd0YXJnZXQnLCdkb3dubG9hZCcsJ3JlbCcsJ2hyZWZsYW5nJywndHlwZScsJ3Bp"
    "bmcnfSwgJ2ltZyc6eydzcmMnLCdzcmNzZXQnLCdzaXplcycsJ2FsdCcsJ3dpZHRoJywnaGVpZ2h0"
    "JywndXNlbWFwJywnaXNtYXAnLCdsb2FkaW5nJywnZGVjb2RpbmcnLCdmZXRjaHByaW9yaXR5Jywn"
    "cmVmZXJyZXJwb2xpY3knLCdjcm9zc29yaWdpbid9LCAnaWZyYW1lJzp7J3NyYycsJ3NyY2RvYycs"
    "J25hbWUnLCdzYW5kYm94JywnYWxsb3cnLCdhbGxvd2Z1bGxzY3JlZW4nLCdsb2FkaW5nJywndGl0"
    "bGUnLCdyZWZlcnJlcnBvbGljeScsJ3dpZHRoJywnaGVpZ2h0J30sICdvYmplY3QnOnsnZGF0YScs"
    "J3R5cGUnLCduYW1lJywnd2lkdGgnLCdoZWlnaHQnfSwgJ2VtYmVkJzp7J3NyYycsJ3R5cGUnLCd3"
    "aWR0aCcsJ2hlaWdodCd9LCAnc291cmNlJzp7J3NyYycsJ3NyY3NldCcsJ3NpemVzJywndHlwZScs"
    "J21lZGlhJ30sICd0cmFjayc6eydzcmMnLCdraW5kJywnc3JjbGFuZycsJ2xhYmVsJywnZGVmYXVs"
    "dCd9LCAndmlkZW8nOnsnc3JjJywncG9zdGVyJywnY29udHJvbHMnLCdhdXRvcGxheScsJ2xvb3An"
    "LCdtdXRlZCcsJ3ByZWxvYWQnLCdwbGF5c2lubGluZScsJ3dpZHRoJywnaGVpZ2h0J30sICdhdWRp"
    "byc6eydzcmMnLCdjb250cm9scycsJ2F1dG9wbGF5JywnbG9vcCcsJ211dGVkJywncHJlbG9hZCd9"
    "LCAnYXJlYSc6eydocmVmJywndGFyZ2V0JywnZG93bmxvYWQnLCdyZWwnLCdzaGFwZScsJ2Nvb3Jk"
    "cycsJ2FsdCcsJ3BpbmcnfSwgJ2NvbCc6eydzcGFuJ30sJ2NvbGdyb3VwJzp7J3NwYW4nfSwndGQn"
    "OnsnY29sc3BhbicsJ3Jvd3NwYW4nLCdoZWFkZXJzJ30sJ3RoJzp7J2NvbHNwYW4nLCdyb3dzcGFu"
    "JywnaGVhZGVycycsJ3Njb3BlJywnYWJicid9LCd0aW1lJzp7J2RhdGV0aW1lJ30sJ2RhdGEnOnsn"
    "dmFsdWUnfSwnZGVsJzp7J2NpdGUnLCdkYXRldGltZSd9LCdpbnMnOnsnY2l0ZScsJ2RhdGV0aW1l"
    "J30sJ3EnOnsnY2l0ZSd9LCdibG9ja3F1b3RlJzp7J2NpdGUnfSwnb2wnOnsnc3RhcnQnLCdyZXZl"
    "cnNlZCcsJ3R5cGUnfSwnbGknOnsndmFsdWUnfSwnbWV0ZXInOnsndmFsdWUnLCdtaW4nLCdtYXgn"
    "LCdsb3cnLCdoaWdoJywnb3B0aW11bSd9LCdwcm9ncmVzcyc6eyd2YWx1ZScsJ21heCd9LCdkZXRh"
    "aWxzJzp7J29wZW4nfSwnZGlhbG9nJzp7J29wZW4nfSwnc2VsZWN0Jzp7J25hbWUnLCdtdWx0aXBs"
    "ZScsJ3NpemUnLCdkaXNhYmxlZCcsJ3JlcXVpcmVkJywnZm9ybSd9LCdvcHRpb24nOnsndmFsdWUn"
    "LCdzZWxlY3RlZCcsJ2Rpc2FibGVkJywnbGFiZWwnfSwnb3B0Z3JvdXAnOnsnbGFiZWwnLCdkaXNh"
    "YmxlZCd9LCd0ZXh0YXJlYSc6eyduYW1lJywncm93cycsJ2NvbHMnLCdwbGFjZWhvbGRlcicsJ3Jl"
    "cXVpcmVkJywnZGlzYWJsZWQnLCdyZWFkb25seScsJ21heGxlbmd0aCcsJ21pbmxlbmd0aCcsJ3dy"
    "YXAnLCdhdXRvY29tcGxldGUnfSwnbGFiZWwnOnsnZm9yJ30sJ291dHB1dCc6eydmb3InLCduYW1l"
    "JywnZm9ybSd9LCdjYW52YXMnOnsnd2lkdGgnLCdoZWlnaHQnfSwnbWFwJzp7J25hbWUnfSwnc3Zn"
    "Jzp7J3ZpZXdib3gnLCd4bWxucycsJ3htbG5zOnhsaW5rJywnd2lkdGgnLCdoZWlnaHQnLCdwcmVz"
    "ZXJ2ZWFzcGVjdHJhdGlvJywnZmlsbCcsJ3N0cm9rZScsJ3N0cm9rZS13aWR0aCcsJ3JvbGUnLCdh"
    "cmlhLWxhYmVsJ30sJ3VzZSc6eydocmVmJywneGxpbms6aHJlZid9LCdhbmltYXRlJzp7J2F0dHJp"
    "YnV0ZW5hbWUnLCdmcm9tJywndG8nLCd2YWx1ZXMnLCdkdXInLCdyZXBlYXRjb3VudCcsJ2JlZ2lu"
    "JywnZmlsbCd9LCdzZXQnOnsnYXR0cmlidXRlbmFtZScsJ3RvJywnZHVyJywnYmVnaW4nLCdmaWxs"
    "J30sJ2ltYWdlJzp7J2hyZWYnLCd4bGluazpocmVmJywneCcsJ3knLCd3aWR0aCcsJ2hlaWdodCd9"
    "LCd0ZXh0cGF0aCc6eydocmVmJywneGxpbms6aHJlZicsJ3N0YXJ0b2Zmc2V0J30sJ2ZpbHRlcic6"
    "eydpZCd9LCdwYXR0ZXJuJzp7J2lkJywncGF0dGVybnVuaXRzJywncGF0dGVybmNvbnRlbnR1bml0"
    "cycsJ3ZpZXdib3gnfSwnbWFzayc6eydpZCd9LCdjbGlwcGF0aCc6eydpZCcsJ2NsaXBwYXRodW5p"
    "dHMnfSwnbGluZWFyZ3JhZGllbnQnOnsnaWQnLCd4MScsJ3kxJywneDInLCd5MicsJ2dyYWRpZW50"
    "dW5pdHMnLCdncmFkaWVudHRyYW5zZm9ybSd9LCdyYWRpYWxncmFkaWVudCc6eydpZCcsJ2N4Jywn"
    "Y3knLCdyJywnZngnLCdmeScsJ2dyYWRpZW50dW5pdHMnLCdncmFkaWVudHRyYW5zZm9ybSd9LCdz"
    "dG9wJzp7J29mZnNldCcsJ3N0b3AtY29sb3InLCdzdG9wLW9wYWNpdHknfSwnbWF0aCc6eydkaXNw"
    "bGF5JywneG1sbnMnLCdtYXRodmFyaWFudCd9LCdtaSc6eydtYXRodmFyaWFudCd9LCdtbyc6eydm"
    "ZW5jZScsJ3NlcGFyYXRvcicsJ3N0cmV0Y2h5J30sJ21hY3Rpb24nOnsnYWN0aW9udHlwZSd9LCdh"
    "bm5vdGF0aW9uLXhtbCc6eydlbmNvZGluZyd9fSkpClBZCg=="
).decode()


def _url_session(user: str | int | None = None) -> TmuxSession:
    """A TmuxSession holding only the attributes the send-keys URL check looks at."""
    session = object.__new__(TmuxSession)
    session._session_name = "terminus-2"
    session._user = user
    session.environment = SimpleNamespace(task_env_config=SimpleNamespace(workdir="/app"))
    return session


def _check_send_keys_url_budget() -> None:
    """Keys with many quotes go through paste instead of send-keys, and short keys go through
    send-keys.

    One case, `cwd="/app"` without an su layer, is pinned to the observed 64,114-byte URL.
    """
    detached_exec.install()
    session = _url_session()
    size = detached_exec.exec_url_size(session._send_keys_command([_TRIAL_KEYSTROKES]), cwd="/app")
    if not 60_000 <= size <= 68_000:
        failures.append(f"exec_url_size 가 #915 관측값(64,114 바이트)에서 벗어남: {size} 바이트")
    if not TmuxSession._key_requires_paste(session, _TRIAL_KEYSTROKES):
        failures.append(f"예산을 넘는 key({size} 바이트)가 paste 로 넘어가지 않음")
    if TmuxSession._key_requires_paste(session, "echo hi"):
        failures.append("짧은 key 도 paste 로 넘어감")
    if not TmuxSession._key_requires_paste(session, "z" * 16_100):
        failures.append("escaped 길이가 tmux 한도를 넘는 평문 key 가 paste 로 넘어가지 않음")
    medium = "y" * 3000 + "'" * 300
    if TmuxSession._key_requires_paste(session, medium):
        failures.append("user 겹이 없는 중간 크기 key 가 paste 로 넘어감")
    if not TmuxSession._key_requires_paste(_url_session(user="root"), medium):
        failures.append("user 겹이 URL 을 키우는데도 send-keys 로 보냄")


def _check_send_keys_batch_url() -> None:
    """A send-keys batch of several keys is also split within the exec URL budget, keeping count
    and order."""
    detached_exec.install()
    session = _url_session()
    keys = ["x" * 40 + "'" * 60 for _ in range(30)]
    batches = TmuxSession._batch_keys_for_send(session, keys)
    for batch in batches:
        size = detached_exec.exec_url_size(session._send_keys_command(batch), cwd="/app")
        if size > detached_exec.SEND_KEYS_URL_BUDGET:
            failures.append(
                "send-keys batch 의 exec URL 이 예산"
                f"({detached_exec.SEND_KEYS_URL_BUDGET} 바이트)을 넘음: {size} 바이트"
            )
            break
    if [k for b in batches for k in b] != keys:
        failures.append("batch 를 나누며 key 의 순서나 개수가 바짐")


def _bash(script: str, command: str, env: dict[str, str] | None = None) -> subprocess.Popen:
    """Receives through `bash -c` as harbor does, and passes the command through env
    (`GKEEnvironment.exec`)."""
    return subprocess.Popen(  # noqa: S603
        ["bash", "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **(env or {}), detached_exec._COMMAND_ENV: command},
    )


def _finish(proc: subprocess.Popen, token: str) -> ExecResult | None:
    stdout, stderr = proc.communicate(timeout=60)
    return finished(ExecResult(stdout=stdout, stderr=stderr, return_code=proc.returncode), token)


def _check_shell_reattach() -> None:
    token = uuid.uuid4().hex
    marker = Path(f"/tmp/studio-detached-test-{token}")
    command = f"echo start >> {marker}; sleep 2; echo out; echo err >&2; exit 5"
    script = detached_command(token)
    first = _bash(script, command)
    time.sleep(0.5)
    # containerd kills only the top-level process of a disconnected exec.
    first.send_signal(signal.SIGKILL)
    first.wait(timeout=10)
    result = _finish(_bash(script, command), token)
    if result is None:
        failures.append("다시 붙은 셸이 끝 표지를 내지 않음")
    elif (result.stdout, result.stderr, result.return_code) != ("out\n", "err\n", 5):
        failures.append(f"다시 붙은 셸의 결과가 명령이 낸 것과 다름: {result}")
    starts = marker.read_text().count("start") if marker.exists() else 0
    if starts != 1:
        failures.append(f"다시 보낸 명령이 명령을 {starts}번 띄움")
    marker.unlink(missing_ok=True)


def _check_shell_caller_env() -> None:
    token = uuid.uuid4().hex
    command = f'echo "$D|$E|${{{detached_exec._COMMAND_ENV}-unset}}"'
    proc = _bash(
        detached_command(token), command, {"D": "expected-directory", "E": "expected-mode"}
    )
    result = _finish(proc, token)
    if result is None or result.stdout != "expected-directory|expected-mode|unset\n":
        failures.append(f"감싼 스크립트가 호출자의 환경 변수를 덮거나 명령 변수를 남김: {result}")


def _check_shell_quoted_command() -> None:
    """Runs a quoted command in the shape the original exec builds (`K=<value> bash -c <script>`
    under `sh -c`); it must run verbatim and grow the URL only by the script size."""
    token = uuid.uuid4().hex
    command = "printf '%s\\n' \"a'b\\\"c\\\\d\""
    full = (
        f"{detached_exec._COMMAND_ENV}={shlex.quote(command)} "
        f"bash -c {shlex.quote(detached_command(token))}"
    )
    proc = subprocess.Popen(  # noqa: S603
        ["sh", "-c", full], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    result = _finish(proc, token)
    if result is None or result.stdout != "a'b\"c\\d\n":
        failures.append(f"따옴표가 든 명령이 글자 그대로 돌지 않음: {result}")

    keys = "print('a', \"b\")\n" * 500
    big = "tmux send-keys -t terminus-2 -- " + shlex.quote(keys)

    def url(value: str) -> int:
        return len(urlencode([("command", "sh"), ("command", "-c"), ("command", value)]))

    plain = url(f"bash -c {shlex.quote(big)}")
    wrapped = url(
        f"{detached_exec._COMMAND_ENV}={shlex.quote(big)} "
        f"bash -c {shlex.quote(detached_command(token))}"
    )
    if wrapped - plain > 2000:
        failures.append(
            f"감싼 명령의 exec URL 이 {wrapped - plain} 바이트 더 김 ({plain} -> {wrapped})"
        )


def _check_shell_parent_killed_after_fork() -> None:
    """Even if the parent shell dies right after starting the command, before the next command, the
    reattaching side gets the command's end.

    A DEBUG trap kills the parent shell just before its first step after starting.
    """
    token = uuid.uuid4().hex
    # Must outlast the reattaching side's 10-second wait for the PID file.
    command = "sleep 12; echo done; exit 7"
    script = detached_command(token)
    # `$!` is escaped so it does not expand and the trap still matches.
    trap = "trap 'case \"$BASH_COMMAND\" in echo\\ \\$!*|wait\\ *) kill -9 $$;; esac' DEBUG\n"
    first = _bash(trap + script, command)
    first.wait(timeout=30)
    result = _finish(_bash(script, command), token)
    if result is None or (result.stdout, result.return_code) != ("done\n", 7):
        failures.append(f"띄운 직후 부모 셸이 죽으면 명령의 끝을 받지 못함: {result}")


def _check_shell_lost() -> None:
    token = uuid.uuid4().hex
    script = detached_command(token)
    first = _bash(script, "sleep 30")
    pid_file = Path(f"{detached_exec._DIR_PREFIX}{token}/pid")
    deadline = time.monotonic() + 10
    while not pid_file.exists() or not pid_file.read_text().strip():
        if time.monotonic() > deadline:
            failures.append("띄운 명령이 PID 를 남기지 않음")
            return
        time.sleep(0.1)
    # Also kills the subshell that would write the exit code, as an OOM kill would.
    os.kill(int(pid_file.read_text()), signal.SIGKILL)
    first.kill()
    first.wait(timeout=10)
    stdout, _ = _bash(script, "sleep 30").communicate(timeout=60)
    if f"{detached_exec._LOST} {token}" not in stdout:
        failures.append(f"종료 코드 없이 사라진 명령을 알리지 않음: {stdout!r}")


def _check_shell_mkdir_failure() -> None:
    token = uuid.uuid4().hex
    prefix = detached_exec._DIR_PREFIX
    detached_exec._DIR_PREFIX = "/nonexistent-studio-test/x-"
    try:
        script = detached_command(token)
    finally:
        detached_exec._DIR_PREFIX = prefix
    proc = _bash(script, "echo ran")
    stdout, stderr = proc.communicate(timeout=30)
    if proc.returncode == 0 or stdout != f"{detached_exec._NOWRITE} {token}\n":
        failures.append(f"쓰지 못하는 디렉터리를 다른 결과로 보고: {proc.returncode} {stdout!r}")
    if "mkdir" not in stderr:
        failures.append(f"mkdir 의 오류가 stderr 에 없음: {stderr!r}")


def _children(pid: int) -> list[int]:
    out: list[int] = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                status = (entry / "status").read_text(encoding="utf-8")
            except OSError:
                continue
            if f"\nPPid:\t{pid}\n" in status:
                out.append(int(entry.name))
    return out


def _check_halt_depth() -> None:
    """Applying depth 1 cleanup to the wrapped command stops only the marked shell's children and
    leaves grandchildren."""
    token = uuid.uuid4().hex
    exec_token = uuid.uuid4().hex
    launched = _bash(detached_command(exec_token), marked_command("sh -c 'sleep 60; true'", token))
    deadline = time.monotonic() + 10
    child = grandchild = None
    while time.monotonic() < deadline:
        mark = Path(PID_PATH).read_text().split() if Path(PID_PATH).exists() else []
        if len(mark) == 2 and mark[1] == token:
            kids = _children(int(mark[0]))
            if kids and _children(kids[0]):
                child, grandchild = kids[0], _children(kids[0])[0]
                break
        time.sleep(0.1)
    if child is None:
        failures.append("감싼 명령에서 표시한 셸 아래 자식과 손자를 찾지 못함")
        launched.kill()
        return
    try:
        halted = subprocess.run(  # noqa: S603
            ["bash", "-c", halt_command(1, token)], capture_output=True, text=True, timeout=60
        )
        if halted.returncode != 0:
            failures.append(f"감싼 명령의 정리가 실패: {halted.stderr}")
        if Path(f"/proc/{grandchild}").exists() is False:
            failures.append("깊이 1 정리가 손자까지 멈춤 (감싸기가 깊이를 바꿨다)")
        result = _finish(launched, exec_token)
        if result is None or result.return_code == 0:
            failures.append(f"정리 뒤 기다리던 exec 가 멈춘 명령의 종료 코드를 내지 않음: {result}")
    finally:
        os.kill(grandchild, signal.SIGKILL)


def main() -> int:
    original = detached_exec._ORIGINAL_EXEC
    interval = detached_exec.RETRY_INTERVAL_SEC
    detached_exec.RETRY_INTERVAL_SEC = 0.01
    try:
        _check_normal()
        _check_cleanup_large_output()
        _check_cleanup_multibyte()
        _check_cleanup_stderr_only()
        _check_cleanup_sum()
        _check_cleanup_user()
        _check_cleanup_failure_keeps_result()
        _check_cleanup_pod_gone_keeps_result()
        _check_cwd_env_passthrough()
        _check_partial_after_marker()
        _check_reattach_warning()
        _check_outside_script_failure()
        _check_cut_then_reattach()
        _check_failed_reattach_continues()
        _check_unreachable()
        _check_pod_gone()
        _check_lost()
        _check_nowrite()
        _check_lost_text_in_partial_output()
        _check_timeout()
        _check_timeout_zero()
        _check_timeout_from_original()
        _check_repeated_short_cuts()
        _check_quick_cuts_reset()
        _check_slow_unreachable()
        _check_long_stream_closed()
        _check_remaining_timeout()
        _check_endless_short_cuts()
        _check_cancel()
        _check_compose_untouched()
    finally:
        detached_exec._ORIGINAL_EXEC = original
        detached_exec.RETRY_INTERVAL_SEC = interval
    _check_installed()
    _check_paste_chunk_url()
    _check_send_keys_url_budget()
    _check_send_keys_batch_url()

    previous = Path(PID_PATH).read_text() if Path(PID_PATH).exists() else None
    try:
        _check_shell_reattach()
        _check_shell_caller_env()
        _check_shell_quoted_command()
        _check_shell_parent_killed_after_fork()
        _check_shell_lost()
        _check_shell_mkdir_failure()
        _check_halt_depth()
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
        "OK: 끊김 없는 결과 보존, 스크립트 밖 실패의 즉시 반환, "
        "큰 출력의 디렉터리 정리(바이트 기준, 실패 무시), cwd/env 전달, "
        "재접속 경고, 표지 뒤 글자 거부, 호출자 환경 보존, 긴 연결 뒤 끊김 셈 초기화, "
        "표지 없는 exit 0 을 끊김으로 판정, "
        "실패한 재접속 뒤 계속, "
        "닿지 않음과 사라진 명령은 삼키지 않는 예외, 사라진 pod 의 즉시 예외, "
        "부분 출력의 표지 글자 무시, 시간 초과 124, "
        "원본 시간 초과의 즉시 반환, 짧은 끊김의 한도 갱신과 상한, 느린 연결 실패의 한도, "
        "시한 0 은 시한 없음, 남은 시한 전달, stderr 크기 반영, 두 스트림 합, 정리 사용자, "
        "오래 선 스트림의 창 갱신, 명령의 env 전달과 URL 크기, paste 조각의 URL 크기, "
        "send-keys 의 URL 예산과 batch 분할, "
        "compose 인자 전달, 띄운 직후 부모 셸 사망, "
        "취소 전달, compose 무개입, 쓰기 실패의 즉시 보고, "
        "실제 셸의 재접속과 단일 실행, 감싼 뒤 정리 깊이 유지"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
