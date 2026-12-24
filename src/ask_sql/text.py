"""The language of the interface, and numbers and text written in it."""

import math
import re
from contextvars import ContextVar

import pandas as pd

_DIGITS = str.maketrans("0123456789,.%-", "۰۱۲۳۴۵۶۷۸۹٬٫٪−")
_UNITS = ((1e9, "میلیارد", "billion"), (1e6, "میلیون", "million"))
PERSIAN = re.compile(r"[\u0600-\u06ff]")
PERSIAN_ZONES = {"Asia/Tehran", "Iran", "Asia/Kabul"}
_language: ContextVar[str] = ContextVar("language", default="fa")


def use_language(language: str) -> None:
    """Choose "fa" or "en" for the current thread or task."""
    _language.set(language)


def current_language() -> str:
    return _language.get()


def tr(persian: str, english: str) -> str:
    """The text in the current language. Call it when the text is shown, not on import."""
    return english if _language.get() == "en" else persian


def likely_language(zone: str | None, locale: str | None) -> str:
    """Persian where it is spoken or where the browser asks for it, English elsewhere."""
    return "fa" if zone in PERSIAN_ZONES or (locale or "").lower().startswith("fa") else "en"


def language_of(text: str) -> str:
    return "fa" if PERSIAN.search(text) else "en"


def count_of(number: int, noun: str, plural: str | None = None) -> str:
    """1 row, 1,284 rows. English only: Persian nouns stay singular after a number."""
    return f"{format_number(number)} {noun if number == 1 else plural or noun + 's'}"


def format_number(value: float, digits: int | None = None) -> str:
    """1234567.8 -> ۱٫۲۳ میلیون or 1.23 million. By default, numbers below ten keep two decimals."""
    if value is None or not math.isfinite(value):
        return "—"
    for size, *names in _UNITS:
        if abs(value) >= size:
            return f"{format_number(value / size, digits)} {tr(*names)}"
    return _plain(value, digits if digits is not None else 2 if abs(value) < 10 else 1)


def _plain(value: float, digits: int) -> str:
    text = f"{value:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    text = "0" if text == "-0" else text
    if current_language() == "en":
        return text
    text = text.translate(_DIGITS)
    # The mark keeps the minus sign on the left of the digits inside Persian text.
    return "\u200e" + text if text.startswith("−") else text


def format_percent(share: float) -> str:
    """0.253 -> ۲۵٪ or 25%"""
    percent = share * 100
    return _plain(percent, 1 if abs(percent) < 10 else 0) + tr("٪", "%")


def format_period(value: object, *, monthly: bool) -> str:
    if isinstance(value, pd.Timestamp):
        value = value.strftime("%Y-%m" if monthly else "%Y-%m-%d")
    text = str(value)
    if current_language() == "fa":
        text = text.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    return isolate(text)


def rtl(text: str) -> str:
    """Force right-to-left order where the surroundings are left-to-right, as in charts."""
    return f"\u2067{text}\u2069" if " " in text else text


def isolate(value: object) -> str:
    """Wrap a name from the data so its direction cannot reorder the sentence."""
    return f"\u2068{value}\u2069"
