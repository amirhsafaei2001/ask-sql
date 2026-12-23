"""One database opened for one caller. Every interface works through this class."""

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from ask_sql.analysis import Analysis, analyze, to_frame
from ask_sql.charts import ChartSpec, suggest_charts
from ask_sql.db import Schema, SQLiteInspector, inspect_database
from ask_sql.security import AccessPolicy, Limits, QueryResult, SQLiteGate


@dataclass(frozen=True)
class QueryOutcome:
    result: QueryResult
    frame: pd.DataFrame
    analysis: Analysis
    charts: tuple[ChartSpec, ...]


class Workspace:
    def __init__(
        self,
        path: Path,
        *,
        allow_sensitive: bool,
        limits: Limits | None = None,
        schema: Schema | None = None,
    ):
        self.schema: Schema = schema or inspect_database(SQLiteInspector(path))
        policy = AccessPolicy.from_schema(self.schema, allow_sensitive=allow_sensitive)
        self._gate = SQLiteGate(path, policy, limits)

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
