"""Harness modules, one file per harness; the contract is in `contract.py`.

No module is imported here, since terminus-2 pulls in the optional harbor extra.
"""

import importlib
from dataclasses import dataclass

from studio.fork.harnesses.contract import (
    AgentSetup,
    HarnessModule,
    HarnessModuleClass,
    HarnessRejected,
    InstalledHarness,
    OriginalRollout,
)


@dataclass(frozen=True)
class HarnessEntry:
    location: str
    # strict needs this; kept here to be known without importing the module.
    compares_results: bool


# From the original rollout's ATIF `agent.name` to its harness module.
MODULES = {
    # The record holds only terminal screens, so nothing to compare (`Terminus2Module.recorded`).
    "terminus-2": HarnessEntry(
        "studio.fork.harnesses.terminus_2:Terminus2Module", compares_results=False
    ),
    "mini-swe-agent": HarnessEntry(
        "studio.fork.harnesses.mini_swe_agent:MiniSweAgentModule", compares_results=True
    ),
}


def harness_entry(name: str) -> HarnessEntry:
    entry = MODULES.get(name)
    if entry is None:
        raise HarnessRejected(f"하네스 {name!r} 를 이어 가는 모듈이 아직 없다")
    return entry


def module_class(name: str) -> HarnessModuleClass:
    module, _, attribute = harness_entry(name).location.partition(":")
    return getattr(importlib.import_module(module), attribute)


__all__ = [
    "MODULES",
    "AgentSetup",
    "HarnessEntry",
    "HarnessModule",
    "HarnessModuleClass",
    "HarnessRejected",
    "InstalledHarness",
    "OriginalRollout",
    "harness_entry",
    "module_class",
]
