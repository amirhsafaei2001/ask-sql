"""Draw a ChartSpec with Plotly. Independent of any model."""

import html
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from pandas.api import types

from ask_sql.analysis.frame import is_monthly
from ask_sql.analysis.insights import Insight
from ask_sql.text import current_language, format_number, format_period, rtl, tr

from .spec import ChartSpec, ChartType, check_spec

RTL = re.compile(r"[\u0590-\u08ff]")
LEADING_NUMBER = re.compile(r"\s*(\d+(?:\.\d+)?)")
MAX_LABEL = 32
FONT = "Vazirmatn, Tahoma, 'Segoe UI', system-ui, sans-serif"


@dataclass(frozen=True)
class Theme:
    surface: str
    ink: str
    muted: str
    grid: str
    axis: str
    context: str  # series that only give background to a highlighted one
    alert: str
    series: tuple[str, ...]  # fixed order, safe for colour-blind readers
    ramp: tuple[str, str]  # low and high end of the heatmap


# Validated for colour-blind readers in this order; scatter charts use the first three.
LIGHT = Theme(
    *("#ffffff", "#17212b", "#55626f", "#e3e8ed", "#c3ccd5", "#c3ccd5", "#b3263a"),
    ("#008f8f", "#e0702a", "#4f5fc9", "#d69a00", "#d9608f", "#2f8a3c", "#8a4fc0", "#c93a3a"),
    ("#d8ecec", "#00474a"),
)
DARK = Theme(
    *("#191919", "#efefef", "#9c9c9c", "#303030", "#474747", "#5a5a5a", "#dc3c3d"),
    ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"),
    ("#0e3d7e", "#cce3fd"),
)


def render(
    spec: ChartSpec,
    frame: pd.DataFrame,
    *,
    theme: Theme = LIGHT,
    insights: Iterable[Insight] = (),
) -> go.Figure:
    problems = check_spec(spec, frame)
    if problems:
        raise ValueError(" ".join(problems))
    columns = [c for c in (spec.x, spec.y, spec.series) if c]
    data = frame[columns].dropna()
    figure = go.Figure()
    match spec.type:
        case ChartType.LINE:
            _line(figure, spec, data, theme, list(insights))
        case ChartType.BAR:
            _bar(figure, spec, data, theme)
        case ChartType.SCATTER:
            _scatter(figure, spec, data, theme)
        case ChartType.HISTOGRAM:
            _histogram(figure, spec, data, theme)
        case ChartType.HEATMAP:
            _heatmap(figure, spec, data, theme)
    start = (
        {"x": 0, "xanchor": "left", "pad": {"l": 24}}
        if current_language() == "en"
        else {"x": 1, "xanchor": "right", "pad": {"r": 24}}
    )
    figure.update_layout(
        title={
            "text": f"<b>{_label(spec.title)}</b>",
            **start,
            "xref": "container",
            "font": {"size": 16, "color": theme.ink},
        },
        font={"family": FONT, "size": 12, "color": theme.muted},
        paper_bgcolor=theme.surface,
        plot_bgcolor=theme.surface,
        hoverlabel={"font": {"family": FONT, "color": theme.ink}, "bgcolor": theme.surface},
        dragmode=False,
    )
    figure.update_xaxes(fixedrange=True, zeroline=False, title_standoff=12)
    figure.update_yaxes(fixedrange=True, zeroline=False)
    return figure


def _safe(value: object) -> str:
    """Plotly renders some HTML in labels; text from the database must stay text."""
    return html.escape(str(value), quote=False)


def _label(text: str) -> str:
    """Chart text is laid out left to right, which would reorder mixed Persian and English."""
    return rtl(_safe(text)) if RTL.search(text) else _safe(text)


def _names(values: pd.Series) -> list[str]:
    if types.is_datetime64_any_dtype(values):
        monthly = is_monthly(values)
        return [format_period(v, monthly=monthly) for v in values]
    if types.is_numeric_dtype(values):
        return [_number(v) for v in values]
    return [_safe(v) for v in values]


def _number(value: float, digits: int | None = None) -> str:
    text = format_number(value, digits)
    return text if current_language() == "en" else rtl(text)


def _short(names: list[str]) -> list[str]:
    """Axis labels; the full name stays in the tooltip."""
    return [n if len(n) <= MAX_LABEL else n[: MAX_LABEL - 1] + "…" for n in names]


