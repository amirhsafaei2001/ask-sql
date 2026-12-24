"""The English interface, and how the language is chosen."""

import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from google.protobuf.json_format import MessageToJson
from streamlit.testing.v1 import AppTest

from ask_sql.analysis import PRESETS, PRESETS_EN, analyze, to_frame
from ask_sql.charts import render, suggest_charts
from ask_sql.chat.intent import Search, search_kind
from ask_sql.chat.verify import _numbers
from ask_sql.config import load_settings
from ask_sql.db import SQLiteInspector, inspect_database
from ask_sql.providers import ProviderError
from ask_sql.sample_data import generate
from ask_sql.services import Explorer, SessionManager, UploadError, Workspace
from ask_sql.text import (
    format_number,
    format_percent,
    likely_language,
    use_language,
)

APP = str(Path("src/ask_sql/ui/app.py").resolve())
PERSIAN = re.compile(r"[\u0600-\u06ff\u2067]")


@pytest.fixture
def english():
    use_language("en")
    yield
    use_language("fa")


@pytest.fixture(scope="session")
def english_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("english") / "clinics-en.db"
    generate.build(path, language="en")
    return path


class FakeModel:
    name, model, is_cloud = "ollama", "fake", False
    replies: list = []

    def complete(self, system, messages, schema, *, stop=None):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def page(clinic_db, english_db, tmp_path, monkeypatch):
    import streamlit as st

    st.cache_resource.clear()
    shutil.copy(clinic_db, tmp_path / "clinics.db")
    shutil.copy(english_db, tmp_path / "clinics-en.db")
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("ask_sql.providers.create_provider", lambda name, settings: FakeModel())
    app = AppTest.from_file(APP, default_timeout=60)
    app.query_params["lang"] = "en"
    yield app
    st.cache_resource.clear()


def everything(app) -> str:
    """All that the page sends to the browser, charts included."""
    return "\n".join(
        MessageToJson(element.proto, ensure_ascii=False)
        for element in app._tree
        if getattr(element, "proto", None) is not None
        and getattr(element, "key", None) != "language"  # the switch names the other language
    )


def persian_in(app) -> list[str]:
    assert not app.exception
    return [line for line in everything(app).splitlines() if PERSIAN.search(line)]


def click(app, text):
    return next(b for b in app.button if text in b.label).click().run()


def test_whole_english_page_has_no_persian(page):
    app = page.run()
    assert "9 tables and 9 relationships found" in everything(app)
    assert not persian_in(app)
    for preset in PRESETS_EN:
        click(app, preset.question[:25])
        assert not persian_in(app), preset.id
    text = everything(app)
    assert "Sepid Clinic" in text and "No model used" in text
    assert all(preset.chart.title in text for preset in PRESETS_EN)


def test_english_search_refusal_and_failures(page, tmp_path):
    app = click(page.run(), "What stands out")
    assert "notable findings" in everything(app)
    before = (tmp_path / "clinics-en.db").read_bytes()
    app.chat_input[0].set_value("DELETE FROM patients").run()
    assert "only reads data" in everything(app)
    FakeModel.replies = [ProviderError("Ollama is not reachable.")]
    app.chat_input[0].set_value("How many patients are there?").run()
    assert "not reachable" in everything(app)
    report = {
        **{"answer": "Tehran leads with 99999 patients.", "chart_type": "(none)", "x": "city"},
        **{"y": "n", "series": "(none)", "title": ""},
    }
    sql = "SELECT city, count(*) AS n FROM patients GROUP BY city"
    FakeModel.replies = [{"action": "query", "sql": sql, "message": ""}, report]
    app.chat_input[0].set_value("Patients in each city?").run()
    text = everything(app)
    assert "had a number that is not in the result, so the computed findings" in text
    assert "99999" not in text and "check the SQL before" in text
    assert not persian_in(app)
    assert (tmp_path / "clinics-en.db").read_bytes() == before


def test_english_page_without_a_database(page, tmp_path):
    (tmp_path / "clinics.db").unlink()
    (tmp_path / "clinics-en.db").unlink()
    app = page.run()
    assert "No database is connected yet" in everything(app) and not persian_in(app)


