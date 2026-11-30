"""Load the synthetic demo tables into Snowflake.

Run once (and again whenever generate.py changes):
    python -m uv run python profiles/demo/load_snowflake.py

Uses the SNOWFLAKE_ settings from .env, switched to the loader role; the agent
itself connects with the read-only role.
"""

import sys

import snowflake.connector

from askdata.config import load_settings
from askdata.store import column_type
from generate import generate

LOADER_ROLE = "ASKDATA_LOADER"
DEMO_DATABASE = "ASKDATA_DEMO"


def load(cur, tables: dict[str, tuple[list[str], list[tuple]]]) -> None:
    """Build every table as <name>__new, then swap them in, then record the load time.

    A failure while loading leaves the live tables and their load time as they were.
    shortcut: the swaps run one by one (seconds), so a failure during them can still mix old and new.
    """
    for name, (columns, rows) in tables.items():
        # The DuckDB type names (BIGINT, DOUBLE, VARCHAR, DATE, TIMESTAMP, BOOLEAN) are valid Snowflake types too.
        types = [column_type([row[i] for row in rows]) for i in range(len(columns))]
        cur.execute(f"create or replace table {name}__new ({', '.join(f'{c} {t}' for c, t in zip(columns, types))})")
        if rows:
            cur.executemany(f"insert into {name}__new values ({', '.join(['%s'] * len(columns))})", rows)
        print(f"{name}: {len(rows)} rows")
    for name in tables:
        cur.execute(f"create table if not exists {name} like {name}__new")  # a first run has nothing to swap with
        cur.execute(f"alter table {name} swap with {name}__new")
        cur.execute(f"drop table {name}__new")
    cur.execute("create table if not exists _load_log (loaded_at timestamp_tz)")
    cur.execute("insert into _load_log select current_timestamp()")


def main() -> None:
    params = {**load_settings().snowflake, "role": LOADER_ROLE}
    if params.get("database", "").upper() != DEMO_DATABASE:
        sys.exit(f"SNOWFLAKE_DATABASE must be {DEMO_DATABASE}: this script replaces every table it loads.")
    with snowflake.connector.connect(**params) as conn, conn.cursor() as cur:
        load(cur, generate())
    # The reader role gets SELECT on new tables through a future grant set up with the account.


if __name__ == "__main__":
    main()