def _margins(left: list[str], right: list[str] = ()) -> dict:
    """Room for the labels on each side, estimated from their length."""

    def room(names):
        return 20 + round(6.8 * max((len(n) for n in names), default=0))

    return {"l": room(left), "r": room(right), "t": 72, "b": 56}


def _measure_name(figure: go.Figure, name: str) -> None:
    """Name the vertical axis horizontally above it: rotated Persian is hard to read."""
    figure.add_annotation(
        **{"text": _label(name), "xref": "paper", "yref": "paper", "x": 0, "y": 1.02},
        **{"showarrow": False, "xanchor": "left", "yanchor": "bottom"},
    )


def _ticks(low: float, high: float, count: int = 5) -> list[float]:
    """Round tick positions that cover low..high."""
    if low == high:
        low, high = min(low, 0), max(high, 0) or 1
    raw = (high - low) / count
    size = 10 ** math.floor(math.log10(raw))
    step = next(s * size for s in (1, 2, 5, 10) if s * size >= raw)
    first = math.floor(low / step)
    last = math.ceil(high / step)
    return [i * step for i in range(first, last + 1)]


def _value_axis(values: pd.Series, title: str, theme: Theme, *, zero: bool) -> dict:
    low, high = float(values.min()), float(values.max())
    if zero:
        low, high = min(low, 0), max(high, 0)
    ticks = _ticks(low, high)
    return {
        "title": {"text": _label(title), "font": {"color": theme.muted}},
        "tickvals": ticks,
        "ticktext": [_number(t, 2) for t in ticks],
        "range": [ticks[0], ticks[-1]],
        "gridcolor": theme.grid,
        "showline": False,
    }


def _position_axis(values: pd.Series, title: str, theme: Theme, most: int = 8) -> dict:
    """A time or ordered axis with a few evenly spaced labels."""
    points = values.drop_duplicates().sort_values()
    points = points.iloc[:: max(1, math.ceil(len(points) / most))]
    axis = {
        "title": {"text": _label(title), "font": {"color": theme.muted}},
        "tickvals": list(points),
        "ticktext": _names(points),
        "showgrid": False,
        "showline": True,
        "linecolor": theme.axis,
    }
    if not types.is_datetime64_any_dtype(values) and not types.is_numeric_dtype(values):
        axis |= {"type": "category", "categoryorder": "array"}
        axis["categoryarray"] = list(values.drop_duplicates().sort_values())
    return axis


def _hover(spec: ChartSpec, group: str | None = None) -> str:
    lines = [f"<b>{_safe(group)}</b>"] if group is not None else []
    lines += ["%{customdata[0]}", f"{_safe(spec.y_label or spec.y)}: %{{customdata[1]}}"]
    return "<br>".join(lines) + "<extra></extra>"


def _custom(data: pd.DataFrame, spec: ChartSpec) -> list:
    return list(zip(_names(data[spec.x]), _names(data[spec.y]), strict=True))


