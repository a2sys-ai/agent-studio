"""Fork record, written by the runner as `fork.json` next to the forked rollout's record.

Mismatched output is stored as a hash only, since it can contain task files.

Failure kinds: `infra`, `spec`, `replay` (strict stop), `harness` and `verifier`. `infra` is kept
apart so it is not counted as a score of 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from studio.fork.replay import Mismatch, Outcome, ReplayReport, output_sha256
from studio.fork.spec import AgentSetup, ForkSpec

FailureKind = Literal["infra", "spec", "replay", "harness", "verifier"]
ConversationSource = Literal["recorded", "rebuilt"]


@dataclass(frozen=True)
class Conversation:
    """How the conversation up to the fork point was restored in the harness.

    `recorded` is the harness's own raw record; `rebuilt`, reconstructed from ATIF, may differ
    from what the model saw. `reason` says why the raw record could not be used.
    """

    source: ConversationSource
    reason: str | None = None


@dataclass(frozen=True)
class ForkFailure:
    kind: FailureKind
    message: str


@dataclass(frozen=True)
class ForkRecord:
    spec: ForkSpec
    replay: ReplayReport | None
    error: ForkFailure | None
    # Forking this rollout again reads this, since its backend config is the fork runner's. None
    # if it stopped before the setup was decided.
    harness: AgentSetup | None = None
    # None if it stopped before the harness was started.
    conversation: Conversation | None = None

    @classmethod
    def after_replay(
        cls, spec: ForkSpec, report: ReplayReport, harness: AgentSetup | None = None
    ) -> ForkRecord:
        """Build a record from a replay result, with its failure kind if replay failed."""
        error = None
        if report.status == "failed":
            error = ForkFailure("infra" if report.infra else "replay", report.error or "")
        return cls(spec=spec, replay=report, error=error, harness=harness)

    def to_dict(self) -> dict[str, Any]:
        # strict comes from the spec, so it is kept even when replay never started.
        replay: dict[str, Any] = {"strict": self.spec.strict}
        if self.replay is not None:
            replay |= {
                "status": self.replay.status,
                "replayed_calls": self.replay.replayed_calls,
                "mismatches": [_mismatch(m) for m in self.replay.mismatches],
            }
        error = {"kind": self.error.kind, "message": self.error.message} if self.error else None
        harness = self.harness.to_dict() if self.harness else None
        conversation = (
            {"source": self.conversation.source, "reason": self.conversation.reason}
            if self.conversation
            else None
        )
        return {
            **self.spec.to_dict(),
            "replay": replay,
            "error": error,
            "harness": harness,
            "conversation": conversation,
        }

    @staticmethod
    def harness_of(data: dict[str, Any]) -> AgentSetup | None:
        """Read the harness setup from a record written by `to_dict`."""
        harness = data.get("harness")
        return AgentSetup.from_dict(harness) if harness else None


def _mismatch(mismatch: Mismatch) -> dict[str, Any]:
    return {
        "part": mismatch.ref.part,
        "step_id": mismatch.ref.step_id,
        "tool_call_id": mismatch.tool_call_id,
        "expected": _outcome(mismatch.expected),
        "actual": _outcome(mismatch.actual),
    }


def _outcome(outcome: Outcome) -> dict[str, Any]:
    return {
        "exit_code": outcome.exit_code,
        "output_sha256": None if outcome.output is None else output_sha256(outcome.output),
        "timed_out": outcome.timed_out,
    }
