"""Connect to PostgreSQL and inspect one schema of it, reading only.

Every statement runs in its own READ ONLY transaction that is always rolled back. The
settings are LOCAL to it, so they also hold behind a connection pooler.
"""

import math
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from urllib.parse import parse_qsl, unquote, urlsplit

import psycopg
from psycopg.types.string import TextLoader

from ask_sql.text import tr

from .inspection import DatabaseError
from .schema import Column, ColumnProfile, Relationship, Table
from .sqlite import quote

PROFILE_ROWS = 200_000
COUNT_ROWS = 5_000_000  # larger tables use the planner's estimate
COLUMNS_PER_QUERY = 30
EXAMPLES = 200
MAX_VALUES = 50
MAX_TEXT = 200
OPTIONS = {"sslmode", "sslrootcert", "schema"}
# Reading files or running programs on the server is not stopped by READ ONLY.
DANGEROUS_ROLES = (
    *("pg_read_server_files", "pg_write_server_files", "pg_execute_server_program"),
    "pg_signal_backend",
)
MAY_WRITE = "This database user may change data. Ask SQL never does, but a read-only user is safer."
NUMBERS = ("smallint", "integer", "bigint", "numeric", "real", "double precision")


@dataclass(frozen=True)
class PostgresAddress:
    """A parsed connection URL. The password never appears in repr or messages."""

    host: str
    port: int
    database: str
    user: str
    schema: str = "public"
    password: str = field(default="", repr=False)
    options: tuple[tuple[str, str], ...] = ()

    @classmethod
    def parse(cls, url: str) -> "PostgresAddress":
        try:
            parts = urlsplit(url.strip())
            port = parts.port or 5432
        except ValueError:
            parts, port = None, 0
        if (
            parts is None
            or parts.scheme not in ("postgresql", "postgres")
            or not (parts.hostname and parts.username and parts.path.strip("/"))
        ):
            raise DatabaseError(
                tr(
                    "نشانی PostgreSQL درست نیست. شکل درست: postgresql://user:password@host:5432/db",
                    "The PostgreSQL address is not valid. Use "
                    "postgresql://user:password@host:5432/database",
                )
            )
        options = dict(parse_qsl(parts.query))
        if unknown := options.keys() - OPTIONS:
            names = ", ".join(sorted(unknown))
            raise DatabaseError(
                tr(
                    f"این گزینه‌های نشانی PostgreSQL پشتیبانی نمی‌شوند: {names}",
                    f"These options of the PostgreSQL address are not supported: {names}",
                )
            )
        schema = options.pop("schema", "public")
        return cls(
            parts.hostname,
            port,
            unquote(parts.path.strip("/")),
            unquote(parts.username),
            schema,
            unquote(parts.password or ""),
            tuple(sorted(options.items())),
        )

    def connect(self) -> psycopg.Connection:
        """Open a connection and refuse accounts that can do harm beyond the data."""
        try:
            conn = psycopg.connect(
                host=self.host,
                port=self.port,
                dbname=self.database,
                user=self.user,
                password=self.password,
                connect_timeout=5,
                autocommit=True,
                application_name="ask-sql",
                client_encoding="utf8",
                **dict(self.options),
            )
        except psycopg.Error:
            # The driver's message may repeat parts of the address.
            raise DatabaseError(
                tr(
                    "اتصال به PostgreSQL برقرار نشد. نشانی، نام کاربری، رمز و روشن بودن سرور را "
                    "بررسی کنید.",
                    "Could not connect to PostgreSQL. Check the address, user name and password, "
                    "and that the server is running.",
                )
            ) from None
        try:
            for name in (
                "date",
                "time",
                "timetz",
                "timestamp",
                "interval",
                "json",
                "jsonb",
                "uuid",
            ):
                conn.adapters.register_loader(name, TextLoader)  # also safe for "infinity"
            conn.adapters.register_loader("timestamptz", _LocalTime)
            conn.adapters.register_loader("numeric", _Number)
            self._refuse_powerful(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _refuse_powerful(conn: psycopg.Connection) -> None:
        with read_only(conn, 5):
            (powerful,) = conn.execute(
                "SELECT bool_or(r.rolsuper) OR bool_or(EXISTS (SELECT 1 FROM pg_roles AS d "
                "WHERE d.rolname = ANY(%s) AND pg_has_role(r.oid, d.oid, 'MEMBER'))) "
                "FROM pg_roles AS r WHERE r.rolname = current_user",
                [list(DANGEROUS_ROLES)],
            ).fetchone()
        if powerful:
            raise DatabaseError(
                tr(
                    "این کاربر PostgreSQL مدیر سرور است و برای امنیت پذیرفته نمی‌شود. یک کاربر "
                    "فقط‌خواندنی بسازید؛ دستور آماده در راهنمای برنامه آمده است.",
                    "This PostgreSQL user administers the server, so it is refused for safety. "
                    "Create a read-only user; the README has the commands.",
                )
            )


class _LocalTime(TextLoader):
    """The time as the session shows it, without the offset: all rows share one zone."""

    def load(self, data):
        return re.sub(r"[+-]\d\d(:?\d\d){0,2}$", "", super().load(data))


class _Number(TextLoader):
    def load(self, data):
        text = super().load(data)
        number = float(text)
        if not math.isfinite(number):
            return None
        return int(text) if re.fullmatch(r"-?\d+", text) else number


@contextmanager
def read_only(conn: psycopg.Connection, seconds: float) -> Iterator[None]:
    """A transaction that cannot write, sees only built-in names and is never committed."""
    milliseconds = max(1, int(seconds * 1000))
    conn.execute(
        "BEGIN TRANSACTION READ ONLY; "
        "SET LOCAL search_path = pg_catalog; "
        f"SET LOCAL statement_timeout = {milliseconds}; "
        "SET LOCAL lock_timeout = 2000; "
        "SET LOCAL idle_in_transaction_session_timeout = 60000; "
        "SET LOCAL standard_conforming_strings = on; "
        "SET LOCAL datestyle = 'ISO, YMD'; "
        "SET LOCAL intervalstyle = 'postgres'; "
        # One query of an analysis tool should not take over a busy server.
        "SET LOCAL max_parallel_workers_per_gather = 0"
    )
    try:
        yield
    finally:
        if not conn.broken and not conn.closed:
            conn.execute("ROLLBACK")


class PostgresInspector:
    dialect = "postgres"

    def __init__(self, address: PostgresAddress, budget_seconds: float = 30):
        self.address = address
        self.budget_seconds = budget_seconds
        self.warnings: list[str] = []

    def __enter__(self) -> "PostgresInspector":
        self.warnings = []
        self._estimates: dict[str, float] = {}
        self._conn = self.address.connect()
        self._deadline = time.monotonic() + self.budget_seconds
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._conn.close()

    def read_structure(self) -> tuple[list[Table], list[Relationship]]:
        try:
            found = self._run(
                "SELECT c.oid, c.relname, c.relkind, c.reltuples, a.attnum, a.attname, "
                "format_type(a.atttypid, a.atttypmod), a.attnotnull, "
                "coalesce(a.attnum = ANY(i.indkey), false), "
                "has_any_column_privilege(c.oid, 'INSERT, UPDATE') "
                "OR has_table_privilege(c.oid, 'DELETE, TRUNCATE') "
                "FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                "JOIN pg_attribute AS a ON a.attrelid = c.oid AND a.attnum > 0 "
                "AND NOT a.attisdropped "
                "LEFT JOIN pg_index AS i ON i.indrelid = c.oid AND i.indisprimary "
                # Foreign tables would send queries on to another server.
                "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm') "
                "AND NOT c.relispartition AND has_schema_privilege(n.oid, 'USAGE') "
                "AND has_column_privilege(c.oid, a.attnum, 'SELECT') "
                "ORDER BY c.relname, a.attnum",
                [self.address.schema],
            )
            keys = self._run(
                "SELECT k.conrelid, k.confrelid, k.conkey, k.confkey FROM pg_constraint AS k "
                "JOIN pg_class AS c ON c.oid = k.conrelid "
                "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                "WHERE k.contype = 'f' AND k.conparentid = 0 AND n.nspname = %s ORDER BY k.oid",
                [self.address.schema],
            )
            if not found:
                self._explain_empty_schema()
        except psycopg.Error:
            raise DatabaseError(
                tr(
                    "ساختار این دیتابیس PostgreSQL خوانده نشد.",
                    "The structure of this PostgreSQL database could not be read.",
                )
            ) from None

        grouped: dict[int, list[tuple]] = {}
        for row in found:
            grouped.setdefault(row[0], []).append(row)
        tables = []
        for rows in grouped.values():
            _, name, kind, estimate, *_ = rows[0]
            self._estimates[name] = estimate
            columns = tuple(
                Column(column, declared, nullable=not required, primary_key=key)
                for *_, column, declared, required, key, _ in rows
            )
            tables.append(Table(name, columns, "table" if kind in ("r", "p") else "view"))
        if any(row[-1] for row in found):
            self.warnings.append(MAY_WRITE)
        return tables, self._links(grouped, keys)

    def _explain_empty_schema(self) -> None:
        others = self._run(
            "SELECT DISTINCT n.nspname FROM pg_class AS c "
            "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p') AND n.nspname <> 'information_schema' "
            "AND n.nspname NOT LIKE 'pg\\_%%' AND has_schema_privilege(n.oid, 'USAGE') "
            "AND has_any_column_privilege(c.oid, 'SELECT') ORDER BY 1 LIMIT 10"
        )
        name = self.address.schema
        listed = ", ".join(row[0] for row in others)
        if listed:
            raise DatabaseError(
                tr(
                    f"در schema با نام {name} جدولی دیده نشد. ‎?schema=NAME را به انتهای نشانی "
                    f"اضافه کنید. موجود: {listed}",
                    f"No readable tables were found in the schema {name}. Add ?schema=NAME to the "
                    f"address. Available: {listed}",
                )
            )
        raise DatabaseError(
            tr(
                "این کاربر اجازهٔ خواندن هیچ جدولی را ندارد.",
                "This user is not allowed to read any table.",
            )
        )

    def _links(self, grouped: dict[int, list[tuple]], keys: list[tuple]) -> list[Relationship]:
        names = {oid: {row[4]: row[5] for row in rows} for oid, rows in grouped.items()}
        links = []
        for child, parent, columns, targets in keys:
            if child not in grouped:
                continue
            table = grouped[child][0][1]
            if (
                parent not in grouped
                or not set(columns) <= names[child].keys()
                or not set(targets) <= names[parent].keys()
            ):
                self.warnings.append(
                    f"A foreign key of {table!r} leads outside the readable tables."
                )
                continue
            links.append(
                Relationship(
                    table,
                    tuple(names[child][c] for c in columns),
                    grouped[parent][0][1],
                    tuple(names[parent][c] for c in targets),
                )
            )
        return links

    def profile(self, table: Table) -> Table:
        """Measure the table's values; on timeout return it unprofiled with a warning."""
        origin = f"{quote(self.address.schema)}.{quote(table.name)}"
        profiles: dict[str, ColumnProfile] = {}
        try:
            row_count = round(self._estimates.get(table.name, 0))
            if row_count < COUNT_ROWS:
                ((row_count,),) = self._run(f"SELECT count(*) FROM {origin}")
            for start in range(0, len(table.columns), COLUMNS_PER_QUERY):
                chunk = table.columns[start : start + COLUMNS_PER_QUERY]
                # Named by position: two columns may differ only after they are cut.
                parts = [f"{self._value(c)} AS v{n}" for n, c in enumerate(chunk)]
                source = f"(SELECT {', '.join(parts)} FROM {origin} LIMIT {PROFILE_ROWS}) AS s"
                facts = ", ".join(
                    f"count(v{n}), count(DISTINCT v{n}), min(v{n}), max(v{n})"
                    for n in range(len(chunk))
                )
                (row,) = self._run(f"SELECT {facts} FROM {source}")
                first = self._run(f"SELECT * FROM {source} LIMIT {EXAMPLES}")
                for n, column in enumerate(chunk):
                    non_null, distinct, low, high = row[n * 4 : n * 4 + 4]
                    examples = [r[n] for r in first if r[n] is not None]
                    if non_null and not examples:
                        examples = [
                            e
                            for (e,) in self._run(
                                f"SELECT v{n} FROM {source} WHERE v{n} IS NOT NULL LIMIT {EXAMPLES}"
                            )
                        ]
                    values = []
                    if 0 < distinct <= MAX_VALUES:
                        values = self._run(
                            f"SELECT DISTINCT v{n} FROM {source} WHERE v{n} IS NOT NULL ORDER BY 1"
                        )
                    profiles[column.name] = ColumnProfile(
                        non_null, distinct, low, high, tuple(examples), tuple(v for (v,) in values)
                    )
        except psycopg.Error as error:
            timed_out = isinstance(error, psycopg.errors.QueryCanceled)
            reason = "time limit reached" if timed_out else "unreadable data"
            self.warnings.append(f"Table {table.name!r} was not profiled: {reason}.")
            return table
        return replace(
            table,
            row_count=row_count,
            sampled=row_count > PROFILE_ROWS,
            columns=tuple(replace(c, profile=profiles[c.name]) for c in table.columns),
        )

    def overlap(self, link: Relationship) -> float | None:
        """Share of the child's distinct values that exist in the parent (single column)."""
        child, parent = quote(link.columns[0]), quote(link.ref_columns[0])
        schema = quote(self.address.schema)
        try:
            ((total, found),) = self._run(
                f"SELECT count(*), sum(CASE WHEN v IN (SELECT {parent}::text "
                f"FROM {schema}.{quote(link.ref_table)}) THEN 1 ELSE 0 END) "
                f"FROM (SELECT DISTINCT {child}::text AS v FROM {schema}.{quote(link.table)} "
                f"WHERE {child} IS NOT NULL LIMIT 1000) AS s"
            )
        except psycopg.Error:
            self.warnings.append(f"Could not check a possible link from {link.table!r}.")
            return None
        return found / total if total else None

    @staticmethod
    def _value(column: Column) -> str:
        """The value in the form the rest of the program expects: numbers and ISO text."""
        name, declared = quote(column.name), column.declared_type.lower()
        if declared.startswith(NUMBERS) and not declared.endswith("[]"):
            return name
        if declared == "boolean":
            return f"{name}::int"
        if declared == "date":
            return f"to_char({name}, 'YYYY-MM-DD')"
        if declared.startswith("timestamp") and not declared.endswith("[]"):
            return f"to_char({name}, 'YYYY-MM-DD HH24:MI:SS')"
        if declared == "bytea":
            return "NULL::text"
        return f"left({name}::text, {MAX_TEXT})"

    def _run(self, sql: str, values: list | None = None) -> list[tuple]:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise psycopg.errors.QueryCanceled("time limit reached")
        with read_only(self._conn, left):
            return self._conn.execute(sql, values).fetchall()