def _line(figure, spec, data, theme, insights) -> None:
    notable = [
        i for i in insights if i.kind in ("anomaly", "season") and i.facts["column"] == spec.y
    ]
    anomalies = [i for i in notable if i.kind == "anomaly"]
    data = data.sort_values(spec.x)
    groups = [(None, data)] if not spec.series else list(data.groupby(spec.series, sort=True))
    marked = {i.facts["series"] for i in notable}
    # With many lines, one unusual series is the story: colour it and grey the rest.
    emphasise = len(groups) > 3 and len(marked) == 1
    for index, (name, piece) in enumerate(groups):
        context = emphasise and name not in marked
        colour = theme.context if context else theme.series[0 if emphasise else index]
        figure.add_scatter(
            x=piece[spec.x],
            y=piece[spec.y],
            mode="lines",
            name=_safe(name) if name is not None else "",
            line={"color": colour, "width": 1.5 if context else 2, "shape": "linear"},
            customdata=_custom(piece, spec),
            hovertemplate=_hover(spec, name),
            showlegend=len(groups) > 1 and not emphasise,
            zorder=0 if context else 1,
        )
        if emphasise and not context:
            last = piece.iloc[-1]
            figure.add_annotation(
                **{"x": last[spec.x], "y": last[spec.y], "text": f"<b>{_safe(name)}</b>"},
                **{"showarrow": False, "xanchor": "right", "yanchor": "bottom", "yshift": 6},
                **{"font": {"color": theme.ink}, "bgcolor": theme.surface, "opacity": 0.9},
            )
    for insight in anomalies:
        facts = insight.facts
        figure.add_scatter(
            x=[facts["time"]],
            y=[facts["value"]],
            mode="markers",
            marker={"size": 11, "color": theme.alert, "line": {"color": theme.surface, "width": 2}},
            **{"showlegend": False, "hoverinfo": "skip", "zorder": 2},
        )
        below = facts["value"] < facts["expected"]
        figure.add_annotation(
            **{"x": facts["time"], "y": facts["value"], "text": _number(facts["value"])},
            **{"showarrow": False, "yshift": -16 if below else 16},
            font={"color": theme.ink, "size": 13},
        )
    if emphasise:
        figure.add_annotation(
            text=_label(tr("خطوط خاکستری: بقیهٔ گروه‌ها", "Grey lines: the other groups")),
            **{"xref": "paper", "yref": "paper", "x": 1, "y": 1.02, "showarrow": False},
            **{"xanchor": "right", "yanchor": "bottom", "font": {"color": theme.muted}},
        )
    axis = _value_axis(data[spec.y], "", theme, zero=True)
    _measure_name(figure, spec.y_label or spec.y)
    figure.update_layout(
        height=420,
        margin=_margins(axis["ticktext"]),
        hovermode="closest",
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 1, "xanchor": "right"},
        xaxis=_position_axis(data[spec.x], spec.x_label or spec.x, theme),
        yaxis=axis,
    )


def _bar(figure, spec, data, theme) -> None:
    ordered = types.is_datetime64_any_dtype(data[spec.x]) or types.is_numeric_dtype(data[spec.x])
    # Largest on top; bars with a natural order keep it.
    if ordered:
        data = data.sort_values(spec.x, ascending=False)
    elif data[spec.x].map(lambda v: LEADING_NUMBER.match(str(v)) is not None).all():
        # Ranges such as "0-2", "3-7", "31+"
        start = data[spec.x].map(lambda v: float(LEADING_NUMBER.match(str(v))[1]))
        data = data.loc[start.sort_values(ascending=False, kind="stable").index]
    else:
        data = data.sort_values(spec.y)
    names = _names(data[spec.x])
    labels = _short(names)
    mirrored = any(RTL.search(n) for n in names) and data[spec.y].min() >= 0
    values = data[spec.y]
    positions = list(range(len(names)))  # names may repeat after formatting
    axis = _value_axis(values, spec.y_label or spec.y, theme, zero=True)
    span = axis["range"][1] - axis["range"][0]
    figure.add_bar(
        x=values,
        y=positions,
        orientation="h",
        width=0.6,
        marker={"color": theme.series[0], "cornerradius": 4},
        text=[_number(v) for v in values],
        textposition="outside",
        textfont={"color": theme.ink},
        cliponaxis=False,
        customdata=_custom(data, spec),
        hovertemplate=_hover(spec),
    )
    low, high = axis["range"]
    room = high + span * 0.12  # space for the value label at the tip
    # Every bar carries its value, so the value axis would only repeat it.
    axis |= {"showticklabels": False, "showgrid": False}
    axis["range"] = [room, low] if mirrored else [low - (span * 0.12 if low < 0 else 0), room]
    figure.update_layout(
        height=130 + 36 * len(names),
        margin=_margins([] if mirrored else labels, labels if mirrored else []),
        showlegend=False,
        xaxis=axis,
        yaxis={
            **{"tickvals": positions, "ticktext": [f" {n} " for n in labels]},
            **{"side": "right" if mirrored else "left", "showgrid": False},
            "tickfont": {"color": theme.ink, "size": 13},
        },
    )


def _scatter(figure, spec, data, theme) -> None:
    groups = [(None, data)] if not spec.series else list(data.groupby(spec.series, sort=True))
    for index, (name, piece) in enumerate(groups):
        figure.add_scatter(
            x=piece[spec.x],
            y=piece[spec.y],
            mode="markers",
            name=_safe(name) if name is not None else "",
            marker={
                **{"size": 9, "color": theme.series[index]},
                "opacity": 0.9 if len(data) <= 200 else 0.5,
                "line": {"color": theme.surface, "width": 1 if len(data) > 200 else 2},
            },
            customdata=_custom(piece, spec),
            hovertemplate=f"{_safe(spec.x_label or spec.x)}: " + _hover(spec, name),
            showlegend=len(groups) > 1,
        )
    axis = _value_axis(data[spec.y], "", theme, zero=False)
    _measure_name(figure, spec.y_label or spec.y)
    figure.update_layout(
        height=420,
        margin=_margins(axis["ticktext"]),
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 1, "xanchor": "right"},
        hovermode="closest",
        xaxis=_value_axis(data[spec.x], spec.x_label or spec.x, theme, zero=False),
        yaxis=axis,
    )


