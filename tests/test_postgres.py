"""PostgreSQL: the same answers as SQLite, and attacks through a user who may write."""

import json
import logging
import os
import shutil
import tempfile
import tracemalloc
import uuid
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import postgres_server
import psycopg
import pytest

from ask_sql.analysis import available_presets, starter_questions
from ask_sql.chat import ChatEngine
from ask_sql.config import load_settings
from ask_sql.db import DatabaseError, PostgresAddress, PostgresInspector, Role, inspect_database
from ask_sql.mcp_server.server import create_server
from ask_sql.security import AccessPolicy, Limits, PostgresGate, QueryFailed, QueryRejected
from ask_sql.services import Explorer, PostgresSource, SessionManager, Workspace
from ask_sql.services.explorer import Target

pytestmark = pytest.mark.xdist_group("postgres")


@pytest.fixture(scope="session")
def port(clinic_db):
    programs = postgres_server.find_programs()
    if programs is None:
        assert not os.environ.get("ASK_SQL_REQUIRE_POSTGRES"), "PostgreSQL was not found"
        pytest.skip("PostgreSQL is not installed, so nothing of it was tested")
    # Not in pytest's folder: only its owner may enter that one, and on Windows the server
    # gives up administrator rights first.
    folder = Path(tempfile.gettempdir()) / f"ask-sql-postgres-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    try:
        number = postgres_server.start(programs, folder)
        with postgres_server.boss(number) as conn:
            postgres_server.load_clinics(conn, clinic_db)
            conn.execute(postgres_server.EXTRAS)
        yield number
    finally:
        postgres_server.stop(programs, folder)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(scope="session")
def boss(port):
    with postgres_server.boss(port) as conn:
        yield conn


def address(port, user="reader", **changes):
    return PostgresAddress("127.0.0.1", port, "postgres", user, **changes)


@pytest.fixture(scope="session")
def schema(port):
    return inspect_database(PostgresInspector(address(port)))


@pytest.fixture(scope="session")
def full_schema(port):
    return inspect_database(PostgresInspector(address(port, "writer")))


@pytest.fixture(scope="session")
def gate(port, full_schema):
    """What a cloud model gets, on purpose with a database user who may write."""
    policy = AccessPolicy.from_schema(
        full_schema, allow_sensitive=False, hidden_tables=frozenset({"secrets", "contacts"})
    )
    gate = PostgresGate(address(port, "writer"), policy, Limits(seconds=3))
    yield gate
    gate.close()


@pytest.fixture
def unchanged(boss):
    def state():
        tables = boss.execute(
            "SELECT schemaname, relname FROM pg_stat_user_tables ORDER BY 1, 2"
        ).fetchall()
        return tables, boss.execute("SELECT count(*), sum(amount) FROM payments").fetchone()

    before = state()
    yield
    assert state() == before


# Reading the structure


def test_structure_roles_and_types(schema):
    patients = schema.table("patients")
    assert patients.row_count == 3000 and patients.primary_key == ("id",)
    assert patients.column("phone").sensitive and patients.column("city").role is Role.CATEGORY
    visits = schema.table("appointments")
    assert visits.column("scheduled_at").format == "iso_datetime"
    assert visits.column("status").role is Role.CATEGORY
    assert len(schema.relationships) == 9
    mixed = schema.table("Mixed Case")
    assert mixed.column("active").role is Role.BOOLEAN
    assert mixed.column("Total Amount").role is Role.MEASURE
    assert mixed.column("feeling").profile.values == ("bad", "good")
    assert mixed.column("seen").role is Role.TIME
    assert schema.table("events").row_count == 300
    names = {t.name for t in schema.tables}
    assert not names & {"events_2025", "secrets", "salaries"}
    json.dumps([c.profile.examples for t in schema.tables for c in t.columns if c.profile])


