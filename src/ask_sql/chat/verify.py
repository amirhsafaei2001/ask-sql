"""Check a model's sentences against the computed result."""

import re
from collections.abc import Iterable

import pandas as pd

from ask_sql.analysis import Analysis
from ask_sql.text import PERSIAN, tr

_TO_ASCII = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")
_UNITS = {
    **{"هزار": 1e3, "میلیون": 1e6, "میلیارد": 1e9},
    **{"thousand": 1e3, "million": 1e6, "billion": 1e9, "k": 1e3, "m": 1e6, "bn": 1e9},
}
_NUMBER = re.compile(
    r"\d+(?:\.\d+)?(?:\s*(هزار|میلیون|میلیارد|thousand|million|billion|bn|k|m)\b)?", re.IGNORECASE
)
SMALL = 10  # "three clinics", "both years": counting words, not findings


def _numbers(text: str) -> list[tuple[float, float]]:
    """(value, rounding error) for each number, reading Persian digits and units."""
    plain = re.sub(r"(?<=\d)[,٬](?=\d)", "", text.translate(_TO_ASCII))
    found = []
    for match in _NUMBER.finditer(plain):
        digits = re.match(r"\d+(?:\.(\d+))?", match[0])
        unit = _UNITS[match[1].lower()] if match[1] else 1
        found.append((float(digits[0]) * unit, 0.5 * 10 ** -len(digits[1] or "") * unit))
    return found


def unverified_numbers(
    answer: str, question: str, frame: pd.DataFrame, analysis: Analysis
) -> list[float]:
    """Numbers in the answer that appear in neither the result, the findings nor the question."""
    known = {float(len(frame))}
    texts: list[str] = [question]
    for insight in analysis.insights:
        texts += [insight.title, insight.detail]
    for column in frame.columns:
        texts.append(str(column))
        for value in frame[column].dropna():
            if isinstance(value, int | float):
                known |= {abs(float(value)), abs(float(value)) * 100}
            else:
                texts.append(str(value))
    for text in texts:
        known |= {value for value, _ in _numbers(text)}
    return [
        value
        for value, error in _numbers(answer)
        if not (value <= SMALL and value.is_integer()) and not _near(value, error, known)
    ]


def _near(value: float, error: float, known: Iterable[float]) -> bool:
    return any(abs(value - k) <= error * 1.001 + 1e-9 for k in known)


def problem_with(answer: str, question: str, frame: pd.DataFrame, analysis: Analysis) -> str | None:
    """Why the text should not be shown, to follow "the model's explanation", or None."""
    if not answer.strip():
        return tr("خالی بود", "was empty")
    if re.search(r"\bselect\b.+\bfrom\b", answer, re.IGNORECASE | re.DOTALL):
        return tr("به‌جای توضیح، SQL داشت", "contained SQL instead of an explanation")
    if PERSIAN.search(question) and not PERSIAN.search(answer):
        return tr("به زبان سؤال نبود", "was not in the language of the question")
    if unverified_numbers(answer, question, frame, analysis):
        return tr("عددی داشت که در نتیجه نیست", "had a number that is not in the result")
    return None
