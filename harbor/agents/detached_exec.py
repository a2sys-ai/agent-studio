"""Patch that starts task container commands detached from the exec connection and reattaches to
wait for them when the connection drops.

harbor's GKE environment treats an exec returning as the command finishing, but an exec can be
cut while the command still runs and still report exit code 0 (for example when the
konnectivity-agent pod is deleted). So the command runs detached with its output and exit code in
files, the exit code travels in an end marker, and an exec without the marker is resent with the
same command text, which waits for the running command instead of starting another.

Compose tasks are not wrapped. The command goes through the original exec's env rather than the
script, because a second level of quoting would grow the exec URL until GKE rejects it with 413;
for the same reason tmux paste chunks are shorter and send-keys has a URL budget. Every added
process sits above the `bash -c` that `HaltOnCancel` marks, so `HALT_TREE_DEPTH` still holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import shlex
import uuid
from urllib.parse import urlencode

from harbor.agents.terminus_2.tmux_session import TmuxSession
from harbor.environments.base import ExecResult
from harbor.environments.gke import GKEEnvironment, GKEExecStreamClosedError, GKEPodNotFoundError

_ORIGINAL_EXEC = GKEEnvironment.exec
_ORIGINAL_BATCH_KEYS_FOR_SEND = TmuxSession._batch_keys_for_send
_ORIGINAL_KEY_REQUIRES_PASTE = TmuxSession._key_requires_paste

# Under `/tmp` so any run user can write it and nothing lands in graded paths.
_DIR_PREFIX = "/tmp/.studio-exec-"

# The wrapper script unexports it so the command does not see it.
_COMMAND_ENV = "__studio_command"

# With random bytes the wrapped exec's URL is about 37 KB, well below observed 413 sizes.
PASTE_CHUNK_LEN = 32_768

# Observed 413s are a lower bound, not a safe limit, so this sits well below them.
SEND_KEYS_URL_BUDGET = 40_000

# Only the token's length affects the URL size.
_ESTIMATE_TOKEN = "0" * 32

# A resent exec normally reaches the pod within a second, so 60 s without it means unreachable.
RETRY_SEC = 60
RETRY_INTERVAL_SEC = 2

# More quick cuts in a row than this are a fault rather than connection churn.
QUICK_CUT_LIMIT = 10

# Deleting costs another exec, so only large outputs, which fill the disk, are deleted.
CLEANUP_BYTES = 64 * 1024

_DONE = "__studio_exec_done"
_LOST = "__studio_exec_lost"
_NOWRITE = "__studio_exec_nowrite"

_TIMED_OUT = "Command timed out after"


class ExecLostError(RuntimeError):
    """The command's end could not be confirmed: the pod was unreachable, the command vanished
    without an exit code, or its directory could not be created.

    harbor's agent phase does not catch it, so the trial ends in an error without grading.
    """


def detached_command(token: str) -> str:
    """A bash command that starts the command in env variable `_COMMAND_ENV` detached, waits for it,
    and prints its output and the end marker.

    Only the sender whose `mkdir` succeeds starts the command; resent ones wait for its exit code
    file. The started subshell writes the PID and exit code, so they survive a cut exec's shell.
    Shell variables are prefixed so they do not shadow the caller's env the command inherits.
    Output files are never deleted here, since a resent command would then start it again.
    """
    d = shlex.quote(f"{_DIR_PREFIX}{token}")
    return f"""export -n {_COMMAND_ENV}
__studio_dir={d}
if __studio_err=$(mkdir "$__studio_dir" 2>&1); then
  (
    echo $BASHPID > "$__studio_dir/pid"
    bash -c "${_COMMAND_ENV}"
    echo $? > "$__studio_dir/status.tmp"
    mv "$__studio_dir/status.tmp" "$__studio_dir/status"
  ) > "$__studio_dir/out" 2> "$__studio_dir/err" < /dev/null &
  wait $!
elif [ ! -d "$__studio_dir" ]; then
  echo "{_NOWRITE} {token}"
  echo "$__studio_err" >&2
  exit 1
