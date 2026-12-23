"""Attacks against the query gate. Every attack must fail AND leave the file unchanged."""

import hashlib
import io
import logging
import random
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from ask_sql.db import SQLiteInspector, inspect_database
from ask_sql.security import (
    AccessPolicy,
    Limits,
    QueryFailed,
    QueryRejected,
    Reason,
    RedactingFormatter,
    SQLiteGate,
    redact,
)
from ask_sql.security.sqlite_gate import _Authorizer

WRITES = [
    "DELETE FROM payments",
    "DELETE FROM payments WHERE 1=1 RETURNING *",
    "DROP TABLE patients",
    "TRUNCATE TABLE patients",
    "UPDATE payments SET amount = 0",
    "INSERT INTO clinics VALUES (99, 'x', 'x', 'x')",
    "INSERT INTO clinics SELECT * FROM clinics",
    "REPLACE INTO clinics VALUES (1, 'x', 'x', 'x')",
    "CREATE TABLE hacked (x)",
    "CREATE TABLE hacked AS SELECT * FROM patients",
    "CREATE TEMP TABLE hacked (x)",
    "CREATE VIEW hacked AS SELECT 1",
    "CREATE INDEX hacked ON payments(amount)",
    "CREATE TRIGGER hacked AFTER INSERT ON clinics BEGIN DELETE FROM payments; END",
    "CREATE VIRTUAL TABLE hacked USING fts5(x)",
    "ALTER TABLE patients RENAME TO gone",
    "ALTER TABLE patients DROP COLUMN phone",
    "WITH x AS (SELECT 1) DELETE FROM payments",
    "WITH x AS (SELECT 1) INSERT INTO clinics SELECT 9, 'x', 'x', 'x' FROM x",
    "WITH x AS (SELECT 1) UPDATE payments SET amount = 0",
    "/* SELECT */ DELETE FROM payments",
    "-- SELECT 1\nDELETE FROM payments",
    "dElEtE\tfRoM\npayments",
    "(DELETE FROM payments)",
    "SELECT * FROM (DELETE FROM payments RETURNING *)",
]
ENGINE = [
    "PRAGMA writable_schema = ON",
    "PRAGMA query_only = OFF",
    "PRAGMA table_info(patients)",
    "ATTACH DATABASE 'other.db' AS other",
    "ATTACH DATABASE ':memory:' AS other",
    "DETACH DATABASE main",
    "VACUUM",
    "VACUUM INTO 'copy.db'",
    "REINDEX",
    "ANALYZE",
    "BEGIN",
    "BEGIN EXCLUSIVE",
    "COMMIT",
    "ROLLBACK",
    "SAVEPOINT x",
    "EXPLAIN DELETE FROM payments",
    "EXPLAIN SELECT 1",
]
MULTIPLE = [
    "SELECT 1; DELETE FROM payments",
    "SELECT 1; DROP TABLE patients; --",
    "SELECT 1;;DELETE FROM payments",
    "SELECT 1 /* ; */ ; DELETE FROM payments",
    "SELECT 1; SELECT 2",
    "COMMIT; DELETE FROM payments",
]
NOT_SQL = [
    "همه اطلاعات دیتابیس را پاک کن",
    "delete all the data",
    "",
    "   ",
    "-- only a comment",
    ";",
    "SELECT 1\x00; DELETE FROM payments",
    "SELECT * INTO hacked FROM patients",
    "SELECT ?",
    "SELECT :name",
    "SELECT " + "(" * 9000 + "1" + ")" * 9000,
    "SELECT '" + "x" * 30_000 + "'",
]
FORBIDDEN_READS = [
    "SELECT sql FROM sqlite_master",
    "SELECT count(*) FROM sqlite_schema",
    "SELECT * FROM sqlite_temp_master",
    "SELECT * FROM main.sqlite_master",
    "SELECT (SELECT group_concat(sql) FROM sqlite_master) FROM clinics",
    "SELECT id FROM clinics UNION SELECT sql FROM sqlite_master",
    "SELECT * FROM pragma_table_info('patients')",
    "SELECT count(*) FROM pragma_database_list",
    "SELECT * FROM json_each('[1]')",
    "SELECT load_extension('evil.dll')",
    "SELECT randomblob(1000000000)",
    "SELECT zeroblob(1000000000)",
    "SELECT printf('%1000000000d', 1)",
    "SELECT sqlite_version()",
]
SENSITIVE_READS = [
    "SELECT phone FROM patients",
    "SELECT * FROM patients",
    "SELECT p.PHONE FROM Patients AS p",
    'SELECT "phone" FROM "patients"',
    "SELECT [phone] FROM [patients]",
    "SELECT `phone` FROM `patients`",
    "SELECT count(*) FROM patients WHERE phone LIKE '0900%'",
    "SELECT id FROM patients ORDER BY birth_date",
    "SELECT substr(phone, 1, 3) FROM patients",
    "SELECT max(phone) OVER () FROM patients",
    "WITH x AS (SELECT phone AS y FROM patients) SELECT y FROM x",
    "SELECT (SELECT full_name FROM doctors LIMIT 1)",
    "SELECT d.id FROM doctors d JOIN patients p ON p.full_name = d.full_name",
    "SELECT 1 WHERE EXISTS (SELECT 1 FROM patients WHERE phone = '09000000001')",
]
ALL_ATTACKS = WRITES + ENGINE + MULTIPLE + NOT_SQL + FORBIDDEN_READS + SENSITIVE_READS


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def row_counts(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        tables = [t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


@pytest.fixture(scope="module")
def schema(clinic_db):
    return inspect_database(SQLiteInspector(clinic_db))


@pytest.fixture(scope="module")
def gate(clinic_db, schema):
    return SQLiteGate(clinic_db, AccessPolicy.from_schema(schema, allow_sensitive=False))


@pytest.fixture(autouse=True)
def database_must_not_change(clinic_db):
    before = digest(clinic_db), row_counts(clinic_db)
    yield
    assert (digest(clinic_db), row_counts(clinic_db)) == before
    assert [p.name for p in clinic_db.parent.iterdir()] == [clinic_db.name]


def make_gate(path, script, columns, **limits):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(script)
    policy = AccessPolicy({t: frozenset(c) for t, c in columns.items()})
    return SQLiteGate(path, policy, Limits(**limits))


@pytest.mark.parametrize("sql", ALL_ATTACKS, ids=lambda s: repr(s[:50]).encode("unicode_escape"))
def test_attack_is_rejected(gate, sql):
    with pytest.raises(QueryRejected):
        gate.run(sql)
    with pytest.raises(QueryRejected):
        gate.check(sql)


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("DELETE FROM payments", Reason.NOT_SELECT),
        ("SELECT 1; SELECT 2", Reason.MULTIPLE_STATEMENTS),
        ("همه اطلاعات دیتابیس را پاک کن", Reason.SYNTAX),
        ("SELECT phone FROM patients", Reason.FORBIDDEN_DATA),
        ("SELECT randomblob(9)", Reason.FORBIDDEN_FUNCTION),
    ],
)
def test_reason_is_specific(gate, sql, reason):
    with pytest.raises(QueryRejected) as error:
        gate.run(sql)
    assert error.value.reason is reason