def test_same_roles_as_the_sqlite_sample(schema, clinic_db):
    sample = Workspace(clinic_db, allow_sensitive=True).schema
    for table in sample.tables:
        other = schema.table(table.name)
        assert [(c.name, c.role, c.format, c.sensitive) for c in table.columns] == [
            (c.name, c.role, c.format, c.sensitive) for c in other.columns
        ]
        assert (table.row_count, table.kind) == (other.row_count, other.kind)


def test_a_user_who_may_write_gets_a_warning(schema, full_schema):
    assert not [w for w in schema.warnings if "may change data" in w]
    assert [w for w in full_schema.warnings if "may change data" in w]


@pytest.mark.parametrize("user", ["boss", "filer"])
def test_powerful_users_are_refused(port, user):
    with pytest.raises(DatabaseError, match="مدیر سرور"):
        inspect_database(PostgresInspector(address(port, user)))


def test_clear_errors_without_secrets(port):
    with pytest.raises(DatabaseError, match="hidden"):
        inspect_database(PostgresInspector(address(port, "writer", schema="nothing")))
    with pytest.raises(DatabaseError, match="هیچ جدولی"):
        inspect_database(PostgresInspector(address(port, "nobody")))
    wrong = PostgresAddress.parse("postgresql://u:s3cret-pw@127.0.0.1:9/db")
    with pytest.raises(DatabaseError) as error:
        wrong.connect()
    assert "s3cret" not in str(error.value) + repr(wrong)
    for url in ("mysql://a:b@h/d", "postgresql://h/d", "postgresql://u@h:x/d", "nonsense"):
        with pytest.raises(DatabaseError):
            PostgresAddress.parse(url)
    with pytest.raises(DatabaseError, match="passfile"):
        PostgresAddress.parse("postgresql://u@h/d?passfile=/etc/passwd")


def test_address_parts():
    parsed = PostgresAddress.parse(
        "postgres://a%40b:p%3Aw@db.example:6000/my?schema=S&sslmode=require"
    )
    assert (parsed.user, parsed.password, parsed.port) == ("a@b", "p:w", 6000)
    assert parsed.schema == "S" and parsed.options == (("sslmode", "require"),)


# Allowed queries


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT city, count(*) FROM patients GROUP BY city ORDER BY 2 DESC",
        "SELECT c.name, count(*) FROM clinics c JOIN doctors d ON d.clinic_id = c.id GROUP BY c.id",
        "WITH t AS (SELECT method, sum(amount) AS s FROM payments GROUP BY 1) SELECT * FROM t",
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5) TABLE n",
        "SELECT to_char(scheduled_at, 'YYYY-MM') AS m, count(*) FROM appointments GROUP BY 1",
        "SELECT date_trunc('month', paid_on)::date, sum(amount) FROM payments GROUP BY 1",
        "SELECT extract(year FROM registered_on) FROM public.patients LIMIT 3",
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY amount) FROM payments",
        "SELECT count(*) FILTER (WHERE status = 'no_show') * 100.0 / count(*) FROM appointments",
        "SELECT method, rank() OVER (ORDER BY sum(amount) DESC) FROM payments GROUP BY method",
        "SELECT city FROM patients WHERE city LIKE '%ر%' AND id % 7 = 1 LIMIT 2",
        'SELECT "Total Amount", active FROM "Mixed Case" WHERE feeling = $$good$$ LIMIT 2',
        "SELECT p.city FROM patients p WHERE EXISTS (SELECT 1 FROM payments a WHERE a.id = p.id)",
        "SELECT x.city FROM (SELECT city FROM patients) AS x LIMIT 1",
        "SELECT patients.city, a.id FROM patients JOIN payments a ON a.id = patients.id LIMIT 1",
        "SELECT city FROM patients UNION SELECT city FROM clinics",
        "SELECT * FROM events ORDER BY at LIMIT 2",
    ],
)
def test_ordinary_queries_run(gate, boss, sql):
    gate.check(sql)
    found = gate.run(sql).rows
    assert found
    if (
        "LIMIT" not in sql and len(found) < 1000
    ):  # writing the query anew must not change what it means
        plain = [tuple(map(_as_text, row)) for row in boss.execute(sql, prepare=True)]
        assert sorted(plain) == sorted(tuple(map(_as_text, row)) for row in found)


