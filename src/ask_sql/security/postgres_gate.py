"""The only path by which user, model or MCP queries reach a PostgreSQL database.

PostgreSQL has no authorizer like SQLite's, so the text is never run as it came. It is
parsed, checked against default-deny lists and written anew from the checked tree:
1. the text must parse as one SELECT (validator);
2. each table must be listed and is written with its schema; a table with closed columns is
   replaced by a subquery that does not contain them;
3. functions and types outside the lists are refused, judged on the final text;
4. the transaction is READ ONLY, sees only built-in names, and is always rolled back;
5. a server-side cursor accepts one statement only and is read in small steps, with long
   values already cut by the server;
6. before a row is read, the server's own list of locks shows which tables it will touch.
"""

import hashlib
import logging
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from ask_sql.db.inspection import DatabaseError
from ask_sql.db.postgres import PostgresAddress, read_only

from .errors import QueryFailed, QueryRejected, Reason
from .policy import AccessPolicy, Limits
from .result import QueryResult
from .validator import ascii_lower, validate_select

logger = logging.getLogger(__name__)

# Left out on purpose: anything that builds long values (repeat, lpad, format,
# generate_series), waits, reads files or settings, or runs SQL from a string.
ALLOWED_FUNCTIONS = frozenset(
    """
    avg count max min sum string_agg array_agg bool_and bool_or every
    stddev stddev_pop stddev_samp variance var_pop var_samp corr covar_pop covar_samp
    regr_slope regr_intercept regr_r2 percentile_cont percentile_disc mode
    row_number rank dense_rank percent_rank cume_dist ntile lag lead
    first_value last_value nth_value
    abs acos asin atan atan2 ceil ceiling cos degrees div exp floor ln log log10 mod pi
    pow power radians round sign sin sqrt tan trunc width_bucket
    coalesce nullif greatest least
    ascii btrim char_length character_length concat concat_ws initcap left length lower ltrim
    octet_length position replace reverse right rtrim split_part starts_with strpos substr
    substring translate trim upper regexp_replace regexp_match regexp_count
    age date_part date_trunc extract make_date now to_char to_date to_number to_timestamp
    current_date current_timestamp localtime localtimestamp
    json_array_length jsonb_array_length json_typeof jsonb_typeof
    json_extract_path json_extract_path_text jsonb_extract_path jsonb_extract_path_text
    array_length cardinality unnest
    """.split()
)
# Words that may stand before a bracket without being a function.
SYNTAX = frozenset(
    """
    all and any array as between by case cast cube decimal distinct else except exists filter
    from grouping having ilike in intersect interval is join lateral like limit materialized not
    numeric offset on or over partition recursive rollup select sets similar some symmetric then
    timestamp timestamptz time to union using values varchar char when where with within group end
    escape
    """.split()
)
TYPES = re.compile(
    r"(SMALLINT|INT|INTEGER|BIGINT|DECIMAL|NUMERIC|REAL|FLOAT|DOUBLE PRECISION|TEXT|VARCHAR|CHAR"
    r"|BOOLEAN|DATE|TIME|TIMESTAMP|TIMESTAMPTZ|INTERVAL|UUID|JSON|JSONB)(\([\d, ]+\))?(\[\])*"
)
SESSION_FACTS = (exp.CurrentUser, exp.SessionUser, exp.CurrentSchema)
STEP = 50
BYTES = 17
# Type numbers never change: bool, int8, int2, int4, float4, float8, numeric, dates and uuid.
SHORT_TYPES = {16, 20, 21, 23, 700, 701, 1700, 1082, 1083, 1114, 1184, 1186, 1266, 2950}