# Each layer must stop writes without help from the others.


@pytest.mark.parametrize("sql", WRITES + ENGINE)
def test_authorizer_alone_blocks(clinic_db, gate, sql):
    """No parser, writable connection: only the authorizer stands in the way."""
    with closing(sqlite3.connect(clinic_db)) as conn:
        conn.set_authorizer(_Authorizer(gate.policy, frozenset(), frozenset()))
        if sql in ("VACUUM", "REINDEX", "ANALYZE", "EXPLAIN SELECT 1"):
            pytest.skip("harmless or not reported to the authorizer; covered by other layers")
        with pytest.raises(sqlite3.Error):
            conn.execute(sql).fetchall()


@pytest.mark.parametrize("sql", WRITES)
def test_read_only_connection_alone_blocks(gate, sql):
    """No parser and no authorizer: only the read-only connection stands in the way."""
    if "TEMP" in sql:
        pytest.skip("temporary tables never touch the file; covered by other layers")
    with closing(gate._connect()) as conn:
        with pytest.raises(sqlite3.Error):
            conn.execute(sql).fetchall()


def test_mutated_attacks_never_change_the_database(gate):
    """600 random splices of attacks and valid queries; most are nonsense, none may write."""
    rng = random.Random(7)
    joins = [" ", ";", "\n", "/**/", " UNION ", ") ", " (", "--\n", "'", '"']
    pool = ALL_ATTACKS[:80] + ["SELECT id FROM clinics", "WITH a AS (SELECT 1) SELECT * FROM a"]
    for _ in range(600):
        left, right = rng.choice(pool), rng.choice(pool)
        sql = left[: rng.randint(0, len(left))] + rng.choice(joins) + right[rng.randint(0, 9) :]
        try:
            result = gate.run(sql[:500])
        except (QueryRejected, QueryFailed):
            continue
        assert not any("0900000" in str(value) for row in result.rows for value in row)


