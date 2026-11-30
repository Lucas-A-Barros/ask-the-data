"""The demo loader replaces the live tables only after every new table loaded."""

import pytest

from load_snowflake import load

TABLES = {"roles": (["role_id"], [("R1",)]), "clients": (["client_name"], [("Acme",)])}


class FakeCursor:
    def __init__(self, fail_on=None):
        self.statements, self.fail_on = [], fail_on

    def execute(self, sql, params=None):
        self.statements.append(sql)

    def executemany(self, sql, rows):
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("network dropped")
        self.statements.append(sql)


def test_a_failed_load_leaves_the_live_tables_alone():
    cur = FakeCursor(fail_on="clients__new")
    with pytest.raises(RuntimeError):
        load(cur, TABLES)
    touched = [s for s in cur.statements if "swap" in s or "_load_log" in s]
    assert touched == []


def test_a_good_load_swaps_every_table_then_records_the_time():
    cur = FakeCursor()
    load(cur, TABLES)
    swaps = [i for i, s in enumerate(cur.statements) if "swap with" in s]
    inserts = [i for i, s in enumerate(cur.statements) if s.startswith("insert into") and "__new" in s]
    assert len(swaps) == 2 and max(inserts) < min(swaps)
    assert "_load_log" in cur.statements[-1]
