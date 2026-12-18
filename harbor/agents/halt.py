"""Stop a cancelled command inside the sandbox and confirm that it stopped.

Dropping the connection alone leaves the remote process running, so the agent could keep working
while the verifier ran. How to choose `Halt` is in `halt_on_cancel.py`.
"""

from __future__ import annotations

from studio.fork.environment import DEFAULT_SIGNALS

# `/tmp` because the agent user must write it and the verifier must not see it.
PID_PATH = "/tmp/.agent-studio-exec.pid"

# STOP moves straight on to the next signal, since it freezes rather than waits for an exit.
_TERM_GRACE_SEC = 5
_KILL_GRACE_SEC = 2

# So an unresponsive pod cannot hold the trial.
HALT_TIMEOUT_SEC = 60


def marked_command(command: str, token: str) -> str:
    """Wrap the command so the shell that receives it records its PID and `token`; cleanup
    starts from that PID.

    The token tells a stale PID from an install phase apart from this command's. The trailing
    lines stop the shell from `exec`ing its last command, which would shift the depth by one, and
    re-raise the exit code that harbor turns into `NonZeroAgentExitCodeError`.
    """
    return f'echo "$$ {token}" > {PID_PATH}\n{command}\n__studio_status=$?\nexit $__studio_status\n'


def halt_command(depth: int, token: str, signals: tuple[str, ...] = DEFAULT_SIGNALS) -> str:
    """A command that stops the PID in `PID_PATH` and `depth` levels of its descendants with
    `signals` in order, then confirms they stopped: exit 0 when nothing is left, 1 otherwise.

    Zombies count as stopped, so the state letter is checked instead of `kill -0`. Parent links
    come from `PPid` in `/proc/<pid>/status`, since `stat` fields shift on names with spaces.

    A missing file or another command's token fails without stopping anything, since the file
    would hold an exited install shell's PID. A run cancelled before its command started thus
    also counts as a cleanup failure.
    """
    return f"""set -u
MARK=$(cat {PID_PATH} 2>/dev/null || true)
ROOT=${{MARK%% *}}
SEEN=${{MARK#* }}
if [ -z "$ROOT" ] || [ "$SEEN" != "{token}" ]; then
  echo "halt: no marker from this command at {PID_PATH} (found '$MARK')" >&2
  exit 1
fi

TABLE=$(for d in /proc/[0-9]*; do
  pid=${{d#/proc/}}
  ppid=$(sed -n 's/^PPid:[^0-9]*//p' "$d/status" 2>/dev/null)
  [ -n "$ppid" ] && echo "$pid $ppid"
done)

TARGETS="$ROOT"
LEVEL="$ROOT"
STEP=0
while [ "$STEP" -lt {depth} ]; do
  LEVEL=$(echo "$TABLE" | while read -r pid ppid; do
    for parent in $LEVEL; do
      [ "$ppid" = "$parent" ] && echo "$pid"
    done
  done)
  [ -n "$LEVEL" ] || break
  TARGETS="$TARGETS $LEVEL"
  STEP=$((STEP + 1))
done

alive() {{
  for pid in $TARGETS; do
    state=$(sed -n 's/^State:[^A-Z]*\\([A-Z]\\).*/\\1/p' "/proc/$pid/status" 2>/dev/null)
    [ -n "$state" ] && [ "$state" != Z ] && printf '%s ' "$pid"
  done
}}

echo "halt: targets $TARGETS"
for sig in {" ".join(signals)}; do
  LIVE=$(alive)
  [ -n "$LIVE" ] || break
  echo "halt: $sig $LIVE"
  for pid in $LIVE; do
    kill -s "$sig" "$pid" 2>/dev/null || true
  done
  case "$sig" in
    TERM) sleep {_TERM_GRACE_SEC} ;;
    KILL) sleep {_KILL_GRACE_SEC} ;;
  esac
done

LIVE=$(alive)
if [ -n "$LIVE" ]; then
  echo "halt: still alive $LIVE" >&2
  exit 1
fi
echo "halt: stopped"
"""
