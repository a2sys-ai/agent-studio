"""fork agent: split a recorded trial at step k and continue it as one harbor trial.

This adapter places `studio.fork`'s harness modules and fork engine in a harbor trial's phases,
so grading and uploads follow a normal trial's path.

- setup: fetch the original records, plan the fork, check the harness can continue, install it
  (before the task's network policy applies).
- run: replay recorded calls up to the split point, then continue with the harness module.

Arguments: `fork_spec` (shaped like `ForkSpec.to_dict`), `original` (a `gs://`, `file://` or local
location of the original trial) and `model_kwargs` (the new model's limits).

The harness settings actually used are kept in `fork.json`'s `harness`, so a forked trial can be
forked again. The outcome, or the reason it could not continue, is in `fork.json` (`ForkRecord`).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any, override

from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.factory import AgentFactory
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from plugins.gcs_upload import LOCAL_SCHEME, local_directory

from agents.fork_environment import ForkEnvironment
from agents.static_tools import ensure_static_tool
from studio.fork import (
    AgentRef,
    ForkFailure,
    ForkPlan,
    ForkPlanError,
    ForkRecord,
    ForkSpec,
    ReplayReport,
    load_trajectory,
    plan_fork,
    replay,
)
from studio.fork.harnesses import (
    AgentSetup,
    HarnessModule,
    HarnessRejected,
    InstalledHarness,
    OriginalRollout,
    module_class,
)
from studio.fork.harnesses.terminus_2 import NAME as TERMINUS_2
from studio.fork.record import FailureKind

FORK_RECORD = "fork.json"
START_ENVIRONMENT = "start-environment.json"
# terminus-2 is harbor code in the runner, so that image is its version.
RUNNER_IMAGE = "runner_image"
# Must match `FILE_NAME` and `KEY` in `harbor/agent_messages.py`.
MESSAGES = "messages.json"
MESSAGES_KEY = "all_messages"
# Grading results and artifacts are not fetched.
ORIGINAL_FILES = re.compile(
    rf"config\.json|result\.json|{re.escape(FORK_RECORD)}|{re.escape(START_ENVIRONMENT)}|agent/.+"
)


class UnforkableRun(ValueError):
    """This record cannot be forked."""


class ForkFailed(RuntimeError):
    """The fork could not continue. The reason is in `fork.json`'s `error`."""


