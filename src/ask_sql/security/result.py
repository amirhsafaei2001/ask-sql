"""What a query returned, whatever the database."""

from dataclasses import dataclass


@dataclass(frozen=True)
class QueryResult:
    sql: str
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    truncated: bool  # more rows exist
    shortened: bool  # some long or binary cells were cut
    seconds: float