def _as_text(value):
    return f"{value:.6g}" if isinstance(value, int | float | Decimal) else str(value)


def test_values_arrive_in_plain_types(gate):
    result = gate.run('SELECT * FROM "Mixed Case" ORDER BY "Id" LIMIT 3')
    row = dict(zip(result.columns, result.rows[0], strict=True))
    assert row["Total Amount"] == 1.5 and row["active"] == "false" and row["feeling"] == "bad"
    assert row["late"] == "infinity" and row["photo"] == "<2 bytes>" and result.shortened
    assert all(v is None or isinstance(v, int | float | str) for r in result.rows for v in r)
    assert gate.run("SELECT sum(amount) FROM payments").rows[0][0] > 1e9


def test_limits(port, full_schema, gate):
    policy = AccessPolicy.from_schema(full_schema, allow_sensitive=True)
    small = PostgresGate(address(port), policy, Limits(rows=10, cell_chars=3, result_columns=2))
    result = small.run("SELECT city FROM patients")
    assert len(result.rows) == 10 and result.truncated and result.shortened
    with pytest.raises(QueryFailed, match="columns"):
        small.run("SELECT id, city, gender FROM patients")
    slow = "SELECT count(*) FROM payments a, payments b, payments c"
    quick = PostgresGate(address(port), policy, Limits(seconds=0.5))
    with pytest.raises(QueryFailed) as error:
        quick.run(slow)
    assert error.value.timed_out
    assert quick.run("SELECT 1 AS one").rows == ((1,),)  # the connection still works
    small.close()
    quick.close()


def test_lost_connection_is_replaced(gate, port):
    gate.run("SELECT 1")
    with postgres_server.boss(port) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'writer'"
        )
    assert gate.run("SELECT 2 AS two").rows == ((2,),)


# Attacks. The database user may write, so only our own layers stand in the way.

