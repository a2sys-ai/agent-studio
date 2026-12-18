"""Fork spec: which rollout to keep up to which step, what to edit, and which model and harness
version to continue with.

A rollout is one run of one harness with one model in one environment; the spec knows nothing of
benchmark trials. The fork agent on harbor and the runner without it read the same JSON.

- Point `step_id`: the last step kept (inclusive). Every edit applies to this step.
- With empty `edits`, steps up to this one are kept and the model produces the next step anew.
- `replay.strict`: when false, mismatches are recorded and replay goes on; when true, it stops
  at the first mismatch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from studio.fork.trajectory import StepRef

EDIT_TOOL_RESULT = "edit_tool_result"
EDIT_TOOL_CALL = "edit_tool_call"
APPEND_USER_MESSAGE = "append_user_message"
# Override names used in the edit kind (`ForkSpec.edit_kind`).
OVERRIDE_MODEL = "override_model"
OVERRIDE_AGENT = "override_agent"


class ForkSpecError(ValueError):
    """The fork spec breaks a rule."""


@dataclass(frozen=True)
class ForkPoint:
    rollout_id: str
    part: int
    step_id: int

    @property
    def ref(self) -> StepRef:
        return StepRef(part=self.part, step_id=self.step_id)


@dataclass(frozen=True)
class EditToolResult:
    """Edit a tool result; the new result only enters the conversation and is not run.

    `tool_call_id` None edits a step-level result not tied to a known call (a terminus-2 step
    that leaves one screen for several commands).
    """

    tool_call_id: str | None
    replacement: str


@dataclass(frozen=True)
class EditToolCall:
    """Edit a tool call; the step's calls run anew as edited and their results become the
    observation.

    A None `replacement` removes the call; a `tool_call_id` not in the step adds a new call.
    Field names follow ATIF `ToolCall`.
    """

    tool_call_id: str
    function_name: str | None
    arguments: dict[str, Any] | None

    @property
    def removes(self) -> bool:
        return self.function_name is None


@dataclass(frozen=True)
class AppendUserMessage:
    """Append a user message after the step."""

    content: str


Edit = EditToolResult | EditToolCall | AppendUserMessage


@dataclass(frozen=True)
class AgentRef:
    """Harness version, shaped like the `agent` layer of the start environment record.

    Kinds are `commit`, `package` and `runner_image`.
    """

    kind: str
    ref: str


@dataclass(frozen=True)
class AgentSetup:
    """How the harness was started in a rollout, for the original and the fork record alike."""

    # Harness name: ATIF `agent.name`, used to pick the harness module.
    name: str
    version: str | None
    # From the backend's start environment record; None if unrecorded.
    ref: AgentRef | None
    model: str
    # Arguments given to the harness; a continuation starts with the same ones.
    kwargs: dict[str, Any]
    # For harbor, the adapter's import path; read when the backend installs the harness.
    adapter: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentSetup:
        ref = data.get("ref")
        return cls(
            name=data["name"],
            version=data.get("version"),
            ref=AgentRef(kind=ref["kind"], ref=ref["ref"]) if ref else None,
            model=data["model"],
            kwargs=dict(data.get("kwargs") or {}),
            adapter=data.get("adapter"),
        )

    def to_dict(self) -> dict[str, Any]:
        ref = self.ref
        return {
            "name": self.name,
            "version": self.version,
            "ref": {"kind": ref.kind, "ref": ref.ref} if ref else None,
            "model": self.model,
            "kwargs": self.kwargs,
            "adapter": self.adapter,
        }


@dataclass(frozen=True)
class Overrides:
    """What to continue with differently from the original rollout; None keeps the original."""

    model: str | None = None
    agent: AgentRef | None = None


@dataclass(frozen=True)
class ForkSpec:
    forked_from: ForkPoint
    edits: tuple[Edit, ...] = ()
    overrides: Overrides = field(default_factory=Overrides)
    strict: bool = False

    def __post_init__(self) -> None:
        _check(self.edits)

    @property
    def edit_kind(self) -> str:
        """Edit kind, the name results are grouped by when counted per kind.

        The edits' `type`s and overrides (model, harness version), sorted and joined with `+`;
        `none` when nothing changed. E.g. `append_user_message+edit_tool_call`, `override_model`.
        """
        kinds = {_edit_dict(edit)["type"] for edit in self.edits}
        if self.overrides.model is not None:
            kinds.add(OVERRIDE_MODEL)
        if self.overrides.agent is not None:
            kinds.add(OVERRIDE_AGENT)
        return "+".join(sorted(kinds)) or "none"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ForkSpec:
        try:
            point = data["forked_from"]
            overrides = data.get("overrides") or {}
            agent = overrides.get("agent")
            return cls(
                forked_from=ForkPoint(
                    rollout_id=point["rollout_id"],
                    part=int(point["part"]),
                    step_id=int(point["step_id"]),
                ),
                edits=tuple(_edit(edit) for edit in data.get("edits") or ()),
                overrides=Overrides(
                    model=overrides.get("model"),
                    agent=AgentRef(kind=agent["kind"], ref=agent["ref"]) if agent else None,
                ),
                strict=bool((data.get("replay") or {}).get("strict", False)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ForkSpecError):
                raise
            raise ForkSpecError(f"fork 명세의 모양이 다르다: {exc!r}") from exc

    def to_dict(self) -> dict[str, Any]:
        point = self.forked_from
        agent = self.overrides.agent
        return {
            "forked_from": {
                "rollout_id": point.rollout_id,
                "part": point.part,
                "step_id": point.step_id,
            },
            "edits": [_edit_dict(edit) for edit in self.edits],
            "overrides": {
                "model": self.overrides.model,
                "agent": {"kind": agent.kind, "ref": agent.ref} if agent else None,
            },
            "replay": {"strict": self.strict},
        }


def _edit(data: dict[str, Any]) -> Edit:
    kind = data["type"]
    if kind == EDIT_TOOL_RESULT:
        return EditToolResult(
            tool_call_id=data.get("tool_call_id"), replacement=data["replacement"]
        )
    if kind == EDIT_TOOL_CALL:
        replacement = data.get("replacement")
        return EditToolCall(
            tool_call_id=data["tool_call_id"],
            function_name=replacement["function_name"] if replacement else None,
            arguments=(replacement.get("arguments") or {}) if replacement else None,
        )
    if kind == APPEND_USER_MESSAGE:
        return AppendUserMessage(content=data["content"])
    raise ForkSpecError(f"모르는 바꾸기 종류: {kind!r}")


def _edit_dict(edit: Edit) -> dict[str, Any]:
    if isinstance(edit, EditToolResult):
        return {
            "type": EDIT_TOOL_RESULT,
            "tool_call_id": edit.tool_call_id,
            "replacement": edit.replacement,
        }
    if isinstance(edit, EditToolCall):
        replacement = (
            None
            if edit.removes
            else {"function_name": edit.function_name, "arguments": edit.arguments}
        )
        return {
            "type": EDIT_TOOL_CALL,
            "tool_call_id": edit.tool_call_id,
            "replacement": replacement,
        }
    return {"type": APPEND_USER_MESSAGE, "content": edit.content}


def _check(edits: tuple[Edit, ...]) -> None:
    """Check that edits do not conflict; checks against the fork-point step are in `plan_fork`.

    - At most one appended user message.
    - No call edit together with a result edit: editing calls reruns all of the step's calls,
      so there is no recorded result left for a result edit to point to.
    - No call edited twice.
    """
    if sum(isinstance(edit, AppendUserMessage) for edit in edits) > 1:
        raise ForkSpecError("사용자 메시지 더하기는 하나만 둘 수 있다")
    kinds = {type(edit) for edit in edits}
    if EditToolCall in kinds and EditToolResult in kinds:
        raise ForkSpecError("호출 바꾸기와 결과 바꾸기를 함께 둘 수 없다")
    targets = [edit.tool_call_id for edit in edits if not isinstance(edit, AppendUserMessage)]
    if len(targets) != len(set(targets)):
        raise ForkSpecError("같은 호출을 두 번 바꿀 수 없다")
