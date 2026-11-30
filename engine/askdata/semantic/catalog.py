"""The metric catalog: the semantic layer.

Each metric in metrics.yaml is a named, described piece of SQL with typed
parameters. The agent picks a metric by name instead of inventing SQL, so
"revenue" always means the same thing.

SQL is written once (DuckDB dialect, with :name placeholders) and translated
to the engine's dialect with sqlglot. Parameter values are never pasted into
the SQL as text: each one is checked against its declared type and inserted as
a typed literal in the parsed tree, which is what makes injection impossible.
"""

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

SOURCE_DIALECT = "duckdb"
PARAM_TYPES = ("date", "int", "enum")
REQUIRED_FIELDS = ("description", "source", "unit", "kind", "freshness", "sql")


@dataclass(frozen=True)
class Param:
    name: str
    type: str  # "date", "int" or "enum"
    choices: tuple[str, ...]  # allowed values, for enum only
    required: bool


@dataclass(frozen=True)
class Metric:
    name: str
    description: str
    source: str
    sql: str
    params: tuple[Param, ...]
    unit: str  # "usd", "count" or "pct"
    kind: str  # "scalar" (one row with a "value" column) or "rows"
    freshness: str  # "event" (final once it happens) or "maturing" (rates that settle over ~90 days)
    history_sql: str | None  # monthly values before the window, for the first-instinct check
    caveat: str | None  # a standing warning shown with every answer from this metric
    value_row: dict[str, str] | None = None  # for a "rows" metric: which row holds the headline value
    tables: frozenset[str] = frozenset()  # tables the SQL reads (filled in when the catalog loads)
    columns: frozenset[str] = frozenset()  # column names the SQL mentions


def placeholder_names(sql: str) -> set[str]:
    """Names of the :placeholders used in a SQL string."""
    tree = sqlglot.parse_one(sql, read=SOURCE_DIALECT)
    return {node.name for node in tree.find_all(exp.Placeholder)}


def _tables_and_columns(sql: str) -> tuple[frozenset[str], frozenset[str]]:
    """The tables a query reads (leaving out names its own WITH clause defines) and the columns it mentions."""
    tree = sqlglot.parse_one(sql, read=SOURCE_DIALECT)
    ctes = {cte.alias for cte in tree.find_all(exp.CTE)}
    tables = frozenset(t.name for t in tree.find_all(exp.Table) if t.name not in ctes)
    columns = frozenset(c.name for c in tree.find_all(exp.Column))
    return tables, columns


def _build_metric(name: str, raw: dict) -> Metric:
    for field in REQUIRED_FIELDS:
        if not raw.get(field):
            raise ValueError(f"Metric '{name}' is missing '{field}'.")

    params = []
    for param_name, spec in (raw.get("params") or {}).items():
        param_type = spec.get("type")
        if param_type not in PARAM_TYPES:
            raise ValueError(f"Metric '{name}': param '{param_name}' has unknown type '{param_type}'.")
        params.append(Param(
            name=param_name,
            type=param_type,
            choices=tuple(spec.get("choices") or ()),
            required=spec.get("required", True),
        ))

    declared = {p.name for p in params}
    for label, sql in (("sql", raw["sql"]), ("history_sql", raw.get("history_sql"))):
        if sql is None:
            continue
        try:
            used = placeholder_names(sql)
        except sqlglot.errors.SqlglotError as error:
            raise ValueError(f"Metric '{name}': {label} does not parse: {error}") from error
        undeclared = used - declared
        if undeclared:
            raise ValueError(
                f"Metric '{name}': {label} uses placeholder(s) {sorted(undeclared)} with no matching param.")

    tables, columns = _tables_and_columns(raw["sql"])
    return Metric(
        name=name,
        description=" ".join(raw["description"].split()),
        source=raw["source"],
        sql=raw["sql"],
        params=tuple(params),
        unit=raw["unit"],
        kind=raw["kind"],
        freshness=raw["freshness"],
        history_sql=raw.get("history_sql"),
        caveat=raw.get("caveat"),
        value_row=raw.get("value_row"),
        tables=tables,
        columns=columns,
    )


