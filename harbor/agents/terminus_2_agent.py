"""Run harbor 0.25.0's `Terminus2` as is, but record each model call's response id in ATIF.

Upstream's chat path does not fill `LLMResponse.response_id`. The recording lives in the class fork
continues with (`Terminus2WithResponseIds`), so normal and forked trials record it the same way.
`name()` and the constructor stay upstream's.
"""

from __future__ import annotations

from dataclasses import replace

from harbor.agents.terminus_2 import Terminus2
from harbor.environments.base import BaseEnvironment

from agents.static_tools import ensure_static_tool
from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds

# Set from the Job pod env for gateway runs, with the model as `litellm_proxy/<id>`.
KEY_ENV = "LITELLM_PROXY_API_KEY"
BASE_URL_ENV = "LITELLM_PROXY_API_BASE"

_UPSTREAM_ACCESS = Terminus2.MODEL_CONNECTION.agent_provider_access


class Terminus2Agent(Terminus2WithResponseIds):
    """`terminus-2` that records each model call's response id in the agent step's
    `extra.studio.response_id`."""

    # Without the gateway names, harbor's credential check would stop the whole job, since
    # `litellm_proxy` is not in its provider table.
    MODEL_CONNECTION = replace(
        Terminus2.MODEL_CONNECTION,
        agent_provider_access=replace(
            _UPSTREAM_ACCESS,
            api_key_candidate_names=[KEY_ENV, *_UPSTREAM_ACCESS.api_key_candidate_names],
            base_url_candidate_names=[BASE_URL_ENV, *_UPSTREAM_ACCESS.base_url_candidate_names],
        ),
    )

    async def setup(self, environment: BaseEnvironment) -> None:
        """Upload a static tmux when the task container lacks one, then run upstream setup."""
        await ensure_static_tool(environment, "tmux")
        await super().setup(environment)
