"""The gate every free-form SQL query passes before it reaches a database.

The database user is already read-only. This is the second lock: the query is
parsed into a tree with sqlglot and checked as a tree, never as text, so tricks
like comments, odd spacing or a write hidden inside a WITH clause do not get by.

Rules:
  1. exactly one statement
  2. it is a SELECT (or a UNION/INTERSECT/EXCEPT of SELECTs)
  3. no write or admin operation anywhere inside it
  4. no dangerous function: only functions sqlglot knows as standard SQL, plus a short
     list of harmless dialect ones (a database's own functions can read whole tables,
     files or settings)
  5. every table is on the allowlist; FROM takes only tables, subqueries, unnest and
     generate_series (no table functions)
  6. on a restricted table, only its allowed columns, and no SELECT *
  7. a row limit is added, or lowered if the query asks for more

Names are compared in lower case: unquoted names are case-insensitive in SQL, so
"C.email" and "c.email" are the same column.
"""

import sqlglot
from sqlglot import exp

ALL_COLUMNS = ["*"]

# Functions sqlglot has no class for that are still plain calculations. Every other
# unknown function is refused: a database's own functions (pg_read_file, table_to_xml,
# dblink, system$...) are all unknown to sqlglot, so this allowlist is what stops them.
SAFE_UNTYPED_FUNCTIONS = {
    "age", "date_part", "dateadd", "epoch", "iff", "listagg", "make_date", "now",
    "strftime", "string_split", "to_date", "to_timestamp",
}
TABLE_FUNCTIONS = tuple(getattr(exp, name) for name in ("GenerateSeries", "ExplodingGenerateSeries")
                        if hasattr(exp, name))
FROM_SOURCES = (exp.Table, exp.Subquery, exp.Unnest, exp.Lateral)

# Node type names are looked up by name because sqlglot versions differ slightly.
FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Alter", "AlterTable", "Drop",
    "Copy", "Command", "Set", "Into", "TruncateTable", "Transaction", "Commit",
    "Rollback", "Grant",
)
FORBIDDEN_NODES = tuple(getattr(exp, name) for name in FORBIDDEN_NODE_NAMES if hasattr(exp, name))

SELECT_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
ALLOWED_SCHEMAS = ("", "public")


class GuardError(ValueError):
    """The query was refused. The message says why, in words a person can act on."""


def _parse_single_statement(sql: str, dialect: str) -> exp.Expression:
    if not sql or not sql.strip():
        raise GuardError("The query is empty.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.SqlglotError as error:
        raise GuardError(f"The query could not be parsed as SQL: {error}") from error
    if len(statements) != 1:
        raise GuardError("Only a single SELECT statement is allowed, and this is more than one statement.")
    return statements[0]


def _check_read_only(tree: exp.Expression) -> None:
    if not isinstance(tree, SELECT_ROOTS):
        raise GuardError("Only a single SELECT statement is allowed.")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise GuardError(
                f"Only a single SELECT statement is allowed; found {type(node).__name__.upper()} inside the query.")


def _check_functions(tree: exp.Expression) -> None:
    for node in tree.find_all(exp.Anonymous):  # a function sqlglot has no special class for
        name = node.name.lower()
        if name not in SAFE_UNTYPED_FUNCTIONS:
            raise GuardError(f"The function '{name}' is not allowed. Use standard SQL functions.")


def _check_tables(tree: exp.Expression, allowlist: dict[str, list[str]]) -> dict[str, str]:
    """Check every table; return a map of alias (or name) -> real table name, all lower case."""
    for source in [node.this for node in tree.find_all(exp.From, exp.Join)]:
        if not isinstance(source, FROM_SOURCES):
            raise GuardError("Read from tables or subqueries only, not from table functions.")
    cte_names = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    alias_to_table = {}
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func):
            if isinstance(table.this, TABLE_FUNCTIONS):
                continue  # generate_series() makes rows from numbers, it reads no table
            raise GuardError("Read from tables or subqueries only, not from table functions.")
        name = table.name.lower()
        if not table.db and name in cte_names:
            continue  # a name defined by this query's own WITH clause
        if table.db.lower() not in ALLOWED_SCHEMAS or table.catalog:
            raise GuardError(f"The table '{table.sql()}' is outside the allowed schema.")
        if name not in allowlist:
            raise GuardError(f"The table '{name}' is not on the allowlist for this source.")
        alias = table.alias_or_name.lower()
        if alias_to_table.setdefault(alias, name) != name:
            # Columns are checked by alias, so one alias must mean one table.
            raise GuardError(f"The alias '{alias}' is used for two different tables.")
    return alias_to_table


def _check_columns(tree: exp.Expression, allowlist: dict[str, list[str]], alias_to_table: dict[str, str]) -> None:
    restricted = {t for t in alias_to_table.values() if allowlist[t] != ALL_COLUMNS}
    if not restricted:
        return
    listed = ", ".join(sorted(restricted))
    # Every name a column prefix may use: tables, their aliases, CTEs and subquery aliases.
    known = set(alias_to_table) | {alias.name.lower() for alias in tree.find_all(exp.TableAlias)}

    for star in tree.find_all(exp.Star):
        if isinstance(star.parent, exp.Count):
            continue  # count(*) reveals no column values
        if isinstance(star.parent, exp.Column):
            table = alias_to_table.get(star.parent.table.lower())
            if table not in restricted:
                continue
        raise GuardError(f"SELECT * is not allowed in a query that reads restricted table(s): {listed}. "
                         f"Name the columns you need.")

    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            continue
        name = column.name.lower()
        if column.table:
            prefix = column.table.lower()
            if prefix not in known:
                raise GuardError(f"The prefix '{column.table}' in '{column.sql()}' names no table in this query.")
            table = alias_to_table.get(prefix)
            if table in restricted and name not in allowlist[table]:
                raise GuardError(f"The column '{column.name}' of '{table}' is not allowed.")
        else:
            # No table prefix: we cannot tell which table it comes from, so it must be
            # allowed on every restricted table in the query.
            for table in restricted:
                if name not in allowlist[table]:
                    raise GuardError(
                        f"The column '{column.name}' has no table prefix and this query reads restricted "
                        f"table '{table}'. Prefix each column with its table (for example r.{column.name}).")


def _apply_limit(tree: exp.Expression, row_limit: int) -> exp.Expression:
    limit = tree.args.get("limit")
    if limit is not None:
        value = limit.expression
        if isinstance(value, exp.Literal) and value.is_int and int(value.name) <= row_limit:
            return tree
    return tree.limit(row_limit)


def guard_sql(sql: str, allowlist: dict[str, list[str]], dialect: str = "postgres", row_limit: int = 200) -> str:
    """Return a safe version of the query, or raise GuardError saying why not."""
    tree = _parse_single_statement(sql, dialect)
    allowlist = {table.lower(): columns if columns == ALL_COLUMNS else [c.lower() for c in columns]
                 for table, columns in allowlist.items()}
    _check_read_only(tree)
    _check_functions(tree)
    alias_to_table = _check_tables(tree, allowlist)
    _check_columns(tree, allowlist, alias_to_table)
    return _apply_limit(tree, row_limit).sql(dialect=dialect)
