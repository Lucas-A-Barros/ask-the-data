"""Loads the reporting spreadsheet into the DuckDB engine.

One refresh:
  1. reads every raw-data tab the profile names and cleans it (cells.py); all
     tabs are read before any is loaded, so a failure halfway leaves the old
     tables untouched instead of a mix of old and new
  2. loads the month trackers (one tab per month), this month and last
  3. checks the revenue metric against the spreadsheet's own revenue grid
     (reconcile.py)
Everything that went wrong is written into the LoadReport.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from askdata.config import MonthlyTabSpec, Profile, Settings
from askdata.load_report import LoadReport
from askdata.semantic.catalog import Metric
from askdata.sources.cells import rows_from_values, tracker_rows
from askdata.sources.google_auth import build_service
from askdata.sources.reconcile import REVENUE_METRIC, reconcile_revenue
from askdata.store import DuckDBEngine
from askdata.tables import PROFILE_TABLE_COLUMNS, SHEET_TABLE_COLUMNS


def fetch_tab(service, sheet_id: str, tab: str) -> list[list]:
    """Every cell of one tab, as raw values (numbers stay numbers, dates come as serial numbers)."""
    quoted = "'" + tab.replace("'", "''") + "'"  # tab names with spaces or quotes need quoting
    response = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=quoted,
        valueRenderOption="UNFORMATTED_VALUE",
        dateTimeRenderOption="SERIAL_NUMBER",
    ).execute()
    return response.get("values", [])


def refresh(engine: DuckDBEngine, profile: Profile, settings: Settings, catalog: dict[str, Metric],
            service=None) -> LoadReport:
    """Reload every tab. On any failure the previous tables stay and the report says why.

    `service` is the Sheets client; it is built from the credentials file when not given
    (tests pass a fake one).
    """
    if service is None:
        if settings.google_credentials_file is None:
            return LoadReport(engine.loaded_at(), error="GOOGLE_CREDENTIALS_FILE is not set, so the sheet cannot be read.")
        try:
            service = build_service(settings.google_credentials_file)
        except Exception as error:
            return LoadReport(engine.loaded_at(), error=f"Could not connect to Google Sheets: {error}")

    parsed = {}
    for tab, spec in profile.tabs.items():
        try:
            parsed[spec.table] = rows_from_values(fetch_tab(service, profile.sheet_id, tab), spec)
        except Exception as error:
            return LoadReport(engine.loaded_at(), error=f"Could not read the '{tab}' tab: {error}")

    report = LoadReport(loaded_at=engine.loaded_at())
    for table, (columns, rows, bad) in parsed.items():
        engine.load_table(table, columns, rows)
        report.rows[table] = len(rows)
        report.bad_cells[table] = bad
    engine.load_table("internal_clients", PROFILE_TABLE_COLUMNS["internal_clients"],
                      [(client,) for client in profile.internal_clients])
    today = _today(ZoneInfo(profile.timezone))
    for spec in profile.monthly_tabs:
        _load_monthly_tabs(engine, service, spec, today, report)
    report.loaded_at = engine.loaded_at()

    if profile.revenue_tab:
        try:
            grid = fetch_tab(service, profile.sheet_id, profile.revenue_tab)
            differences = reconcile_revenue(engine, catalog, grid, today.year)
        except Exception as error:
            differences = [f"Could not check revenue against the '{profile.revenue_tab}' tab: {error}"]
        if differences:
            report.reconciliation[REVENUE_METRIC] = differences
    return report


# --- month trackers: one tab per month ------------------------------------------

def _today(zone: ZoneInfo) -> date:
    return datetime.now(zone).date()


def month_tab_names(today: date, tab_format: str, months_back: int) -> list[tuple[date, str]]:
    """(first day of the month, tab name) for this month and the months before it, newest first."""
    names = []
    month_start = today.replace(day=1)
    for _ in range(months_back + 1):
        names.append((month_start, month_start.strftime(tab_format)))
        month_start = (month_start - timedelta(days=1)).replace(day=1)
    return names


def _load_monthly_tabs(engine: DuckDBEngine, service, spec: MonthlyTabSpec, today: date, report: LoadReport) -> None:
    """Load this month's tab and the ones before it. A missing older tab is fine; a missing current one is reported."""
    rows: list[tuple] = []
    bad: dict[str, int] = {}
    for position, (month_start, tab) in enumerate(month_tab_names(today, spec.tab_format, spec.months_back)):
        try:
            tab_rows, tab_bad = tracker_rows(fetch_tab(service, spec.sheet_id, tab), spec, month_start)
        except Exception as error:
            if position == 0:
                report.table_errors[spec.table] = f"Could not read the '{tab}' tab: {error}"
            continue
        rows.extend(tab_rows)
        for column, count in tab_bad.items():
            bad[column] = bad.get(column, 0) + count
    if rows:  # keep the previous table when nothing could be read
        engine.load_table(spec.table, SHEET_TABLE_COLUMNS[spec.table], rows)
        report.rows[spec.table] = len(rows)
        report.bad_cells[spec.table] = bad
