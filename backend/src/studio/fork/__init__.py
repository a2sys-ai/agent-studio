"""Fork engine: branch a recorded agent run at one step and run it again.

The part independent of harness and backend: `load_trajectory`, `plan_fork` and `replay`. What
differs per harness belongs to the harness modules.
"""

from studio.fork.plan import ForkPlan, ForkPlanError, ReplayCall, plan_fork
from studio.fork.record import ForkFailure, ForkRecord
from studio.fork.replay import (
    Bash,
    ExecutingTools,
    Mismatch,
    Outcome,
    Primitive,
    PrimitiveTools,
    ReplayReport,
    StrReplace,
    ToolMap,
    WriteFile,
    replay,
    run_call,
)
from studio.fork.spec import (
    AgentRef,
    AgentSetup,
    AppendUserMessage,
    EditToolCall,
    EditToolResult,
    ForkPoint,
    ForkSpec,
    ForkSpecError,
    Overrides,
)
from studio.fork.trajectory import (
    Step,
    StepRef,
    ToolCall,
    ToolResult,
    TrajectoryError,
    load_trajectory,
)

__all__ = [
    "AgentRef",
    "AgentSetup",
    "AppendUserMessage",
    "Bash",
    "EditToolCall",
    "EditToolResult",
    "ExecutingTools",
    "ForkFailure",
    "ForkPlan",
    "ForkPlanError",
    "ForkPoint",
    "ForkRecord",
    "ForkSpec",
    "ForkSpecError",
    "Mismatch",
    "Outcome",
    "Overrides",
    "Primitive",
    "PrimitiveTools",
    "ReplayCall",
    "ReplayReport",
    "Step",
    "StepRef",
    "StrReplace",
    "ToolCall",
    "ToolMap",
    "ToolResult",
    "TrajectoryError",
    "WriteFile",
    "load_trajectory",
    "plan_fork",
    "replay",
    "run_call",
]