class ForkAgent(BaseAgent):
    # harbor rejects tasks with skills or MCP servers for agents not declaring them, so a fork
    # declares what the continued harnesses do.
    capabilities = AgentCapabilities(skills=True, mcp_servers=True)

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *args: Any,
        fork_spec: dict[str, Any] | str,
        original: str,
        model_kwargs: dict[str, Any] | str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(logs_dir, model_name, *args, **kwargs)
        data = json.loads(fork_spec) if isinstance(fork_spec, str) else fork_spec
        self._spec = ForkSpec.from_dict(data)
        self._original = original
        self._model_kwargs: dict[str, Any] = (
            json.loads(model_kwargs) if isinstance(model_kwargs, str) else dict(model_kwargs or {})
        )
        self._workdir = tempfile.TemporaryDirectory()
        self._plan: ForkPlan | None = None
        self._module: HarnessModule | None = None
        self._fork_environment: ForkEnvironment | None = None
        self._harness: AgentSetup | None = None
        self._record: ForkRecord | None = None

    @staticmethod
    @override
    def name() -> str:
        return "fork"

    @override
    def version(self) -> str | None:
        return None

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        try:
            directory = fetch_original(self._original, Path(self._workdir.name))
        except Exception as exc:
            raise self._failed(None, "infra", exc) from exc
        try:
            original = original_rollout(directory)
        except UnforkableRun as exc:
            raise self._failed(None, "spec", exc) from exc
        except Exception as exc:
            raise self._failed(None, "infra", exc) from exc
        if self._spec.overrides.model is not None:
            agent = with_model_kwargs(original.agent, self._model_kwargs)
            original = replace(original, agent=agent)
        target = self._spec.overrides.agent
        self._harness = replace(
            original.agent,
            ref=target or original.agent.ref,
            model=self._spec.overrides.model or original.agent.model,
        )
        try:
            plan = plan_fork(load_trajectory(list(original.trajectory)), self._spec)
        except ForkPlanError as exc:
            raise self._failed(None, "spec", exc) from exc
        try:
            module = module_class(original.agent.name)(original, self.logs_dir)
            module.check(plan, self._spec.overrides.agent)
        except HarnessRejected as exc:
            raise self._failed(None, "harness", exc) from exc
        fork_environment = ForkEnvironment(environment, self.logger)
        try:
            # Upload a static tmux when the container lacks one, as `Terminus2Agent.setup` does.
            if original.agent.name == TERMINUS_2:
                await ensure_static_tool(environment, "tmux")
            installed = (
                await self._install_harness(environment) if module.installed_by_base else None
            )
            await module.install(fork_environment, self._spec.overrides.agent, installed=installed)
        except Exception as exc:
            raise self._failed(None, "infra", exc) from exc
        self._plan, self._module, self._fork_environment = plan, module, fork_environment

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        if self._plan is None or self._module is None or self._fork_environment is None:
            raise RuntimeError("setup 이 끝나지 않았다")
        try:
            report = await replay(self._plan, self._fork_environment, self._module.tools)
            self._settle_harness()
            record = ForkRecord.after_replay(self._spec, report, self._harness)
            self._record = record
            self._write(record)
            if record.error is not None:
                raise ForkFailed(f"{record.error.kind}: {record.error.message}")
            try:
                metadata = await self._module.resume(
                    self._fork_environment, self._plan, instruction, self._spec.overrides.model
                )
            except asyncio.CancelledError:
                # Record how the conversation was restored even after a timeout.
                self._write(replace(record, conversation=self._module.conversation))
                raise
            except Exception as exc:
                raise self._failed(report, "harness", exc) from exc
            self._write(replace(record, conversation=self._module.conversation))
            context.metadata = metadata
        finally:
            fill_context(self.logs_dir, context)
            self._workdir.cleanup()

    async def _install_harness(self, environment: BaseEnvironment) -> InstalledHarness:
        """Install the harness with the original run's adapter as a normal run does, and return the
        command that calls the harness.

        Used when `HarnessModule.installed_by_base`. The adapter must expose `HARNESS_COMMAND`, to
        which the module appends the harness's arguments.
        """
        setup = self._harness
        if setup is None or not setup.adapter or ":" not in setup.adapter:
            raise RuntimeError(f"하네스를 설치할 어댑터를 모른다: {setup and setup.adapter!r}")
        adapter = AgentFactory.create_agent_from_import_path(
            setup.adapter, logs_dir=self.logs_dir, model_name=setup.model, **setup.kwargs
        )
        command = getattr(adapter, "HARNESS_COMMAND", None)
        if not isinstance(command, str):
            raise RuntimeError(f"어댑터 {setup.adapter} 가 하네스를 부르는 명령을 내놓지 않는다")
        adapter.session_id = self.session_id
        await adapter.install(environment)
        return InstalledHarness(command=command)

    def _failed(
        self, report: ReplayReport | None, kind: FailureKind, exc: BaseException
    ) -> ForkFailed:
        message = f"{type(exc).__name__}: {exc}"
        base = self._record or ForkRecord(self._spec, report, None, self._harness)
        conversation = self._module.conversation if self._module is not None else None
        self._write(replace(base, error=ForkFailure(kind, message), conversation=conversation))
        return ForkFailed(f"{kind}: {message}")

    def _settle_harness(self) -> None:
        """Set the harness version to record to the version actually used: the requested one, this
        trial's runner image, or the original."""
        if self._harness is None or self._spec.overrides.agent is not None:
            return
        if self._harness.ref is not None and self._harness.ref.kind == RUNNER_IMAGE:
            own = _recorded_ref(self.logs_dir.parent / START_ENVIRONMENT)
            actual = own if own is not None and own.kind == RUNNER_IMAGE else None
            self._harness = replace(self._harness, ref=actual)

    def _write(self, record: ForkRecord) -> None:
        path = self.logs_dir.parent / FORK_RECORD
        path.write_text(json.dumps(record.to_dict(), ensure_ascii=False, indent=2) + "\n")


def with_model_kwargs(agent: AgentSetup, model_kwargs: dict[str, Any]) -> AgentSetup:
    """Lay the new model's limit arguments over the original harness settings. Keys whose value is
    None also remove the original value, so the harness uses its defaults."""
    kwargs = {**agent.kwargs, **model_kwargs}
    return replace(agent, kwargs={key: value for key, value in kwargs.items() if value is not None})


