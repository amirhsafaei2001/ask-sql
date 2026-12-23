"""The only path by which user, model or MCP queries reach a SQLite database.

Independent layers, each sufficient to stop a write on its own:
1. the text must parse as one SELECT (validator);
2. a default-deny authorizer allows only listed columns and functions;
3. the file is opened read-only, with query_only on.
Time, size and row limits bound what an allowed query can cost.
"""

import hashlib
import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .errors import QueryFailed, QueryRejected, Reason
from .policy import AccessPolicy, Limits
from .validator import ascii_lower, validate_select

logger = logging.getLogger(__name__)

# Left out on purpose: load_extension, randomblob, zeroblob, printf/format (memory),
# and anything about the engine or connection (sqlite_version, changes, ...).
ALLOWED_FUNCTIONS = frozenset(
    """
    avg count group_concat string_agg max min sum total median
    row_number rank dense_rank percent_rank cume_dist ntile lag lead
    first_value last_value nth_value
    abs acos asin atan atan2 ceil ceiling cos degrees exp floor ln log log10 log2 mod pi
    pow power radians round sign sin sqrt tan trunc
    coalesce ifnull iif if nullif typeof likely unlikely
    concat concat_ws glob instr length like lower ltrim replace rtrim substr substring trim
    unicode upper
    date time datetime julianday strftime timediff unixepoch current_date current_time
    current_timestamp
    json_extract json_array_length json_type json_valid -> ->>
    """.split()
)
MAX_PATTERN = 200


@dataclass(frozen=True)
class QueryResult:
    sql: str
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    truncated: bool  # more rows exist
    shortened: bool  # some long or binary cells were cut
    seconds: float


class _Authorizer:
    """Default-deny callback. Remembers the first denial, for a clear message."""

    def __init__(self, policy: AccessPolicy, objects: frozenset[str], ctes: frozenset[str]):
        self.policy = policy
        # SQLite also reports CTE names as tables. Trust one only if no real object has
        # that name; otherwise a CTE could disguise a hidden table.
        self.ctes = ctes - objects
        self.denied: tuple[Reason, str] | None = None

    def __call__(self, action, arg1, arg2, database, source) -> int:
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            columns = self.policy.columns.get(arg1)
            if columns is not None and (arg2 in columns or arg2 in ("", "ROWID")):
                return sqlite3.SQLITE_OK
            if columns is None and arg2 == "" and ascii_lower(arg1) in self.ctes:
                return sqlite3.SQLITE_OK
            what = f"{arg1}.{arg2}" if arg2 else str(arg1)
            message = f"Access to {what} is not allowed."
            if (arg1, arg2) in self.policy.personal:
                message += (
                    " It may hold personal data, so it cannot be used at all here, not even in "
                    "aggregates or filters. Leave this column out."
                )
            return self._deny(Reason.FORBIDDEN_DATA, message)
        if action == sqlite3.SQLITE_FUNCTION:
            if arg2 and arg2.lower() in ALLOWED_FUNCTIONS:
                return sqlite3.SQLITE_OK
            return self._deny(Reason.FORBIDDEN_FUNCTION, f"Function {arg2} is not allowed.")
        return self._deny(Reason.FORBIDDEN_ACTION, "This operation is not allowed.")

    def _deny(self, reason: Reason, message: str) -> int:
        self.denied = self.denied or (reason, message)
        return sqlite3.SQLITE_DENY


def _bounded(function):
    """Refuse a long second argument: SQLite cannot interrupt a single slow call."""

    def wrapper(text, pattern, *rest):
        if text is None or pattern is None or None in rest:
            return None
        pattern = str(pattern)
        if len(pattern) > MAX_PATTERN:
            raise ValueError
        return function(str(text), pattern, *map(str, rest))

    return wrapper


def _replace(text: str, old: str, new: str) -> str:
    if not old:
        return text
    if len(text) + text.count(old) * (len(new) - len(old)) > Limits.value_bytes:
        raise ValueError
    return text.replace(old, new)


