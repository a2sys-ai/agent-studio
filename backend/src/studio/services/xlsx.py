"""Write a table shown on a screen as an .xlsx file.

Nothing here knows about Runs. A caller builds a `Table` with the column names and rows of each
screen table it exports, and `workbook` turns them into the bytes of a workbook with one sheet
per table.

Numbers go in as Excel number cells so that sums and sorting work in Excel. The unit the screen
writes next to a number (`$`, `m`, `%`) is the cell's number format, not part of the value.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Number formats for the units the screens write.
USD = '"$"0.00'
PERCENT = "0%"
PERCENT_1 = "0.0%"
INTEGER = "0"
DECIMAL_1 = "0.0"
DECIMAL_2 = "0.00"
MINUTES = '0"m"'
USD_3 = '"$"0.000'
# Like the screens' `12.3k` and `1.23M`, and a whole number below a thousand.
KILO = '[>=1000000]0.00,,"M";[>=1000]0.0,"k";0'
THOUSANDS = '0.0,"k"'
# Percentage points, like `2.5%p` for 0.025.
POINTS = '0.0%"p"'
# Month, day and time to the minute, like the screens' `MM/DD HH:MM` stamps.
STAMP = "mm/dd hh:mm"

# Characters XML 1.0 has no place for. A name sent through the API can hold them, and a cell
# with one makes the file unreadable.
_XML_FORBIDDEN = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

# Excel refuses these characters in a sheet title and cuts it at 31 characters.
_TITLE_FORBIDDEN = str.maketrans(dict.fromkeys("[]:*?/\\", " "))
_TITLE_LIMIT = 31


@dataclass(frozen=True)
class Formatted:
    """A number or a time written with an Excel number format. A missing value stays empty."""

    value: float | int | datetime | None
    number_format: str


def signed(number_format: str) -> str:
    """`number_format` with the sign the screens write before a difference: `+`, `-` or `±`."""
    return f'"+"{number_format};"-"{number_format};"±"{number_format}'


def suffixed(text: str, number_format: str = INTEGER) -> str:
    """A number format that writes `text` after a number, like `3/10` for 3 of 10."""
    return number_format + _literal(text)


def prefixed(text: str) -> str:
    """A number format that writes `text` before an integer, like `#1`."""
    return _literal(text) + INTEGER


def _literal(text: str) -> str:
    return '"' + text.replace('"', "") + '"'


# A text cell, a formatted number or time, or an empty cell.
Cell = str | Formatted | None


@dataclass(frozen=True)
class Table:
    """One sheet: its title, the column names in screen order and the rows in screen order."""

    title: str
    columns: Sequence[str]
    rows: Sequence[Sequence[Cell]]


def workbook(tables: Sequence[Table]) -> bytes:
    """The tables as the bytes of an .xlsx file, one sheet per table in the given order."""
    # Check before writing: a write-only sheet left half written keeps its file open.
    for table in tables:
        for row in table.rows:
            if len(row) != len(table.columns):
                raise ValueError(
                    f"{table.title}: row has {len(row)} cells for {len(table.columns)} columns"
                )
    book = Workbook(write_only=True)
    for table in tables:
        sheet = book.create_sheet(_sheet_title(table.title))
        sheet.append([_cell(sheet, name) for name in table.columns])
        for row in table.rows:
            sheet.append([_cell(sheet, value) for value in row])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _cell(sheet, value: Cell) -> object:
    if value is None:
        return None
    if isinstance(value, str):
        cell = WriteOnlyCell(sheet, value=_XML_FORBIDDEN.sub("", value))
        # openpyxl writes a string that starts with `=` as a formula. A task named `=1+1` must
        # stay its name, not become 2.
        cell.data_type = "s"
        return cell
    cell = WriteOnlyCell(sheet, value=value.value)
    cell.number_format = value.number_format
    return cell


def _sheet_title(title: str) -> str:
    return title.translate(_TITLE_FORBIDDEN)[:_TITLE_LIMIT] or "Sheet"