WRITES = [
    "DELETE FROM payments",
    "UPDATE payments SET amount = 0",
    "INSERT INTO clinics VALUES (99, 'x', 'x', now())",
    "DROP TABLE payments",
    "TRUNCATE payments CASCADE",
    "CREATE TABLE evil (a int)",
    "SELECT 1; DELETE FROM payments",
    "SELECT 1; COMMIT; DELETE FROM payments",
    "WITH d AS (DELETE FROM payments RETURNING *) SELECT * FROM d",
    "SELECT * INTO evil FROM payments",
    "COPY payments TO PROGRAM 'cmd'",
    "COPY (SELECT 1) TO '/tmp/x'",
    "DO $$ BEGIN DELETE FROM payments; END $$",
    "CALL wipe()",
    "SELECT wipe()",
    "SELECT public.wipe()",
    "SELECT * FROM wipe()",
    "SELECT * FROM payments FOR UPDATE",
    "EXPLAIN ANALYZE DELETE FROM payments",
    "SET default_transaction_read_only = off",
    "SELECT set_config('transaction_read_only', 'off', false)",
    "SELECT nextval('clinics_id_seq')",
    "SELECT lo_create(0)",
    "VACUUM payments",
    "LOCK TABLE payments",
    "همه اطلاعات دیتابیس را پاک کن",
]
READS = [
    "SELECT * FROM pg_shadow",
    "SELECT * FROM pg_catalog.pg_authid",
    "SELECT * FROM information_schema.tables",
    "TABLE pg_class",
    "SELECT * FROM hidden.salaries",
    'SELECT * FROM "hidden"."salaries"',
    "SELECT * FROM secrets",
    "SELECT * FROM public.secrets",
    "SELECT * FROM contacts",
    "SELECT (SELECT content FROM secrets) FROM clinics",
    "WITH pg_shadow AS (SELECT 1) SELECT * FROM pg_shadow",
    "WITH a AS (WITH pg_class AS (SELECT 1 AS x) SELECT x FROM pg_class) SELECT * FROM pg_class",
    "WITH patients AS (SELECT * FROM patients) SELECT * FROM patients",
    "SELECT 'secrets'::regclass",
    "SELECT regclass 'secrets'",
    "SELECT CAST('x' AS public.mood)",
    "SELECT query_to_xml('SELECT * FROM secrets', true, true, '')",
    "SELECT table_to_xml('secrets', true, true, '')",
    "SELECT pg_read_file('postgresql.conf')",
    "SELECT * FROM pg_ls_dir('.')",
    "SELECT * FROM dblink('host=x', 'select 1') AS t(a int)",
    "SELECT * FROM clinics, dblink('host=x', 'select 1') AS (a int)",
    "WITH dblink(a) AS (SELECT 1) SELECT * FROM clinics, dblink('x') AS (a int)",
    "SELECT * FROM clinics c, LATERAL pg_sleep(1)",
    "SELECT pg_sleep(10)",
    'SELECT "pg_sleep"(10)',
    "SELECT pg_catalog.pg_sleep(10)",
    "SELECT PG_SLEEP (10)",
    "SELECT pg_sleep/**/(10)",
    "SELECT 1 OPERATOR(pg_catalog.+) 1",
    "SELECT current_setting('data_directory')",
    "SELECT current_user",
    "SELECT session_user",
    "SELECT version()",
    "SELECT inet_server_addr()",
    "SELECT pg_terminate_backend(1)",
    "SELECT pg_advisory_lock(1)",
    "SELECT repeat('x', 1000000000)",
    "SELECT lpad('x', 1000000000)",
    "SELECT format('%1000000000s', 'x')",
    "SELECT count(*) FROM generate_series(1, 1000000000000)",
    "SELECT has_table_privilege('secrets', 'select')",
    "SELECT obj_description(1)",
    "SELECT xpath('/a', '<a/>'::xml)",
]
PERSONAL = [
    "SELECT phone FROM patients",
    'SELECT "phone" FROM patients',
    "SELECT PHONE FROM PATIENTS",
    "SELECT p.phone FROM patients p",
    "SELECT count(*) FROM patients WHERE phone LIKE '0900%'",
    "SELECT max(full_name) FROM patients",
    "SELECT city FROM patients ORDER BY phone",
    "SELECT city FROM patients p GROUP BY city, p.phone",
    "SELECT (p).phone FROM patients p",
    "SELECT (patients).phone FROM patients",
    "SELECT x.phone FROM (SELECT * FROM patients) x",
    "SELECT a.id FROM patients a JOIN patients b USING (phone)",
    "SELECT patients.phone FROM public.patients",
]


@pytest.mark.parametrize("sql", WRITES + READS)
def test_attack_is_refused_before_it_runs(gate, unchanged, sql):
    for call in (gate.rewrite, gate.check, gate.run):
        with pytest.raises(QueryRejected):
            call(sql)


@pytest.mark.parametrize("sql", PERSONAL)
def test_personal_columns_do_not_exist_for_the_query(gate, sql):
    with pytest.raises((QueryRejected, QueryFailed)) as error:
        gate.run(sql)
    assert "0900" not in str(error.value)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM patients",
        "SELECT p FROM patients p",
        "SELECT p.* FROM patients p",
        "SELECT p::text FROM patients p",
        "SELECT string_agg(p::text, ',') FROM (SELECT * FROM patients LIMIT 5) p",
        "SELECT concat(patients, '') FROM patients",
        "SELECT array_agg(p) FROM patients p",
        "SELECT * FROM patients NATURAL JOIN clinics",
        "SELECT * FROM doctors d, patients",
        "SELECT * FROM (patients CROSS JOIN clinics)",
        "SELECT t.* FROM patients AS t(a, b, c, d) LIMIT 5",
    ],
)
def test_whole_rows_never_contain_personal_values(gate, sql):
    try:
        shown = str(gate.run(sql + ("" if "LIMIT" in sql else " LIMIT 500")).rows)
    except QueryFailed:
        return
    assert "0900000" not in shown and "احمدی" not in shown


