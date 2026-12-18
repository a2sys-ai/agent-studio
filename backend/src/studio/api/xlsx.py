"""The HTTP response for tables exported as .xlsx (`services/xlsx.py`)."""

import asyncio
from collections.abc import Sequence
from urllib.parse import quote

from fastapi import Response

from studio.services.xlsx import MEDIA_TYPE, Table, workbook


class XlsxResponse(Response):
    """Gives the route's schema the spreadsheet media type. Without it the generated client
    reads the response as application/json."""

    media_type = MEDIA_TYPE


async def xlsx_response(tables: Sequence[Table], filename: str) -> XlsxResponse:
    """The tables as a download named `filename`, one sheet each. The workbook is written off the
    event loop: a table of thousands of tasks takes long enough to hold up the other requests."""
    return XlsxResponse(
        content=await asyncio.to_thread(workbook, tables),
        # Names can hold non-ASCII text and spaces, which latin-1 headers cannot carry, so the
        # name goes in RFC 8187 form. `safe=""` also encodes `/`, which attr-char leaves out.
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )
