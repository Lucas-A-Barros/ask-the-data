"""The tools the model can call, and the only way it touches data.

Every tool returns a ToolResult: the numbers plus where they came from, how
they were worked out, how fresh they are, and what to be careful about. The
model writes the answer from these fields; it never computes numbers itself.

Four tools:
  get_metric        a named, reviewed metric from the catalog (the default)
  monday_report     the five numbers of the Monday report in one call
  describe_schema   what metrics and tables exist
  run_readonly_sql  free SQL, checked by the SQL guard (the fallback)

call() is what the agent loop uses: it never raises. Any problem, from a bad
date to a database timeout, comes back as ok=False with a readable reason,
so the model can explain it or try something else.
"""

import difflib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from askdata.access import can_see
from askdata.checks import first_instinct_flag, freshness_label
from askdata.config import Profile
from askdata.semantic.catalog import Metric, catalog_text, headline, metric_args, render_sql
from askdata.sources.postgres import PostgresSource
from askdata.load_report import LoadReport
from askdata.sql_guard import guard_sql

DATA_SOURCE = "data"  # the tables loaded into the engine (spreadsheet tabs and extracts)
ROW_LIMIT = 200
FRIDAY = 4
# What the model is told about each kind of metric param in the get_metric tool definition.
PARAM_HELP = {
    "start": "First day of the window, YYYY-MM-DD (inclusive).",
    "end": "Last day of the window, or the as-of date, YYYY-MM-DD (inclusive).",
    "months": "A number of months, for metrics that take one.",
}


@dataclass
class ToolResult:
    ok: bool
    data: dict = field(default_factory=dict)
    source: str = ""
    how: str = ""
    as_of: str = ""
    caveats: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str)  # dates become "2026-10-01"


@dataclass
class ExtraTool:
    """A tool a profile adds on top of the four (the demo adds a Cortex search)."""
    spec: dict
    run: Callable[[dict], ToolResult]


class ToolInputError(ValueError):
    """The model passed something unusable; the message says what to send instead."""


# --- dates --------------------------------------------------------------------

def most_recent_friday(today: date) -> date:
    """The Friday that closes the last reported week (today, if today is a Friday)."""
    return today - timedelta(days=(today.weekday() - FRIDAY) % 7)


def week_bounds(as_of: date) -> tuple[date, date]:
    """Monday to Sunday of the week containing as_of."""
    monday = as_of - timedelta(days=as_of.weekday())
    return monday, monday + timedelta(days=6)


def quarter_start(d: date) -> date:
    return date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)


def _parse_date(text: object, label: str) -> date:
    if isinstance(text, date):
        return text
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        raise ToolInputError(f"'{label}' must be a date written YYYY-MM-DD, got {text!r}.") from None


def unique(items) -> list[str]:
    return list(dict.fromkeys(items))


def _to_go(target: float | None, done: float | None) -> float | None:
    """How far from a target; worked out here so the model never subtracts."""
    if target is None or done is None:
        return None
    return max(target - done, 0)


# --- the toolbox ----------------------------------------------------------------

class Toolbox:
    def __init__(self, profile: Profile, catalog: dict[str, Metric], engine, sources: dict[str, PostgresSource],
                 load_report: Callable[[], LoadReport], today: Callable[[], date],
                 extra: dict[str, ExtraTool] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.profile = profile
        self.catalog = catalog
        self.engine = engine
        self.sources = sources
        self.load_report = load_report
        self.today = today
        self.now = now
        self.extra = extra or {}
        self.zone = ZoneInfo(profile.timezone)

    # --- get_metric -------------------------------------------------------------

    def get_metric(self, name: str, args: dict, user: str = "") -> ToolResult:
        """args: the metric's params as text or dates (start, end, months...); other keys are ignored."""
        metric = self.catalog.get(name)
        if metric is None:
            close = difflib.get_close_matches(name, self.catalog, n=3)
            hint = f" Did you mean: {', '.join(close)}?" if close else ""
            return ToolResult(ok=False, caveats=[
                f"There is no metric called '{name}'.{hint} Available: {', '.join(sorted(self.catalog))}."])
        if not can_see(user, name):
            return ToolResult(ok=False, caveats=[f"You do not have access to '{name}'."])
        try:
            typed = metric_args(metric, args)
        except ValueError as error:
            return ToolResult(ok=False, caveats=[str(error)])
        start, end = typed.get("start"), typed.get("end")
        if start and end and start > end:
            return ToolResult(ok=False, caveats=[f"The start date {start} is after the end date {end}."])

        rows = self.engine.query(render_sql(metric, typed, self.engine.dialect))
        value = headline(metric, rows)
        data = {"rows": rows}
        if value is not None:
            data["value"] = value

        if start:
            window = f"{start} to {end}"
        elif end:
            window = f"as of {end}"
        else:
            window = "a snapshot of the data now"
        return ToolResult(
            ok=True, data=data, source=metric.source,
            how=f"{metric.description} Window: {window}.",
            as_of=f"{end or 'now'} ({self._refreshed_text()})",
            caveats=self._metric_caveats(metric, typed, value))

    def _refreshed_text(self) -> str:
        loaded = self.load_report().loaded_at.astimezone(self.zone)
        return f"data refreshed {loaded:%Y-%m-%d %H:%M}"

    def _metric_caveats(self, metric: Metric, args: dict, value: float | None) -> list[str]:
        caveats = []
        label = freshness_label(args.get("end") or self.today(), self.today(), metric.freshness)
        if label == "directional":
            caveats.append("Directional: this rate is less than 60 days old and will still move.")
        elif label == "firming":
            caveats.append("Firming: this rate is 60 to 90 days old and may still move a little.")

        flag = self._first_instinct(metric, args, value)
        if flag:
            caveats.append(flag)

        report = self.load_report()
        if report.error:
            caveats.append(f"The last data refresh failed ({report.error}), so this uses the data from the "
                           f"refresh before it.")
        for table in sorted(metric.tables):
            if report.table_errors.get(table):
                caveats.append(f"The {table} table could not be refreshed: {report.table_errors[table]}.")
            for column, count in sorted(report.bad_cells.get(table, {}).items()):
                if column in metric.columns:
                    caveats.append(f"{count} cells in {table}.{column} could not be read and count as empty.")
        caveats.extend(report.reconciliation.get(metric.name, []))

        age_minutes = (self.now() - report.loaded_at).total_seconds() / 60
        if age_minutes > 2 * self.profile.refresh_minutes:
            caveats.append(f"The data is {age_minutes:.0f} minutes old.")

        if metric.caveat:
            caveats.append(" ".join(metric.caveat.split()))
        return caveats

    def _first_instinct(self, metric: Metric, args: dict, value: float | None) -> str | None:
        """Compare a one-month figure with the months before it. Longer windows are not comparable."""
        start, end = args.get("start"), args.get("end")
        if value is None or not metric.history_sql or start is None or end is None:
            return None
        if (start.year, start.month) != (end.year, end.month):
            return None
        history_metric = Metric(**{**metric.__dict__, "sql": metric.history_sql})
        history = self.engine.query(render_sql(history_metric, args, self.engine.dialect))
        return first_instinct_flag(float(value), [float(r["value"]) for r in history])

    # --- monday_report ------------------------------------------------------------

    def _figure(self, name: str, args: dict, user: str) -> ToolResult:
        if name not in self.catalog:
            return ToolResult(ok=False, caveats=[f"{name} is not available: no metric defines it."])
        return self.get_metric(name, args, user)

    def monday_report(self, as_of: str | None = None, user: str = "") -> ToolResult:
        try:
            as_of_date = _parse_date(as_of, "as_of") if as_of else most_recent_friday(self.today())
        except ToolInputError as error:
            return ToolResult(ok=False, caveats=[str(error)])
        week_start, week_end = week_bounds(as_of_date)
        month_start = as_of_date.replace(day=1)
        results = {
            # the weekly report reads the revenue tracker, so its revenue comes from there
            "revenue": self._figure("report_revenue", {"start": quarter_start(as_of_date), "end": as_of_date}, user),
            "final_stages": self._figure("confirmed_final_stages", {"end": as_of_date}, user),
            "projected": self._figure("projected_closures", {"end": as_of_date}, user),
            "reactivations": self._figure("reactivations", {"start": month_start, "end": as_of_date}, user),
            # new clients are counted over the whole Monday-to-Sunday week, not only up to as_of
            "new_clients": self._figure("new_clients", {"start": week_start, "end": week_end}, user),
        }
        ok = {key: result for key, result in results.items() if result.ok}

        revenue = ok["revenue"].data.get("value") if "revenue" in ok else None
        reactivation_rows = ok["reactivations"].data["rows"] if "reactivations" in ok else []
        reactivation_count = len(reactivation_rows) if "reactivations" in ok else None
        revenue_target = self.profile.targets.get("quarter_revenue_usd")
        reactivation_target = self.profile.targets.get("reactivations_per_month")
        data = {
            "as_of": as_of_date.isoformat(),
            "week": [week_start.isoformat(), week_end.isoformat()],
            "revenue_qtd": revenue,
            "revenue_target": revenue_target,
            "revenue_pct_of_target": (round(revenue / revenue_target * 100, 1)
                                      if revenue is not None and revenue_target else None),
            "revenue_to_go": _to_go(revenue_target, revenue),
            "confirmed_final_stages": ok["final_stages"].data.get("value") if "final_stages" in ok else None,
            "projected_closures": ok["projected"].data.get("value") if "projected" in ok else None,
            "reactivations_mtd": reactivation_count,
            "reactivations_target": reactivation_target,
            "reactivations_to_go": _to_go(reactivation_target, reactivation_count),
            "reactivations": reactivation_rows,
            "new_clients_week": ok["new_clients"].data["rows"] if "new_clients" in ok else [],
        }
        return ToolResult(
            ok=revenue is not None, data=data,
            source=", ".join(unique(result.source for result in ok.values())) or "none",
            how=("Revenue is quarter to date as of the Friday; reactivations are month to date; new clients "
                 "are the Monday-to-Sunday week. Percentages are worked out here, not by the model."),
            as_of=f"{as_of_date} ({self._refreshed_text()})",
            caveats=unique(caveat for result in results.values() for caveat in result.caveats))

    # --- describe_schema and run_readonly_sql --------------------------------------

    def _data_tables(self) -> dict[str, list[str]]:
        # Same text on DuckDB and Snowflake; Snowflake keeps names upper case and lists its system views too.
        rows = self.engine.query(
            "select lower(table_name) as table_name, lower(column_name) as column_name from information_schema.columns"
            " where table_schema = current_schema() order by table_name, ordinal_position")
        tables: dict[str, list[str]] = {}
        for row in rows:
            tables.setdefault(row["table_name"], []).append(row["column_name"])
        return tables

    def _source_names(self) -> list[str]:
        return ["metrics", DATA_SOURCE, *self.sources]

    def describe_schema(self, source: str) -> ToolResult:
        if source == "metrics":
            return ToolResult(ok=True, data={"text": catalog_text(self.catalog)}, source="metric catalog")
        if source == DATA_SOURCE:
            return ToolResult(ok=True, data={"tables": self._data_tables()}, source=self.engine.source_label)
        if source in self.sources:
            return ToolResult(ok=True, data={"tables": self.sources[source].describe()}, source=source,
                              caveats=['["*"] means every column; otherwise only the columns listed can be read.'])
        return ToolResult(ok=False, caveats=[
            f"Unknown source '{source}'. Choose one of: {', '.join(self._source_names())}."])

    def run_readonly_sql(self, source: str, sql: str, user: str = "") -> ToolResult:
        if source not in self.sources and source != DATA_SOURCE:
            return ToolResult(ok=False, caveats=[
                f"Unknown source '{source}'. Choose one of: {DATA_SOURCE}, {', '.join(self.sources)}."])
        if not can_see(user, f"sql:{source}"):
            return ToolResult(ok=False, caveats=[f"You do not have access to free SQL on '{source}'."])
        try:
            if source == DATA_SOURCE:
                allowlist = {table: ["*"] for table in self._data_tables()}
                rows = self.engine.query(guard_sql(sql, allowlist, dialect=self.engine.dialect, row_limit=ROW_LIMIT))
                label = self.engine.source_label
            else:
                rows = self.sources[source].query(sql)
                label = f"{source} database"
        except ValueError as error:  # the guard's refusals are ValueErrors with a readable reason
            return ToolResult(ok=False, caveats=[str(error)])

        caveats = ["Free SQL, not a reviewed metric: check the query before relying on the number."]
        if len(rows) >= ROW_LIMIT:
            caveats.append(f"Only the first {ROW_LIMIT} rows are shown.")
        return ToolResult(ok=True, data={"rows": rows, "sql": sql}, source=label,
                          how="Free SQL checked by the SQL guard (one SELECT, allowed tables only, row limit).",
                          as_of=f"now ({self._refreshed_text()})" if source == DATA_SOURCE else "now (live query)",
                          caveats=caveats)

    # --- the model-facing surface ----------------------------------------------------

    def _param_properties(self) -> dict:
        """One input field per kind of param the catalog's metrics use, typed from the catalog."""
        properties = {}
        for metric in self.catalog.values():
            for param in metric.params:
                if param.name in properties:
                    continue
                if param.type == "int":
                    schema = {"type": "integer", "minimum": 0}
                elif param.type == "enum":
                    schema = {"type": "string", "enum": list(param.choices)}
                else:
                    schema = {"type": "string"}
                schema["description"] = PARAM_HELP.get(param.name, f"The metric param {param.name}.")
                properties[param.name] = schema
        return properties

    def specs(self) -> list[dict]:
        """Tool definitions in the format the Anthropic API expects."""
        date_field = {"type": "string", "description": "A date, YYYY-MM-DD."}
        specs = [
            {
                "name": "get_metric",
                "description": (
                    "Get a reviewed business metric. Use this first for any number question. Pass the params "
                    "the chosen metric lists (see describe_schema with source 'metrics'); most take a start and "
                    "an end date, and snapshots of today take none."),
                "input_schema": {
                    "type": "object",
                    "properties": {"name": {"type": "string", "enum": sorted(self.catalog)},
                                   **self._param_properties()},
                    "required": ["name"],
                },
            },
            {
                "name": "monday_report",
                "description": (
                    "The Monday report's numbers in one call: quarter-to-date revenue against target, confirmed "
                    "final stages, projected closures, reactivations this month against target, and new clients "
                    "this week. as_of is the Friday closing the week; leave it out for the most recent Friday."),
                "input_schema": {
                    "type": "object",
                    "properties": {"as_of": {**date_field, "description": "The Friday to report on, YYYY-MM-DD."}},
                },
            },
            {
                "name": "describe_schema",
                "description": (
                    "List what can be queried. 'metrics': the metric catalog with definitions. 'data': the "
                    "loaded tables and their columns. A database name: the tables and columns free SQL may read."),
                "input_schema": {
                    "type": "object",
                    "properties": {"source": {"type": "string", "enum": self._source_names()}},
                    "required": ["source"],
                },
            },
            {
                "name": "run_readonly_sql",
                "description": (
                    "Run one read-only SELECT when no metric answers the question. 'data' is the "
                    f"{self.engine.source_label} ({self.engine.dialect} SQL); the other sources are Postgres. "
                    f"At most {ROW_LIMIT} rows come back. Call describe_schema first to see the columns."),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "enum": [DATA_SOURCE, *self.sources]},
                        "sql": {"type": "string", "description": "A single SELECT statement."},
                    },
                    "required": ["source", "sql"],
                },
            },
        ]
        specs.extend(tool.spec for tool in self.extra.values())
        return specs

    def call(self, name: str, args: dict, user: str) -> ToolResult:
        """Run a tool by name. Never raises: problems come back as ok=False."""
        spec = next((s for s in self.specs() if s["name"] == name), None)
        if spec is None:
            return ToolResult(ok=False, caveats=[f"There is no tool called '{name}'."])
        missing = [key for key in spec["input_schema"].get("required", []) if args.get(key) in (None, "")]
        if missing:
            return ToolResult(ok=False, caveats=[f"The '{name}' tool needs the argument(s) {', '.join(missing)}."])
        reads_loaded_data = name in ("get_metric", "monday_report") or args.get("source") == DATA_SOURCE
        if reads_loaded_data and self.load_report().loading:
            return ToolResult(ok=False, caveats=[
                "The data is still loading after start-up (this takes about a minute). Try again shortly."])
        try:
            if name == "get_metric":
                return self.get_metric(args["name"], args, user)
            if name == "monday_report":
                return self.monday_report(args.get("as_of"), user)
            if name == "describe_schema":
                return self.describe_schema(args["source"])
            if name == "run_readonly_sql":
                return self.run_readonly_sql(args["source"], args["sql"], user)
            return self.extra[name].run(args)
        except Exception as error:
            return ToolResult(ok=False, caveats=[f"The '{name}' tool failed: {type(error).__name__}: {error}"])
