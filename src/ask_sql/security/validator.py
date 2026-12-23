"""First layer: the text must parse as exactly one SELECT.

This gives early, clear errors and works for every dialect. It is not the only
defence: the database connection enforces the same rules independently.
"""

import logging

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .errors import QueryRejected, Reason

# sqlglot logs the SQL text of unusual statements; queries may contain private values.
logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

FORBIDDEN_NODES = (
    *(exp.DML, exp.DDL, exp.Drop, exp.Alter, exp.Command, exp.Pragma, exp.Attach, exp.Detach),
    *(exp.Set, exp.Into, exp.Lock, exp.Transaction, exp.Commit, exp.Rollback, exp.TruncateTable),
)


def ascii_lower(name: str) -> str:
    """Fold names the way SQLite does: ASCII letters only."""
    return "".join(c.lower() if c.isascii() else c for c in name)


def validate_select(sql: str, dialect: str, max_chars: int) -> frozenset[str]:
    """Raise QueryRejected unless `sql` is one SELECT. Return the names of its CTEs."""
    if not sql.strip():
        raise QueryRejected(Reason.EMPTY, "The query is empty.")
    if len(sql) > max_chars:
        raise QueryRejected(Reason.TOO_LONG, f"The query is longer than {max_chars} characters.")
    if "\x00" in sql:
        raise QueryRejected(Reason.SYNTAX, "The query contains an invalid character.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except (SqlglotError, RecursionError):
        raise QueryRejected(Reason.SYNTAX, "This is not a valid SQL query.") from None

    if not statements:
        raise QueryRejected(Reason.EMPTY, "The query is empty.")
    if len(statements) > 1:
        raise QueryRejected(Reason.MULTIPLE_STATEMENTS, "Only one statement is allowed.")
    root = statements[0]
    ctes = set()
    allowed_root = isinstance(root, exp.Select | exp.SetOperation | exp.Subquery)
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES):
            allowed_root = False
        elif isinstance(node, exp.Placeholder | exp.Parameter):
            raise QueryRejected(Reason.PARAMETERS, "Query parameters are not supported.")
        elif isinstance(node, exp.CTE):
            ctes.add(ascii_lower(node.alias))
    if not allowed_root:
        raise QueryRejected(Reason.NOT_SELECT, "Only SELECT queries are allowed.")
    return frozenset(ctes)
