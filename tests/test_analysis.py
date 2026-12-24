import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

from ask_sql.analysis import PRESETS, Kind, analyze, available_presets, column_kinds, to_frame
from ask_sql.charts import (
    DARK,
    LIGHT,
    ChartSpec,
    ChartType,
    check_spec,
    render,
    suggest_charts,
)
from ask_sql.db import SQLiteInspector, inspect_database
from ask_sql.sample_data import generate
from ask_sql.security import AccessPolicy, SQLiteGate
from ask_sql.text import format_number, format_percent

MONTHS = pd.date_range("2024-01-01", periods=24, freq="MS")
CLINIC_3 = generate.CLINICS[generate.OUTAGE_CLINIC_ID - 1][0]
WINTER = list(generate.SPECIALTIES)[generate.WINTER_SPECIALTY_ID - 1]


@pytest.fixture(scope="module")
def run(clinic_db):
    schema = inspect_database(SQLiteInspector(clinic_db))
    gate = SQLiteGate(clinic_db, AccessPolicy.from_schema(schema, allow_sensitive=False))

    def execute(sql):
        result = gate.run(sql)
        return to_frame(result.columns, result.rows), result.truncated

    execute.schema = schema
    return execute


@pytest.fixture(scope="module")
def raw(clinic_db):
    with closing(sqlite3.connect(clinic_db)) as conn:
        tables = ["appointments", "doctors", "clinics", "specialties", "patients", "insurers"]
        tables += ["appointment_services", "payments"]
        return {t: pd.read_sql(f"SELECT * FROM {t}", conn) for t in tables}


@pytest.fixture(scope="module")
def results(run):
    return {p.id: run(p.sql) for p in PRESETS}


def kinds_of(analysis):
    return [i.kind for i in analysis.insights]


# Preset results against an independent pandas calculation from the raw tables


def visits_by(raw, table, key):
    visits = raw["appointments"].merge(raw["doctors"], left_on="doctor_id", right_on="id")
    visits = visits.merge(raw[table], left_on=key, right_on="id", suffixes=("", "_group"))
    month = pd.to_datetime(visits["scheduled_at"].str[:7])
    return visits.groupby([month, "name"]).size()


@pytest.mark.parametrize(
    ("preset", "table", "key"),
    [
        ("monthly_visits_by_clinic", "clinics", "clinic_id"),
        ("seasonality_by_specialty", "specialties", "specialty_id"),
    ],
)
def test_monthly_presets_match_pandas(results, raw, preset, table, key):
    frame, truncated = results[preset]
    actual = {(a, b): n for a, b, n in frame.itertuples(index=False)}
    assert actual == visits_by(raw, table, key).to_dict() and not truncated


def test_billing_preset_matches_pandas(results, raw):
    items = raw["appointment_services"].merge(
        raw["appointments"], left_on="appointment_id", right_on="id"
    )
    items = items.merge(raw["doctors"], left_on="doctor_id", right_on="id")
    items = items.merge(raw["clinics"], left_on="clinic_id", right_on="id", suffixes=("", "_c"))
    expected = (items["quantity"] * items["unit_price"]).groupby(items["name"]).sum()
    frame, _ = results["billing_by_clinic"]
    assert dict(frame.itertuples(index=False)) == expected.to_dict()


def test_no_show_preset_matches_pandas(results, raw):
    visits = raw["appointments"]
    lead = pd.to_datetime(visits["scheduled_at"].str[:10]) - pd.to_datetime(visits["booked_on"])
    groups = (visits["status"] == "no_show").groupby(lead.dt.days)
    expected = (groups.mean() * 100)[groups.size() >= 100]
    frame, _ = results["no_show_by_lead_time"]
    assert list(frame.iloc[:, 0]) == list(expected.index)
    assert np.allclose(frame.iloc[:, 1], expected, atol=0.051)


