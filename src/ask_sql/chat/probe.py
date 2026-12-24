"""Find out whether a model can propose usable charts, and tell the user."""

from dataclasses import dataclass

import pandas as pd

from ask_sql.analysis import analyze
from ask_sql.charts import ChartType
from ask_sql.providers import Message, ModelProvider, ProviderError
from ask_sql.text import tr

from . import prompts
from .engine import model_chart

CASES = (
    (
        "How did sales change over time?",
        pd.DataFrame(
            {"month": pd.date_range("2024-01-01", periods=4, freq="MS"), "sales": [5, 7, 6, 9]}
        ),
        ChartType.LINE,
    ),
    (
        "Which city has the most customers?",
        pd.DataFrame({"city": ["A", "B", "C"], "customers": [40, 25, 31]}),
        ChartType.BAR,
    ),
)


@dataclass(frozen=True)
class ChartAbility:
    supported: bool
    message: str


def probe_chart_ability(provider: ModelProvider) -> ChartAbility:
    """Ask for two easy charts and check that they are valid and of the right type."""
    passed = 0
    for question, frame, expected in CASES:
        request = prompts.report_request(question, frame, analyze(frame), show_rows=True, limit=10)
        try:
            report = provider.complete(
                prompts.reporter_prompt("English"),
                [Message("user", request)],
                prompts.report_schema(frame),
            )
        except ProviderError as error:
            return ChartAbility(
                False,
                tr(
                    f"توانایی نمودار این مدل سنجیده نشد: {error}",
                    f"This model's chart ability could not be tested: {error}",
                ),
            )
        chart, _ = model_chart(report, frame)
        passed += chart is not None and chart.type is expected
    if passed == len(CASES):
        return ChartAbility(
            True,
            tr(
                "این مدل می‌تواند نمودار مناسب پیشنهاد دهد.",
                "This model can suggest suitable charts.",
            ),
        )
    return ChartAbility(
        False,
        tr(
            "این مدل در پیشنهاد نمودار قابل‌اعتماد نیست. نمودارها بر اساس نوع داده و با قاعده "
            "انتخاب می‌شوند؛ پاسخ، SQL و یافته‌های آماری تغییری نمی‌کنند.",
            "This model is not reliable at suggesting charts. Charts are chosen by rules from the "
            "type of data instead; answers, SQL and statistical findings are not affected.",
        ),
    )
