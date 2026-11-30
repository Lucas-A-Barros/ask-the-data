"""Where metric SQL runs.

An Engine is anything that can run a SQL string and hand back rows as
dictionaries. Two exist: DuckDBEngine (an in-memory database inside this
process, filled from the spreadsheet) and SnowflakeEngine (sources/snowflake.py).
The rest of the code only ever talks to the Engine interface, which is what
lets the same metrics run on both.
"""

import threading
from datetime import date, datetime, timezone
from typing import Protocol

import duckdb


class Engine(Protocol):
    dialect: str
    source_label: str  # how answers name this data, e.g. "Snowflake tables"

    def query(self, sql: str) -> list[dict[str, object]]: ...

    def loaded_at(self) -> datetime: ...


def column_type(values: list[object]) -> str:
    """Pick one SQL type for a column from the Python values in it.

    Spreadsheet columns are not typed, so we look at what is actually there.
    A column that mixes kinds (say numbers and text) is kept as text.
    """
    present = [v for v in values if v is not None]
    if not present:
        return "VARCHAR"
    # bool is checked before int because in Python True is also an int.
    if all(isinstance(v, bool) for v in present):
        return "BOOLEAN"
    if any(isinstance(v, bool) for v in present):
        return "VARCHAR"
    if all(isinstance(v, int) for v in present):
        return "BIGINT"
    if all(isinstance(v, (int, float)) for v in present):
        return "DOUBLE"
    # datetime is checked before date because a datetime is also a date.
    if all(isinstance(v, datetime) for v in present):
        return "TIMESTAMP"
    if all(isinstance(v, date) and not isinstance(v, datetime) for v in present):
        return "DATE"
    return "VARCHAR"


class DuckDBEngine:
    dialect = "duckdb"
    source_label = "loaded data (spreadsheet tabs and database extracts)"

    def __init__(self, timeout_seconds: float = 15) -> None:
        # Free SQL runs on this connection: no files, no network, and the setting cannot be turned back on.
        self._conn = duckdb.connect(":memory:", config={"enable_external_access": False, "lock_configuration": True})
        self._timeout = timeout_seconds
        # A background thread reloads tables while questions are being answered,
        # so every use of the connection takes this lock.
        self._lock = threading.Lock()
        self._loaded_at = datetime.now(timezone.utc)

    def load_table(self, name: str, columns: list[str], rows: list[tuple]) -> None:
        """Create (or replace) a table from column names and row tuples."""
        types = []
        for index in range(len(columns)):
            types.append(column_type([row[index] for row in rows]))

        # Text columns may hold mixed values; store them all as strings.
        clean_rows = []
        for row in rows:
            clean = []
            for value, sql_type in zip(row, types):
                if sql_type == "VARCHAR" and value is not None:
                    value = str(value)
                clean.append(value)
            clean_rows.append(clean)

        column_defs = ", ".join(f'"{col}" {sql_type}' for col, sql_type in zip(columns, types))
        placeholders = ", ".join("?" for _ in columns)

        with self._lock:
            self._conn.execute(f'CREATE OR REPLACE TABLE "{name}" ({column_defs})')
            if clean_rows:
                self._conn.executemany(f'INSERT INTO "{name}" VALUES ({placeholders})', clean_rows)
            self._loaded_at = datetime.now(timezone.utc)

    def query(self, sql: str) -> list[dict[str, object]]:
        with self._lock:
            # One slow query holds the lock for everyone, so it is interrupted (same limit as Postgres).
            timer = threading.Timer(self._timeout, self._conn.interrupt)
            timer.start()
            try:
                cursor = self._conn.execute(sql)
                names = [column[0] for column in cursor.description]
                return [dict(zip(names, row)) for row in cursor.fetchall()]
            finally:
                timer.cancel()

    def loaded_at(self) -> datetime:
        return self._loaded_at
