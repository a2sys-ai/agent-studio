"""Run pi as is, with a registered repo loaded as a pi package.

harbor 0.25.0's `Pi` has no place for extensions, skills and prompts assembled in a repo. This
adapter registers that repo with pi, points gateway models at their URL and records the tools sent
with each model call (`pi_request_tools/index.js`).

`run` is not overridden: its tee leaves `agent/pi.txt`, the span source the backend table promises
for this runtime (`test_pi_package.py` checks it).

job.yaml:

    agents:
      - name: agents.pi_package_agent:PiPackageAgent
        model_name: openrouter/z-ai/glm-5.2
        kwargs:
          agent_source: https://github.com/<org>/<repo>.git
          agent_ref: <sha>
        env:
          OPENROUTER_API_KEY: ${OPENROUTER_API_KEY}

The repo only needs to follow pi's package convention (upstream `docs/packages.md`).
Dependencies are installed before `pi install`, since pi does not install them for local paths.

pi's built-in providers hard-code their URL, so `install` writes gateway models to
`~/.pi/agent/models.json` (pi-ai 0.87.1).
"""

from __future__ import annotations

import os
import shlex
from dataclasses import replace
from pathlib import Path
from typing import Any, override

from harbor.agents.agent_auth_resolution import (
    ProviderAccess,
    ResolvedModelConnection,
    with_api_key_destination,
)
from harbor.agents.installed.pi import _REMOTE_PI_CONFIG_DIR, Pi, PiOptions
from harbor.environments.base import BaseEnvironment

from agents import atif_dump
from agents.agent_repo import (
    DEFAULT_AGENT_DIR,
    agent_root,
    materialize,
    own_command,
    record_commit,
)
from agents.gateway_model import (
    PRICING_ENV,
    model_cost,
    models_json_command,
    parse_gateway_model_name,
    split_model,
)
from agents.halt_on_cancel import HaltOnCancel

# Must match the backend table's `pi` row (`test_runtime_table.py` checks it).
KEY_ENV = "PI_API_KEY"
BASE_URL_ENV = "PI_BASE_URL"

PI_AGENT_DIR = "~/.pi/agent"
MODELS_JSON = f"{PI_AGENT_DIR}/models.json"
ISOLATED_CONFIG_DIR = _REMOTE_PI_CONFIG_DIR.as_posix()

# The file name matches the extension's `OUTPUT`.
REQUEST_TOOLS_PACKAGE = Path(__file__).parent / "pi_request_tools"
REQUEST_TOOLS_DIR = "/opt/agent-studio/pi-request-tools"
REQUEST_TOOLS_FILE = "pi-request-tools.jsonl"
# Uploaded next to the extension, which imports it as `./messages.mjs`.
REQUEST_MESSAGES = Path(__file__).parent / "request_tools" / "messages.mjs"
# Response end times and the harness's summary calls are only in these session files.
SESSION_DIR = Path("pi") / "sessions"
# Studio reads this key as the trial's compactions (`providers/harbor/results.py`).
SUMMARIZATION_COUNT = "summarization_count"


def session_compactions(directory: Path) -> int | None:
    """Number of `compaction` entries in the pi session directory. None without session files.

    Branch summaries are not compactions and are not counted.
    """
    paths = sorted(directory.glob("*.jsonl")) if directory.is_dir() else []
    if not paths:
        return None
    rows = (row for path in paths for row in atif_dump.read_events(path))
    return sum(1 for row in rows if row.get("type") == "compaction")


def _register_command(root: str) -> str:
    """Command that installs the uploaded repo's dependencies and registers its path with pi.

    `nvm.sh` is sourced first, since `npm` and `pi` resolve only through it. Registration is global
    because `-l` would write into the graded task tree.
    """
    quoted = shlex.quote(root)
    return f"""set -eu
. ~/.nvm/nvm.sh
if [ -f {quoted}/package.json ]; then
  npm install --prefix {quoted}
fi
pi install {quoted}
"""


def _request_tools_command() -> str:
    """Command registering the recording extension with pi. Exits 0 even if registration fails."""
    quoted = shlex.quote(REQUEST_TOOLS_DIR)
    return f""". ~/.nvm/nvm.sh
pi install {quoted} || echo "기록 확장을 등록하지 못했다: {quoted}" >&2
"""


def _isolated_config_command() -> str:
    """Command copying the pi config folder `install` built to upstream's folder for MCP tasks."""
    target = shlex.quote(ISOLATED_CONFIG_DIR)
    return f"mkdir -p {target} && cp -R {PI_AGENT_DIR}/. {target}/"


class PiPackageOptions(PiOptions):
    """kwargs studio passes to this runtime that upstream `PiOptions` lacks.

    harbor rejects the whole job for any kwarg not declared here.
    """

    agent_source: str | None = None
    agent_ref: str | None = None
    agent_subdir: str | None = None
    context_window: int | str | None = None
    max_output_tokens: int | str | None = None