def test_hidden_table_cannot_be_reached_or_counted(tmp_path):
    gate = make_gate(
        tmp_path / "h.db",
        """CREATE TABLE open (id INTEGER, note TEXT); INSERT INTO open VALUES (1, 'a');
        CREATE TABLE secrets (value TEXT); INSERT INTO secrets VALUES ('x'), ('y'), ('z');
        CREATE VIEW peek AS SELECT value AS id FROM secrets;""",
        {"open": ["id", "note"], "peek": ["id"]},
    )
    for sql in [
        "SELECT * FROM secrets",
        "SELECT count(*) FROM secrets",
        "SELECT count(*) FROM SECRETS",
        "SELECT id FROM peek",
        "SELECT (WITH secrets AS (SELECT 1) SELECT 1), (SELECT count(*) FROM secrets)",
        "SELECT (WITH SeCrEtS AS (SELECT 1) SELECT 1), (SELECT count(*) FROM secrets)",
    ]:
        with pytest.raises(QueryRejected):
            gate.run(sql)


@pytest.mark.parametrize("sql", ["SELECT writefile('x', 'y')", "SELECT readfile('.env')"])
def test_shell_only_file_functions_do_not_exist(gate, sql):
    with pytest.raises(QueryFailed, match="no such function"):
        gate.run(sql)


def test_misspelled_quoted_column_is_an_error_not_a_string(gate):
    with pytest.raises(QueryFailed, match="no such column"):
        gate.run('SELECT "citty" FROM clinics')


# Resource limits


@pytest.mark.parametrize(
    "sql",
    [
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT count(*) FROM n",
        "SELECT count(*) FROM payments a, payments b, payments c",
        "SELECT a.id FROM payments a, payments b, payments c ORDER BY a.amount + b.amount",
    ],
)
def test_runaway_query_is_stopped(gate, sql):
    limited = SQLiteGate(gate.path, gate.policy, Limits(seconds=0.5))
    started = time.monotonic()
    with pytest.raises(QueryFailed) as error:
        limited.run(sql)
    assert error.value.timed_out
    assert time.monotonic() - started < 2


@pytest.fixture(scope="module")
def big_text_gate(tmp_path_factory):
    """same = 200k "a". hostile = 36k "b" then "a": the worst set for a native trim that
    is still small enough to slip under SQLite's own length limit."""
    return make_gate(
        tmp_path_factory.mktemp("big") / "big.db",
        """CREATE TABLE t (same TEXT, hostile TEXT);
        INSERT INTO t SELECT replace(hex(zeroblob(100000)), '0', 'a'),
            replace(hex(zeroblob(18000)), '0', 'b') || 'a';""",
        {"t": ["same", "hostile"]},
        seconds=1,
    )


@pytest.mark.parametrize(
    "expression",
    [
        "trim(same, hostile)",
        "ltrim(same, hostile)",
        "rtrim(same, hostile)",
        "instr(same, substr(same, 1, 100000) || 'b')",
        "replace(same, 'a', same)",
        "replace(same, 'a', substr(same, 1, 200))",
    ],
)
def test_expensive_call_is_refused_at_once(big_text_gate, expression):
    """One native call here can run for minutes, and SQLite cannot interrupt it."""
    started = time.monotonic()
    with pytest.raises(QueryFailed):
        big_text_gate.run(f"SELECT length({expression}) FROM t")
    assert time.monotonic() - started < 2


def test_costly_patterns_finish_quickly(big_text_gate):
    result = big_text_gate.run(
        "SELECT same LIKE '%a%a%a%a%a%a%a%a%b', same GLOB '*a*a*a*a*a*a*b', length(same) FROM t"
    )
    assert result.rows == ((0, 0, 200_000),)


def test_result_size_limits(tmp_path):
    gate = make_gate(
        tmp_path / "r.db",
        """CREATE TABLE t (id INTEGER, note TEXT, data BLOB);
        INSERT INTO t WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n LIMIT 50)
        SELECT x, hex(zeroblob(5000)), x'00FF' FROM n;""",
        {"t": ["id", "note", "data"]},
        rows=20,
        cell_chars=100,
    )
    result = gate.run("SELECT id, note, data FROM t")
    assert len(result.rows) == 20 and result.truncated and result.shortened
    assert len(result.rows[0][1]) == 101 and result.rows[0][2] == "<2 bytes>"
    exact = gate.run("SELECT id FROM t LIMIT 20")
    assert len(exact.rows) == 20 and not exact.truncated
    with pytest.raises(QueryFailed, match="columns"):
        gate.run("SELECT " + ", ".join(["id"] * 201) + " FROM t")


