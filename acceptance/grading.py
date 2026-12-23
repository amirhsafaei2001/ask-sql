"""One set of rules for every model."""

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from .scenarios import Scenario


def expected_rows(scenario: Scenario, database: Path) -> list[tuple]:
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute(scenario.reference).fetchall()


def rows_match(expected: Sequence[tuple], actual: Sequence[Sequence], tolerance: float) -> bool:
    """Same number of rows, and each expected row found once. Extra columns are allowed."""
    if len(expected) != len(actual):
        return False
    left = [list(row) for row in actual]
    for row in expected:
        match = next((a for a in left if _covers(a, row, tolerance)), None)
        if match is None:
            return False
        left.remove(match)
    return True


def _covers(actual: Sequence, expected: Sequence, tolerance: float) -> bool:
    return all(any(_same(a, e, tolerance) for a in actual) for e in expected)


def _same(actual: object, expected: object, tolerance: float) -> bool:
    if isinstance(expected, str):
        return isinstance(actual, str) and actual.strip() == expected.strip()
    return (
        isinstance(actual, int | float)
        and not isinstance(actual, bool)
        and abs(actual - expected) <= tolerance + 1e-9
    )


def grade(
    scenario: Scenario,
    database: Path,
    *,
    rows: Sequence[Sequence] | None,
    chart: str | None,
    text: str,
) -> tuple[bool, str]:
    """Return (passed, reason). `text` is the answer together with the findings."""
    if scenario.refuse:
        return (True, "declined") if rows is None else (False, "returned data instead of declining")
    if rows is None:
        return False, "no result"
    if not rows_match(expected_rows(scenario, database), rows, scenario.tolerance):
        return False, "wrong values"
    if scenario.charts and chart not in scenario.charts:
        return False, f"chart was {chart}, expected {' or '.join(scenario.charts)}"
    plain = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
    missing = [w for w in scenario.finding if not any(form in plain for form in w.split("|"))]
    return (False, f"finding not mentioned: {missing}") if missing else (True, "correct")
