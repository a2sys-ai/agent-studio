from io import BytesIO
from uuid import uuid4

from openpyxl import load_workbook

from studio.models.compare import (
    CompareResult,
    Contrast,
    GroupSummary,
    MetricDelta,
    MetricValue,
    TaskCell,
    TaskMetric,
    TaskRow,
    TrialMetricValue,
)
from studio.models.scoring import ScoreConfig
from studio.services.compare_tables import COLUMNS, TASK_METRICS, summary_table, task_tables
from studio.services.xlsx import workbook

# The Summary table's header on the screen (`SummaryTable.tsx`), without the checkbox and menu.
SCREEN_HEADER = [
    "Run",
    "Success",
    "Cost / task",
    "Input tok",
    "Output tok",
    "Cache hit",
    "Tool / task",
    "LLM / task",
    "Input / call",
]
PT = ScoreConfig(metric="mean", reward_min=0, reward_max=1, pass_threshold=1, bar_max=1, unit="pt")


def delta(value: float | None) -> MetricDelta:
    return MetricDelta(value=value, tasks=1)


def contrast(success: float, metric: float) -> Contrast:
    return Contrast(
        axes={},
        success_delta=delta(success),
        trial_metrics={name: delta(metric) for name, _ in COLUMNS},
    )


def group(
    name: str,
    rate: float | None,
    contrasts: list[Contrast | None],
    *,
    metric: float | None = 10.0,
    observed: int = 1,
    withheld: list | None = None,
) -> GroupSummary:
    return GroupSummary(
        name=name,
        run_ids=[uuid4()],
        in_progress=[],
        fetch_failed=[],
        withheld=withheld or [],
        success_rate=MetricValue(value=rate, observed=1, planned=1),
        trial_metrics=[
            TrialMetricValue(
                metric=name_, value=MetricValue(value=metric, observed=observed, planned=1)
            )
            for name_, _ in COLUMNS
        ],
        success_std=None,
        runs=[],
        contrasts=contrasts,
    )


def result(*groups: GroupSummary) -> CompareResult:
    return CompareResult(
        comparable=True,
        reason=None,
        tasks_in_scope=1,
        excluded_tasks=[],
        groups=list(groups),
        tasks=[],
        conditions=[],
        resamples=0,
        seed=0,
    )


def three_groups() -> CompareResult:
    # Group i's contrast against group j holds 0.1 * (i - j) for success and i - j for metrics.
    return result(
        *(
            group(
                name,
                0.5 + 0.1 * i,
                [None if i == j else contrast(0.1 * (i - j), i - j) for j in range(3)],
            )
            for i, name in enumerate(["base", "second", "third"])
        )
    )


def sheet_rows(content: bytes):
    return [list(row) for row in load_workbook(BytesIO(content)).active.iter_rows()]


def test_the_columns_are_the_screen_header_with_a_difference_after_each_value():
    columns = summary_table(three_groups(), 0, None).columns

    assert columns[::2] == ["Run", "Success Δ"] + [f"{label} Δ" for _, label in COLUMNS]
    assert [columns[0]] + columns[1::2] == SCREEN_HEADER
    assert columns[1:3] == ["Success", "Success Δ"]


def test_a_continuous_score_compare_calls_the_success_column_score():
    columns = summary_table(three_groups(), 0, PT).columns

    assert columns[1:3] == ["Score", "Score Δ"]


def test_rows_follow_the_groups_and_differences_are_against_the_baseline():
    table = summary_table(three_groups(), 1, None)

    assert [row[0] for row in table.rows] == ["base", "second", "third"]
    base, second, third = table.rows
    assert [base[2].value, second[2], third[2].value] == [-0.1, None, 0.1]
    assert [base[4].value, second[4], third[4].value] == [-1, None, 1]


def test_without_a_baseline_every_difference_is_empty():
    table = summary_table(three_groups(), None, None)

    assert all(row[index] is None for row in table.rows for index in range(2, 17, 2))


def test_values_and_differences_are_number_cells_with_the_screen_unit_as_their_format():
    rows = sheet_rows(workbook([summary_table(three_groups(), 0, None)]))
    second = rows[2]

    assert [cell.data_type for cell in second[1:]] == ["n"] * 16
    assert (second[1].value, second[1].number_format) == (0.6, "0%")
    assert second[2].number_format == '"+"0.0%"p";"-"0.0%"p";"±"0.0%"p"'
    assert second[3].number_format == '"$"0.000'
    assert second[5].number_format == '[>=1000000]0.00,,"M";[>=1000]0.0,"k";0'
    assert second[6].number_format == '"+"0.0,"k";"-"0.0,"k";"±"0.0,"k"'


