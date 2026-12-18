"""Launch prime-agent in ACP mode.

prime-agent has no harbor adapter and is not in the ACP registry, so this adapter builds the
registry entry for harbor's `AcpAgent` from the version. ACP mode is the only run path where the
parent waits for subagents (`rlm.spawn`); `--print` ends without waiting for them.

On top of upstream, it creates the Python kernel during install (a failed kernel makes every tool
call an error string while the agent exits 0), writes the gateway URL to `models.json`, sums
tokens and cost from session files (prime-agent sends no ACP usage), records per-call tools with
pi's extension, and halts the model-calling daemon on cancel.

job.yaml:

    agents:
      - name: agents.prime_agent:PrimeAgent
        model_name: openrouter/z-ai/glm-5.2
        kwargs:
          version: 0.9.8
        env:
          OPENROUTER_API_KEY: ${OPENROUTER_API_KEY}
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any, override

from harbor.agents.agent_auth_resolution import ModelConnectionSpec, ProviderAccess
from harbor.agents.installed.acp import AcpAgent, AcpOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.trial.paths import EnvironmentPaths

from agents import atif_dump
from agents.acp_runner_compat import AcpRunnerCompat
from agents.agent_repo import UV_VERSION
from agents.gateway_model import (
    PRICING_ENV,
    model_cost,
    models_json_command,
    parse_gateway_model_name,
    split_model,
)
from agents.halt_on_cancel import HaltOnCancel
from agents.pi_package_agent import (
    REQUEST_MESSAGES,
    REQUEST_TOOLS_DIR,
    REQUEST_TOOLS_FILE,
    REQUEST_TOOLS_PACKAGE,
    SUMMARIZATION_COUNT,
)

# Must match the `prime-agent` row of `RUNTIMES` in `services/runs.py` (`test_runtime_table.py`).
KEY_ENV = "PRIME_AGENT_API_KEY"
BASE_URL_ENV = "PRIME_AGENT_BASE_URL"

# The default of upstream's install script (`prime_agent_base_url` in `install.sh`).
RELEASE_BASE_URL = "https://pub-728493de92a943e2a9b2d17b4719f318.r2.dev"

# Only glibc builds: harbor's platform names cannot tell musl or non-AVX2 x64 apart.
_PLATFORMS = {"linux-x86_64": "linux-x64", "linux-aarch64": "linux-arm64"}

# Subagent sessions appear next to it in `session-artifacts/`.
SESSION_DIR = EnvironmentPaths.agent_dir / "prime-agent" / "sessions"

# Same string as the backend's runtime name in `RUNTIMES`.
RUNTIME_NAME = "prime-agent"

# Unlike upstream's install script, a failure stops install: the trial would run without tools.
BOOTSTRAP_ENV = {"PRIME_AGENT_TELEMETRY": "0"}

# Outside PATH: upstream's `PRIME_AGENT_INSTALL_UV=1` would put `uv` and `python3.11` on the PATH
# of the graded task's shell.
_UV_DIR = "/opt/prime-agent-uv"

# Without `PRIME_AGENT_KERNEL_PYTHON` pointing here, every tool call fails with "uv is required".
KERNEL_PYTHON = ".prime/agent/kernel-venv/bin/python"

MODELS_JSON = "~/.prime/agent/models.json"

# prime-agent v0.9.8 loads each directory here through its `package.json` `pi.extensions`.
REQUEST_TOOLS_EXTENSION = "~/.prime/agent/extensions/agent-studio-request-tools"


def _request_tools_command() -> str:
    """Command placing the recording extension; exits 0 even on failure, as recording never
    blocks a run."""
    source = shlex.quote(REQUEST_TOOLS_DIR)
    return (
        f"mkdir -p {REQUEST_TOOLS_EXTENSION} && cp -R {source}/. {REQUEST_TOOLS_EXTENSION}/ "
        f'|| echo "기록 확장을 두지 못했다: {source}" >&2'
    )


def _uv_install_command() -> str:
    """Command installing uv for kernel setup outside PATH, without editing shell config files."""
    return f"""set -eu
