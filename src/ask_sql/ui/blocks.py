"""HTML pieces of the page. Every value from the database or a model is escaped here."""

import html
import re

from ask_sql.analysis import Insight
from ask_sql.chat import ChatAnswer
from ask_sql.db import Schema
from ask_sql.text import fa_number

ALERTS = {"anomaly", "outlier", "constant"}
WORDMARK = '<div class="wordmark"><i aria-hidden="true"></i>Ask SQL</div>'
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa_digits(text: str) -> str:
    """Persian digits in Persian prose; names such as Q1 or llama3 keep theirs."""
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
    links = f" و {fa_number(len(schema.relationships))} رابطه" if schema.relationships else ""
    return (
        '<section class="opening"><h1>از این داده‌ها چه می‌خواهید بدانید؟</h1>'
        f"<p>{fa_number(len(schema.tables))} جدول{links} شناخته شد. سؤال را به زبان خودتان "
        f'بنویسید یا SQL وارد کنید.</p><ul class="sheet">{cells}</ul></section>'
    )


def _size(table) -> str:
    if table.kind == "view":
        return "نما"
    return "نامشخص" if table.row_count is None else f"{fa_number(table.row_count)} ردیف"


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
    parts = [f"مدل <bdi>{_text(answer.model)}</bdi>" if answer.model else "بدون استفاده از مدل"]
    if answer.outcome:
        rows = len(answer.outcome.result.rows)
        more = "، بریده‌شده در سقف ردیف" if answer.outcome.result.truncated else ""
        parts.append(f"{fa_number(rows)} ردیف{more}")
    seconds = fa_number(round(answer.seconds)) if answer.seconds >= 1 else "کمتر از یک"
    parts.append(f"{seconds} ثانیه")
    if answer.attempts > 1:
        parts.append("با یک بار اصلاح خودکار")
    line = f'<p class="source">{"، ".join(parts)}</p>'
    if answer.outcome and (answer.model or "").startswith("ollama/"):
        # In the acceptance test the small local model was often wrong without any sign of it.
        line += notes(["مدل محلی زیاد اشتباه می‌کند؛ پیش از استفاده، SQL را بررسی کنید."])
    return line