def test_overpayment_preset_matches_pandas(results, raw):
    items = raw["appointment_services"]
    bills = (items["quantity"] * items["unit_price"]).groupby(items["appointment_id"]).sum()
    paid = (
        raw["payments"]
        .query("payer == 'patient'")
        .merge(raw["appointments"], left_on="appointment_id", right_on="id", suffixes=("", "_a"))
    )
    paid = paid.merge(raw["patients"], left_on="patient_id", right_on="id", suffixes=("", "_p"))
    cover = paid["insurer_id"].map(raw["insurers"].set_index("id")["coverage_percent"]).fillna(0)
    total = paid["appointment_id"].map(bills)
    due = total - (total * cover // 100)
    over = paid["amount"] > due
    frame, _ = results["payments_above_bill"]
    assert set(frame["پرداخت"]) == {f"پرداخت {i}" for i in paid.loc[over, "id"]}
    assert sorted(frame["مازاد (تومان)"]) == sorted((paid["amount"] - due)[over])
    assert len(frame) == generate.OUTLIER_PAYMENTS


# Planted patterns must be found, and nothing louder than them


def test_outage_is_the_top_insight(results):
    top = analyze(results["monthly_visits_by_clinic"][0]).insights[0]
    assert (top.kind, top.facts["series"]) == ("anomaly", CLINIC_3)
    assert top.facts["time"] == pd.Timestamp(*generate.OUTAGE_MONTH, 1)


def test_winter_season_is_found_only_for_its_specialty(results):
    analysis = analyze(results["seasonality_by_specialty"][0])
    seasons = [i for i in analysis.insights if i.kind == "season"]
    assert [i.facts["series"] for i in seasons] == [WINTER]
    assert seasons[0].facts["peak_months"] == [1, 2, 12]
    assert "anomaly" not in kinds_of(analysis)


def test_lead_time_correlation(results):
    top = analyze(results["no_show_by_lead_time"][0]).insights[0]
    assert top.kind == "correlation" and top.facts["rho"] > 0.8 and top.caution


def test_overpayments_share_one_factor(results):
    top = analyze(results["payments_above_bill"][0]).insights[0]
    assert top.kind == "constant" and top.facts["value"] == generate.OUTLIER_FACTOR


def test_waiting_time_lowers_satisfaction(run):
    frame, _ = run(
        """SELECT wait_minutes / 5 * 5 AS wait, avg(satisfaction) AS score FROM appointments
           WHERE satisfaction IS NOT NULL GROUP BY 1 HAVING count(*) >= 30 ORDER BY 1"""
    )
    (insight,) = analyze(frame).insights
    assert insight.kind == "correlation" and insight.facts["rho"] < -0.8


def test_price_rise_is_a_trend(run):
    frame, _ = run(
        """SELECT strftime('%Y-%m', a.scheduled_at) AS month, avg(x.unit_price) AS price
           FROM appointment_services x JOIN appointments a ON a.id = x.appointment_id
           WHERE x.service_id = 1 GROUP BY 1"""
    )
    trends = [i for i in analyze(frame).insights if i.kind == "trend"]
    assert trends and trends[0].facts["change"] > 0.15


# Detectors on synthetic data


def test_outliers_in_plain_rows():
    rng = np.random.default_rng(1)
    values = np.r_[rng.lognormal(10, 0.4, 500), 5e7]
    (insight,) = analyze(pd.DataFrame({"amount": values})).insights
    assert insight.kind == "outlier" and insight.facts["rows"] == [500]


NOISE = {
    "monthly counts": lambda rng: pd.DataFrame({"m": MONTHS, "n": rng.poisson(200, 24)}),
    "four columns": lambda rng: pd.DataFrame(rng.normal(size=(40, 4)), columns=list("abcd")),
    "normal": lambda rng: pd.DataFrame({"v": rng.normal(50, 10, 300)}),
    "lognormal": lambda rng: pd.DataFrame({"v": rng.lognormal(10, 0.5, 300)}),
    "exponential": lambda rng: pd.DataFrame({"v": rng.exponential(30, 300)}),
}


@pytest.mark.parametrize("shape", NOISE)
def test_pure_noise_rarely_produces_insights(shape):
    """False alarms on 200 datasets that contain no pattern."""
    rng = np.random.default_rng(5)
    alarms = sum(bool(analyze(NOISE[shape](rng)).insights) for _ in range(200))
    print(f"false alarms, {shape}: {alarms}/200")
    assert alarms <= 8  # 4%


def test_usual_value_beside_unusual_ones_is_not_an_anomaly():
    """Reported by Claude: zero unpaid claims in October looked like a 100% drop."""
    unpaid = [0] * 22 + [310, 465]
    found = analyze(pd.DataFrame({"m": MONTHS, "unpaid": unpaid})).insights
    assert not [i for i in found if i.kind == "anomaly" and i.facts["value"] == 0]


def test_incomplete_edge_period_is_a_weak_finding():
    counts = [16, *[30, 31, 30, 29, 31, 30, 31, 30] * 2, 10]
    frame = pd.DataFrame({"m": MONTHS[: len(counts)], "n": counts})
    edges = [i for i in analyze(frame).insights if i.kind == "anomaly"]
    assert edges and all(i.score < 0.6 and i.caution for i in edges)


def test_only_the_first_measure_is_ranked():
    frame = pd.DataFrame({"g": list("abcd"), "n": [9, 5, 3, 1], "ratio": [1, 2, 3, 4]})
    assert [i.facts["column"] for i in analyze(frame).insights if i.kind == "ranking"] == ["n"]


def test_truncated_result_gives_no_patterns_and_says_so():
    analysis = analyze(pd.DataFrame({"a": range(50), "b": range(50)}), truncated=True)
    assert analysis.insights == () and "ناقص" in analysis.limitations[0]


def test_identifiers_are_not_analysed():
    rng = np.random.default_rng(2)
    ids = np.arange(50)
    frame = pd.DataFrame({"customer_id": ids, "total": ids * 3.0 + rng.normal(size=50)})
    assert analyze(frame).insights == ()


@pytest.mark.parametrize(
    "frame",
    [
        pd.DataFrame(),
        pd.DataFrame({"a": []}),
        pd.DataFrame({"a": [None, None]}),
        pd.DataFrame({"a": [1]}),
        pd.DataFrame({"a": [0] * 30, "b": [0.0] * 30}),
        pd.DataFrame({"m": MONTHS, "v": [0] * 24}),
        pd.DataFrame({"m": MONTHS, "v": [None] * 12 + [1.5] * 12}),
        pd.DataFrame({"c": list("abc"), "v": [-1, 0, 1]}),
    ],
)
def test_degenerate_results_do_not_crash(frame):
    analyze(frame)
    for spec in suggest_charts(frame):
        render(spec, frame)


# Frames


def test_frame_types():
    frame = to_frame(
        ["m", "d", "jalali", "n", "text", "n"],
        [("2024-01", "2024-01-05 10:00:00", "1403-01", 1, "2024", 2.5)] * 2,
    )
    assert list(frame.columns) == ["m", "d", "jalali", "n", "text", "n (2)"]
    assert list(column_kinds(frame).values()) == [
        *(Kind.TIME, Kind.TIME, Kind.TIME, Kind.NUMBER, Kind.CATEGORY, Kind.NUMBER)
    ]


def test_persian_numbers():
    assert format_number(3_403_591_000) == "۳٫۴ میلیارد"
    assert format_number(1284) == "۱٬۲۸۴" and format_number(1_013_250_000) == "۱٫۰۱ میلیارد"
    assert format_number(6.97) == "۶٫۹۷" and format_number(-0.123) == "\u200e−۰٫۱۲"
    assert format_percent(0.774) == "۷۷٪" and format_number(float("nan")) == "—"


# Charts


def spec(kind, x, y=None, series=None):
    return ChartSpec(type=kind, x=x, y=y, series=series, title="t")


def test_every_preset_chart_is_valid_and_renders(results, run):
    assert available_presets(run.schema) == PRESETS
    for preset in PRESETS:
        frame, _ = results[preset.id]
        assert check_spec(preset.chart, frame) == []
        for theme in (LIGHT, DARK):
            assert render(preset.chart, frame, theme=theme, insights=analyze(frame).insights).data


def test_suggested_first_chart_fits_the_data(results):
    first = {name: suggest_charts(frame)[0].type for name, (frame, _) in results.items()}
    assert first == {
        "monthly_visits_by_clinic": ChartType.LINE,
        "seasonality_by_specialty": ChartType.LINE,
        "billing_by_clinic": ChartType.BAR,
        "no_show_by_lead_time": ChartType.SCATTER,
        "payments_above_bill": ChartType.BAR,
    }


@pytest.mark.parametrize(
    ("chart", "problem"),
    [
        (spec("bar", "شهر", "v"), "no column"),  # what llama3.1 did in phase one
        (spec("bar", "city", "city"), "only once"),
        (spec("bar", "v", "city"), "must be numeric"),
        (spec("bar", "city", "v"), "one row per bar"),
        (spec("line", "city", "v"), "time or numeric"),
        (spec("scatter", "city", "v"), "numeric x"),
        (spec("scatter", "v", "w", "city"), "point groups"),
        (spec("histogram", "city"), "numeric x"),
        (spec("heatmap", "city", "v"), "needs series"),
        (spec("line", "v"), "needs y"),
    ],
)
def test_wrong_specs_are_explained(chart, problem):
    frame = pd.DataFrame({"city": list("abcde") * 2, "v": range(10), "w": range(10)})
    assert any(problem in p for p in check_spec(chart, frame))
    with pytest.raises(ValueError, match="."):
        render(chart, frame)


def test_single_value_needs_no_chart():
    assert suggest_charts(pd.DataFrame({"total": [42]})) == []


def test_database_text_cannot_inject_markup():
    link = '<a href="https://evil.example">click</a>'
    frame = pd.DataFrame({link: [link, "b", "c"], "v": [1, 2, 3]})
    chart = ChartSpec(type="bar", x=link, y="v", title=link)
    assert "<a" not in render(chart, frame).to_json().replace("\\u003c", "<")


def test_unusual_series_is_emphasised(results):
    frame, _ = results["monthly_visits_by_clinic"]
    figure = render(PRESETS[0].chart, frame, insights=analyze(frame).insights)
    coloured = [t.name for t in figure.data if t.line.color == LIGHT.series[0]]
    assert coloured == [CLINIC_3]


def test_range_bars_keep_their_order_and_labels_are_readable():
    frame = pd.DataFrame({"days": ["8-14", "31+", "0-2", "15-30", "3-7"], "pct": [12, 9, 5, 20, 8]})
    chart = ChartSpec(type="bar", x="days", y="pct", title="t", y_label="نرخ غیبت (٪)")
    figure = render(chart, frame)
    shown = [label.strip() for label in figure.layout.yaxis.ticktext]
    assert shown[::-1] == ["0-2", "3-7", "8-14", "15-30", "31+"]
    assert figure.layout.xaxis.title.text.strip("\u2067\u2069") == "نرخ غیبت (٪)"


def test_mixed_language_titles_keep_their_order():
    frame = pd.DataFrame({"c": list("abc"), "n": [3, 2, 1]})
    chart = ChartSpec(type="bar", x="c", y="n", title="تعداد orders به تفکیک shops.name")
    title = render(chart, frame).layout.title.text
    assert title == "<b>\u2067تعداد orders به تفکیک shops.name\u2069</b>"
    english = render(chart.model_copy(update={"title": "Orders by shop"}), frame)
    assert english.layout.title.text == "<b>Orders by shop</b>"
