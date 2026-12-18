"""Shell text that stops a cancelled command. Stop scope and signals on a real process tree are
tested in `harbor/agents/test_halt_on_cancel.py`; here we only check that the depth and signals
the caller picks reach the command unchanged."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from agents.halt import PID_PATH, halt_command, marked_command
from studio.fork.environment import DEFAULT_SIGNALS, Halt


def test_the_marked_command_records_its_shell_and_keeps_the_exit_code():
    command = marked_command("python resume.py", "t0k")

    assert command.startswith(f'echo "$$ t0k" > {PID_PATH}\n')
    assert "python resume.py\n" in command
    assert command.rstrip().endswith("exit $__studio_status")


def test_the_halt_command_uses_the_chosen_depth_and_signals():
    halt = Halt(depth=2, signals=("STOP", "KILL"))

    command = halt_command(halt.depth, "t0k", halt.signals)

    assert '[ "$SEEN" != "t0k" ]' in command
    assert "-lt 2 ]" in command
    assert "for sig in STOP KILL; do" in command
    assert Halt().signals == DEFAULT_SIGNALS == ("TERM", "KILL")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
