"""The Compare tab's Summary table and By task tables, built for export the way the screen builds
them.

The screen draws the tables in the browser from a compare result
(`frontend/src/routes/experiments/compare/SummaryTable.tsx` and `TaskTab.tsx`). The export builds
the same columns here so that a call with a personal API token gets the same file as the button.
Change both together, or the screen and the file disagree.
"""

import math
from typing import Literal

from studio.models.compare import (
    CompareResult,
    Contrast,
    GroupSummary,
    MetricDelta,
    TaskCell,
    TaskRow,
    TrialMetric,
)
from studio.models.scoring import ScoreConfig
from studio.services.run_tables import formatted_score
from studio.services.xlsx import (
    DECIMAL_1,
    DECIMAL_2,
    INTEGER,
    KILO,
    PERCENT,
    POINTS,
    THOUSANDS,
    USD_3,
    Cell,
    Formatted,
    Table,
    signed,
    suffixed,
)

TITLE = "Summary"
TaskMetric = Literal[
    "success",
    "cost_usd",
    "tokens_input",
    "tokens_output",
    "cache_hit_rate",
    "tool_calls",
    "llm_calls",
]
# `COLUMNS` in SummaryTable.tsx, in screen order.
COLUMNS: list[tuple[TrialMetric, str]] = [
    ("cost_usd", "Cost / task"),
    ("tokens_input", "Input tok"),
    ("tokens_output", "Output tok"),
    ("cache_hit_rate", "Cache hit"),
    ("tool_calls", "Tool / task"),
    ("llm_calls", "LLM / task"),
    ("input_per_call", "Input / call"),
]
# `METRIC_TEXT` in compare/labels.ts: the value's format, then the difference's.
_METRIC_FORMAT: dict[TrialMetric, tuple[str, str]] = {
    "cost_usd": (USD_3, USD_3),
    "tokens_input": (KILO, THOUSANDS),
    "tokens_output": (KILO, THOUSANDS),
    "cache_hit_rate": (PERCENT, POINTS),
    "tool_calls": (DECIMAL_1, DECIMAL_1),
    "llm_calls": (DECIMAL_1, DECIMAL_1),
    "input_per_call": (KILO, THOUSANDS),
}
# `METRIC_LABEL` in TaskTab.tsx, in screen order. Excel refuses `/` in a sheet title, so the
# success sheet uses the look-alike division slash (U+2215).
TASK_METRICS: list[tuple[TaskMetric, str]] = [
    ("success", "Success \u2215 attempts"),
    ("cost_usd", "Avg cost per task"),
    ("tokens_input", "Input tokens"),
    ("tokens_output", "Output tokens"),
    ("cache_hit_rate", "Cache hit rate"),
    ("tool_calls", "Tool calls"),
    ("llm_calls", "LLM calls"),
]
# The screen's words for a group without totals and for a Run older than LLM call counts.
WITHHELD = "Withheld"
NOT_RECORDED = "Not recorded"
DELTA = " Δ"


def summary_table(
    result: CompareResult, baseline: int | None, scoring: ScoreConfig | None
) -> Table:
    """One row per compared group in request order. Each value column of the screen is followed by
    its difference against `baseline`, which the screen writes in the same cell.

    `scoring` is the compare's continuous scoring, None for pass rates (`continuousScoringOf`).
    """
    success = "Score" if scoring else "Success"
    columns = ["Run", success, success + DELTA]
    for _, label in COLUMNS:
        columns += [label, label + DELTA]
    return Table(
        title=TITLE,
        columns=columns,
        rows=[
            _row(group, index == baseline, _contrast(group, baseline), scoring)
            for index, group in enumerate(result.groups)
        ],
    )


def _contrast(group: GroupSummary, baseline: int | None) -> Contrast | None:
    return None if baseline is None else group.contrasts[baseline]


def _row(
    group: GroupSummary, is_base: bool, contrast: Contrast | None, scoring: ScoreConfig | None
) -> list[Cell]:
    if group.withheld:
        # `SuccessCell` and `MetricCell` show no values or differences for a withheld group.
        return [group.name, WITHHELD, None] + [None] * (2 * len(COLUMNS))
    rate = group.success_rate.value
    if rate is None:
        value: Cell = None
    elif scoring:
        value = formatted_score(scoring, rate)
    else:
        value = Formatted(rate, PERCENT)
    row: list[Cell] = [
        group.name,
        value,
        None
        if is_base or contrast is None
        else _success_delta(contrast.success_delta.value, scoring),
    ]
    metrics = {item.metric: item.value for item in group.trial_metrics}
    for metric, _ in COLUMNS:
        value_format = _METRIC_FORMAT[metric][0]
        measured = metrics.get(metric)
        if measured is None or measured.value is None:
            # `MetricCell` names Runs that ended before LLM calls were counted.
            known = metric == "llm_calls" and measured is not None and measured.observed == 0
            row += [NOT_RECORDED if known else None, None]
            continue
        delta = None if is_base or contrast is None else contrast.trial_metrics.get(metric)
        row += [Formatted(measured.value, value_format), _delta(delta, metric)]
    return row