def fetch_original(location: str, into: Path) -> Path:
    """Fetch the original trial's `ORIGINAL_FILES` into `into` and return `into`.

    `location` is a `gs://` prefix or a `file://` uri, read only; a plain path is returned as is.
    """
    if location.startswith(LOCAL_SCHEME):
        return _copy_original(local_directory(location), into)
    if not location.startswith("gs://"):
        return Path(location)
    from google.cloud import storage

    bucket, _, prefix = location.removeprefix("gs://").partition("/")
    prefix = prefix.rstrip("/") + "/"
    for blob in storage.Client().list_blobs(bucket, prefix=prefix):
        relative = blob.name.removeprefix(prefix)
        if ORIGINAL_FILES.fullmatch(relative):
            target = into / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            blob.download_to_filename(target)
    return into


def _copy_original(directory: Path, into: Path) -> Path:
    for source in directory.rglob("*"):
        relative = source.relative_to(directory).as_posix()
        # GCS has no links, so skipping them keeps the set a `gs://` fetch gets.
        if source.is_file() and not source.is_symlink() and ORIGINAL_FILES.fullmatch(relative):
            target = into / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    return into


def _metadata(result: dict[str, Any], agent_dir: Path) -> dict[str, Any]:
    metadata = dict((result.get("agent_result") or {}).get("metadata") or {})
    messages = agent_dir / MESSAGES
    if messages.is_file():
        metadata[MESSAGES_KEY] = json.loads(messages.read_text())
    return metadata


def original_rollout(trial_dir: Path) -> OriginalRollout:
    """Convert a harbor trial directory into the `OriginalRollout` harness modules read.

    The harness name comes from the ATIF `agent` block, since `config.json` holds an import path.
    terminus-2's raw conversation is read back from `agent/messages.json` into metadata.
    A fork from a later `linear_history` part cannot be forked again: its ATIF lacks earlier calls.
    """
    agent_dir = trial_dir / "agent"
    parts = trajectory_parts(agent_dir)
    result = json.loads((trial_dir / "result.json").read_text())
    fork = trial_dir / FORK_RECORD
    if fork.is_file():
        record = json.loads(fork.read_text())
        if record["forked_from"]["part"] > 0:
            raise UnforkableRun(
                "요약 뒤 지점에서 갈라 온 fork 라 앞 조각의 호출이 기록에 없다. "
                "원래 rollout 에서 fork 한다"
            )
        setup = ForkRecord.harness_of(record)
        if setup is None:
            raise UnforkableRun("fork 기록에 하네스 설정이 없다. 이어 가기 전에 멈춘 fork 다")
    else:
        recorded = parts[0]["agent"]
        config = json.loads((trial_dir / "config.json").read_text())["agent"]
        setup = AgentSetup(
            name=recorded["name"],
            version=recorded.get("version"),
            ref=_recorded_ref(trial_dir / START_ENVIRONMENT),
            model=config["model_name"],
            kwargs=dict(config.get("kwargs") or {}),
            # Our adapters put an import path in job.yaml's `name`.
            adapter=config.get("import_path") or config.get("name"),
        )
    return OriginalRollout(
        trajectory=tuple(parts),
        agent=setup,
        metadata=_metadata(result, agent_dir),
        files=agent_dir,
    )


def _recorded_ref(path: Path) -> AgentRef | None:
    """The harness version layer of the start environment record (`agent{kind, ref, reason}`), or
    None when unknown."""
    if not path.is_file():
        return None
    agent = json.loads(path.read_text()).get("agent") or {}
    if not agent.get("ref"):
        return None
    return AgentRef(kind=agent["kind"], ref=agent["ref"])


def trajectory_parts(agent_dir: Path) -> list[dict[str, Any]]:
    """Read `trajectory.json` and the `trajectory.cont-N.json` parts split by summarization, in
    order."""
    paths = [agent_dir / "trajectory.json"]
    paths += sorted(
        agent_dir.glob("trajectory.cont-*.json"),
        key=lambda path: int(path.name.removeprefix("trajectory.cont-").removesuffix(".json")),
    )
    return [json.loads(path.read_text()) for path in paths]


def fill_context(logs_dir: Path, context: AgentContext) -> None:
    """Fill tokens and cost from the totals in the continued record's last part, which holds the
    whole run's totals."""
    if not (logs_dir / "trajectory.json").is_file():
        return
    metrics = trajectory_parts(logs_dir)[-1].get("final_metrics") or {}
    context.n_input_tokens = metrics.get("total_prompt_tokens")
    context.n_output_tokens = metrics.get("total_completion_tokens")
    context.n_cache_tokens = metrics.get("total_cached_tokens")
    context.cost_usd = metrics.get("total_cost_usd")
