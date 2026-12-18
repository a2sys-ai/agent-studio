"""Patch that turns exceptions from the agent setup phase into `AgentSetupError`.

Studio retries setup failures (`SETUP_RETRY` in backend `services/bench.py`), mostly stalled apt
mirrors, but harbor picks retryable exceptions by name and a failed setup command raises the same
`NonZeroAgentExitCodeError` as a failed agent run. So only setup exceptions are renamed, keeping
the message and `__cause__`. `AgentSetupTimeoutError` keeps its own name for failure rules.
"""

from __future__ import annotations

from harbor.trial.errors import AgentSetupTimeoutError
from harbor.trial.trial import Trial

_ORIGINAL_SETUP_AGENT = Trial._setup_agent


class AgentSetupError(Exception):
    """An exception from the agent setup phase (`Trial._setup_agent`), except a timeout."""


async def setup_agent(self) -> None:
    """Call the original and re-raise any non-timeout exception as `AgentSetupError`.
    Cancellation passes through."""
    try:
        await _ORIGINAL_SETUP_AGENT(self)
    except AgentSetupTimeoutError:
        raise
    except Exception as exc:
        raise AgentSetupError(str(exc)) from exc


def install() -> None:
    """Install the patch. Called when the progress plugin (`plugins/progress.py`) is imported."""
    Trial._setup_agent = setup_agent
