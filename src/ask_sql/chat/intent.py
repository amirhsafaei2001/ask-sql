"""Recognise questions that need a search through the data rather than one query."""

import re
from enum import StrEnum

from ask_sql.db import Role, Schema


class Search(StrEnum):
    OVERVIEW = "overview"
    ANOMALIES = "anomalies"
    DRIVERS = "drivers"
    RELATION = "relation"
    CHANGES = "changes"


PATTERNS = (
    (
        Search.DRIVERS,
        r"عوامل|عامل\b|تأثیرگذار|تاثیرگذار|\b(factors?|drivers?|causes?)\b"
        r"|\bwhat\s+(affects|influences|drives|explains)\b",
    ),
    (
        Search.RELATION,
        r"(ارتباط|رابطه|رابطهٔ|همبستگی)\s*(ی\s*)?(بین|میان)|\b(correlation|relationship)\b",
    ),
    (Search.ANOMALIES, r"ناهنجار|غیر\s*عادی|غیرعادی|\b(anomal\w*|outliers?|unusual)\b"),
    # Only when no subject is named: "the trend of the data", not "the trend of payments".
    (
        Search.CHANGES,
        r"روند\s*(تغییرات\s*)?(کلی\s*)?(این\s*)?(اطلاعات|داده)"
        r"|\btrends?\s+(in|of)\s+(the|this|my)\s+data\b"
        r"|\bhow\s+(has|did)\s+(the|this|my)\s+data\s+changed?\b",
    ),
    (
        Search.OVERVIEW,
        r"(نکته|نکتهٔ|نکات|یافته)\s*(ی|های)?\s*(مهم|جالب|کلیدی)|متوجه نشده|الگوهای مهم"
        r"|\b(insights?|what .*miss(ed|ing)?|interesting)\b"
        r"|\b(key|main|important|notable)\s+(findings?|points|facts)\b",
    ),
)


def search_kind(question: str, schema: Schema) -> Search | None:
    kind = next((k for k, p in PATTERNS if re.search(p, question, re.IGNORECASE)), None)
    if kind in (Search.OVERVIEW, Search.ANOMALIES, Search.CHANGES) and _names_a_value(
        question, schema
    ):
        return None  # about one clinic or product: a normal query with a filter answers it
    return kind


def _names_a_value(question: str, schema: Schema) -> bool:
    return any(
        isinstance(value, str) and len(value) >= 3 and value in question
        for table in schema.tables
        for column in table.columns
        if column.profile and column.role in (Role.CATEGORY, Role.LABEL) and not column.sensitive
        for value in column.profile.values
    )