BOUNDED_FUNCTIONS = {
    ("instr", 2): lambda text, part: text.find(part) + 1,
    ("replace", 3): _replace,
    ("trim", 2): lambda text, chars: text.strip(chars) if chars else text,
    ("ltrim", 2): lambda text, chars: text.lstrip(chars) if chars else text,
    ("rtrim", 2): lambda text, chars: text.rstrip(chars) if chars else text,
}


class SQLiteGate:
    """Runs read-only queries on one database file. Safe to share between threads."""

    dialect = "sqlite"

    def __init__(self, path: Path, policy: AccessPolicy, limits: Limits | None = None):
        self.path = Path(path)
        self.policy = policy
        self.limits = limits or Limits()

    def check(self, sql: str) -> None:
        """Raise unless `sql` is allowed and compiles. Does not run it."""
        ctes = validate_select(sql, self.dialect, self.limits.sql_chars)
        with self._guarded(sql, ctes) as conn:
            conn.execute(f"EXPLAIN {sql}").fetchone()

    def run(self, sql: str) -> QueryResult:
        ctes = validate_select(sql, self.dialect, self.limits.sql_chars)
        started = time.monotonic()
        with self._guarded(sql, ctes) as conn:
            cursor = conn.execute(sql)
            columns = tuple(d[0] for d in cursor.description)
            if len(columns) > self.limits.result_columns:
                raise QueryFailed(f"The result has more than {self.limits.result_columns} columns.")
            rows, truncated, shortened = self._fetch(cursor)
        return QueryResult(
            sql, columns, tuple(rows), truncated, shortened, time.monotonic() - started
        )

    def _fetch(self, cursor: sqlite3.Cursor) -> tuple[list[tuple], bool, bool]:
        rows, size, shortened = [], 0, False
        for raw in cursor:
            if len(rows) >= self.limits.rows or size > self.limits.result_chars:
                return rows, True, shortened
            row = []
            for value in raw:
                if isinstance(value, bytes):
                    value, shortened = f"<{len(value)} bytes>", True
                elif isinstance(value, str) and len(value) > self.limits.cell_chars:
                    value, shortened = value[: self.limits.cell_chars] + "…", True
                size += len(value) if isinstance(value, str) else 8
                row.append(value)
            rows.append(tuple(row))
        return rows, False, shortened

    @contextmanager
    def _guarded(self, sql: str, ctes: frozenset[str]) -> Iterator[sqlite3.Connection]:
        """A locked-down connection that turns SQLite errors into ours and logs the outcome."""
        # The text may hold private values, so only its hash is logged.
        query_id = hashlib.sha256(sql.encode()).hexdigest()[:12]
        authorizer = None
        try:
            with closing(self._connect()) as conn:
                found = conn.execute("SELECT name FROM sqlite_master").fetchall()
                objects = frozenset(ascii_lower(name) for (name,) in found)
                authorizer = _Authorizer(self.policy, objects, ctes)
                conn.set_authorizer(authorizer)
                yield conn
        except sqlite3.Error as error:
            if authorizer and authorizer.denied:
                reason, message = authorizer.denied
                logger.warning("query %s denied: %s", query_id, reason)
                raise QueryRejected(reason, message) from None
            logger.info("query %s failed: %s", query_id, type(error).__name__)
            timed_out = "interrupted" in str(error)
            message = (
                f"The query was stopped after {self.limits.seconds:g} seconds."
                if timed_out
                else f"The database could not run the query: {error}"
            )
            raise QueryFailed(message, timed_out=timed_out) from None
        logger.info("query %s ok", query_id)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
            # Otherwise a misspelled "column" silently becomes a string.
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
            conn.execute("PRAGMA query_only = ON")
            conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, self.limits.value_bytes)
            conn.setlimit(sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, MAX_PATTERN)
            conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 50)
            for (name, args), function in BOUNDED_FUNCTIONS.items():
                conn.create_function(name, args, _bounded(function), deterministic=True)
            deadline = time.monotonic() + self.limits.seconds
            conn.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
        except BaseException:
            conn.close()
            raise
        return conn
