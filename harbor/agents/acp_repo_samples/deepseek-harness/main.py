"""Run the DeepSeek harness ACP profile with the env the acp runtime gives.

The harness calls the Anthropic Messages API at `DEEPSEEK_BASE_URL/messages`, so the key's
address must serve that API.
"""

import os

from deepseek_harness_runtime import resolve_bundled_launch_args

# A key at the official Anthropic address comes without AGENT_BASE_URL; fail here rather than send
# it to the harness's default address.
os.environ["DEEPSEEK_BASE_URL"] = os.environ["AGENT_BASE_URL"]
os.environ["DEEPSEEK_API_KEY"] = os.environ["AGENT_API_KEY"]
# Task containers have no bubblewrap or Landlock; run bash unconfined.
os.environ.setdefault("DSH_PERMISSION_MODE", "danger-full-access")
os.environ.setdefault("DSH_HOME", os.path.join(os.environ["AGENT_ROOT"], ".dsh-home"))
args = [*resolve_bundled_launch_args(), "--profile", "acp"]
os.execv(args[0], args)
