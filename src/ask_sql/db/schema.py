"""Dialect-independent description of a database."""

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    """What a column means for analysis."""

    IDENTIFIER = "identifier"  # keys and codes: join or count, never average
    TIME = "time"
    MEASURE = "measure"
    CATEGORY = "category"  # few repeating values: good for grouping
    LABEL = "label"  # human-readable name of the row
    BOOLEAN = "boolean"
    TEXT = "text"
    UNKNOWN = "unknown"  # no data and no telling name or type


@dataclass(frozen=True)
class ColumnProfile:
    """Observed facts about a column's values."""

    non_null: int
    distinct: int
    minimum: object = None
    maximum: object = None
    examples: tuple = ()  # some non-null values, for format detection
    values: tuple = ()  # every distinct value, when there are only a few


@dataclass(frozen=True)
class Column:
    name: str
    declared_type: str
    nullable: bool = True
    primary_key: bool = False
    profile: ColumnProfile | None = None
    role: Role = Role.UNKNOWN
    format: str | None = None  # storage format, e.g. "iso_date" or "epoch_seconds"
    sensitive: bool = False  # personal or secret: its values are never described


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    kind: str = "table"  # "table", "bridge" (many-to-many) or "view"
    row_count: int | None = None
    sampled: bool = False  # profile covers only the first rows

    @property
    def primary_key(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns if c.primary_key)

    def column(self, name: str) -> Column:
        return next(c for c in self.columns if c.name == name)


@dataclass(frozen=True)
class Relationship:
    table: str
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]
    # None: declared by the database. Otherwise the share of values found in the parent.
    inferred_overlap: float | None = None


@dataclass(frozen=True)
class Schema:
    dialect: str
    tables: tuple[Table, ...]
    relationships: tuple[Relationship, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def unread(self) -> tuple[str, ...]:
        """Tables whose values were not looked at, for example because time ran out."""
        return tuple(t.name for t in self.tables if t.kind != "view" and t.row_count is None)

    def table(self, name: str) -> Table:
        return next(t for t in self.tables if t.name == name)
