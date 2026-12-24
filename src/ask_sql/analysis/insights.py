"""Find noteworthy facts in a result with plain statistics.

Everything here is computed, so insights stay correct even with a weak model. A model
may rephrase them but never produces the numbers. Tests are deliberately strict: a
missed weak signal is better than an invented one.
"""

import math
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import pandas as pd

from ask_sql.text import count_of, format_number, format_percent, format_period, isolate, tr

from .frame import Kind, column_kinds, is_monthly

MAX_INSIGHTS = 6
MAX_SERIES = 20
ANOMALY_Z = 5.0
OUTLIER_Z = 6.0
MIN_CHANGE = 0.05
MONTHS = (
    *(("ژانویه", "January"), ("فوریه", "February"), ("مارس", "March"), ("آوریل", "April")),
    *(("مه", "May"), ("ژوئن", "June"), ("ژوئیه", "July"), ("اوت", "August")),
    *(("سپتامبر", "September"), ("اکتبر", "October"), ("نوامبر", "November")),
    ("دسامبر", "December"),
)


@dataclass(frozen=True)
class Insight:
    kind: str  # anomaly, season, trend, correlation, outlier, constant, ranking
    score: float  # 0..1, for ordering
    title: str
    detail: str
    facts: dict = field(default_factory=dict)
    caution: str | None = None


@dataclass(frozen=True)
class Analysis:
    insights: tuple[Insight, ...]
    limitations: tuple[str, ...]
    next_steps: tuple[str, ...]


def analyze(frame: pd.DataFrame, *, truncated: bool = False) -> Analysis:
    kinds = column_kinds(frame)
    by_kind = {kind: [c for c, k in kinds.items() if k is kind] for kind in Kind}
    times, numbers, categories = (
        by_kind[Kind.TIME],
        by_kind[Kind.NUMBER],
        by_kind[Kind.CATEGORY],
    )
    found: list[Insight] = []
    # A cut result is an arbitrary slice, so patterns across it would mislead.
    if not truncated:
        group = False
        if len(times) == 1 and _is_regular(frame[times[0]]):
            group = _series_column(frame, times[0], categories)
        found += _constants(frame, numbers)
        if group is not False:
            for number in numbers:
                found += _time_insights(frame, times[0], number, group)
        else:
            found += _correlations(frame, numbers)
            if len(categories) == 1 and frame[categories[0]].is_unique:
                found += [i for n in numbers[:1] for i in _ranking(frame, categories[0], n)]
            else:
                found += [i for n in numbers for i in _outliers(frame, n)]
    found.sort(key=lambda insight: -insight.score)
    found = found[:MAX_INSIGHTS]
    return Analysis(tuple(found), _limitations(frame, truncated), _next_steps(found))


def _is_regular(times: pd.Series) -> bool:
    """True for periods such as every month or day, False for dates of separate events."""
    points = times.dropna().drop_duplicates().sort_values()
    if len(points) < 3 or not isinstance(points.iloc[0], pd.Timestamp) or is_monthly(points):
        return len(points) >= 3
    return points.diff().value_counts(normalize=True).iloc[0] >= 0.6


def _series_column(frame: pd.DataFrame, time: str, categories: list[str]):
    """The column that splits rows into series, None for one series, False if neither fits."""
    if frame[time].dropna().is_unique:
        return None
    for column in categories:
        few = frame[column].nunique() <= MAX_SERIES
        if few and not frame.duplicated([time, column]).any():
            return column
    return False


