import pytest

from askdata.sql_guard import GuardError, guard_sql

ALLOW = {"roles": ["*"], "candidates": ["id", "first_name", "last_name"]}


@pytest.mark.parametrize("sql", [
    "delete from roles",
    "update roles set status = 'x'",
    "insert into roles (id) values (1)",
    "drop table roles",
    "select 1; select 2",
    "select * from roles; drop table roles",
    "with x as (update roles set status = 'x' returning 1) select * from x",
    "select * from invoices",                      # table not allowed
    "select id from public.invoices",              # schema-qualified, still not allowed
    "select email from candidates",                # column not allowed
    "select c.email from candidates c",            # same, through an alias
    "select * from candidates",                    # star on a restricted table
    "select c.* from candidates c",
    "select id from roles where id in (select id from invoices)",   # hidden in a subquery
    "select c.email from candidates c where exists (select 1 from roles c)",  # alias reused for a looser table
    "select candidates.email from candidates, roles candidates",
    "select pg_read_file('/etc/passwd')",
    "select pg_sleep(60) from roles",
    "select id into new_table from roles",
    "copy roles to '/tmp/x.csv'",
    "set statement_timeout = 0",
    "",
    "   ",
    "this is not sql at all",
    # the same table or alias spelled in another case (unquoted names are case-insensitive)
    "select C.email from candidates c",
    "select c.email from candidates C",
    "select Candidates.email from candidates",
    "select max(CANDIDATES.email) from candidates",
    "select r.id, C.email from roles r join candidates c on c.id = r.id",
    "select EMAIL from candidates",
    "select * from CANDIDATES",
    "select id from INVOICES",
    # a prefix that names no table in the query
    "select x.email from candidates c",
    # functions that run SQL text or read whole tables, and other unknown functions
    "select table_to_xml('candidates', true, false, '')",
    "select query_to_xml_and_xmlschema('select email from candidates', true, false, '')",
    "select database_to_xml(true, false, '')",
    "select * from ts_stat('select to_tsvector(email) from candidates')",
    "select current_setting('data_directory')",
    "select dblink_connect('host=x')",
    "select * from pg_stat_get_activity(null)",
    "select id from roles, lateral pg_stat_get_activity(null) a",
])
def test_guard_refuses(sql):
    with pytest.raises(GuardError):
        guard_sql(sql, ALLOW)


@pytest.mark.parametrize("sql", [
    "select * from identifier('other_db.public.secret')",
    "select * from table(identifier('snowflake.account_usage.users'))",
    "select system$wait(100)",
    "select system$cancel_all_queries(1)",
])
def test_guard_refuses_on_snowflake(sql):
    with pytest.raises(GuardError):
        guard_sql(sql, ALLOW, dialect="snowflake")


@pytest.mark.parametrize("sql, dialect", [
    ("select R.id, c.first_name from ROLES R join candidates c on c.id = R.id", "postgres"),
    ("select n from generate_series(1, 3) as g(n)", "postgres"),
    ("select x from unnest(array[1, 2]) as u(x)", "postgres"),
    ("select age(now()), date_part('year', now()) from roles", "duckdb"),
    ("select iff(id > 1, 1, 0), dateadd(day, 1, current_date) from roles", "snowflake"),
    ("select x.n from (select count(*) as n from roles) x", "postgres"),
])
def test_guard_still_allows_ordinary_queries(sql, dialect):
    guard_sql(sql, ALLOW, dialect=dialect)


def test_guard_adds_a_row_limit():
    assert guard_sql("select id from roles", ALLOW).upper().endswith("LIMIT 200")


def test_guard_lowers_a_larger_limit():
    safe = guard_sql("select id from roles limit 100000", ALLOW).upper()
    assert "LIMIT 200" in safe and "100000" not in safe


def test_guard_keeps_a_smaller_limit():
    assert guard_sql("select id from roles limit 5", ALLOW).upper().endswith("LIMIT 5")


def test_guard_allows_cte_join_and_allowed_columns():
    sql = ("with r as (select id from roles) "
           "select c.first_name, c.last_name from candidates c join r on r.id = c.id")
    guard_sql(sql, ALLOW)


def test_guard_allows_union_and_aggregates():
    guard_sql("select count(*) as n from roles union all select count(id) from candidates", ALLOW)


def test_count_star_on_a_restricted_table_is_fine():
    guard_sql("select count(*) from candidates", ALLOW)


def test_unqualified_column_in_a_join_with_a_restricted_table_is_refused():
    # "email" has no table prefix, so it could come from candidates: refuse rather than guess.
    with pytest.raises(GuardError, match="email"):
        guard_sql("select email from roles r join candidates c on c.id = r.id", ALLOW)


def test_guard_error_names_the_table():
    with pytest.raises(GuardError, match="invoices"):
        guard_sql("select * from invoices", ALLOW)


def test_guard_error_for_writes_says_only_select():
    with pytest.raises(GuardError, match="SELECT"):
        guard_sql("delete from roles", ALLOW)
