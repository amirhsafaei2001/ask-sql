"""Choose charts from the shape of the data, without a model."""

import pandas as pd

from ask_sql.analysis.frame import Kind, column_kinds

from .spec import ChartSpec, ChartType, check_spec


def suggest_charts(frame: pd.DataFrame, limit: int = 3) -> list[ChartSpec]:
    """Best charts first. Empty when a table or a single number says it better."""
    if len(frame) < 2:
        return []
    kinds = column_kinds(frame)
    times, numbers, categories = (
        [c for c, k in kinds.items() if k is kind]
        for kind in (Kind.TIME, Kind.NUMBER, Kind.CATEGORY)
    )
    options: list[ChartSpec] = []

    def add(kind: ChartType, x: str, y: str | None, series: str | None, title: str) -> None:
        options.append(ChartSpec(type=kind, x=x, y=y, series=series, title=title[:120]))

    for number in numbers:
        for time in times:
            add(ChartType.LINE, time, number, None, f"{number} در طول زمان")
            for category in categories:
                title = f"{number} به تفکیک {category}"
                add(ChartType.LINE, time, number, category, title)
                add(ChartType.HEATMAP, time, number, category, title)
        for category in categories:
            add(ChartType.BAR, category, number, None, f"{number} بر حسب {category}")
        for i, first in enumerate(categories):
            for second in categories[i + 1 :]:
                title = f"{number} بر حسب {first} و {second}"
                add(ChartType.HEATMAP, first, number, second, title)
    for i, a in enumerate(numbers):
        for b in numbers[i + 1 :]:
            add(ChartType.SCATTER, a, b, None, f"رابطهٔ {a} و {b}")
    if len(frame) >= 20 and not times and not categories and len(numbers) == 1:
        for number in numbers:
            if frame[number].nunique() > 5:
                add(ChartType.HISTOGRAM, number, None, None, f"توزیع {number}")
    return [o for o in options if not check_spec(o, frame)][:limit]
