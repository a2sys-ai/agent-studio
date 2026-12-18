"""Adapter for the BrowseComp-Plus official agent runtime (`browsecomp-plus-parity-agent`).

The official texttron/BrowseComp-Plus `04694903` agent is kept byte for byte in
`browsecomp_plus_official/` and its `main` runs unchanged; only the model address differs
(`browsecomp_plus_run_official.py`). The searcher and index are in the task's shared image.

The official `main` applies the query template itself, so the question is extracted from the
instruction; if reformatting it does not give back the instruction, the run does not start.
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import tempfile
import types
from pathlib import Path
from typing import Any, override

from harbor.agents.agent_auth_resolution import ModelConnectionSpec
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.utils.trajectory_utils import format_trajectory_json
from spans import (
    EXTRA_REQUEST_TOOL_FORMAT,
    EXTRA_REQUEST_TOOLS,
    REQUEST_TOOL_FORMAT_NATIVE,
    TRAJECTORY_FILE,
)

from agents import atif_dump
from agents.automationbench_parity_agent import _messages_to_atif_trajectory, _metrics_from_usage
from agents.gateway_model import split_model
from agents.halt_on_cancel import HaltOnCancel
from studio.fork.harnesses import request_messages

OFFICIAL_COMMIT = "04694903"
OFFICIAL_DIR = Path(__file__).parent / "browsecomp_plus_official"
# Laid out as in the official repo, next to the image's `searcher/`. LICENSE carries the MIT notice.
OFFICIAL_FILES = ("glm_zai_client.py", "prompts.py", "utils.py", "LICENSE")
SEARCH_AGENT_DIR = "/opt/browsecomp-plus/search_agent"
QUERY_TEMPLATE = "QUERY_TEMPLATE_NO_GET_DOCUMENT"

LAUNCHER = Path(__file__).parent / "browsecomp_plus_run_official.py"
LAUNCHER_PATH = "/installed-agent/browsecomp_plus_run_official.py"
QUESTION_PATH = "/installed-agent/browsecomp-plus-question.txt"

RESPONSE_NOTE = (
    "When you are done, write your complete response, in the format requested above, "
    "to `/app/response.txt`. Only that file is graded."
)
CALLS_LOG = "browsecomp-plus-calls.jsonl"
REQUEST_FILE = "browsecomp-plus-request.json"

# Types from the official parser. The template is not accepted, since it would change the task.
OFFICIAL_OPTIONS: dict[str, tuple[str, type]] = {
    "max_tokens": ("--max_tokens", int),
    "max_iterations": ("--max-iterations", int),
    "k": ("--k", int),
    "snippet_max_tokens": ("--snippet-max-tokens", int),
    "temperature": ("--temperature", float),
    "top_p": ("--top_p", float),
}


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prompts = _load("browsecomp_plus_prompts", OFFICIAL_DIR / "prompts.py")


def official_question(instruction: str) -> str:
    """Extract the official question from the task instruction."""
    text = instruction.rstrip()
    if not text.endswith(RESPONSE_NOTE):
        raise ValueError("BrowseComp-Plus 과제의 지시문이 아니다: 응답 파일 문단으로 끝나지 않는다")
    prompt = text[: -len(RESPONSE_NOTE)].rstrip()
    marker = "\0"
    before, after = prompts.format_query(marker, QUERY_TEMPLATE).split(marker)
    question = prompt[len(before) : len(prompt) - len(after)]
    if prompts.format_query(question, QUERY_TEMPLATE) != prompt:
        raise ValueError(f"BrowseComp-Plus 과제의 지시문이 아니다: 공식 {QUERY_TEMPLATE} 와 다르다")
    return question


def official_args(config_specs: list[str] | None) -> list[str]:
    """Turn the submission's `config_specs` into official `main` arguments.

    Each line must be one `OFFICIAL_OPTIONS` name with a value of its type, or ValueError is raised.
    """
    args: list[str] = []
    for spec in config_specs or []:
        name, has_value, value = spec.partition("=")
        option = OFFICIAL_OPTIONS.get(name)
        if not has_value or option is None:
            raise ValueError(
                f"browsecomp-plus-parity-agent config spec {spec!r} must be <name>=<value> "
                f"with a name from {sorted(OFFICIAL_OPTIONS)}"
            )
        flag, kind = option
        try:
            kind(value)
        except ValueError:
            raise ValueError(
                f"browsecomp-plus-parity-agent config spec {spec!r}: {name} takes {kind.__name__}"
            ) from None
        args += [flag, value]
    return args


def _metrics(usage: dict[str, Any] | None) -> Any:
    """The response's usage (a dict) as Studio's ATIF metrics."""
    if usage is None:
        return None
    details = usage.get("prompt_tokens_details") or {}
    return _metrics_from_usage(
        types.SimpleNamespace(
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            prompt_tokens_details=types.SimpleNamespace(cached_tokens=details.get("cached_tokens")),
        )
    )


def _sent(calls: list[dict[str, Any]]) -> list[list[Any] | None]:
    """For each call line, all messages the call sent (in the shape the UI reads), or None if
    unknown.

    Lines hold only new messages, so they are joined in order; after a gap, the rest are None.
    """
    found: list[list[Any] | None] = []
    whole: list[Any] | None = None
    for call in calls:
        shaped = request_messages.chat_messages(call.get("input"))
        if shaped is None:
            whole = None
        elif call.get("input_continues") is True:
            whole = None if whole is None else whole + shaped
        else:
            whole = shaped
        found.append(whole)
    return found


def _with_reasoning(trajectory: Any, calls: list[dict[str, Any]]) -> None:
    """Attach each model call's reasoning to its agent step.

    The official loop drops `reasoning_content` from the conversation. The converter's "Tool call"
    placeholder on empty steps is removed. Nothing is attached if step and call counts differ.
    """
    steps = [step for step in trajectory.steps if step.source == "agent"]
    if len(steps) != len(calls):
        return
    for step, call in zip(steps, calls, strict=True):
        message = call["response"]["choices"][0]["message"]
        if message.get("reasoning_content"):
            step.reasoning_content = message["reasoning_content"]
        if not step.tool_calls and step.message == "Tool call":
            step.message = ""


class BrowseCompPlusAgent(HaltOnCancel, BaseInstalledAgent):
    SUPPORTS_ATIF: bool = True
    # Unused, but harbor rejects tasks declaring MCP servers for agents without it.
    capabilities = AgentCapabilities(atif=True, mcp_servers=True)

    # The official client uses the OpenAI SDK, so gateways come in under openai's env names.
    MODEL_CONNECTION = ModelConnectionSpec(default_provider="openai")

    def __init__(
        self,
        *args: Any,
        version: str | None = None,
        config_specs: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        if version is not None:
            raise ValueError(
                f"browsecomp-plus-parity-agent runs the vendored official commit "
                f"{OFFICIAL_COMMIT}; version {version!r} cannot be selected"
            )
        super().__init__(*args, version=OFFICIAL_COMMIT, **kwargs)
        self._official_args = official_args(config_specs)

    @classmethod
    @override
    def preflight(cls, kwargs: dict[str, Any] | None = None, env: Any = None) -> None:
        """Check `config_specs` once before the job queues trials, not in every trial."""
        official_args((kwargs or {}).get("config_specs"))
        super().preflight(kwargs, env)

    @staticmethod
    @override
    def name() -> str:
        return "browsecomp-plus-parity-agent"

    @staticmethod
    @override
    def _parse_model_name_for_connection(
        model_name: str, *, skip_model_parsing: bool = False
    ) -> tuple[str | None, str]:
        """Leave the provider empty so `MODEL_CONNECTION.default_provider` is always used."""
        return None, split_model(model_name)[1]

    @override
    def get_version_command(self) -> str | None:
        return None

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        await self.exec_as_root(environment, command=f"mkdir -p {SEARCH_AGENT_DIR}")
        for name in OFFICIAL_FILES:
            await environment.upload_file(OFFICIAL_DIR / name, f"{SEARCH_AGENT_DIR}/{name}")
        await environment.upload_file(LAUNCHER, LAUNCHER_PATH)

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        if not self.model_name:
            raise RuntimeError("model_name is required for BrowseCompPlusAgent")
        question = official_question(instruction)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "question.txt"
            path.write_text(question, encoding="utf-8")
            await environment.upload_file(path, QUESTION_PATH)
        model = split_model(self.model_name)[1]
        command = shlex.join(["python3", LAUNCHER_PATH, QUESTION_PATH, model, *self._official_args])
        await self.exec_as_agent(environment, command=command, env=dict(self.model_connection.env))

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """Write ATIF from the launcher's call record and sum the tokens.

        A timed-out trial keeps the calls made so far; a last line cut off mid-write is skipped.
        """
        calls_log = self.logs_dir / CALLS_LOG
        if not calls_log.exists():
            return
        calls = []
        for line in calls_log.read_text().splitlines():
            try:
                calls.append(json.loads(line))
            except json.JSONDecodeError:
                break
        if not calls:
            return
        metrics = [_metrics(call["response"].get("usage")) for call in calls]
        request_file = self.logs_dir / REQUEST_FILE
        if request_file.exists():
            request = json.loads(request_file.read_text())
            done = request["calls"]
            self._write_trajectory(calls[:done], request, metrics[:done])
        counted = [m for m in metrics if m is not None]
        context.n_input_tokens = sum(m.prompt_tokens for m in counted) or None
        context.n_output_tokens = sum(m.completion_tokens for m in counted) or None
        context.n_cache_tokens = sum(m.cached_tokens or 0 for m in counted) or None

    def _write_trajectory(
        self, calls: list[dict[str, Any]], request: dict[str, Any], metrics: list[Any]
    ) -> None:
        """Write ATIF with one agent step per model call, read by Studio's traces and spans."""
        last = dict(calls[-1]["response"]["choices"][0]["message"])
        last.pop("reasoning_content", None)
        trajectory = _messages_to_atif_trajectory(
            request["messages"] + [last],
            session_id=None,
            model_name=self.model_name,
            agent_name=self.name(),
            agent_version=self.version(),
            tool_definitions=request["tools"],
            completion_metrics=metrics,
            tool_steps_used=None,
        )
        if trajectory is None:
            return
        _with_reasoning(trajectory, calls)
        trajectory.notes = f"BrowseComp-Plus official glm_zai_client.main ({OFFICIAL_COMMIT})"
        (self.logs_dir / TRAJECTORY_FILE).write_text(
            format_trajectory_json(trajectory.to_json_dict()), encoding="utf-8"
        )
        atif_dump.write(
            self.logs_dir,
            lambda: atif_dump.with_calls(
                self.logs_dir / TRAJECTORY_FILE,
                [
                    {
                        "requested": {
                            EXTRA_REQUEST_TOOL_FORMAT: REQUEST_TOOL_FORMAT_NATIVE,
                            EXTRA_REQUEST_TOOLS: call["tools"],
                        },
                        "response_id": call["response"].get("id"),
                        "window": tuple(call["window"]),
                        "input": sent,
                    }
                    for call, sent in zip(calls, _sent(calls), strict=True)
                ],
            ),
        )
