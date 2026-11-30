"""Read-only access to a Postgres database.

Three layers keep this read-only:
  1. the database user itself has read-only rights (set up outside this code)
  2. every query runs inside a transaction marked READ ONLY, with a time limit
  3. free-form SQL goes through sql_guard first (query); only SQL files that
     ship with this repo may skip the allowlist (query_trusted)

Every query, refused or not, is appended to a log file as one JSON line.

load_extracts copies a few flat tables (profiles/<name>/extracts/*.sql) from
the databases into the in-process engine, so the metrics can join them with
the spreadsheet tables.
"""

import json
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from askdata.load_report import LoadReport
from askdata.sql_guard import guard_sql
from askdata.store import DuckDBEngine
from askdata.tables import EXTRACT_COLUMNS

SOURCE_LINE_PREFIX = "-- source:"

QUERY_TIMEOUT_MS = 15000  # free-form questions
TRUSTED_TIMEOUT_MS = 60000  # the repo's own extract queries, which read more


def _plain(value: object) -> object:
    """Convert database-specific types to plain Python ones."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class PostgresSource:
    def __init__(
        self,
        name: str,
        dsn: str,
        allowlist: dict[str, list[str]],
        log_path: Path,
        connect: Callable = psycopg.connect,
    ) -> None:
        self.name = name
        self._dsn = dsn
        self._allowlist = allowlist
        self._log_path = log_path
        self._connect = connect  # replaceable so tests can run without a database

    def query(self, sql: str) -> list[dict]:
        """Run free-form SQL after the guard has approved (and limited) it."""
        try:
            safe_sql = guard_sql(sql, self._allowlist)
        except ValueError as error:
            self._log(sql, rows=0, ms=0, error=str(error))
            raise
        return self._run(safe_sql, QUERY_TIMEOUT_MS)

    def query_trusted(self, sql: str) -> list[dict]:
        """Run SQL that ships with this repo. No allowlist or row limit, still read-only."""
        return self._run(sql, TRUSTED_TIMEOUT_MS)

    def describe(self) -> dict[str, list[str]]:
        """The tables and columns free-form SQL may read."""
        return self._allowlist

    def _run(self, sql: str, timeout_ms: int) -> list[dict]:
        started = time.monotonic()
        try:
            with self._connect(self._dsn) as conn:
                with conn.cursor(row_factory=dict_row) as cursor:
                    # Both settings last for this transaction only.
                    cursor.execute("SET TRANSACTION READ ONLY")
                    cursor.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                    cursor.execute(sql)
                    rows = cursor.fetchall()
        except Exception as error:
            self._log(sql, rows=0, ms=self._elapsed_ms(started), error=str(error))
            raise
        self._log(sql, rows=len(rows), ms=self._elapsed_ms(started), error=None)
        return [{key: _plain(value) for key, value in row.items()} for row in rows]

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def _log(self, sql: str, rows: int, ms: int, error: str | None) -> None:
        entry = {
            "time": datetime.now(timezone.utc).isoformat(),
            "source": self.name,
            "sql": sql,
            "rows": rows,
            "ms": ms,
            "error": error,
        }
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


# --- extracts: database tables copied into the engine ------------------------

def _source_name(sql: str) -> str:
    """The database an extract reads, from its first line: -- source: platform"""
    first_line = sql.splitlines()[0] if sql else ""
    if not first_line.startswith(SOURCE_LINE_PREFIX):
        raise ValueError(f"the first line must be '{SOURCE_LINE_PREFIX} <name>'")
    return first_line[len(SOURCE_LINE_PREFIX):].strip()


def _local(value: object, zone: ZoneInfo) -> object:
    """A timestamp with a time zone -> the same moment as local wall-clock time."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(zone).replace(tzinfo=None)
    return value


def _rows_in_order(table: str, rows: list[dict], zone: ZoneInfo) -> list[tuple]:
    columns = EXTRACT_COLUMNS[table]
    ordered = []
    for row in rows:
        missing = [c for c in columns if c not in row]
        extra = [c for c in row if c not in columns]
        if missing or extra:
            raise ValueError(f"the result does not match the table's shape (missing {missing}, extra {extra})")
        ordered.append(tuple(_local(row[c], zone) for c in columns))
    return ordered


def load_extracts(engine: DuckDBEngine, sources: dict[str, "PostgresSource"], extract_dir: Path,
                  timezone_name: str, report: LoadReport) -> None:
    """Run every extract file and load its result as a table named after the file.

    One extract failing (a database down, a wrong column) does not stop the
    others; that table keeps its previous contents and the report says why.
    """
    zone = ZoneInfo(timezone_name)
    for path in sorted(extract_dir.glob("*.sql")):
        table = path.stem
        try:
            if table not in EXTRACT_COLUMNS:
                raise ValueError(f"'{table}' is not one of the known tables {sorted(EXTRACT_COLUMNS)}")
            sql = path.read_text(encoding="utf-8")
            source_name = _source_name(sql)
            if source_name not in sources:
                raise ValueError(f"the '{source_name}' database is not configured")
            rows = _rows_in_order(table, sources[source_name].query_trusted(sql), zone)
        except Exception as error:
            report.table_errors[table] = f"{path.name}: {error}"
            continue
        engine.load_table(table, EXTRACT_COLUMNS[table], rows)
        report.rows[table] = len(rows)
