"""Excel files."""

import io
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Font


def book(pages: dict[str, tuple[list[list], list[int]]], plain: tuple[str, ...] = ()) -> bytes:
    """`pages` is {title: (rows, column widths)}. The first row is a heading, except on `plain` pages.

    Decimals are money and are rounded to paise. Text is never read as a formula.
    """
    made = Workbook()
    made.remove(made.active)
    for title, (rows, widths) in pages.items():
        page = made.create_sheet(title)
        for row in rows:
            page.append([round(float(v), 2) if isinstance(v, Decimal) else v for v in row])
        for line, cells in zip(rows, page.iter_rows(), strict=True):
            for value, cell in zip(line, cells, strict=False):
                if isinstance(value, Decimal):
                    cell.number_format = "#,##0.00"
                elif isinstance(value, str):
                    cell.data_type = "s"
        for cell, width in zip(next(page.iter_rows(max_row=1, max_col=len(widths))), widths, strict=True):
            page.column_dimensions[cell.column_letter].width = width
        if title not in plain:
            page.freeze_panes = "A2"
            for cell in page[1]:
                cell.font = Font(bold=True)
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()
