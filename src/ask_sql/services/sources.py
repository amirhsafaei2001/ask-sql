"""Where a database lives: a SQLite file or a PostgreSQL server."""

import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ask_sql.db import (
    PostgresAddress,
    PostgresInspector,
    Schema,
    SQLiteInspector,
    inspect_database,
)
from ask_sql.security import AccessPolicy, Limits, PostgresGate, SQLiteGate

REFRESH = 600  # seconds before the structure of a server is read again


@dataclass(frozen=True)
class SQLiteSource:
    path: Path

    def version(self) -> object:
        """Changes when the database may have changed."""
        stat = self.path.stat()
        return (stat.st_mtime_ns, stat.st_size)

    def inspect(self) -> Schema:
        return inspect_database(SQLiteInspector(self.path))

    def gate(self, policy: AccessPolicy, limits: Limits | None) -> SQLiteGate:
        return SQLiteGate(self.path, policy, limits)


@dataclass(frozen=True)
class PostgresSource:
    address: PostgresAddress

    def version(self) -> object:
        return int(time.monotonic() // REFRESH)

    def inspect(self) -> Schema:
        """Shared by all visitors, so many of them do not mean many profiling runs."""
        with _lock:
            known = _schemas.get(self.address)
            if known is None or known[0] != self.version():
                known = (self.version(), inspect_database(PostgresInspector(self.address)))
                _schemas[self.address] = known
            return known[1]

    def gate(self, policy: AccessPolicy, limits: Limits | None) -> PostgresGate:
        return PostgresGate(self.address, policy, limits)


Source = SQLiteSource | PostgresSource
_schemas: dict[PostgresAddress, tuple[object, Schema]] = {}
_lock = threading.Lock()


def as_source(place: Path | str | Source) -> Source:
    return SQLiteSource(Path(place)) if isinstance(place, Path | str) else place