class PostgresGate:
    """Runs read-only queries on one PostgreSQL schema. Safe to share between threads."""

    dialect = "postgres"

    def __init__(
        self, address: PostgresAddress, policy: AccessPolicy, limits: Limits | None = None
    ):
        self.address = address
        self.policy = policy
        self.limits = limits or Limits()
        self._conn: psycopg.Connection | None = None
        self._lock = threading.Lock()

    def check(self, sql: str) -> None:
        """Raise unless `sql` is allowed and compiles. Does not run it."""
        safe = self._prepared(sql)
        with self._guarded(sql) as conn, conn.cursor(name="ask_sql") as cursor:
            cursor.execute(self._bounded(self._describe(conn, safe), safe))
            self._check_tables(conn)

    def run(self, sql: str) -> QueryResult:
        safe = self._prepared(sql)
        started = time.monotonic()
        with self._guarded(sql) as conn:
            columns = self._describe(conn, safe)
            if len(columns) > self.limits.result_columns:
                raise QueryFailed(f"The result has more than {self.limits.result_columns} columns.")
            # Without a name the driver would accept several statements in one text.
            with conn.cursor(name="ask_sql") as cursor:
                cursor.execute(self._bounded(columns, safe))  # planned, but no row read yet
                self._check_tables(conn)
                rows, truncated, shortened = self._fetch(cursor, started)
        return QueryResult(
            sql,
            tuple(name for name, _ in columns),
            tuple(rows),
            truncated,
            shortened or any(kind == BYTES for _, kind in columns),
            time.monotonic() - started,
        )

    def close(self) -> None:
        with self._lock:
            if self._conn:
                self._conn.close()
                self._conn = None

    # Checking and rewriting

    def _prepared(self, sql: str) -> str:
        try:
            return self.rewrite(sql)
        except QueryRejected as error:
            logger.warning("query %s denied: %s", _query_id(sql), error.reason)
            raise

    def rewrite(self, sql: str) -> str:
        """The text that is really sent. Raises QueryRejected for anything not allowed."""
        ctes = validate_select(sql, self.dialect, self.limits.sql_chars)
        root = sqlglot.parse_one(sql, read=self.dialect)
        for name in ctes:
            # Unknown names resolve to the system catalog, whose tables all start with pg_.
            if name.startswith("pg_") or name in self.policy.columns:
                raise QueryRejected(
                    Reason.FORBIDDEN_DATA, f"Give the WITH query {name} a name no table has."
                )
        for node in root.walk():
            if isinstance(node, SESSION_FACTS):
                self._refuse_function(node.key)
            is_type = isinstance(node, exp.DataType)
            if isinstance(node, exp.ObjectIdentifier) or (
                is_type and not TYPES.fullmatch(node.sql(self.dialect).upper())
            ):
                self._refuse_function(f"cast to {node.sql(self.dialect)}")
        for table in list(root.find_all(exp.Table)):
            self._rewrite_table(table, ctes)
        try:
            text = root.sql(self.dialect, comments=False, unsupported_level=None)
        except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
            raise QueryRejected(Reason.SYNTAX, "This is not a valid SQL query.") from None
        self._check_calls(text)
        return text

    def _rewrite_table(self, table: exp.Table, ctes: frozenset[str]) -> None:
        if isinstance(table.this, exp.Func):
            return  # a table function: judged by name with all other calls
        if not isinstance(table.this, exp.Identifier) or table.args.get("pivots"):
            raise QueryRejected(Reason.FORBIDDEN_ACTION, "This kind of table is not allowed.")
        name = _fold(table.this)
        schema = table.args.get("db")
        if schema is None and not table.args.get("catalog") and ascii_lower(name) in ctes:
            return
        known = self.policy.columns.get(name)
        if (
            known is None
            or table.args.get("catalog")
            or (schema is not None and _fold(schema) != self.address.schema)
        ):
            shown = f"{_fold(schema)}.{name}" if schema is not None else name
            raise QueryRejected(Reason.FORBIDDEN_DATA, f"Access to {shown} is not allowed.")
        full = exp.table_(name, db=self.address.schema, quoted=True)
        if not any(owner == name for owner, _ in self.policy.personal):
            table.set("this", full.this)
            table.set("db", full.args["db"])
            return
        if table.args.get("sample"):
            raise QueryRejected(Reason.FORBIDDEN_ACTION, "TABLESAMPLE is not allowed here.")
        columns = [exp.column(column, quoted=True) for column in sorted(known)] or [exp.null()]
        alias = table.args.get("alias") or exp.TableAlias(this=exp.to_identifier(name, quoted=True))
        kept = {k: v for k in ("joins", "laterals") if (v := table.args.get(k))}
        table.replace(exp.Subquery(this=exp.select(*columns).from_(full), alias=alias, **kept))

    def _check_calls(self, text: str) -> None:
        """Every name before a bracket must be a listed function or a word of the language."""
        tokens = sqlglot.tokenize(text, read=self.dialect)
        for index, token in enumerate(tokens[:-1]):
            if tokens[index + 1].token_type != TokenType.L_PAREN:
                continue
            if not re.match(r"[^\W\d]", token.text) or token.token_type == TokenType.STRING:
                continue
            before = tokens[index - 1] if index else None
            word = token.text.lower().split()[-1]
            if before and before.token_type == TokenType.DOT:
                self._refuse_function(token.text)
            if before and before.text.upper() in ("AS", "WITH", "RECURSIVE", "WITH RECURSIVE"):
                continue  # column names of an alias; a call cannot stand here
            quoted = token.token_type == TokenType.IDENTIFIER
            if (token.text if quoted else word) in ALLOWED_FUNCTIONS:
                continue
            if quoted or word not in SYNTAX:
                self._refuse_function(token.text)

    @staticmethod
    def _refuse_function(name: str) -> None:
        raise QueryRejected(Reason.FORBIDDEN_FUNCTION, f"Function {name.lower()} is not allowed.")

    # Running

    @staticmethod
    def _describe(conn: psycopg.Connection, safe: str) -> list[tuple[str, int]]:
        """(name, type) of each result column, from the server, without running anything."""
        server = conn.pgconn
        for answer in (server.prepare(b"", safe.encode()), server.describe_prepared(b"")):
            if answer.status != psycopg.pq.ExecStatus.COMMAND_OK:
                raise psycopg.errors.error_from_result(answer)
        return [(answer.fname(n).decode(), answer.ftype(n)) for n in range(answer.nfields)]

    def _bounded(self, columns: list[tuple[str, int]], safe: str) -> str:
        """Cut long values on the server, so none of them has to fit in our memory."""
        names, shown = [], []
        for number, (_, kind) in enumerate(columns):
            name = f"c{number}"
            names.append(name)
            if kind == BYTES:
                shown.append(f"'<' || octet_length({name}) || ' bytes>'")
            elif kind in SHORT_TYPES:
                shown.append(name)
            else:
                shown.append(f"left({name}::text, {self.limits.cell_chars + 1})")
        if not columns:
            raise QueryFailed("The query returns no columns.")
        return f"SELECT {', '.join(shown)} FROM ({safe}) AS q({', '.join(names)})"  # noqa: S608

    @staticmethod
    def _check_tables(conn: psycopg.Connection) -> None:
        """Ask the server which tables it locked for the query: independent of our parser.

        With only the catalog in the search path, its own tables are the ones shown bare.
        """
        locked = conn.execute(
            "SELECT DISTINCT relation::regclass::text FROM pg_locks "
            "WHERE pid = pg_backend_pid() AND locktype = 'relation'"
        ).fetchall()
        for (name,) in locked:
            system = "." not in name and name != "pg_locks"
            if system or name.startswith("information_schema."):
                raise QueryRejected(Reason.FORBIDDEN_DATA, "Access to the system is not allowed.")

    def _fetch(self, cursor, started: float) -> tuple[list[tuple], bool, bool]:
        rows, size, shortened = [], 0, False
        while batch := cursor.fetchmany(STEP):
            for raw in batch:
                if len(rows) >= self.limits.rows or size > self.limits.result_chars:
                    return rows, True, shortened
                row = []
                for value in raw:
                    if isinstance(value, bool):
                        value = "true" if value else "false"
                    elif isinstance(value, float) and value != value:  # NaN
                        value = None
                    elif value is not None and not isinstance(value, int | float | str):
                        value = str(value)
                    if isinstance(value, str) and len(value) > self.limits.cell_chars:
                        value, shortened = value[: self.limits.cell_chars] + "…", True
                    size += len(value) if isinstance(value, str) else 8
                    row.append(value)
                rows.append(tuple(row))
            if time.monotonic() - started > self.limits.seconds:
                raise psycopg.errors.QueryCanceled
        return rows, False, shortened

    @contextmanager
    def _guarded(self, sql: str) -> Iterator[psycopg.Connection]:
        """A read-only transaction that turns driver errors into ours and logs the outcome."""
        query_id = _query_id(sql)
        with self._lock:
            try:
                conn = self._connected()
                with read_only(conn, self.limits.seconds):
                    yield conn
            except DatabaseError as error:  # the server went away and cannot be reached again
                logger.info("query %s failed: no connection", query_id)
                raise QueryFailed(str(error)) from None
            except psycopg.Error as error:
                logger.info("query %s failed: %s", query_id, type(error).__name__)
                raise self._explained(error) from None
            except QueryRejected as error:
                logger.warning("query %s denied: %s", query_id, error.reason)
                raise
        logger.info("query %s ok", query_id)

    def _connected(self) -> psycopg.Connection:
        """The open connection, or a new one when the server has closed it."""
        if self._conn:
            try:
                self._conn.execute("SELECT 1")
                return self._conn
            except psycopg.Error:
                self._conn.close()
        self._conn = self.address.connect()
        return self._conn

    def _explained(self, error: psycopg.Error) -> Exception:
        code, message = error.sqlstate or "", error.diag.message_primary or ""
        if isinstance(error, psycopg.errors.QueryCanceled):
            return QueryFailed(
                f"The query was stopped after {self.limits.seconds:g} seconds.", timed_out=True
            )
        if code == "25006":
            return QueryRejected(Reason.FORBIDDEN_ACTION, "This operation is not allowed.")
        if code == "42501":
            return QueryRejected(Reason.FORBIDDEN_DATA, "The database user may not read this.")
        if code == "42703":
            for table, column in self.policy.personal:
                if re.search(rf"(?<!\w){re.escape(column)}(?!\w)", message):
                    return QueryRejected(
                        Reason.FORBIDDEN_DATA,
                        f"Access to {table}.{column} is not allowed. It may hold personal data, "
                        "so it cannot be used at all here, not even in aggregates or filters. "
                        "Leave this column out.",
                    )
        if code.startswith("42"):  # wrong names or types: the text speaks of the query only
            return QueryFailed(f"The database could not run the query: {message}")
        if code.startswith("22"):
            # The server's text would quote the value itself, which may be private.
            return QueryFailed(
                "The database could not run the query: a value could not be converted or "
                "calculated, for example text cast to a number or a division by zero."
            )
        return QueryFailed("The database could not run the query.")


def _query_id(sql: str) -> str:
    """The text may hold private values, so only its hash is logged."""
    return hashlib.sha256(sql.encode()).hexdigest()[:12]


def _fold(name: exp.Identifier) -> str:
    """The name as PostgreSQL reads it: lower case unless quoted."""
    return name.name if name.args.get("quoted") else ascii_lower(name.name)
