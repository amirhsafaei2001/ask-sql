"""One database opened for one caller. Every interface works through this class."""

from dataclasses import dataclass, replace
from pathlib import Path

import pandas as pd

from ask_sql.analysis import Analysis, analyze, to_frame
from ask_sql.charts import ChartSpec, suggest_charts
from ask_sql.db import Column, Schema, Table
from ask_sql.db.postgres import NUMBERS
from ask_sql.security import AccessPolicy, Limits, QueryResult

from .sources import Source, as_source


@dataclass(frozen=True)
class QueryOutcome:
    result: QueryResult
    frame: pd.DataFrame
    analysis: Analysis
    charts: tuple[ChartSpec, ...]


class Workspace:
    def __init__(
        self,
        place: Path | Source,
        *,
        allow_sensitive: bool,
        limits: Limits | None = None,
        schema: Schema | None = None,
    ):
        source = as_source(place)
        self.schema: Schema = schema or source.inspect()
        if self.schema.dialect == "postgres" and not allow_sensitive:
            # A view may show a closed column under another name.
            tables = tuple(_careful(t) for t in self.schema.tables if t.kind != "view")
            self.schema = replace(self.schema, tables=tables)
        policy = AccessPolicy.from_schema(self.schema, allow_sensitive=allow_sensitive)
        self._gate = source.gate(policy, limits)

    def close(self) -> None:
        """Give the connection back until the next query."""
        self._gate.close()

    def check(self, sql: str) -> None:
        self._gate.check(sql)

    def query(self, sql: str) -> QueryOutcome:
        result = self._gate.run(sql)
        frame = to_frame(result.columns, result.rows)
        return QueryOutcome(
            result,
            frame,
            analyze(frame, truncated=result.truncated),
            tuple(suggest_charts(frame)),
        )


def _careful(table: Table) -> Table:
    """Without a look at the values, any text column may hold an email or a phone number."""
    if table.row_count is not None:
        return table

    def close(column: Column) -> Column:
        plain = column.declared_type.lower().startswith((*NUMBERS, "date", "time", "boolean"))
        return column if plain else replace(column, sensitive=True)

    return replace(table, columns=tuple(map(close, table.columns)))
