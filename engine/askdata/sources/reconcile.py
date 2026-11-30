"""Checks the revenue metric against the spreadsheet's own revenue grid, month by month.

A wrong metric then shows up at load time rather than in an answer. The
differences found are attached to the revenue metric's answers as caveats.
"""

import calendar
from datetime import date

from askdata.semantic.catalog import Metric, render_sql
from askdata.sources.cells import MONTH_NUMBERS, is_blank
from askdata.store import DuckDBEngine

REVENUE_METRIC = "revenue"
# Section titles in the revenue grid -> the service names the revenue metric uses.
# "contigency" is how the spreadsheet spells it.
REVENUE_SECTIONS = {"contigency": "contingency", "contingency": "contingency",
                    "staffing": "staffing", "rpo": "rpo"}
SERVICES = ("contingency", "staffing", "rpo")
TOLERANCE_USD = 1.0


def _number(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0  # blank or text cells in the grid count as zero


def _grid_by_service(values: list[list], year: int) -> dict[str, dict[int, float]]:
    """Read the grid into service -> month number -> value, for one year's column.

    The grid has one section per service: a title row, a "Month" row with the
    years across, then one row per month name.
    """
    found: dict[str, dict[int, float]] = {}
    service = None
    year_column = None
    for row in values:
        if not row or is_blank(row[0]):
            continue
        first = str(row[0]).strip().lower()
        if first in REVENUE_SECTIONS:
            service = REVENUE_SECTIONS[first]
            year_column = None
        elif first == "month" and service is not None:
            for index, cell in enumerate(row):
                if isinstance(cell, (int, float)) and not isinstance(cell, bool) and int(cell) == year:
                    year_column = index
                    found[service] = {}
        elif first in MONTH_NUMBERS and service in found and year_column is not None:
            cell = row[year_column] if year_column < len(row) else None
            found[service][MONTH_NUMBERS[first]] = _number(cell)
    return found


def _agent_month(engine: DuckDBEngine, revenue: Metric, year: int, month: int) -> dict[str, float]:
    last_day = calendar.monthrange(year, month)[1]
    sql = render_sql(revenue, {"start": date(year, month, 1), "end": date(year, month, last_day)}, engine.dialect)
    return {row["service"]: float(row["value"]) for row in engine.query(sql)}


def reconcile_revenue(engine: DuckDBEngine, catalog: dict[str, Metric], revenue_tab_values: list[list],
                      year: int) -> list[str]:
    """Compare the revenue metric with the grid, month by month and service by service.

    Returns one message per month and service that differ by more than 1 USD,
    plus one per section the grid lacks. An empty list means they agree.
    """
    grid = _grid_by_service(revenue_tab_values, year)
    messages = []
    for service in SERVICES:
        if service not in grid:
            messages.append(f"Revenue tab has no {year} column in the '{service}' section.")
    if len(messages) == len(SERVICES):
        return messages

    revenue = catalog[REVENUE_METRIC]
    for month in range(1, 13):
        agent = _agent_month(engine, revenue, year, month)
        for service in SERVICES:
            if service not in grid:
                continue
            tab_value = grid[service].get(month, 0.0)
            agent_value = agent.get(service, 0.0)
            if abs(tab_value - agent_value) > TOLERANCE_USD:
                messages.append(f"Revenue tab and agent differ for {year}-{month:02d} {service}: "
                                f"tab {tab_value:.0f}, agent {agent_value:.0f}")
    return messages