def _histogram(figure, spec, data, theme) -> None:
    values = data[spec.x].to_numpy(float)
    edges = np.array(_ticks(values.min(), values.max(), count=20))
    counts, edges = np.histogram(values, edges)
    ranges = [
        f"{_number(a, 2)} {tr('تا', 'to')} {_number(b, 2)}"
        for a, b in zip(edges, edges[1:], strict=False)
    ]
    figure.add_bar(
        x=(edges[:-1] + edges[1:]) / 2,
        y=counts,
        width=np.diff(edges) * 0.94,
        marker={"color": theme.series[0], "cornerradius": 4},
        customdata=list(zip(ranges, [_number(c) for c in counts], strict=True)),
        hovertemplate="%{customdata[0]}<br>"
        + tr("تعداد", "Count")
        + ": %{customdata[1]}<extra></extra>",
    )
    axis = _value_axis(data[spec.x], spec.x_label or spec.x, theme, zero=False)
    axis |= {"range": [edges[0], edges[-1]], "showgrid": False}
    heights = _value_axis(pd.Series(counts), "", theme, zero=True)
    _measure_name(figure, tr("تعداد ردیف", "Number of rows"))
    figure.update_layout(
        height=380,
        margin=_margins(heights["ticktext"]),
        showlegend=False,
        xaxis=axis,
        yaxis=heights,
    )


def _heatmap(figure, spec, data, theme) -> None:
    table = data.pivot(index=spec.series, columns=spec.x, values=spec.y).sort_index(axis=1)
    if not types.is_datetime64_any_dtype(table.index) and not types.is_numeric_dtype(table.index):
        table = table.loc[table.mean(axis=1).sort_values().index]
    columns, rows = _names(pd.Series(table.columns)), _names(pd.Series(table.index))
    ticks = _ticks(float(data[spec.y].min()), float(data[spec.y].max()), count=4)
    hover = [
        [
            f"{r}<br>{c}<br>{_safe(spec.y_label or spec.y)}: {_number(v)}"
            for c, v in zip(columns, line, strict=True)
        ]
        for r, line in zip(rows, table.to_numpy(float), strict=True)
    ]
    shown = range(0, len(columns), max(1, math.ceil(len(columns) / 7)))
    # Row names go on the side where reading starts, the colour scale on the other.
    english = current_language() == "en"
    figure.add_heatmap(
        z=table.to_numpy(float),
        x=list(range(len(columns))),
        y=list(range(len(rows))),
        colorscale=[[0, theme.ramp[0]], [1, theme.ramp[1]]],
        **{"xgap": 2, "ygap": 2, "text": hover, "hovertemplate": "%{text}<extra></extra>"},
        colorbar={
            **{"tickvals": ticks, "ticktext": [_number(t) for t in ticks]},
            **{"thickness": 10, "outlinewidth": 0},
            **({"x": 1.02, "xanchor": "left"} if english else {"x": -0.02, "xanchor": "right"}),
        },
    )
    labels = _short(rows)
    scale = [_number(t) for t in ticks]
    margins = _margins(labels, scale) if english else _margins(scale, labels)
    side = "r" if english else "l"
    _measure_name(figure, spec.y_label or spec.y)
    figure.update_layout(
        height=170 + 38 * len(rows),
        margin=margins | {side: margins[side] + 24},
        xaxis={
            "title": {"text": _label(spec.x_label or spec.x)},
            **{"tickvals": list(shown), "ticktext": [columns[i] for i in shown]},
            "tickangle": 0,
            "showgrid": False,
        },
        yaxis={
            **{"tickvals": list(range(len(rows))), "ticktext": [f" {r} " for r in labels]},
            **{"side": "left" if english else "right", "showgrid": False},
            "tickfont": {"color": theme.ink, "size": 13},
        },
    )