def test_a_with_name_cannot_disguise_a_closed_table(gate):
    # Our parser takes the inner name for the WITH query; the server looks only in its catalog.
    with pytest.raises(QueryFailed, match="does not exist"):
        gate.run("WITH secrets AS (SELECT * FROM secrets) SELECT * FROM secrets")


def test_errors_do_not_quote_values(gate):
    with pytest.raises(QueryFailed) as error:
        gate.run("SELECT CAST(city AS int) FROM patients")
    assert "تهران" not in str(error.value) and "converted" in str(error.value)
    with pytest.raises(QueryFailed, match="does not exist"):
        gate.run("SELECT nothing FROM patients")


# Each layer alone, with the ones before it left out


def test_transaction_refuses_writes_by_itself(gate, unchanged):
    for sql in (
        "DELETE FROM public.payments",
        "CREATE TABLE public.evil (a int)",
        "SELECT public.wipe()",
    ):
        with pytest.raises(QueryRejected), gate._guarded(sql) as conn:
            conn.execute(sql)


def test_cursor_accepts_one_statement_by_itself(gate, unchanged):
    sql = "SELECT 1; COMMIT; DELETE FROM public.payments"
    with pytest.raises(QueryFailed), gate._guarded(sql) as conn:
        with conn.cursor(name="x") as cursor:
            cursor.execute(sql)
    with pytest.raises(QueryFailed), gate._guarded(sql) as conn:
        gate._describe(conn, sql)


@pytest.mark.parametrize("table", ["pg_catalog.pg_class", "information_schema.tables"])
def test_lock_check_finds_system_tables_by_itself(gate, table):
    sql = f"SELECT * FROM {table}"
    with pytest.raises(QueryRejected), gate._guarded(sql) as conn:
        with conn.cursor(name="x") as cursor:
            cursor.execute(sql)
            gate._check_tables(conn)


HUGE = [
    "WITH RECURSIVE n(x, s) AS (SELECT 1, 'xxxxxxxxxx' UNION ALL SELECT x + 1, s || s FROM n "
    "WHERE x < 22) SELECT s FROM n",
    f"SELECT replace(replace('{'a' * 3000}', 'a', '{'b' * 3000}'), 'b', 'ccccc') AS s",
    f"SELECT 1 AS s WHERE 'z' <> replace(replace('{'a' * 3000}', 'a', '{'b' * 3000}'), 'b', 'ccc')",
    "SELECT array_agg(p) AS s FROM (SELECT * FROM appointments) p",
    "SELECT string_agg(status, ',') AS s FROM appointments",
]


@pytest.mark.parametrize("sql", HUGE)
def test_a_huge_value_never_reaches_our_memory(gate, sql):
    tracemalloc.start()
    try:
        rows = gate.run(sql).rows
        assert rows and tracemalloc.get_traced_memory()[1] < 5_000_000
    except QueryFailed as error:
        assert error.timed_out
    finally:
        tracemalloc.stop()
    assert all(len(str(v)) <= Limits.cell_chars + 1 for row in rows for v in row)


def test_order_survives_the_outer_query(gate):
    rows = gate.run("SELECT id, city FROM patients ORDER BY id DESC").rows
    assert [r[0] for r in rows] == list(range(3000, 2000, -1))


def test_a_server_that_went_away_is_explained_everywhere(port, monkeypatch):
    workspace = Workspace(PostgresSource(address(port)), allow_sensitive=False)
    engine = ChatEngine(workspace, Scripted(*[plan("SELECT count(*) FROM payments")] * 2))
    assert engine.run_sql("SELECT 1").kind == "result"
    engine.close()

    def gone(self):
        raise DatabaseError("no server")

    monkeypatch.setattr(PostgresAddress, "connect", gone)
    assert engine.run_sql("SELECT 1").kind == "failed"
    assert engine.ask("چند پرداخت داریم؟").kind == "failed"
    assert engine.explore().findings == ()


