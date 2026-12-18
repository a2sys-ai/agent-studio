"""Harness module contract. The fork engine (`studio.fork`) does the harness-independent
work, and modules implementing this contract do what differs per harness.

One module object handles one fork. The module class builds the object from the original
rollout record (`OriginalRollout`) and the directory for the continued record
(`HarnessModuleClass`), and the object is used in this order:

1. `check(plan, target)`: whether this harness can continue this fork. Raises `HarnessRejected`
   with the reason when the harness version does not fit or the conversation at the fork point
   cannot be restored. Called before the environment is created.
2. `install(environment, target, installed=...)`: install and start what the harness needs. Modules
   install public packages and backend code themselves (`installed_by_base` false). Harnesses
   from a user repository commit are installed by the backend like a regular run, since the
   credentials live there; it passes `InstalledHarness` and the module appends its arguments.
3. The engine's `replay(plan, environment, module.tools)` rebuilds the environment at the fork
   point. `tools` is used after install, which creates the harness's tool state.
4. `resume(environment, plan, instruction, model)`: feed the conversation up to the fork point to
   the harness and start it again, running an edited call first. The continued record is written
   as ATIF (`trajectory.json`, plus `trajectory.cont-N.json` per summarization), steps up to the
   point marked `is_copied_context` and the last part's `final_metrics` holding run totals.
   Returns what becomes `OriginalRollout.metadata` when forked again; sets `conversation`.

Modules know nothing about backends and read only `OriginalRollout`, which each backend fills in.

`target` is the harness version to continue with (`overrides.agent` in the fork spec), None for
the original. `model` is the model to continue with, None for the original; harnesses the
backend installs get their model from the install and ignore `resume`'s `model`.
`instruction` is the task instruction, which harnesses reuse when they shrink the context.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from studio.fork.environment import Environment
from studio.fork.plan import ForkPlan
from studio.fork.record import Conversation
from studio.fork.replay import ToolMap
from studio.fork.spec import AgentRef, AgentSetup


@dataclass(frozen=True)
class OriginalRollout:
    """The original rollout record harness modules read, in a backend-independent shape."""

    # ATIF parts, in the order summarizations split them.
    trajectory: tuple[dict[str, Any], ...]
    agent: AgentSetup
    # What the harness left at the end (terminus-2's raw conversation, `all_messages`).
    metadata: dict[str, Any]
    # Directory with the harness's own raw files (its session files).
    files: Path


@dataclass(frozen=True)
class InstalledHarness:
    """A harness the backend installed the same way as for a regular run.

    The module invokes `command` with its arguments appended.
    """

    command: str


class HarnessRejected(Exception):
    """This harness cannot continue this fork; the message gives the reason."""


class HarnessModule(Protocol):
    # Harness name: the original rollout's ATIF `agent.name` and the key in `MODULES`.
    name: str
    # How the conversation up to the fork point was restored; set by `resume`, None before.
    conversation: Conversation | None
    installed_by_base: bool

    @property
    def tools(self) -> ToolMap: ...

    def check(self, plan: ForkPlan, target: AgentRef | None) -> None: ...

    async def install(
        self,
        environment: Environment,
        target: AgentRef | None,
        *,
        installed: InstalledHarness | None = None,
    ) -> None: ...

    async def resume(
        self, environment: Environment, plan: ForkPlan, instruction: str, model: str | None
    ) -> dict[str, Any]: ...


class HarnessModuleClass(Protocol):
    def __call__(self, original: OriginalRollout, logs_dir: Path) -> HarnessModule: ...