def test_switching_language_changes_the_page_and_the_sample(page):
    app = click(page.run(), PRESETS_EN[0].question[:20])
    app.button(key="language").click().run()
    assert not app.exception and app.query_params["lang"] == "fa"
    text = everything(app)
    assert "۹ جدول و ۹ رابطه" in text  # another file, so a new conversation
    click(app, PRESETS[0].question[:20])
    assert "درمانگاه سپید" in everything(app)
    app.button(key="language").click().run()
    assert app.query_params["lang"] == "en" and not persian_in(app)


def test_english_upload_errors(english, tmp_path, monkeypatch):
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path))
    session = SessionManager(load_settings()).create()
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database")
    with bad.open("rb") as file, pytest.raises(UploadError, match="not a valid SQLite"):
        session.add_database("bad.db", file)


@pytest.mark.parametrize(
    ("zone", "locale", "expected"),
    [
        ("Asia/Tehran", "en-US", "fa"),
        ("Asia/Kabul", "en", "fa"),
        ("America/Toronto", "fa-IR", "fa"),
        ("Europe/Berlin", "de-DE", "en"),
        (None, None, "en"),
    ],
)
def test_language_follows_place_then_browser(zone, locale, expected):
    assert likely_language(zone, locale) == expected


def test_english_numbers_can_be_read_back(english):
    assert format_number(1_013_250_000) == "1.01 billion" and format_number(1284) == "1,284"
    assert format_percent(0.774) == "77%" and format_number(-0.123) == "-0.12"
    assert _numbers(format_number(3_400_000))[0][0] == 3_400_000


def test_english_sample_is_the_same_data(clinic_db, english_db):
    def read(path, sql):
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute(sql).fetchall()

    numbers = (
        "SELECT patient_id, doctor_id, scheduled_at, status, wait_minutes FROM appointments",
        "SELECT appointment_id, amount FROM payments",
    )
    assert all(read(clinic_db, sql) == read(english_db, sql) for sql in numbers)
    schema = inspect_database(SQLiteInspector(english_db))
    roles = [[c.role for c in t.columns] for t in schema.tables]
    persian = inspect_database(SQLiteInspector(clinic_db))
    assert roles == [[c.role for c in t.columns] for t in persian.tables]
    names = read(english_db, "SELECT name FROM services UNION SELECT full_name FROM patients")
    assert not [n for (n,) in names if PERSIAN.search(n)]


def test_search_finds_the_same_facts_in_both_languages(english_db, clinic_db):
    def facts(path, language):
        use_language(language)
        try:
            found = Explorer(Workspace(path, allow_sensitive=False)).overview().findings
        finally:
            use_language("fa")
        return [(f.insight.kind, round(f.insight.score, 6)) for f in found]

    assert facts(english_db, "en") == facts(clinic_db, "fa") != []


def test_every_english_chart_type_reads_left_to_right(english, english_db):
    workspace = Workspace(english_db, allow_sensitive=False)
    queries = (
        "SELECT wait_minutes FROM appointments WHERE wait_minutes IS NOT NULL LIMIT 500",
        "SELECT method, payer, sum(amount) AS total FROM payments GROUP BY 1, 2",
        "SELECT city, sum(p.amount) AS total FROM payments p JOIN appointments a "
        "ON a.id = p.appointment_id JOIN patients t ON t.id = a.patient_id GROUP BY 1",
    )
    drawn = 0
    for sql in queries:
        result = workspace.query(sql).result
        frame = to_frame(result.columns, result.rows)
        for spec in suggest_charts(frame):
            figure = render(spec, frame, insights=analyze(frame).insights)
            assert not PERSIAN.search(figure.to_json().encode().decode("unicode_escape"))
            assert figure.layout.title.x == 0
            drawn += 1
    assert drawn >= 3


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What affects patient satisfaction?", Search.DRIVERS),
        ("How has the data changed?", Search.CHANGES),
        ("What are the key findings?", Search.OVERVIEW),
        ("What did I miss?", Search.OVERVIEW),
        ("How many payments were made by card?", None),
        ("How has the number of payments changed?", None),
        ("Show the trend of appointments", None),
        ("How many patients missed appointments?", None),
    ],
)
def test_english_questions_that_need_a_search(english_db, question, expected):
    schema = inspect_database(SQLiteInspector(english_db))
    assert search_kind(question, schema) is expected