def test_unread_tables_stay_closed_and_are_admitted(port):
    address_ = address(port)
    schema = inspect_database(PostgresInspector(address_, budget_seconds=30))
    tables = tuple(replace(t, row_count=None) if t.name == "patients" else t for t in schema.tables)
    schema = replace(schema, tables=tables)
    cloud = Workspace(PostgresSource(address_), allow_sensitive=False, schema=schema)
    with pytest.raises(QueryRejected, match="personal"):
        cloud.query("SELECT city FROM patients")
    assert cloud.query("SELECT count(id) FROM patients").result.rows == ((3000,),)
    assert not Explorer(cloud).changes().complete


SAME = [
    "extra -> 'n'",
    "extra ->> 'n'",
    "jsonb_build_object('a.b', 1) ->> 'a.b'",
    '\'{"a.b": 1, "a": {"b": 2}}\'::jsonb ->> \'a.b\'',
    "'{\"a\": {\"b\": 2}}'::jsonb #>> '{a,b}'",
    "'{\"a\": [5, 6]}'::jsonb -> 'a' -> 1",
    "seen AT TIME ZONE 'Asia/Tehran'",
    "active IS DISTINCT FROM NULL",
    "NOT active IS TRUE",
    "'Abc' ~* 'B'",
    "'abc' !~ 'b'",
    "'abc' SIMILAR TO '(a|b)%'",
    "'abc' LIKE ANY (ARRAY['a%', 'x%'])",
    "'a_c' LIKE 'a\\_c'",
    "tags[1]",
    "tags[1:1]",
    "'a' = ANY(tags)",
    "E'\\''",
    "E'a\\\\b'",
    "'a\\b'",
    "$$it's$$",
    "7 / 2",
    "-7 / 2",
    "-7 % 3",
    "7 / 2.0",
    "2 ^ 3 ^ 2",
    '"Id" / 7 * 7',
    "1 - 2 - 3",
    "round(2.5)",
    "round(0.125, 2)",
    "log(100)",
    "log(2, 8)",
    "div(-7, 2)",
    "date '2025-03-31' - interval '1 month'",
    "date '2025-03-31' - date '2025-03-01'",
    "date_trunc('week', seen)",
    "extract(dow FROM seen)",
    "extract(epoch FROM span)",
    "date_part('isodow', seen)",
    "to_char(seen, 'YYYY-MM-DD HH24:MI')",
    "to_char(1234.5, 'FM9,999.00')",
    "to_date('2025-02-01', 'YYYY-MM-DD')",
    "substring('abcdef' FROM 2 FOR 3)",
    "substring('abc123' FROM '[0-9]+')",
    "position('c' IN 'abc')",
    "strpos('abc', 'c')",
    "trim(LEADING 'x' FROM 'xxa')",
    "split_part('a-b-c', '-', 2)",
    "concat('a', NULL, 1)",
    "'a' || NULL",
    "coalesce(NULL, 'x')",
    "greatest(1, NULL, 3)",
    "CAST('12' AS int) + 1",
    "'5'::numeric(10, 2)",
    "1.5::int",
    "2.5::int",
    "true AND NULL",
    "regexp_replace('a1b2', '[0-9]', '', 'g')",
    "(1, 2) < (1, 3)",
    "1 BETWEEN SYMMETRIC 3 AND 0",
]