def _time_insights(frame, time, number, group) -> list[Insight]:
    pieces = [(None, frame)] if group is None else list(frame.groupby(group, sort=True))
    found, trends = [], []
    for name, piece in pieces:
        piece = piece[[time, number]].dropna().sort_values(time)
        times, values = piece[time], piece[number].to_numpy(float)
        anomalies = _anomalies(times, values, number, name)
        season = _season(times, values, number, name)
        if season:
            found.append(season)
            # A peak that returns every year is not an anomaly.
            peaks = season.facts["peak_months"]
            anomalies = [
                a
                for a in anomalies
                if a.facts["value"] < a.facts["expected"] or a.facts["time"].month not in peaks
            ]
        else:
            trends.append(_trend(times, values, number, name))
        found += anomalies
    trends = sorted((t for t in trends if t), key=lambda t: -t.score)
    return found + trends[:1]


def _of(name: object) -> str:
    return f" {tr('در', 'in')} {isolate(name)}" if name is not None else ""


def _anomalies(times, values, number, name) -> list[Insight]:
    """Points far from the median of their neighbours, measured in robust deviations."""
    n = len(values)
    if n < 8:
        return []
    expected = np.array(
        [np.median(np.r_[values[max(0, i - 2) : i], values[i + 1 : i + 3]]) for i in range(n)]
    )
    residual = values - expected
    spread = 1.4826 * np.median(np.abs(residual - np.median(residual)))
    spread = max(spread, 0.02 * np.median(np.abs(values)), 1e-12)
    found = []
    for i in np.flatnonzero(np.abs(residual) / spread > ANOMALY_Z):
        change = residual[i] / abs(expected[i]) if expected[i] else math.inf
        if abs(change) < 0.15 or np.mean(values == values[i]) >= 0.5:
            continue  # small, or simply the usual value next to unusual ones
        monthly = is_monthly(times)
        when = format_period(times.iloc[i], monthly=monthly)
        word = tr("افت", "drop") if residual[i] < 0 else tr("جهش", "jump")
        amount = f" {format_percent(abs(change))}" if math.isfinite(change) else ""
        found.append(
            Insight(
                "anomaly",
                # The first or last period is often just incomplete.
                0.45 if i in (0, n - 1) else min(1.0, 0.7 + abs(residual[i]) / spread / 100),
                tr(
                    f"{word}{amount} {isolate(number)}{_of(name)} در {when}",
                    f"{isolate(number)}{_of(name)}:{amount} {word} in {when}",
                ),
                tr(
                    f"مقدار {format_number(values[i])} ثبت شده؛ دوره‌های مجاور حدود "
                    f"{format_number(expected[i])} بوده‌اند.",
                    f"The value is {format_number(values[i])}; the periods around it are about "
                    f"{format_number(expected[i])}.",
                ),
                {
                    "series": name,
                    "time": times.iloc[i],
                    "column": number,
                    "value": float(values[i]),
                    "expected": float(expected[i]),
                },
                tr(
                    "این نقطه در ابتدا یا انتهای بازه است و شاید دادهٔ آن دوره کامل نباشد.",
                    "This is the first or last period, so its data may be incomplete.",
                )
                if i in (0, n - 1)
                else None,
            )
        )
    return found


def _season(times, values, number, name) -> Insight | None:
    """The same months stand out in two consecutive years."""
    if len(values) < 24 or not is_monthly(times):
        return None
    months = times.dt.to_period("M")
    if (months.max() - months.min()).n + 1 != len(values):
        return None  # missing months
    last, before = values[-12:], values[-24:-12]
    if min(last.mean(), before.mean()) <= 0 or last.std() == 0 or before.std() == 0:
        return None
    match = float(np.corrcoef(before, last)[0, 1])
    shape = (before / before.mean() + last / last.mean()) / 2
    lift = shape.max() - 1
    if match < 0.75 or lift < 0.2:
        return None
    calendar = times.dt.month.to_numpy()[-12:]
    peaks = sorted(int(m) for m, level in zip(calendar, shape, strict=True) if level > 1 + lift / 2)
    listed = tr(" و ", " and ").join(tr(*MONTHS[m - 1]) for m in peaks)
    return Insight(
        "season",
        min(1.0, 0.6 + lift / 5),
        tr(
            f"الگوی فصلی {isolate(number)}{_of(name)}",
            f"Seasonal pattern: {isolate(number)}{_of(name)}",
        ),
        tr(
            f"اوج در هر دو سال در {listed} تکرار شده و تا {format_percent(lift)} "
            "بالاتر از میانگین سال است.",
            f"It peaks in {listed} in both years, up to {format_percent(lift)} above the "
            "yearly average.",
        ),
        {"series": name, "column": number, "peak_months": peaks, "lift": float(lift)},
        tr("فقط دو سال آخر مقایسه شده است.", "Only the last two years were compared."),
    )


