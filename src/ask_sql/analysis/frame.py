"""Turn query results into typed data frames."""

import re
from collections.abc import Sequence
from enum import StrEnum

import pandas as pd
from pandas.api import types

from ask_sql.db.semantics import ID_WORDS, words

GREGORIAN = re.compile(r"(1[5-9]|2[01])\d{2}-(0[1-9]|1[0-2])(-\d{2}([T ]\d{2}:\d{2}.*)?)?")
JALALI = re.compile(r"1[34]\d{2}[-/](0[1-9]|1[0-2])([-/](0[1-9]|[12]\d|3[01]))?")


class Kind(StrEnum):
    TIME = "time"
    NUMBER = "number"
    CATEGORY = "category"
    IDENTIFIER = "identifier"  # never averaged, correlated or charted as a quantity


def to_frame(columns: Sequence[str], rows: Sequence[Sequence]) -> pd.DataFrame:
    """Build a frame with unique column names and real dates."""
    names, seen = [], set()
    for column in columns:
        name, n = column, 2
        while name in seen:
            name, n = f"{column} ({n})", n + 1
        seen.add(name)
        names.append(name)
    frame = pd.DataFrame(list(rows), columns=names)
    for name in names:
        present = frame[name].dropna()
        if len(present) and present.map(_is_gregorian).all():
            parsed = pd.to_datetime(frame[name], format="ISO8601", errors="coerce", utc=True)
            if parsed.notna().sum() == len(present):
                frame[name] = parsed.dt.tz_localize(None)
        elif len(present) and present.map(_is_number).all():
            frame[name] = pd.to_numeric(frame[name])
    return frame


def _is_gregorian(value: object) -> bool:
    return isinstance(value, str) and GREGORIAN.fullmatch(value) is not None


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def column_kinds(frame: pd.DataFrame) -> dict[str, Kind]:
    return {name: _kind(name, frame[name]) for name in frame.columns}


def _kind(name: str, series: pd.Series) -> Kind:
    if types.is_datetime64_any_dtype(series):
        return Kind.TIME
    present = series.dropna()
    # Jalali periods stay text: their order is right, but they are not Gregorian dates.
    if (
        len(present)
        and present.map(lambda v: isinstance(v, str) and bool(JALALI.fullmatch(v))).all()
    ):
        return Kind.TIME
    if words(name)[-1:] and words(name)[-1] in ID_WORDS:
        return Kind.IDENTIFIER
    if types.is_numeric_dtype(series) and len(present):
        return Kind.NUMBER
    return Kind.CATEGORY


def is_monthly(times: pd.Series) -> bool:
    return types.is_datetime64_any_dtype(times) and bool((times.dropna().dt.day == 1).all())