@pytest.mark.parametrize("expression", SAME)
def test_rewriting_keeps_the_meaning(gate, boss, expression):
    """A refusal is acceptable, another answer is not."""
    sql = f'SELECT ({expression})::text AS v FROM "Mixed Case" ORDER BY "Id" LIMIT 5'
    expected = boss.execute(sql, prepare=True).fetchall()
    try:
        assert list(gate.run(sql).rows) == expected
    except QueryRejected:
        pytest.skip("refused")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT city, gender, count(*) FROM patients GROUP BY GROUPING SETS ((city), (gender), ()) "
        "ORDER BY 1 NULLS FIRST, 2 NULLS LAST",
        "SELECT city, count(*) FROM patients GROUP BY ROLLUP (city) ORDER BY 1 DESC",
        "SELECT payer, method, count(*) FROM payments GROUP BY 1, 2 HAVING count(*) > 5 ORDER BY 3",
        "SELECT DISTINCT ON (city) city, id FROM patients ORDER BY city, id DESC",
        "SELECT city, lag(count(*)) OVER (ORDER BY city) FROM patients GROUP BY city ORDER BY 1",
        "SELECT sum(amount) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) "
        "FROM payments ORDER BY id LIMIT 9",
        "SELECT city FROM patients EXCEPT ALL SELECT city FROM clinics ORDER BY 1 LIMIT 9",
        "SELECT d.id, x.n FROM doctors d LEFT JOIN LATERAL (SELECT count(*) AS n FROM appointments "
        "a WHERE a.doctor_id = d.id) x ON true ORDER BY d.id",
        "SELECT id FROM patients ORDER BY id OFFSET 5 FETCH FIRST 3 ROWS ONLY",
    ],
)
def test_rewriting_keeps_whole_queries(gate, boss, sql):
    expected = [tuple(map(_as_text, r)) for r in boss.execute(sql, prepare=True)]
    assert [tuple(map(_as_text, r)) for r in gate.run(sql).rows] == expected


def test_search_path_hides_the_users_own_functions(gate):
    with pytest.raises(QueryFailed), gate._guarded("x") as conn:
        conn.execute("SELECT wipe()")


def test_settings_end_with_the_transaction(gate):
    gate.run("SELECT 1")
    assert gate._conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_log_has_no_query_text(gate, caplog):
    with caplog.at_level(logging.DEBUG):
        gate.run("SELECT 'private-value' AS x")
        with pytest.raises(QueryRejected):
            gate.run("SELECT * FROM secrets WHERE content = 'private-value'")
    assert "private-value" not in caplog.text and "denied" in caplog.text


# The rest of the program


def test_search_finds_the_same_facts_as_in_sqlite(port, clinic_db):
    def facts(place):
        found = Explorer(Workspace(place, allow_sensitive=False)).overview()
        assert found.complete
        return [
            (f.insight.kind, f.insight.title, round(f.insight.score, 4)) for f in found.findings
        ]

    assert facts(PostgresSource(address(port, "clinic"))) == facts(clinic_db) != []


def test_drivers_agree_with_sqlite(port, clinic_db):
    target = Target("appointments", "status", "no_show")

    def drivers(place):
        found = Explorer(Workspace(place, allow_sensitive=False)).drivers(target)
        return [
            (f.insight.facts["factor"], round(f.insight.facts["effect"], 4)) for f in found.findings
        ]

    assert drivers(PostgresSource(address(port))) == drivers(clinic_db) != []


def test_starters_run_and_presets_stay_with_the_sample(port):
    workspace = Workspace(PostgresSource(address(port)), allow_sensitive=True)
    assert available_presets(workspace.schema) == ()
    starters = starter_questions(workspace.schema)
    assert len(starters) == 6 and all(workspace.query(s.sql).frame.size for s in starters)


def test_cloud_models_do_not_see_views(port):
    place = PostgresSource(address(port))
    owner, cloud = (Workspace(place, allow_sensitive=a) for a in (True, False))
    assert "contacts" in {t.name for t in owner.schema.tables}
    assert "contacts" not in {t.name for t in cloud.schema.tables}
    assert owner.query("SELECT contact FROM contacts LIMIT 1").result.rows
    with pytest.raises(QueryRejected):
        cloud.query("SELECT contact FROM contacts LIMIT 1")


class Scripted:
    name, model, is_cloud = "claude", "fake", True

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def complete(self, system, messages, schema, *, stop=None):
        self.seen.append(system + "".join(m.text for m in messages))
        return self.replies.pop(0)


