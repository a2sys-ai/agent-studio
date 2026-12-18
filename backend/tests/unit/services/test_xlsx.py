from datetime import datetime
from io import BytesIO

import pytest
from openpyxl import load_workbook

from studio.services.xlsx import (
    MINUTES,
    PERCENT,
    POINTS,
    STAMP,
    USD,
    Formatted,
    Table,
    prefixed,
    signed,
    suffixed,
    workbook,
)


def sheet_of(content: bytes):
    return load_workbook(BytesIO(content)).active


def test_a_table_becomes_one_sheet_with_the_columns_first_and_the_rows_in_order():
    table = Table(title="Repeats", columns=["#", "Status"], rows=[["a", "b"], ["c", None]])

    sheet = sheet_of(workbook([table]))

    assert sheet.title == "Repeats"
    assert [[cell.value for cell in row] for row in sheet.iter_rows()] == [
        ["#", "Status"],
        ["a", "b"],
        ["c", None],
    ]


def test_numbers_are_number_cells_that_carry_the_unit_in_their_format():
    started = datetime(2026, 11, 1, 10, 0)
    table = Table(
        title="T",
        columns=["Cost", "Duration", "Success", "Score", "#", "Started"],
        rows=[
            [
                Formatted(1.5, USD),
                Formatted(30, MINUTES),
                Formatted(0.67, PERCENT),
                Formatted(2, suffixed("/3")),
                Formatted(1, prefixed("#")),
                Formatted(started, STAMP),
            ]
        ],
    )

    sheet = sheet_of(workbook([table]))
    cost, duration, success, score, number, stamp = next(sheet.iter_rows(min_row=2))

    assert [cell.data_type for cell in (cost, duration, success, score, number)] == ["n"] * 5
    assert (cost.value, cost.number_format) == (1.5, '"$"0.00')
    assert (duration.value, duration.number_format) == (30, '0"m"')
    assert (success.value, success.number_format) == (0.67, "0%")
    assert (score.value, score.number_format) == (2, '0"/3"')
    assert (number.value, number.number_format) == (1, '"#"0')
    assert (stamp.value, stamp.number_format) == (started, "mm/dd hh:mm")


def test_text_that_looks_like_a_formula_stays_text():
    table = Table(title="T", columns=["=Task"], rows=[["=1+1"], ["@SUM(A1)"]])

    sheet = sheet_of(workbook([table]))

    assert [(cell.value, cell.data_type) for cell in sheet["A"]] == [
        ("=Task", "s"),
        ("=1+1", "s"),
        ("@SUM(A1)", "s"),
    ]


def test_a_missing_number_is_an_empty_cell():
    table = Table(title="T", columns=["Cost"], rows=[[Formatted(None, USD)]])

    sheet = sheet_of(workbook([table]))

    assert sheet["A2"].value is None


def test_a_sheet_title_drops_the_characters_excel_refuses_and_keeps_31_characters():
    table = Table(title="Problems × repeats [a/b]: " + "x" * 40, columns=["A"], rows=[])

    assert sheet_of(workbook([table])).title == "Problems × repeats  a b   xxxxx"


def test_a_row_with_a_different_number_of_cells_from_the_columns_is_refused():
    with pytest.raises(ValueError, match="T: row has 1 cells for 2 columns"):
        workbook([Table(title="T", columns=["A", "B"], rows=[["a"]])])


def test_each_table_is_a_sheet_in_the_given_order():
    content = workbook(
        [
            Table(title="Problems × repeats", columns=["Task"], rows=[["fix-git"]]),
            Table(title="Repeats", columns=["#"], rows=[[Formatted(1, prefixed("#"))]]),
        ]
    )

    problems, repeats = load_workbook(BytesIO(content)).worksheets
    assert (problems.title, problems["A2"].value) == ("Problems × repeats", "fix-git")
    assert (repeats.title, repeats["A2"].value) == ("Repeats", 1)


def test_a_signed_format_writes_plus_minus_and_plus_minus_for_zero():
    assert signed(POINTS) == '"+"0.0%"p";"-"0.0%"p";"±"0.0%"p"'


def test_characters_xml_has_no_place_for_are_dropped_from_text_cells():
    names = ["A\u0001B", "A\ufffeB", "A\uffffB", "A\ud800B", "A\U0001f600B"]
    table = Table(title="T", columns=["Run"], rows=[[name] for name in names])

    sheet = sheet_of(workbook([table]))

    assert [sheet[f"A{row}"].value for row in range(2, 7)] == ["AB"] * 4 + ["A\U0001f600B"]
