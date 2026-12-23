"""Read-only inspection of SQLite files.

This is the only place that uses PRAGMA. It never runs SQL that came from a user or a
model. The file itself is untrusted: views are listed but never executed, identifiers
are always quoted, and all work shares one time budget.
"""

import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from .inspection import DatabaseError
from .schema import Column, ColumnProfile, Relationship, Table

HEADER = b"SQLite format 3\x00"
PROFILE_ROWS = 200_000
COLUMNS_PER_QUERY = 50
EXAMPLES = 200
MAX_VALUES = 50
MAX_TEXT = 200


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


class SQLiteInspector:
    dialect = "sqlite"

    def __init__(self, path: Path, budget_seconds: float = 20):
        self.path = Path(path)
        self.budget_seconds = budget_seconds
        self.warnings: list[str] = []

    def __enter__(self) -> "SQLiteInspector":
        self.warnings = []
        try:
            with self.path.open("rb") as file:
                header = file.read(len(HEADER))
        except OSError:
            raise DatabaseError("The database file cannot be opened.") from None
        if header != HEADER:
            raise DatabaseError("The file is not a SQLite database.")
        self._conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
        self._conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        self._conn.execute("PRAGMA query_only = ON")
        self._conn.execute("PRAGMA trusted_schema = OFF")
        self._deadline = time.monotonic() + self.budget_seconds
        self._conn.set_progress_handler(lambda: time.monotonic() >= self._deadline, 1000)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._conn.close()

    def read_structure(self) -> tuple[list[Table], list[Relationship]]:
        try:
            listed = self._conn.execute("PRAGMA main.table_list").fetchall()
        except sqlite3.DatabaseError:
            raise DatabaseError("The database is damaged, locked or encrypted.") from None

        tables, raw_links = [], []
        for _, name, kind, *_ in sorted(listed, key=lambda row: row[1]):
            if name.lower().startswith("sqlite_") or kind not in ("table", "view"):
                continue  # internal, virtual and shadow tables
            try:
                info = self._conn.execute(f"PRAGMA main.table_xinfo({quote(name)})").fetchall()
                keys = self._conn.execute(f"PRAGMA main.foreign_key_list({quote(name)})").fetchall()
            except sqlite3.DatabaseError:
                self.warnings.append(f"Skipped unreadable {kind} {name!r}.")
                continue
            # hidden == 1 marks internal columns of virtual tables.
            columns = tuple(
                Column(c[1], c[2] or "", nullable=not (c[3] or c[5]), primary_key=c[5] > 0)
                for c in info
                if c[6] != 1
            )
            tables.append(Table(name, columns, kind))
            grouped: dict[int, list] = {}
            for key in keys:
                grouped.setdefault(key[0], []).append(key)
            raw_links += [(name, sorted(g, key=lambda k: k[1])) for _, g in sorted(grouped.items())]
        return tables, self._declared_links(tables, raw_links)

    def _declared_links(self, tables: list[Table], raw_links: list) -> list[Relationship]:
        # SQLite matches names case-insensitively and lets a key omit the parent columns.
        by_name = {t.name.lower(): t for t in tables}
        links = []
        for child, parts in raw_links:
            parent = by_name.get(parts[0][2].lower())
            targets = parent and [part[4] for part in parts]
            if parent and None in targets:
                targets = list(parent.primary_key)
            child_names = {c.name.lower(): c.name for c in by_name[child.lower()].columns}
            parent_names = {c.name.lower(): c.name for c in parent.columns} if parent else {}
            if (
                not targets
                or len(targets) != len(parts)
                or any(t.lower() not in parent_names for t in targets)
            ):
                self.warnings.append(f"Ignored a broken foreign key in {child!r}.")
                continue
            links.append(
                Relationship(
                    child,
                    tuple(child_names[part[3].lower()] for part in parts),
                    parent.name,
                    tuple(parent_names[t.lower()] for t in targets),
                )
            )
        return links

    def profile(self, table: Table) -> Table:
        """Measure the table's values; on timeout return it unprofiled with a warning."""
        source = f"(SELECT * FROM main.{quote(table.name)} LIMIT {PROFILE_ROWS})"
        profiles: dict[str, ColumnProfile] = {}
        try:
            ((row_count,),) = self._run(f"SELECT count(*) FROM main.{quote(table.name)}")
            for start in range(0, len(table.columns), COLUMNS_PER_QUERY):
                chunk = table.columns[start : start + COLUMNS_PER_QUERY]
                parts = []
                for column in chunk:
                    value = self._value(column.name)
                    parts.append(
                        f"count({quote(column.name)}), count(DISTINCT {value}), "
                        f"min({value}), max({value})"
                    )
                (row,) = self._run(f"SELECT {', '.join(parts)} FROM {source}")
                for index, column in enumerate(chunk):
                    non_null, distinct, low, high = row[index * 4 : index * 4 + 4]
                    value = self._value(column.name)
                    present = f"FROM {source} WHERE {value} IS NOT NULL"
                    examples = self._run(f"SELECT {value} {present} LIMIT {EXAMPLES}")
                    values = []
                    if 0 < distinct <= MAX_VALUES:
                        values = self._run(f"SELECT DISTINCT {value} {present} ORDER BY 1")
                    profiles[column.name] = ColumnProfile(
                        non_null,
                        distinct,
                        low,
                        high,
                        tuple(e for (e,) in examples),
                        tuple(v for (v,) in values),
                    )
        except sqlite3.DatabaseError as error:
            timed_out = "interrupted" in str(error)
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
        try:
            ((total, found),) = self._run(
                f"SELECT count(*), sum(v IN (SELECT {parent} FROM main.{quote(link.ref_table)})) "
                f"FROM (SELECT DISTINCT {child} AS v FROM main.{quote(link.table)} "
                f"WHERE {child} IS NOT NULL LIMIT 1000)"
            )
        except sqlite3.DatabaseError:
            self.warnings.append(f"Could not check a possible link from {link.table!r}.")
            return None
        return found / total if total else None

    @staticmethod
    def _value(name: str) -> str:
        """The column with blobs dropped and long text cut, so profiles stay small."""
        col = quote(name)
        return (
            f"CASE typeof({col}) WHEN 'blob' THEN NULL "
            f"WHEN 'text' THEN substr({col}, 1, {MAX_TEXT}) ELSE {col} END"
        )

    def _run(self, sql: str) -> list[tuple]:
        if time.monotonic() >= self._deadline:
            raise sqlite3.OperationalError("interrupted")
        return self._conn.execute(sql).fetchall()
