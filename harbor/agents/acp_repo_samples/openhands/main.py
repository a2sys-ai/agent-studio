"""Run the OpenHands CLI as an ACP agent with the env the acp runtime gives.

The CLI reads its model from `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` when started with
`--override-with-envs`, so this maps the `AGENT_*` variables of `docs/acp-agent-repo.md` onto them.
"""

import os
import sys

# A key at the official Anthropic address comes without AGENT_BASE_URL; fail here rather than send
# it to OpenAI's default address.
os.environ["LLM_BASE_URL"] = os.environ["AGENT_BASE_URL"]
os.environ["LLM_API_KEY"] = os.environ["AGENT_API_KEY"]
# litellm's route for an OpenAI-compatible base URL.
os.environ["LLM_MODEL"] = "openai/" + os.environ["AGENT_MODEL"]

from openhands.sdk import LLM  # noqa: E402
from openhands_cli.entrypoint import main  # noqa: E402
from openhands_cli.stores.agent_store import AgentStore  # noqa: E402
from openhands_cli.utils import get_default_cli_agent  # noqa: E402

# The ACP server opens a session only when saved agent settings exist.
store = AgentStore()
if store.load_from_disk() is None:
    llm = LLM(
        model=os.environ["LLM_MODEL"],
        api_key=os.environ["LLM_API_KEY"],
        base_url=os.environ["LLM_BASE_URL"],
        usage_id="agent",
    )
    store.save(get_default_cli_agent(llm))

sys.argv = ["openhands", "acp", "--override-with-envs", "--always-approve"]
main()
