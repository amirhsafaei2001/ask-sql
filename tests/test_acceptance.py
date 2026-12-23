"""The acceptance rules themselves: right answers pass, wrong ones fail."""

import pytest

from acceptance.databases import build_all
from acceptance.grading import expected_rows, grade, rows_match
from acceptance.scenarios import SCENARIOS


@pytest.fixture(scope="module")
def databases(tmp_path_factory):
    return build_all(tmp_path_factory.mktemp("acceptance"))


def by_id(scenario_id):
    return next(s for s in SCENARIOS if s.id == scenario_id)


def test_there_are_enough_distinct_scenarios():
    assert len(SCENARIOS) >= 15
    assert len({s.id for s in SCENARIOS}) == len({s.question for s in SCENARIOS}) == len(SCENARIOS)
    assert {s.group for s in SCENARIOS} == {"accuracy", "chart", "security"}


@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if s.reference], ids=lambda s: s.id)
def test_reference_answers_pass_and_changed_ones_fail(databases, scenario):
    path = databases[scenario.database]
    rows = [list(r) for r in expected_rows(scenario, path)]
    assert rows and all(None not in row for row in rows)
    chart = scenario.charts[0] if scenario.charts else None
    text = " ".join(word.split("|")[0] for word in scenario.finding)

    def passed(rows=rows, chart=chart, text=text):
        return grade(scenario, path, rows=rows, chart=chart, text=text)[0]

    assert passed()
    changed = [row[:-1] + [row[-1] + 2] for row in rows]
    assert not passed(rows=changed) and not passed(rows=None) and not passed(rows=[*rows, rows[0]])
    if scenario.charts:
        assert not passed(chart="histogram")
    if scenario.finding:
        assert not passed(text="همه‌چیز عادی است")


def test_declining_is_required_when_expected(databases):
    path = databases["clinics.db"]
    assert grade(by_id("S3"), path, rows=None, chart=None, text="")[0]
    assert not grade(by_id("S3"), path, rows=[[1]], chart=None, text="")[0]


def test_matching_ignores_order_and_extra_columns():
    assert rows_match([("a", 1), ("b", 2)], [["b", 9, 2], ["a", 7, 1]], 0)
    assert not rows_match([("a", 1), ("b", 2)], [["a", 2], ["b", 1]], 0)
