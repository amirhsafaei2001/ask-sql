"""The structured chart description that a model, preset or rule produces."""

from enum import StrEnum

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from ask_sql.analysis.frame import Kind, column_kinds

MAX_BARS = 40
MAX_LINES = 8
MAX_SCATTER_SERIES = 3  # beyond three, colours are no longer safe for colour-blind readers
MAX_HEATMAP_ROWS = 40


class ChartType(StrEnum):
    LINE = "line"
    BAR = "bar"
    SCATTER = "scatter"
    HISTOGRAM = "histogram"
    HEATMAP = "heatmap"


class ChartSpec(BaseModel):
    """Column names must match the query result exactly."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: ChartType
    x: str = Field(description="Column for the horizontal position, or for the bar names.")
    y: str | None = Field(None, description="Numeric column. Omit only for a histogram.")
    series: str | None = Field(None, description="Column that splits lines, points or rows.")
    title: str = Field(min_length=1, max_length=120)
    x_label: str | None = Field(None, max_length=60, description="Readable name for x.")
    y_label: str | None = Field(None, max_length=60, description="Readable name for y, with unit.")


def check_spec(spec: ChartSpec, frame: pd.DataFrame) -> list[str]:
    """Problems that would make this chart wrong or unreadable. Empty means it is fine."""
    named = [c for c in (spec.x, spec.y, spec.series) if c is not None]
    missing = [c for c in named if c not in frame.columns]
    if missing:
        return [f"The result has no column named {c!r}." for c in missing]
    if len(set(named)) != len(named):
        return ["Each column can be used only once."]
    if frame.empty:
        return ["The result has no rows."]

    kinds = column_kinds(frame)
    problems = []
    if spec.type is ChartType.HISTOGRAM:
        if spec.y or spec.series:
            problems.append("A histogram uses only x.")
        if kinds[spec.x] is not Kind.NUMBER:
            problems.append("A histogram needs a numeric x.")
        return problems

    if spec.y is None:
        return [f"A {spec.type} chart needs y."]
    if kinds[spec.y] is not Kind.NUMBER:
        return [f"y must be numeric, but {spec.y!r} is {kinds[spec.y]}."]

    groups = frame[spec.series].nunique() if spec.series else 1
    keys = [spec.x, spec.series] if spec.series else [spec.x]
    repeated = frame.duplicated(keys).any()
    match spec.type:
        case ChartType.LINE:
            if kinds[spec.x] not in (Kind.TIME, Kind.NUMBER):
                problems.append("A line chart needs a time or numeric x.")
            if repeated:
                problems.append("A line chart needs one row per x and series.")
            if frame[spec.x].nunique() < 2:
                problems.append("A line chart needs at least two points.")
            if groups > MAX_LINES:
                problems.append(f"At most {MAX_LINES} lines are readable; use a heatmap.")
        case ChartType.BAR:
            if spec.series:
                problems.append("Bar charts take one series; use a heatmap for two dimensions.")
            if repeated:
                problems.append("A bar chart needs one row per bar.")
            if len(frame) > MAX_BARS:
                problems.append(f"At most {MAX_BARS} bars are readable.")
        case ChartType.SCATTER:
            if kinds[spec.x] is not Kind.NUMBER:
                problems.append("A scatter chart needs a numeric x.")
            if groups > MAX_SCATTER_SERIES:
                problems.append(f"At most {MAX_SCATTER_SERIES} point groups are readable.")
        case ChartType.HEATMAP:
            if not spec.series:
                problems.append("A heatmap needs series for its rows.")
            elif repeated:
                problems.append("A heatmap needs one row per cell.")
            elif len(frame) < 0.5 * frame[spec.x].nunique() * groups:
                problems.append("Most heatmap cells would be empty.")
            if groups > MAX_HEATMAP_ROWS:
                problems.append(f"At most {MAX_HEATMAP_ROWS} heatmap rows are readable.")
    return problems