export UV_INSTALL_DIR={_UV_DIR} UV_NO_MODIFY_PATH=1
curl -LsSf https://astral.sh/uv/{UV_VERSION}/install.sh | sh
chmod -R a+rX {_UV_DIR}
"""


def _registry_entry(version: str) -> dict[str, Any]:
    """Registry entry for one version. The tarball is flat, with the binary at the top.

    No checksum: upstream treats it as a same-origin corruption check, and the download is HTTPS.
    """
    release = f"{RELEASE_BASE_URL}/releases/v{version}"
    return {
        "id": "prime-agent",
        "name": "prime-agent",
        "version": version,
        "description": "Prime Agent over ACP",
        "distribution": {
            "binary": {
                harbor: {
                    "archive": f"{release}/prime-agent-{version}-{suffix}.tar.gz",
                    "cmd": "prime-agent",
                    "env": {"PRIME_AGENT_TELEMETRY": "0"},
                }
                for harbor, suffix in _PLATFORMS.items()
            }
        },
    }


def _launch_args(model_name: str | None) -> list[str]:
    """Arguments the launcher adds to the binary; the provider is the model string's first part.

    `AcpRunnerCompat.run` turns off harbor's session model negotiation, so the model goes here.
    """
    args = ["--mode", "acp", "--session-dir", SESSION_DIR.as_posix()]
    if model_name:
        provider, model_id = split_model(model_name)
        args += (
            ["--provider", provider, "--model", model_id]
            if "/" in model_name
            else ["--model", model_name]
        )
    return args


def session_usage(root: Path) -> dict[str, float] | None:
    """Sum of assistant and summary entry `usage` across session files under `root`, subagents
    included. None without any session file.

    Compaction calls leave usage only in summary entries (0.9.8), summed like harbor
    `Pi._accounting_metrics` does for pi.
    """
    totals = {"input": 0.0, "output": 0.0, "cacheRead": 0.0, "cost": 0.0, "compactions": 0.0}
    found = False
    for path in sorted(root.rglob("*.jsonl")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        rows = []
        for line in lines:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        if not rows or not isinstance(rows[0], dict) or rows[0].get("type") != "session":
            continue
        found = True
        for row in rows:
            if not isinstance(row, dict):
                continue
            message = row.get("message")
            if row.get("type") == "compaction":
                totals["compactions"] += 1
            if row.get("type") in atif_dump.PI_SUMMARIES:
                usage = row.get("usage") or {}
            elif row.get("type") == "message" and isinstance(message, dict):
                if message.get("role") != "assistant":
                    continue
                usage = message.get("usage") or {}
            else:
                continue
            for key in ("input", "output", "cacheRead"):
                totals[key] += float(usage.get(key) or 0)
            totals["cost"] += float((usage.get("cost") or {}).get("total") or 0)
    return totals if found else None


class PrimeAgentOptions(AcpOptions):
    """kwargs studio passes to this runtime that upstream `AcpOptions` lacks.

    harbor rejects the whole job for any kwarg not declared here.
    """

    context_window: int | str | None = None
    max_output_tokens: int | str | None = None


class PrimeAgent(HaltOnCancel, AcpRunnerCompat, AcpAgent):
    """Launch the prime-agent release chosen by version over ACP."""

    # The model-calling daemon stays a descendant of the shell (prime-agent 0.9.8):
    #   shell -> 1 ACP runner, tee -> 2 prime-agent (ACP) -> 3 supervisor -> 4 worker
    #   -> 5 Python kernel -> 6 shells and subprocess tools `bash()` starts -> 7 services below
    # STOP then KILL, since a worker on TERM shuts down the kernel, which kills `bash()` services.
    HALT_TREE_DEPTH = 5
    HALT_SIGNALS = ("STOP", "KILL")

    # Pinned names, so `install` finds the gateway URL even when the provider is litellm-known
    # (`openai`); harbor would otherwise export under that provider's name.
    MODEL_CONNECTION = ModelConnectionSpec(
        agent_provider_access=ProviderAccess(
            api_key_candidate_names=[KEY_ENV], base_url_candidate_names=[BASE_URL_ENV]
        ),
        api_key_destination_names={"default": KEY_ENV},
        base_url_destination_names={"default": BASE_URL_ENV},
    )
    options_model = PrimeAgentOptions

    def __init__(
        self,
        *args: Any,
        version: str | None = None,
        context_window: int | str | None = None,
        max_output_tokens: int | str | None = None,
        **kwargs: Any,
    ) -> None:
        self._context_window = int(context_window) if context_window else None
        self._max_output_tokens = int(max_output_tokens) if max_output_tokens else None
        if not version:
            raise ValueError("prime-agent needs a release version (kwargs.version)")
        kwargs.setdefault("registry_entry", _registry_entry(version))
        super().__init__(*args, version=version, **kwargs)
        for target in (self._require_registry_entry().distribution.binary or {}).values():
            target.args = _launch_args(self.model_name)

    @staticmethod
    @override
    def _parse_model_name_for_connection(
        model_name: str, *, skip_model_parsing: bool = False
    ) -> tuple[str | None, str]:
        """Fill a gateway model's provider with the slug so the result's `model_info` records it."""
        return parse_gateway_model_name(model_name, skip_model_parsing=skip_model_parsing)

    def _bootstrap_command(self) -> str:
        """Create the kernel and check that its python exists where the launcher will point.

        uv is on PATH only for this command; harbor extracts the binary under
        `_BINARY_INSTALL_DIR/dist`.
        """
        binary = f"{self._BINARY_INSTALL_DIR}/dist/prime-agent"
        return (
            f'PATH={_UV_DIR}:"$PATH" UV_PYTHON_BIN_DIR="$HOME/.prime/agent/python-bin" '
            f'{binary} --prime-agent-bootstrap && test -x "$HOME/{KERNEL_PYTHON}"'
        )

    def _build_launcher_script(self, kind: Any, target: Any) -> str:
        """Add the kernel python location to upstream's launcher.

        `$HOME` expands when the launcher runs, since the agent user's home differs per image.
        """
        script = super()._build_launcher_script(kind, target)
        export = f'export PRIME_AGENT_KERNEL_PYTHON="$HOME/{KERNEL_PYTHON}"\n'
        return script.replace("set -eu\n", f"set -eu\n{export}", 1)

    async def install(self, environment: BaseEnvironment) -> None:
        """After harbor installs, create the kernel and, for gateways, write `models.json`.

        Kernel setup must come after because that step places the binary and `curl`.
        """
        await super().install(environment)
        await self.exec_as_root(environment, command=_uv_install_command())
        await self.exec_as_agent(environment, command=self._bootstrap_command(), env=BOOTSTRAP_ENV)
        # The handler's presence makes prime-agent use a new `Idempotency-Key` on auto-retry
        # (`_retryAfterDelay` in `agent-session.ts`), though the payload is unchanged.
        await environment.upload_dir(REQUEST_TOOLS_PACKAGE, REQUEST_TOOLS_DIR)
        await environment.upload_file(REQUEST_MESSAGES, f"{REQUEST_TOOLS_DIR}/messages.mjs")
        await self.exec_as_agent(environment, command=_request_tools_command())

        base_url = self.model_connection.env.get(BASE_URL_ENV)
        if not base_url or not self.model_name or "/" not in self.model_name:
            return
        provider, model_id = split_model(self.model_name)
        cost = model_cost(os.environ.get(PRICING_ENV, ""))
        # prime-agent 0.9.8 reads an env name here per request; `$PRIME_GW_KEY` is sent literally.
        command = models_json_command(
            MODELS_JSON,
            provider,
            model_id,
            base_url,
            KEY_ENV,
            cost,
            context_window=self._context_window,
            max_output_tokens=self._max_output_tokens,
        )
        await self.exec_as_agent(environment, command=command)

    def populate_context_post_run(self, context: Any) -> None:
        """Move tokens and cost from session files into the result, as harbor `Pi` does.

        A cost of 0 stays empty, since it would make a model with unknown prices look free.
        """
        super().populate_context_post_run(context)
        root = self.logs_dir / SESSION_DIR.parent.name
        # Upstream's ATIF has no step tokens or times and no subagent calls.
        requests = self.logs_dir / REQUEST_TOOLS_FILE
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.from_prime_agent(
                root, RUNTIME_NAME, requests=atif_dump.read_events(requests)
            ),
        )
        totals = session_usage(root)
        if totals is None:
            return
        context.n_input_tokens = int(totals["input"] + totals["cacheRead"])
        context.n_output_tokens = int(totals["output"])
        context.n_cache_tokens = int(totals["cacheRead"])
        context.cost_usd = totals["cost"] if totals["cost"] > 0 else None
        context.metadata = {
            **(context.metadata or {}),
            SUMMARIZATION_COUNT: int(totals["compactions"]),
        }