def _trend(times, values, number, name) -> Insight | None:
    """Mann-Kendall test and Theil-Sen slope for direction, ends of the series for size."""
    n = len(values)
    if n < 8:
        return None
    i, j = np.triu_indices(n, 1)
    difference = values[j] - values[i]
    balance = np.sign(difference).sum()
    z = (abs(balance) - 1) / math.sqrt(n * (n - 1) * (2 * n + 5) / 18)
    p = math.erfc(z / math.sqrt(2))
    slope = float(np.median(difference / (j - i)))
    # Size from typical values at both ends: a straight line can overshoot below zero.
    quarter = max(2, n // 4)
    start, end = float(np.median(values[:quarter])), float(np.median(values[-quarter:]))
    change = (end - start) / abs(start) if start else math.inf
    if p > 0.005 or abs(change) < MIN_CHANGE or (change > 0) != (slope > 0):
        return None
    monthly = is_monthly(times)
    size = (
        f" {tr('حدود', 'by about')} {format_percent(abs(change))}" if math.isfinite(change) else ""
    )
    first = format_period(times.iloc[0], monthly=monthly)
    final = format_period(times.iloc[-1], monthly=monthly)
    return Insight(
        "trend",
        0.4 + 0.4 * abs(balance) / (n * (n - 1) / 2),
        tr(
            f"روند {'صعودی' if slope > 0 else 'نزولی'} {isolate(number)}{_of(name)}",
            f"{'Upward' if slope > 0 else 'Downward'} trend: {isolate(number)}{_of(name)}",
        ),
        tr(
            f"از {first} تا {final}{size} {'افزایش' if slope > 0 else 'کاهش'} دیده می‌شود.",
            f"It {'rises' if slope > 0 else 'falls'}{size} from {first} to {final}.",
        ),
        {"series": name, "column": number, "change": change, "p_value": p},
    )


def _correlations(frame: pd.DataFrame, numbers: list[str]) -> list[Insight]:
    pairs = list(combinations([c for c in numbers if frame[c].nunique() > 3], 2))
    found = []
    for a, b in pairs:
        data = frame[[a, b]].dropna()
        n = len(data)
        if n < 10:
            continue
        if abs(data[a].corr(data[b])) > 0.99999:
            continue  # one column is computed from the other
        rho = float(data[a].rank().corr(data[b].rank()))
        if not math.isfinite(rho) or abs(rho) < 0.3:
            continue
        # Fisher z-test, with Bonferroni correction for the number of pairs tried.
        z = math.atanh(min(abs(rho), 0.999999)) * math.sqrt((n - 3) / 1.06)
        if math.erfc(z / math.sqrt(2)) * len(pairs) > 0.01:
            continue
        strength = (
            tr("بسیار قوی", "Very strong")
            if abs(rho) >= 0.8
            else tr("قوی", "Strong")
            if abs(rho) >= 0.6
            else tr("متوسط", "Moderate")
        )
        found.append(
            Insight(
                "correlation",
                0.4 + 0.5 * abs(rho),
                tr(
                    f"رابطهٔ {strength} {isolate(a)} و {isolate(b)}",
                    f"{strength} link between {isolate(a)} and {isolate(b)}",
                ),
                tr(
                    f"با افزایش {isolate(a)}، {isolate(b)} معمولاً "
                    f"{'بیشتر' if rho > 0 else 'کمتر'} می‌شود "
                    f"(همبستگی رتبه‌ای {format_number(rho, 2)} در {format_number(n)} ردیف).",
                    f"When {isolate(a)} is higher, {isolate(b)} is usually "
                    f"{'higher' if rho > 0 else 'lower'} "
                    f"(rank correlation {format_number(rho, 2)} over {count_of(n, 'row')}).",
                ),
                {"columns": (a, b), "rho": rho, "n": n},
                tr(
                    "همبستگی به‌تنهایی رابطهٔ علت و معلولی را ثابت نمی‌کند.",
                    "A correlation alone does not prove cause and effect.",
                ),
            )
        )
    return found


def _constants(frame: pd.DataFrame, numbers: list[str]) -> list[Insight]:
    """A ratio or amount that never varies often points to one systematic cause."""
    found = []
    groups = [c for c, k in column_kinds(frame).items() if k is Kind.CATEGORY]
    # Equal totals for every group are suspicious even with few groups.
    enough = 4 if len(groups) == 1 and frame[groups[0]].is_unique else 8
    for column in numbers:
        values = frame[column].dropna()
        if len(values) >= enough and values.nunique() == 1 and values.iloc[0] not in (0, 1):
            found.append(
                Insight(
                    "constant",
                    0.75,
                    tr(
                        f"{isolate(column)} در همهٔ ردیف‌ها یکسان است",
                        f"{isolate(column)} is the same in every row",
                    ),
                    tr(
                        f"هر {format_number(len(values))} ردیف مقدار "
                        f"{format_number(values.iloc[0])} دارد؛ "
                        "چنین نظمی معمولاً یک علت مشترک دارد.",
                        f"All {count_of(len(values), 'row')} have the value "
                        f"{format_number(values.iloc[0])}. Such regularity usually has one "
                        "common cause.",
                    ),
                    {"column": column, "value": float(values.iloc[0]), "n": len(values)},
                    tr(
                        "اگر انتظار تفاوت دارید، پیوند جدول‌ها در SQL را بررسی کنید.",
                        "If you expected differences, check how the SQL joins the tables.",
                    )
                    if enough == 4
                    else None,
                )
            )
    return found


def _outliers(frame: pd.DataFrame, column: str) -> list[Insight]:
    values = frame[column].dropna().astype(float)
    if len(values) < 20 or values.nunique() < 3:
        return []
    # Skewed positive data (money, durations) is judged on a log scale.
    low, middle, high = values.quantile([0.1, 0.5, 0.9])
    skewed = values.min() > 0 and high - middle > 1.3 * (middle - low)
    scaled = np.log(values) if skewed else values
    center = scaled.median()
    spread = max(
        1.4826 * (scaled - center).abs().median(),
        (scaled.quantile(0.75) - scaled.quantile(0.25)) / 1.349,
    )
    if spread == 0:
        return []
    # On a log scale every value near zero looks far away, so only large ones count.
    distance = scaled - center if skewed else (scaled - center).abs()
    far = values[distance / spread > OUTLIER_Z]
    if far.empty or len(far) > 0.05 * len(values):
        return []
    extreme = far.loc[(far - values.median()).abs().idxmax()]
    return [
        Insight(
            "outlier",
            0.8,
            tr(
                f"{format_number(len(far))} مقدار غیرعادی در {isolate(column)}",
                f"{count_of(len(far), 'unusual value')} in {isolate(column)}",
            ),
            tr(
                f"دورترین مقدار {format_number(extreme)} است و میانه "
                f"{format_number(values.median())}.",
                f"The furthest is {format_number(extreme)}; the median is "
                f"{format_number(values.median())}.",
            ),
            {"column": column, "rows": [int(i) for i in far.index], "extreme": float(extreme)},
            tr(
                "ممکن است خطای ثبت یا یک مورد واقعی و نادر باشد؛ ردیف‌ها را بررسی کنید.",
                "It may be an entry error or a real but rare case; check the rows.",
            ),
        )
    ]


def _ranking(frame: pd.DataFrame, category: str, number: str) -> list[Insight]:
    data = frame[[category, number]].dropna().sort_values(number, ascending=False)
    if len(data) < 3 or data[number].iloc[-1] < 0 or data[number].iloc[0] <= 0:
        return []
    (top, high), (bottom, low) = data.iloc[0], data.iloc[-1]
    if low and high / low < 1.1:
        return []
    ratio = format_number(high / low) if low else ""
    times = tr(f"، {ratio} برابر کمترین", f", {ratio} times the lowest") if low else ""
    return [
        Insight(
            "ranking",
            0.3 + 0.2 * (1 - low / high),
            tr(
                f"بیشترین {isolate(number)}: {isolate(top)}",
                f"Highest {isolate(number)}: {isolate(top)}",
            ),
            tr(
                f"مقدار آن {format_number(high)} است{times} "
                f"({isolate(bottom)} با {format_number(low)}).",
                f"Its value is {format_number(high)}{times} "
                f"({isolate(bottom)}, {format_number(low)}).",
            ),
            {"column": number, "top": top, "bottom": bottom, "high": high, "low": low},
        )
    ]


def _limitations(frame: pd.DataFrame, truncated: bool) -> tuple[str, ...]:
    notes = []
    if truncated:
        notes.append(
            tr(
                "نتیجه به سقف ردیف رسیده و ناقص است؛ برای جلوگیری از برداشت غلط، الگویابی "
                "انجام نشد.",
                "The result was cut at the row limit, so no patterns were looked for: they could "
                "mislead.",
            )
        )
    if 0 < len(frame) < 8 and Kind.TIME in column_kinds(frame).values():
        notes.append(
            tr(
                "تعداد ردیف‌ها برای تشخیص الگوی آماری کم است.",
                "There are too few rows to detect a statistical pattern.",
            )
        )
    for column in frame.columns:
        missing = frame[column].isna().mean() if len(frame) else 0
        if missing >= 0.1:
            notes.append(
                tr(
                    f"{format_percent(missing)} مقادیر {isolate(column)} خالی است.",
                    f"{format_percent(missing)} of the values in {isolate(column)} are missing.",
                )
            )
    return tuple(notes)


NEXT_STEPS = {
    "anomaly": (
        "آن دوره را به تفکیک جزئیات بررسی کنید تا علت تغییر ناگهانی روشن شود.",
        "Break that period down by detail to see what caused the sudden change.",
    ),
    "season": (
        "ظرفیت و برنامه‌ریزی را در ماه‌های اوج با ماه‌های عادی مقایسه کنید.",
        "Compare capacity and planning in the peak months with ordinary months.",
    ),
    "trend": (
        "روند را به تفکیک گروه‌ها بشکنید تا معلوم شود کدام بخش آن را می‌سازد.",
        "Split the trend by group to see which part drives it.",
    ),
    "correlation": (
        "همین رابطه را در زیرگروه‌ها بسنجید تا اثر عامل سوم کنار گذاشته شود.",
        "Check the same link inside subgroups to rule out a third factor.",
    ),
    "outlier": (
        "ردیف‌های غیرعادی را با منبع اصلی داده تطبیق دهید.",
        "Compare the unusual rows with the original source of the data.",
    ),
    "constant": (
        "منشأ مشترک این ردیف‌ها، مثل روش ثبت یا تاریخ، را بررسی کنید.",
        "Look for what these rows share, such as how or when they were recorded.",
    ),
    "ranking": (
        "ببینید تفاوت گروه‌ها از تعداد است یا از مقدار متوسط هر مورد.",
        "See whether the groups differ in number or in the average size of each case.",
    ),
}


def _next_steps(insights: list[Insight]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tr(*NEXT_STEPS[i.kind]) for i in insights))[:3]
