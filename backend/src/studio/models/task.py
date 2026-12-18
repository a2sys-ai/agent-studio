from typing import Literal

from pydantic import BaseModel


class TaskDefinition(BaseModel):
    """One task definition: what the agent was asked, not run output.

    Read from the dataset repo the harbor registry points to. Package datasets read it from the
    package registry's task version row and the task archive that row points to.
    """

    # The registry entry actually chosen. It can differ from the version the run recorded, so the
    # screen shows both in its source line.
    dataset: str
    version: str
    name: str
    # Source of the content shown; the screen builds a GitHub link from these three. Package tasks
    # have no git coordinates, so all three are empty strings.
    git_url: str
    git_commit_id: str
    path: str
    # The problem statement the agent actually received. Every dataset has one.
    instruction: str
    # From `tests/config.json` in swebench-style datasets and DeepSWE. Empty without that file.
    fail_to_pass: list[str] | None
    pass_to_pass: list[str] | None
    # A gold diff for swebench and DeepSWE, otherwise the raw `solution/` script. The screen needs
    # to know which to decide whether to highlight it as a diff.
    solution: str | None
    solution_format: Literal["diff", "script"] | None
    # Raw task.toml, shown as is under the task detail's Environment section. Empty if unreadable.
    task_toml: str | None