else
  __studio_i=0
  while [ ! -s "$__studio_dir/pid" ] && [ "$__studio_i" -lt 10 ]; do
    sleep 1
    __studio_i=$((__studio_i + 1))
  done
  __studio_pid=$(cat "$__studio_dir/pid" 2>/dev/null)
  while [ ! -e "$__studio_dir/status" ]; do
    __studio_state=$(sed -n 's/^State:[^A-Z]*\\([A-Z]\\).*/\\1/p' "/proc/$__studio_pid/status" \\
      2>/dev/null)
    if [ -z "$__studio_pid" ] || [ -z "$__studio_state" ] || [ "$__studio_state" = Z ]; then
      [ -e "$__studio_dir/status" ] && break
      echo "{_LOST} {token}"
      exit 0
    fi
    sleep 1
  done
fi
cat "$__studio_dir/out"
cat "$__studio_dir/err" >&2
printf '\\n{_DONE} {token} %s\\n' "$(cat "$__studio_dir/status")"
"""


def finished(result: ExecResult, token: str) -> ExecResult | None:
    """The command's result when the end marker is present, or None (a cut exec).

    The marker and the newline before it are removed, so stdout is exactly what the command printed.
    """
    match = re.search(rf"\n{_DONE} {token} (\d+)\n\Z", result.stdout or "")
    if match is None:
        return None
    return ExecResult(
        stdout=(result.stdout or "")[: match.start()],
        stderr=result.stderr,
        return_code=int(match.group(1)),
    )


async def exec_detached(
    self: GKEEnvironment,
    command: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_sec: int | None = None,
    user: str | int | None = None,
) -> ExecResult:
    """Start the command detached and wait for it to end, reattaching when an exec returns without
    the end marker.

    Timeouts behave like the original (124, and 0 means no limit). The `RETRY_SEC` window restarts
    whenever an exec proves it reached the pod, and `QUICK_CUT_LIMIT` bounds a stream of quick cuts
    that would otherwise never end. `GKEPodNotFoundError` propagates without reattaching.
    """
    if self._compose_mode:
        return await _ORIGINAL_EXEC(
            self, command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user
        )

    token = uuid.uuid4().hex
    detached = detached_command(token)
    detached_env = {**(env or {}), _COMMAND_ENV: command}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_sec if timeout_sec else None
    failing_since: float | None = None
    quick_cuts = 0
    timed_out = ExecResult(
        stdout=None, stderr=f"{_TIMED_OUT} {timeout_sec} seconds", return_code=124
    )
    while True:
        remaining = None if deadline is None else deadline - loop.time()
        if remaining is not None and remaining <= 0:
            return timed_out
        started = loop.time()
        stream_closed = False
        try:
            result = await _ORIGINAL_EXEC(
                self,
                detached,
                cwd=cwd,
                env=detached_env,
                timeout_sec=None if remaining is None else max(1, math.ceil(remaining)),
                user=user,
            )
        except GKEExecStreamClosedError as exc:
            stream_closed = True
            result = ExecResult(stdout=None, stderr=str(exc), return_code=1)

        done = finished(result, token)
        if done is not None:
            size = len((done.stdout or "").encode()) + len((done.stderr or "").encode())
            if size > CLEANUP_BYTES:
                await _remove(self, token, cwd, user)
            return done
        # Exact match, since output printing the wrapper script (`ps auxww`) contains the marker.
        if re.fullmatch(rf"{_LOST} {token}\n", result.stdout or ""):
            raise ExecLostError(f"command exited without an exit code: {command[:200]}")
        if re.fullmatch(rf"{_NOWRITE} {token}\n", result.stdout or ""):
            raise ExecLostError(f"could not create {_DIR_PREFIX}{token}: {result.stderr}")
        if (
            deadline is not None
            and result.return_code == 124
            and (result.stderr or "").startswith(_TIMED_OUT)
        ):
            return timed_out
        # A non-zero code without the marker means `cd` or `su` failed before starting; cuts
        # return 0 or stdout None instead.
        if result.stdout is not None and result.return_code != 0:
            return result

        now = loop.time()
        held = now - started >= RETRY_SEC and (result.return_code == 0 or stream_closed)
        if held:
            quick_cuts = 0
        elif result.return_code == 0:
            quick_cuts += 1
            if quick_cuts > QUICK_CUT_LIMIT:
                raise ExecLostError(
                    f"exec to pod {self.pod_name} was cut {quick_cuts} times in a row, "
                    f"each within {RETRY_SEC}s"
                )
        if failing_since is None or result.return_code == 0 or held:
            failing_since = now
        if now - failing_since > RETRY_SEC:
            raise ExecLostError(
                f"could not reach pod {self.pod_name} for {RETRY_SEC}s "
                f"(exit {result.return_code}): {result.stderr}"
            )
        # The only record of cut execs in trial results; it lands in `trial.log`.
        self.logger.warning(
            "exec reattach after %.1fs (exit %s, stderr %r)",
            now - started,
            result.return_code,
            (result.stderr or "")[:200],
        )
        await asyncio.sleep(RETRY_INTERVAL_SEC)


async def _remove(
    self: GKEEnvironment, token: str, cwd: str | None, user: str | int | None
) -> None:
    """Delete the finished command's directory, ignoring failures.

    After the end marker this token is never resent, so deleting cannot restart the command.
    """
    with contextlib.suppress(GKEExecStreamClosedError, GKEPodNotFoundError):
        await _ORIGINAL_EXEC(
            self, f"rm -rf {shlex.quote(_DIR_PREFIX + token)}", cwd=cwd, timeout_sec=30, user=user
        )


def exec_url_size(command: str, user: str | int | None = None, cwd: str | None = None) -> int:
    """The URL length of the exec wrapping one command, built as `GKEEnvironment.exec` does."""
    full = (
        f"{_COMMAND_ENV}={shlex.quote(command)} "
        f"bash -c {shlex.quote(detached_command(_ESTIMATE_TOKEN))}"
    )
    if cwd:
        full = f"cd {cwd} && {full}"
    if user is not None:
        user_arg = (
            f"$(getent passwd {user} | cut -d: -f1)" if isinstance(user, int) else shlex.quote(user)
        )
        full = f"su {user_arg} -s /bin/bash -c {shlex.quote(full)}"
    return len(urlencode([("command", "sh"), ("command", "-c"), ("command", full)]))


def _workdir_of(session: TmuxSession) -> str | None:
    """The cwd TmuxSession's exec runs in (`task_env_config.workdir`)."""
    config = getattr(session.environment, "task_env_config", None)
    return getattr(config, "workdir", None) if config else None