def load_catalog(path: Path) -> dict[str, Metric]:
    """Read and validate metrics.yaml. A broken metric fails loudly, by name."""
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return {name: _build_metric(name, spec) for name, spec in raw["metrics"].items()}


def _literal(metric: Metric, param: Param, value: object) -> exp.Expression:
    """Turn one checked Python value into a typed SQL literal."""
    where = f"Metric '{metric.name}', param '{param.name}'"
    if value is None:
        return exp.Null()
    if param.type == "date":
        # A datetime is also a date in Python; only plain dates are accepted.
        if not isinstance(value, date) or isinstance(value, datetime):
            raise ValueError(f"{where}: expected a date, got {type(value).__name__}.")
        return exp.Cast(this=exp.Literal.string(value.isoformat()), to=exp.DataType.build("date"))
    if param.type == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{where}: expected an int, got {type(value).__name__}.")
        return exp.Literal.number(value)
    # enum
    if value not in param.choices:
        raise ValueError(f"{where}: must be one of {list(param.choices)}.")
    return exp.Literal.string(value)


def _typed_value(metric: Metric, param: Param, value: object) -> object:
    """A param value as given by a person or a model (often text) -> the Python type the param declares."""
    where = f"'{metric.name}' needs {param.name}"
    if param.type == "date":
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise ValueError(f"{where} as a date written YYYY-MM-DD, got {value!r}.") from None
    if param.type == "int":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{where} as a whole number (0 or more), got {value!r}.")
        return value
    if value not in param.choices:
        raise ValueError(f"{where} as one of {list(param.choices)}, got {value!r}.")
    return value


def metric_args(metric: Metric, given: dict[str, object]) -> dict[str, object]:
    """The args a metric declares, picked from `given` and converted to their types.

    Keys the metric does not declare are ignored (a tool call carries every
    possible field). A missing required param raises ValueError naming it.
    """
    args = {}
    for param in metric.params:
        value = given.get(param.name)
        if value is None:
            if param.required:
                raise ValueError(f"'{metric.name}' needs {param.name}.")
            continue
        args[param.name] = _typed_value(metric, param, value)
    return args


def headline(metric: Metric, rows: list[dict]) -> float | None:
    """The one number a metric's answer leads with, if it has one.

    A scalar metric's single "value"; a rows metric's value on the row its
    value_row names (for revenue, the total). A plain list has none.
    """
    if metric.kind == "scalar":
        return rows[0]["value"] if rows else None
    if metric.value_row:
        for row in rows:
            if all(row.get(key) == wanted for key, wanted in metric.value_row.items()):
                return row["value"]
    return None


def render_sql(metric: Metric, args: dict[str, object], dialect: str) -> str:
    """Fill a metric's placeholders and translate it to the engine's dialect."""
    known = {p.name: p for p in metric.params}

    unknown = set(args) - set(known)
    if unknown:
        raise ValueError(f"Metric '{metric.name}': unknown param(s) {sorted(unknown)}.")
    for param in metric.params:
        if param.required and args.get(param.name) is None:
            raise ValueError(f"Metric '{metric.name}': missing required param '{param.name}'.")

    literals = {name: _literal(metric, known[name], args.get(name)) for name in known}

    def fill(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Placeholder):
            return literals[node.name].copy()
        return node

    tree = sqlglot.parse_one(metric.sql, read=SOURCE_DIALECT)
    return tree.transform(fill).sql(dialect=dialect)


def catalog_text(catalog: dict[str, Metric]) -> str:
    """The list of metrics as the model reads it in its instructions."""
    blocks = []
    for metric in catalog.values():
        params = ", ".join(f"{p.name} ({p.type})" for p in metric.params) or "none"
        lines = [
            f"{metric.name} ({metric.unit}, source: {metric.source})",
            f"  {metric.description}",
            f"  params: {params}",
        ]
        if metric.caveat:
            lines.append(f"  caveat: {metric.caveat}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