class PiPackageAgent(HaltOnCancel, Pi):
    """pi with a registered repo loaded as a pi package."""

    # Two levels below the shell are pi's tool commands, so they are left alone.
    HALT_TREE_DEPTH = 1

    # `PI_BASE_URL` is not declared: upstream `Pi.run` would then switch to its own endpoint
    # provider and diverge from the `models.json` entry `install` wrote (harbor 0.25.0).
    MODEL_CONNECTION = replace(
        Pi.MODEL_CONNECTION,
        agent_provider_access=ProviderAccess(api_key_candidate_names=[KEY_ENV]),
    )
    options_model = PiPackageOptions

    def __init__(
        self,
        *args: Any,
        agent_source: str,
        agent_ref: str | None = None,
        agent_subdir: str | None = None,
        context_window: int | str | None = None,
        max_output_tokens: int | str | None = None,
        **kwargs: Any,
    ) -> None:
        self._agent_source = agent_source
        # Written to `models.json` by `install`; pi defaults apply when not passed.
        self._context_window = int(context_window) if context_window else None
        self._max_output_tokens = int(max_output_tokens) if max_output_tokens else None
        self._agent_ref = agent_ref
        # Where the pi package sits in the repo, for monorepos (`agent_repo.agent_root`).
        self._agent_subdir = agent_subdir.strip("/") if agent_subdir else ""
        self._agent_root = agent_root(self._agent_subdir)
        super().__init__(*args, **kwargs)

    @staticmethod
    @override
    def _parse_model_name_for_connection(
        model_name: str, *, skip_model_parsing: bool = False
    ) -> tuple[str | None, str]:
        """Split a `slug/model-id` litellm does not know at the first `/`.

        harbor 0.25.0 passes such names whole with no provider, diverging from `models.json`.
        """
        return parse_gateway_model_name(model_name, skip_model_parsing=skip_model_parsing)

    @classmethod
    @override
    def resolve_model_connection_config(
        cls, model_name: str | None, resolve_env: Any, **kwargs: Any
    ) -> ResolvedModelConnection:
        """Put the gateway key only in `PI_API_KEY`.

        Under a provider name like `OPENAI_API_KEY`, task code could send it to that provider.
        """
        connection = super().resolve_model_connection_config(model_name, resolve_env, **kwargs)
        if connection.api_key_source_name == KEY_ENV:
            return with_api_key_destination(connection, KEY_ENV)
        return connection

    async def install(self, environment: BaseEnvironment) -> None:
        """Install pi first, then upload and register the repo.

        Only runs given a URL write `models.json`; official endpoints are built into pi.
        """
        await super().install(environment)
        source, head = materialize(self._agent_source, self._agent_ref)
        if failure := record_commit(self.logs_dir, head):
            self.logger.warning(f"시작 환경 기록에 commit 을 쓰지 못했다: {failure}")
        await environment.upload_dir(source, DEFAULT_AGENT_DIR)
        await self.exec_as_root(environment, command=own_command(environment.default_user))
        await self.exec_as_agent(environment, command=_register_command(self._agent_root))
        # Registered last so it sees the payload after user extensions changed it (pi 1.4.0 load
        # order). A failed registration does not stop install: observation never blocks a run.
        await environment.upload_dir(REQUEST_TOOLS_PACKAGE, REQUEST_TOOLS_DIR)
        await environment.upload_file(REQUEST_MESSAGES, f"{REQUEST_TOOLS_DIR}/messages.mjs")
        await self.exec_as_agent(environment, command=_request_tools_command())

        base_url = self._get_env(BASE_URL_ENV)
        if base_url:
            await self._write_models_json(environment, base_url)
        # With MCP servers upstream `Pi.run` moves pi's config folder, so the settings above are
        # copied there; without them pi ends right after starting (harbor 0.25.0).
        if self.mcp_servers:
            await self.exec_as_agent(environment, command=_isolated_config_command())

    async def _write_models_json(self, environment: BaseEnvironment, base_url: str) -> None:
        """Write the gateway provider to `~/.pi/agent/models.json`."""
        # Unprefixed names are left for upstream `Pi.run` to decide on.
        prefix, model_id = split_model(self.model_name)
        provider = self.model_connection.provider or prefix
        # This entry overrides a built-in provider of the same name (pi 0.87.1). The key is
        # written as `$PI_API_KEY` for pi to resolve; the URL is literal, as `$NAME` is invalid.
        # Prices give the trial cost, and without `reasoning` pi drops `--thinking`.
        command = models_json_command(
            MODELS_JSON,
            provider,
            model_id,
            base_url,
            f"${KEY_ENV}",
            model_cost(os.environ.get(PRICING_ENV, "")),
            context_window=self._context_window,
            max_output_tokens=self._max_output_tokens,
            reasoning_effort=self.options.reasoning_effort,
        )
        await self.exec_as_agent(environment, command=command)

    def build_cli_flags(self) -> str:
        """Append `--` to upstream flags so pi does not read the instruction right after as options.

        Instructions starting with `-` otherwise end with `Unknown option` (pi 1.5.2). `@` paths
        are still read as files after `--`.
        """
        return " ".join(part for part in (super().build_cli_flags(), "--") if part)

    def populate_context_post_run(self, context: Any) -> None:
        """After upstream fills tokens and cost, write `pi.txt` as ATIF with the compaction count.

        Written after upstream, which overwrites the same file, and in `finally` to keep the trace
        when upstream raises on a non-UTF-8 byte.
        """
        dump = self.logs_dir / self._OUTPUT_FILENAME
        requests = self.logs_dir / REQUEST_TOOLS_FILE
        try:
            super().populate_context_post_run(context)
        finally:
            atif_dump.write(
                self.logs_dir,
                lambda: atif_dump.from_pi(
                    atif_dump.read_events(dump),
                    self.name(),
                    requests=atif_dump.read_events(requests),
                    ends=atif_dump.pi_session_ends(self.logs_dir / SESSION_DIR),
                    summaries=atif_dump.pi_session_summaries(
                        self.logs_dir / SESSION_DIR, atif_dump.read_events(requests)
                    ),
                ),
            )
        compactions = session_compactions(self.logs_dir / SESSION_DIR)
        if compactions is not None:
            context.metadata = {**(context.metadata or {}), SUMMARIZATION_COUNT: compactions}
