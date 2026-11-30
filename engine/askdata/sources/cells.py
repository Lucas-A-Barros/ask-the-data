"""Turning a spreadsheet tab's raw cells into clean rows: the one place cells are cleaned.

The spreadsheet is the messy part of the system:
  - the header is read from the row the profile names (tabs have a title block)
  - rows whose id cell is blank are dropped (tabs carry pre-filled empty rows)
  - short rows are padded, extra cells past the header are cut
  - dates arrive as Sheets serial numbers and become real dates
  - money written as text ("n/a", "$1,200") becomes a number, or NULL if it
    cannot be read; every NULL made this way is counted so answers can say so
  - month names ("August") become month numbers (8)

A column's name says how it is cleaned: *_date, date_*, bill_start and
bill_end are dates; *_usd, usd_revenue and profit are money.
"""

import calendar
from datetime import date, datetime, timedelta

from askdata.config import MonthlyTabSpec, TabSpec
from askdata.tables import SHEET_TABLE_COLUMNS

SHEETS_EPOCH = date(1899, 12, 30)  # serial number 0 in Google Sheets
MONTH_NUMBERS = {name.lower(): number for number, name in enumerate(calendar.month_name) if name}
MONEY_COLUMNS = ("usd_revenue", "profit")
DATE_COLUMNS = ("bill_start", "bill_end")


def is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_date_column(name: str) -> bool:
    return name.endswith("_date") or name.startswith("date_") or name in DATE_COLUMNS


def _is_money_column(name: str) -> bool:
    return name.endswith("_usd") or name in MONEY_COLUMNS


def _to_date(value: object) -> date | None:
    """A Sheets serial number, a datetime or an ISO date string -> date. None if it is none of those."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return SHEETS_EPOCH + timedelta(days=int(value))
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _to_money(value: object) -> float | None:
    """A number, or text like "$1,200.50" -> float. None if it cannot be read."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("$", "").replace(",", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _clean_cell(column: str, value: object) -> tuple[object, bool]:
    """Return (clean value, was it unreadable)."""
    if is_blank(value):
        return None, False
    if _is_date_column(column):
        converted = _to_date(value)
        return converted, converted is None
    if _is_money_column(column):
        converted = _to_money(value)
        return converted, converted is None
    if column == "month" and isinstance(value, str) and value.strip().lower() in MONTH_NUMBERS:
        return MONTH_NUMBERS[value.strip().lower()], False
    return value, False


def rows_from_values(values: list[list], spec: TabSpec) -> tuple[list[str], list[tuple], dict[str, int]]:
    """Turn a tab's raw cells into (column names, clean rows, unreadable cells per column)."""
    if len(values) < spec.header_row:
        raise ValueError(f"The tab has no header row at row {spec.header_row}.")
    header = values[spec.header_row - 1]

    # Keep only columns that have a name, remembering where each one sits.
    positions = []
    columns = []
    for index, name in enumerate(header):
        if not is_blank(name):
            positions.append(index)
            columns.append(str(name).strip())
    if spec.id_column not in columns:
        raise ValueError(f"The header at row {spec.header_row} has no '{spec.id_column}' column.")
    id_position = positions[columns.index(spec.id_column)]

    rows = []
    bad: dict[str, int] = {}
    for raw in values[spec.header_row:]:
        if id_position >= len(raw) or is_blank(raw[id_position]):
            continue  # a pre-filled empty row
        clean = []
        for column, index in zip(columns, positions):
            value = raw[index] if index < len(raw) else None
            value, unreadable = _clean_cell(column, value)
            clean.append(value)
            if unreadable:
                bad[column] = bad.get(column, 0) + 1
        rows.append(tuple(clean))
    return columns, rows, bad


def tracker_rows(values: list[list], spec: MonthlyTabSpec, tab_month: date) -> tuple[list[tuple], dict[str, int]]:
    """One month-tracker tab -> rows in the table's column order, plus unreadable cells per column.

    The tab's headers are renamed to the table's column names, so the usual
    cleaning applies (revenue_usd is money, close_date a date). Only rows with
    a client and a status are kept: section titles, blank lines and totals drop out.
    """
    if len(values) < spec.header_row:
        raise ValueError(f"The tab has no header row at row {spec.header_row}.")
    header = [str(cell).strip() for cell in values[spec.header_row - 1]]
    for wanted in spec.columns.values():
        if wanted not in header:
            raise ValueError(f"The tab has no '{wanted}' column.")
    column_for = {wanted: column for column, wanted in spec.columns.items()}
    renamed = [column_for.get(name, "") for name in header]  # unmapped columns get no name and drop out
    grid = [*values[:spec.header_row - 1], renamed, *values[spec.header_row:]]
    columns, rows, bad = rows_from_values(grid, TabSpec(spec.table, spec.header_row, id_column="client"))

    ordered = []
    for row in rows:
        record = {column: (value.strip() if isinstance(value, str) else value) for column, value in zip(columns, row)}
        if is_blank(record["status"]):
            continue
        record["tab_month"] = tab_month
        ordered.append(tuple(record[column] for column in SHEET_TABLE_COLUMNS[spec.table]))
    return ordered, bad