def test_a_points_score_is_written_out_of_a_hundred_like_the_screen():
    base, second, _ = summary_table(three_groups(), 0, PT).rows

    assert (second[1].value, second[1].number_format) == (60, "0.0")
    assert (round(second[2].value, 6), second[2].number_format) == (10, '"+"0.0;"-"0.0;"±"0.0')


def test_a_withheld_group_has_its_name_and_the_screen_word_only():
    withheld = group("broken", None, [contrast(0.1, 1), None], withheld=["fetch_failed"])
    rows = summary_table(result(group("base", 0.5, [None, None]), withheld), 0, None).rows

    assert rows[1] == ["broken", "Withheld"] + [None] * 15


def test_llm_calls_of_runs_older_than_the_count_read_not_recorded():
    old = group("old", 0.5, [None, None], metric=None, observed=0)
    unknown = group("unknown", 0.5, [None, None], metric=None, observed=1)
    rows = summary_table(result(old, unknown), None, None).rows
    llm = SCREEN_HEADER.index("LLM / task") * 2 - 1

    assert [rows[0][llm], rows[1][llm]] == ["Not recorded", None]
    assert rows[0][3] is None


# `METRIC_LABEL` in TaskTab.tsx, the By task metric picker.
SCREEN_METRICS = [
    "Success / attempts",
    "Avg cost per task",
    "Input tokens",
    "Output tokens",
    "Cache hit rate",
    "Tool calls",
    "LLM calls",
]


def cell(resolved: int, planned: int, metric: float | None = 10.0) -> TaskCell:
    return TaskCell(
        planned=planned,
        resolved=resolved,
        exceptions=0,
        ungraded=0,
        not_run=0,
        success_rate=resolved / planned if planned else 0.0,
        metrics={name: TaskMetric(value=metric, observed=1) for name, _ in COLUMNS},
        trials=[],
        tool_names=[],
        tool_names_observed=0,
    )


def with_tasks(compared: CompareResult, *rows: TaskRow) -> CompareResult:
    in_scope = sum(row.in_scope for row in rows)
    return compared.model_copy(update={"tasks": list(rows), "tasks_in_scope": in_scope})


def two_tasks() -> CompareResult:
    return with_tasks(
        three_groups(),
        TaskRow(task="a", in_scope=True, cells=[cell(1, 2, 10), cell(2, 2, 12), None]),
        TaskRow(task="b", in_scope=True, cells=[cell(0, 2, 20), cell(1, 2, 15), cell(2, 2, 30)]),
        TaskRow(task="outside", in_scope=False, cells=[cell(1, 1), None, None]),
    )


def test_there_is_one_task_sheet_per_screen_metric_in_screen_order():
    tables = task_tables(two_tasks(), 0, None)

    assert [table.title.replace("\u2215", "/") for table in tables] == SCREEN_METRICS
    assert [table.title for table in task_tables(two_tasks(), 0, PT)][:2] == [
        "Score",
        "Avg cost per task",
    ]
    assert len(TASK_METRICS) == 7


def test_the_file_holds_the_summary_and_the_task_sheets_with_titles_excel_accepts():
    compared = two_tasks()
    content = workbook([summary_table(compared, 0, None), *task_tables(compared, 0, None)])

    titles = load_workbook(BytesIO(content)).sheetnames
    assert titles == ["Summary", "Success \u2215 attempts", *SCREEN_METRICS[1:]]


def test_each_task_sheet_has_a_row_per_task_in_scope_with_a_difference_after_each_group():
    compared = two_tasks()

    for table in task_tables(compared, 0, None):
        assert table.columns == ["Task", "base", "base Δ", "second", "second Δ", "third", "third Δ"]
        assert len(table.rows) == compared.tasks_in_scope
        assert [row[0] for row in table.rows] == ["a", "b"]