def _delta(delta: MetricDelta | None, metric: TrialMetric) -> Cell:
    if delta is None or delta.value is None:
        return None
    return _metric_delta(delta.value, metric)


def _metric_delta(value: float, metric: TrialMetric) -> Formatted:
    if metric != "cost_usd":
        return Formatted(value, signed(_METRIC_FORMAT[metric][1]))
    # `usd` in compare/labels.ts: two decimals from $1, else three significant digits.
    size = abs(value)
    if size >= 1 or not math.isfinite(size):
        digits = "0.00"
    elif size == 0:
        digits = "0"
    else:
        digits = "0." + "#" * (2 - math.floor(math.log10(size)))
    return Formatted(value, signed('"$"' + digits))


def _success_delta(delta: float | None, scoring: ScoreConfig | None) -> Cell:
    """`formatScoreAmount` in routes/runs/scoring.ts; pass rates use percentage points."""
    if delta is None:
        return None
    if scoring is None or scoring.unit == "pct":
        return Formatted(delta, signed(POINTS))
    if scoring.unit == "pt":
        return Formatted(delta * 100, signed(DECIMAL_1))
    if scoring.unit == "x":
        return Formatted(delta, signed(DECIMAL_2 + '"×"'))
    return Formatted(delta, signed(DECIMAL_2))


def task_tables(
    result: CompareResult, baseline: int | None, scoring: ScoreConfig | None
) -> list[Table]:
    """One sheet per By task metric. Rows are every in-scope task in result order, whatever task
    filter the screen has; each group's value is followed by its difference against `baseline`."""
    columns = ["Task"]
    for group in result.groups:
        columns += [group.name, group.name + DELTA]
    rows = [row for row in result.tasks if row.in_scope]
    withheld = [bool(group.withheld) for group in result.groups]
    return [
        Table(
            title="Score" if metric == "success" and scoring else label,
            columns=columns,
            rows=[_task_row(row, metric, withheld, baseline, scoring) for row in rows],
        )
        for metric, label in TASK_METRICS
    ]


def _task_row(
    row: TaskRow,
    metric: TaskMetric,
    withheld: list[bool],
    baseline: int | None,
    scoring: ScoreConfig | None,
) -> list[Cell]:
    out: list[Cell] = [row.task]
    for index, cell in enumerate(row.cells):
        if withheld[index]:
            out += [WITHHELD, None]
            continue
        # `compareView` in api/queries/insights.ts: no difference for the baseline itself.
        base = None if baseline is None or index == baseline else row.cells[baseline]
        if metric == "success":
            out += _task_success(cell, base, scoring)
        else:
            out += _task_metric(cell, base, metric)
    return out


def _task_success(
    cell: TaskCell | None, base: TaskCell | None, scoring: ScoreConfig | None
) -> list[Cell]:
    """`SuccessTag` and `PointsDelta` in TaskTab.tsx."""
    if cell is None:
        return [None, None]
    if scoring:
        value: Cell = formatted_score(scoring, cell.success_rate) if cell.planned else None
    else:
        points = cell.success_rate * cell.planned
        whole = abs(points - round(points)) < 1e-9
        value = Formatted(
            round(points) if whole else points,
            suffixed(f"/{cell.planned}", INTEGER if whole else DECIMAL_2),
        )
    # A cell with no attempts has no rate, so it gets no difference.
    if base is None or not cell.planned or not base.planned:
        return [value, None]
    return [value, _success_delta(cell.success_rate - base.success_rate, scoring)]


def _task_metric(cell: TaskCell | None, base: TaskCell | None, metric: TrialMetric) -> list[Cell]:
    """`TaskValue` in TaskTab.tsx for a metric other than success."""
    if cell is None:
        return [None, None]
    measured = cell.metrics.get(metric)
    if measured is None or measured.value is None:
        return [NOT_RECORDED if metric == "llm_calls" else None, None]
    value_format = _METRIC_FORMAT[metric][0]
    base_value = None if base is None else base.metrics.get(metric)
    if base_value is None or base_value.value is None:
        return [Formatted(measured.value, value_format), None]
    return [
        Formatted(measured.value, value_format),
        _metric_delta(measured.value - base_value.value, metric),
    ]