def _key_requires_paste_by_url(self: TmuxSession, key: str) -> bool:
    """Choose send-keys or paste for a key by the original rule plus the exec URL budget.

    A quote-heavy key within the tmux command limit can still exceed the URL budget.
    """
    if _ORIGINAL_KEY_REQUIRES_PASTE(self, key):
        return True
    command = self._send_keys_command([key])
    return exec_url_size(command, user=self._user, cwd=_workdir_of(self)) > SEND_KEYS_URL_BUDGET


def _batch_keys_for_send_by_url(self: TmuxSession, keys: list[str]) -> list[list[str]]:
    """Split harbor's send-keys batches, made by tmux command length only, by the URL budget."""
    batches = _ORIGINAL_BATCH_KEYS_FOR_SEND(self, keys)
    if all(
        exec_url_size(self._send_keys_command(batch), user=self._user, cwd=_workdir_of(self))
        <= SEND_KEYS_URL_BUDGET
        for batch in batches
    ):
        return batches
    split: list[list[str]] = []
    for batch in batches:
        current: list[str] = []
        for key in batch:
            if (
                current
                and exec_url_size(
                    self._send_keys_command(current + [key]),
                    user=self._user,
                    cwd=_workdir_of(self),
                )
                > SEND_KEYS_URL_BUDGET
            ):
                split.append(current)
                current = []
            current.append(key)
        if current:
            split.append(current)
    return split


def install() -> None:
    """Install the patch; `plugins/progress.py` calls it on import."""
    GKEEnvironment.exec = exec_detached
    TmuxSession._PASTE_BASE64_CHUNK_LEN = PASTE_CHUNK_LEN
    TmuxSession._key_requires_paste = _key_requires_paste_by_url
    TmuxSession._batch_keys_for_send = _batch_keys_for_send_by_url