def test_success_is_solved_over_attempts_with_the_points_difference_against_the_baseline():
    success = task_tables(two_tasks(), 0, None)[0]
    a, b = success.rows

    assert [(c.value, c.number_format) for c in (a[1], a[3])] == [(1, '0"/2"'), (2, '0"/2"')]
    assert (a[2], a[4].value, a[5], a[6]) == (None, 0.5, None, None)
    assert [b[4].value, b[6].value] == [0.5, 1.0]
    assert b[4].number_format == '"+"0.0%"p";"-"0.0%"p";"±"0.0%"p"'


def test_a_metric_sheet_writes_the_value_and_its_difference_in_the_screen_units():
    cost = task_tables(two_tasks(), 1, None)[1]
    a, b = cost.rows

    assert (a[1].value, a[1].number_format) == (10, '"$"0.000')
    assert (a[2].value, a[3].value, a[4]) == (-2, 12, None)
    assert [b[2].value, b[6].value] == [5, 15]


def test_a_continuous_score_writes_each_task_score_like_the_screen():
    score = task_tables(two_tasks(), 0, PT)[0]

    assert (score.rows[0][1].value, score.rows[0][1].number_format) == (50, "0.0")
    assert (score.rows[0][4].value, score.rows[0][4].number_format) == (50, '"+"0.0;"-"0.0;"±"0.0')


def test_task_sheets_without_a_baseline_have_no_differences():
    for table in task_tables(two_tasks(), None, None):
        assert all(row[i] is None for row in table.rows for i in (2, 4, 6))


def test_a_withheld_group_reads_withheld_in_every_task_sheet():
    compared = two_tasks()
    compared.groups[2].withheld = ["fetch_failed"]

    for table in task_tables(compared, 0, None):
        assert [row[5:] for row in table.rows] == [["Withheld", None]] * 2


def test_a_missing_llm_count_reads_not_recorded_and_other_missing_values_stay_empty():
    compared = with_tasks(
        three_groups(),
        TaskRow(task="a", in_scope=True, cells=[cell(1, 1, None), cell(1, 1), cell(0, 0)]),
    )
    tables = {table.title: table for table in task_tables(compared, 1, None)}

    assert tables["LLM calls"].rows[0][1:3] == ["Not recorded", None]
    assert tables["Tool calls"].rows[0][1:3] == [None, None]
    # No attempts: the screen shows 0/0 and no difference.
    assert tables["Success \u2215 attempts"].rows[0][5].value == 0
    assert tables["Success \u2215 attempts"].rows[0][6] is None


def test_a_cost_difference_has_the_screen_digits_in_both_sheets():
    """`usd` in compare/labels.ts: two decimals from $1, else three significant digits."""
    costs = [0.001, 0.00125, 0.001004]
    compared = result(
        *(
            group(
                name, 0.5, [None if i == j else contrast(0, costs[i] - costs[j]) for j in range(3)]
            )
            for i, name in enumerate(["base", "second", "third"])
        )
    )
    compared = with_tasks(
        compared, TaskRow(task="a", in_scope=True, cells=[cell(1, 1, cost) for cost in costs])
    )
    book = load_workbook(
        BytesIO(workbook([summary_table(compared, 0, None), *task_tables(compared, 0, None)]))
    )
    summary, by_task = book["Summary"], book["Avg cost per task"]

    signed_usd = '"+""$"{0};"-""$"{0};"±""$"{0}'.format
    assert [summary["E3"].number_format, summary["E4"].number_format] == [
        signed_usd("0.######"),
        signed_usd("0.########"),
    ]
    assert [by_task["E2"].number_format, by_task["G2"].number_format] == [
        signed_usd("0.######"),
        signed_usd("0.########"),
    ]
    assert round(by_task["G2"].value, 9) == 0.000004


def test_a_cost_difference_that_is_not_a_number_still_exports():
    compared = with_tasks(
        three_groups(),
        TaskRow(task="a", in_scope=True, cells=[cell(1, 1, 0.001), cell(1, 1, float("nan")), None]),
    )

    cost = task_tables(compared, 0, None)[1]
    assert cost.rows[0][4].number_format == '"+""$"0.00;"-""$"0.00;"±""$"0.00'


def test_without_common_tasks_every_task_sheet_keeps_only_its_header():
    compared = with_tasks(
        three_groups(), TaskRow(task="only-base", in_scope=False, cells=[cell(1, 1), None, None])
    )
    content = workbook(task_tables(compared, 0, None))

    for sheet in load_workbook(BytesIO(content)).worksheets:
        assert sheet.max_row == 1
