"""What a caller may read, and how much work a query may do."""

from collections.abc import Mapping
from dataclasses import dataclass

from ask_sql.db.schema import Schema


@dataclass(frozen=True)
class AccessPolicy:
    """Whitelist of readable columns per table. Anything not listed is denied."""

    columns: Mapping[str, frozenset[str]]
    # Denied because they look personal; only used to explain the refusal.
    personal: frozenset[tuple[str, str]] = frozenset()

    @classmethod
    def from_schema(
        cls, schema: Schema, *, allow_sensitive: bool, hidden_tables: frozenset[str] = frozenset()
    ) -> "AccessPolicy":
        """Callers must decide about sensitive columns: deny them when a cloud model is involved."""
        return cls(
            {
                table.name: frozenset(
                    c.name for c in table.columns if allow_sensitive or not c.sensitive
                )
                for table in schema.tables
                if table.name not in hidden_tables
            },
            frozenset(
                (table.name, c.name)
                for table in schema.tables
                for c in table.columns
                if c.sensitive and not allow_sensitive and table.name not in hidden_tables
            ),
        )


@dataclass(frozen=True)
class Limits:
    seconds: float = 10
    rows: int = 1000
    result_columns: int = 200
    cell_chars: int = 2000
    result_chars: int = 5_000_000
    sql_chars: int = 20_000
    value_bytes: int = 500_000  # any single value SQLite builds or reads