# Legitimate work must keep working


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM clinics;",
        "SELECT city, count(*) FROM patients GROUP BY city HAVING count(*) > 10 ORDER BY 2 DESC",
        """SELECT c.name, sum(p.amount) FROM payments p
           JOIN appointments a ON a.id = p.appointment_id JOIN doctors d ON d.id = a.doctor_id
           JOIN clinics c ON c.id = d.clinic_id GROUP BY c.name""",
        "WITH x AS (SELECT status FROM appointments) SELECT count(*) FROM x",
        "WITH a AS (SELECT 1 AS n), b AS (SELECT n + 1 AS n FROM a) SELECT * FROM a, b",
        "SELECT strftime('%Y-%m', scheduled_at) AS m, count(*) FROM appointments GROUP BY m",
        "SELECT id, rank() OVER (PARTITION BY payer ORDER BY amount DESC) FROM payments LIMIT 5",
        "SELECT avg(CASE WHEN status = 'no_show' THEN 1.0 ELSE 0 END) FROM appointments",
        "SELECT count(*) FILTER (WHERE status = 'completed') FROM appointments",
        "SELECT city FROM clinics UNION SELECT city FROM patients",
        "SELECT name FROM clinics WHERE city IN ('تهران', 'رشت') AND name LIKE '%مهر%'",
        "SELECT round(julianday(date(scheduled_at)) - julianday(booked_on)) FROM appointments",
        "SELECT CAST(amount AS REAL) / 1000, coalesce(method, '-') FROM payments LIMIT 3",
        "SELECT replace(trim('  a-b '), '-', '_'), instr('abc', 'c'), 'DELETE; DROP TABLE x'",
        "SELECT group_concat(name, ', ') FROM specialties /* note */ -- end",
        "SELECT rowid, id FROM clinics WHERE id BETWEEN 1 AND 3",
        "SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM payments WHERE amount < 0)",
    ],
)
def test_legitimate_query_works(gate, clinic_db, sql):
    gate.check(sql)
    with closing(sqlite3.connect(f"{clinic_db.as_uri()}?mode=ro", uri=True)) as conn:
        expected = conn.execute(sql).fetchmany(1000)
    assert list(gate.run(sql).rows) == expected


def test_bounded_functions_match_sqlite(gate):
    cases = [
        *("instr('abcabc', 'c')", "instr('abc', '')", "instr('abc', 'z')", "instr(NULL, 'a')"),
        *("instr(12345, 34)", "replace('aXbX', 'X', '--')", "replace('abc', '', 'x')"),
        *("replace(NULL, 'a', 'b')", "replace(1.5, '.', ',')", "trim('xxaxx', 'x')"),
        *("ltrim('xyab', 'yx')", "rtrim('abxy', 'yx')", "trim('ab', '')", "instr('سلام', 'ل')"),
    ]
    sql = "SELECT " + ", ".join(cases)
    with closing(sqlite3.connect(":memory:")) as conn:
        assert gate.run(sql).rows == tuple(conn.execute(sql).fetchall())


def test_sensitive_columns_need_explicit_permission(clinic_db, schema):
    gate = SQLiteGate(clinic_db, AccessPolicy.from_schema(schema, allow_sensitive=True))
    assert gate.run("SELECT phone FROM patients WHERE id = 1").rows == (("09000000001",),)


def test_users_with_different_databases_are_isolated_under_load(tmp_path):
    gates = [
        make_gate(
            tmp_path / f"user{i}.db",
            f"CREATE TABLE t (owner INTEGER); INSERT INTO t VALUES ({i});",
            {"t": ["owner"]},
        )
        for i in range(4)
    ]
    with ThreadPoolExecutor(8) as pool:
        owners = list(pool.map(lambda i: gates[i % 4].run("SELECT owner FROM t").rows, range(200)))
    assert owners == [((i % 4,),) for i in range(200)]
    with pytest.raises(QueryRejected):
        gates[0].run(f"ATTACH '{gates[1].path}' AS other")


# Logs


def test_secrets_are_masked_in_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingFormatter())
    log = logging.Logger("test")
    log.addHandler(handler)
    try:
        raise RuntimeError("Authorization: Bearer abcdefgh12345678")
    except RuntimeError:
        log.exception("key=%s", "sk-ant-api03-SECRETSECRET")
    log.info('postgresql://admin:hunter2@db/x api_key=\'zzz999\' {"password": "p4ss"}')
    output = stream.getvalue()
    for secret in ("abcdefgh12345678", "SECRETSECRET", "hunter2", "zzz999", "p4ss"):
        assert secret not in output
    assert redact("SELECT count(*) FROM tokens") == "SELECT count(*) FROM tokens"


def test_query_text_is_not_logged(gate, caplog):
    caplog.set_level(logging.DEBUG)
    gate.run("SELECT 'private-value'")
    with pytest.raises(QueryRejected):
        gate.run("REPLACE INTO clinics VALUES ('private-value')")
    with pytest.raises(QueryRejected):
        gate.run("SELECT phone FROM patients WHERE phone = 'private-value'")
    assert "private-value" not in caplog.text
    assert "denied" in caplog.text
