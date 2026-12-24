"""HTML pieces of the page. Every value from the database or a model is escaped here."""

import html
import re

from ask_sql.analysis import Insight
from ask_sql.chat import ChatAnswer
from ask_sql.db import Schema
from ask_sql.text import PERSIAN, count_of, format_number, tr

ALERTS = {"anomaly", "outlier", "constant"}
WORDMARK = '<div class="wordmark"><i aria-hidden="true"></i>Ask SQL</div>'
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa_digits(text: str) -> str:
    """Persian digits in Persian prose; names such as Q1 or llama3 keep theirs."""
    if not PERSIAN.search(text):
        return text
    return re.sub(r"(?<![A-Za-z0-9_])\d[\d,.]*(?![A-Za-z_])", lambda m: _persian(m[0]), text)


def _persian(number: str) -> str:
    tail = ""
    while number and number[-1] in ",.":
        number, tail = number[:-1], number[-1] + tail
    return number.replace(",", "٬").replace(".", "٫").translate(_FA) + tail


def _text(value: object) -> str:
    return html.escape(str(value))


def button_label(text: str) -> str:
    """Streamlit reads button labels as Markdown."""
    return re.sub(r"([\\`*_{}\[\]()#+!|<>~$:])", r"\\\1", text)


def opening(schema: Schema) -> str:
    tables = sorted(schema.tables, key=lambda t: -(t.row_count or 0))
    cells = "".join(
        f'<li><bdi dir="ltr" title="{_text(t.name)}">{_text(t.name)}</bdi>'
        f"<small>{_size(t)}</small></li>"
        for t in tables[:24]
    )
    count, linked = len(schema.tables), len(schema.relationships)
    links = tr(f" و {format_number(linked)} رابطه", f" and {count_of(linked, 'relationship')}")
    links = links if linked else ""
    heading = tr("از این داده‌ها چه می‌خواهید بدانید؟", "What do you want to know from this data?")
    intro = tr(
        f"{format_number(count)} جدول{links} شناخته شد. سؤال را به زبان خودتان بنویسید یا SQL "
        "وارد کنید.",
        f"{count_of(count, 'table')}{links} found. Ask in your own words or enter SQL.",
    )
    return (
        f'<section class="opening"><h1>{heading}</h1><p>{intro}</p>'
        f'<ul class="sheet">{cells}</ul></section>'
    )


def _size(table) -> str:
    if table.kind == "view":
        return tr("نما", "view")
    if table.row_count is None:
        return tr("نامشخص", "unknown")
    return tr(f"{format_number(table.row_count)} ردیف", count_of(table.row_count, "row"))


def question(text: str, *, is_sql: bool) -> str:
    if is_sql:
        return f'<div class="question code">{_text(text)}</div>'
    return f'<div class="question" dir="auto">{_text(text)}</div>'


def answer_text(answer: ChatAnswer, *, with_text: bool = True) -> str:
    parts = []
    if answer.warning:
        parts.append(f'<p class="warning" role="alert">{_text(answer.warning)}</p>')
    if with_text:
        parts.append(f'<p class="answer" dir="auto">{_text(fa_digits(answer.text))}</p>')
    return "".join(parts) or "<span></span>"


def findings(insights: tuple[Insight, ...], *, first: bool = True) -> str:
    items = []
    for index, insight in enumerate(insights):
        # Size shows importance: one leading finding, then clear ones, then weak ones.
        level = "high" if index == 0 and first else "mid" if insight.score >= 0.6 else "low"
        alert = " alert" if insight.kind in ALERTS and insight.score >= 0.6 else ""
        caution = f" {insight.caution}" if insight.caution else ""
        items.append(
            f'<li class="{level}{alert}"><strong>{_text(insight.title)}</strong>'
            f"<span>{_text(insight.detail + caution)}</span></li>"
        )
    return f'<ul class="findings">{"".join(items)}</ul>'


def bullet_list(lines: tuple[str, ...]) -> str:
    return '<ul class="next">' + "".join(f"<li>{_text(line)}</li>" for line in lines) + "</ul>"


def notes(lines: list[str]) -> str:
    return "".join(f'<p class="note">{_text(line)}</p>' for line in lines)


def source(answer: ChatAnswer) -> str:
    model = f"<bdi>{_text(answer.model)}</bdi>"
    parts = [
        tr(f"مدل {model}", f"Model {model}")
        if answer.model
        else tr("بدون استفاده از مدل", "No model used")
    ]
    if answer.outcome:
        rows = len(answer.outcome.result.rows)
        parts.append(tr(f"{format_number(rows)} ردیف", count_of(rows, "row")))
        if answer.outcome.result.truncated:
            parts.append(tr("بریده‌شده در سقف ردیف", "cut at the row limit"))
    seconds = round(answer.seconds)
    parts.append(
        tr(f"{format_number(seconds)} ثانیه", count_of(seconds, "second"))
        if answer.seconds >= 1
        else tr("کمتر از یک ثانیه", "under a second")
    )
    if answer.attempts > 1:
        parts.append(tr("با یک بار اصلاح خودکار", "corrected once automatically"))
    line = f'<p class="source">{tr("، ", ", ").join(parts)}</p>'
    if answer.outcome and (answer.model or "").startswith("ollama/"):
        # In the acceptance test the small local model was often wrong without any sign of it.
        line += notes(
            [
                tr(
                    "مدل محلی زیاد اشتباه می‌کند؛ پیش از استفاده، SQL را بررسی کنید.",
                    "The local model is often wrong; check the SQL before you use the answer.",
                )
            ]
        )
    return line
