"""Persian number and text formatting shared by insights and charts."""

import math

import pandas as pd

_DIGITS = str.maketrans("0123456789,.%-", "۰۱۲۳۴۵۶۷۸۹٬٫٪−")
_UNITS = ((1e9, "میلیارد"), (1e6, "میلیون"))


def fa_number(value: float, digits: int | None = None) -> str:
    """1234567.8 -> ۱٫۲۳ میلیون. By default, numbers below ten keep two decimals."""
    if value is None or not math.isfinite(value):
        return "—"
    for size, unit in _UNITS:
        if abs(value) >= size:
            return f"{fa_number(value / size, digits)} {unit}"
    return _plain(value, digits if digits is not None else 2 if abs(value) < 10 else 1)


def _plain(value: float, digits: int) -> str:
    text = f"{value:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    text = ("0" if text == "-0" else text).translate(_DIGITS)
    # The mark keeps the minus sign on the left of the digits inside Persian text.
    return "\u200e" + text if text.startswith("−") else text


def fa_percent(share: float) -> str:
    """0.253 -> ۲۵٪"""
    percent = share * 100
    return _plain(percent, 1 if abs(percent) < 10 else 0) + "٪"


def fa_period(value: object, *, monthly: bool) -> str:
    if isinstance(value, pd.Timestamp):
        value = value.strftime("%Y-%m" if monthly else "%Y-%m-%d")
    return isolate(str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")))


def rtl(text: str) -> str:
    """Force right-to-left order where the surroundings are left-to-right, as in charts."""
    return f"\u2067{text}\u2069" if " " in text else text


def isolate(value: object) -> str:
    """Wrap a name from the data so its direction cannot reorder the sentence."""
    return f"\u2068{value}\u2069"