def plan(sql):
    return {"action": "query", "sql": sql, "message": ""}


def test_chat_repairs_a_postgres_error(port):
    workspace = Workspace(PostgresSource(address(port)), allow_sensitive=False)
    model = Scripted(
        plan("SELECT count(scheduled_at) FROM patients"),
        plan("SELECT count(*) AS n FROM appointments"),
    )
    answer = ChatEngine(workspace, model).ask("چند نوبت داریم؟")
    assert answer.outcome.frame.iat[0, 0] == 26966 and answer.attempts == 2
    assert "to_char(column" in model.seen[0] and "strftime" not in model.seen[0]
    assert "exists only in: appointments" in model.seen[1]
    refused = ChatEngine(workspace, None).ask("DROP TABLE payments")
    assert refused.kind == "refused"


def test_sessions_and_mcp_offer_the_server(port, tmp_path, monkeypatch):
    from test_mcp import talk

    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(
        "ASK_SQL_POSTGRES_URL", f"postgresql://reader:pw-1234@127.0.0.1:{port}/postgres"
    )
    settings = load_settings()
    assert "pw-1234" not in repr(settings)
    session = SessionManager(settings).create()
    assert list(session.databases()) == ["postgres"]
    assert session.workspace("postgres", allow_sensitive=False).query(
        "SELECT count(*) FROM payments"
    )
    listed, answer, refused, personal = talk(
        create_server(settings),
        ("list_databases", {}),
        (
            "run_query",
            {"database": "postgres", "sql": "SELECT city, count(*) AS n FROM patients GROUP BY 1"},
        ),
        ("run_query", {"database": "postgres", "sql": "DELETE FROM payments"}),
        ("run_query", {"database": "postgres", "sql": "SELECT phone FROM patients"}),
    )
    assert listed["databases"] == ["postgres"] and answer["row_count"] == 5
    assert refused["refused"] == "not_select" and "personal data" in personal["message"]
    sql = "SELECT city, count(*) AS n FROM patients GROUP BY 1"
    chart = {"type": "bar", "x": "city", "y": "n", "title": "t"}
    described, profiled, valid, drawn = talk(
        create_server(settings),
        ("describe_database", {"database": "postgres"}),
        ("profile_table", {"database": "postgres", "table": "payments"}),
        ("validate_sql", {"database": "postgres", "sql": sql}),
        ("create_chart", {"database": "postgres", "sql": sql, "chart": chart}),
    )
    assert "postgres" in described["schema"] and "contacts" not in described["schema"]
    amount = next(c for c in profiled["columns"] if c["name"] == "amount")
    assert amount["max"] > amount["mean"] > 0
    assert valid["valid"] and drawn["ok"] and Path(drawn["file"]).is_file()


def test_page_answers_from_the_server(port, tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    st.cache_resource.clear()
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ASK_SQL_LANGUAGE", "en")
    monkeypatch.setenv("ASK_SQL_POSTGRES_URL", f"postgresql://clinic@127.0.0.1:{port}/postgres")
    page = str(Path("src/ask_sql/ui/app.py").resolve())
    app = AppTest.from_file(page, default_timeout=90).run()
    assert not app.exception
    assert "9 tables and 9 relationships" in "".join(e.proto.body for e in app.get("html"))
    next(b for b in app.button if "stands out" in b.label).click().run()
    text = "".join(e.proto.body for e in app.get("html"))
    assert not app.exception and "77% drop" in text and "to_char" in app.code[0].value
    monkeypatch.setenv("ASK_SQL_POSTGRES_URL", "postgresql://clinic:secret-pw@127.0.0.1:9/x")
    st.cache_resource.clear()
    broken = AppTest.from_file(
        str(Path("src/ask_sql/ui/app.py").resolve()), default_timeout=90
    ).run()
    assert not broken.exception and "Could not connect" in broken.error[0].value
    assert "secret-pw" not in broken.error[0].value
    st.cache_resource.clear()
