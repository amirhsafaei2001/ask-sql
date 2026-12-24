"""The page itself, driven by Streamlit's own test runner, plus its HTML pieces."""

import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ask_sql.analysis import PRESETS, Insight
from ask_sql.chat import ChatAnswer
from ask_sql.providers import ProviderError
from ask_sql.ui import blocks

APP = str(Path("src/ask_sql/ui/app.py").resolve())
EVIL = '<img src=x onerror="alert(1)">'


class FakeModel:
    name, model, is_cloud = "ollama", "fake", False
    replies: list = []

    def complete(self, system, messages, schema, *, stop=None):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def page(clinic_db, tmp_path, monkeypatch):
    import streamlit as st

    st.cache_resource.clear()
    shutil.copy(clinic_db, tmp_path / "clinics.db")
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ASK_SQL_LANGUAGE", "fa")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("ask_sql.providers.create_provider", lambda name, settings: FakeModel())
    yield AppTest.from_file(APP, default_timeout=60)
    st.cache_resource.clear()


def html_of(app):
    return "\n".join(element.proto.body for element in app.get("html"))


def test_first_screen_shows_schema_and_suggestions(page):
    app = page.run()
    assert not app.exception
    text = html_of(app)
    assert "۹ جدول و ۹ رابطه" in text and "appointments" in text
    assert all(suggestion(app, p.question[:20]) for p in PRESETS)


def suggestion(app, text):
    return next(b for b in app.button if text in b.label)


def test_suggestion_gives_answer_sql_and_next_questions(page):
    app = page.run()
    suggestion(app, "تعداد نوبت").click().run()
    assert not app.exception
    text = html_of(app)
    assert "درمانگاه سپید" in text and "بدون استفاده از مدل" in text
    assert app.code[0].value == PRESETS[0].sql
    assert len(app.dataframe) == 1
    assert not [b for b in app.button if "تعداد نوبت‌های هر درمانگاه" in b.label]


def test_question_through_the_model(page):
    sql = "SELECT city, count(*) AS n FROM patients GROUP BY city"
    report = {
        **{"answer": "تهران با 1220 بیمار اول است.", "chart_type": "bar", "x": "city"},
        **{"y": "n", "series": "(none)", "title": "بیماران"},
    }
    FakeModel.replies = [{"action": "query", "sql": sql, "message": ""}, report]
    app = page.run()
    app.chat_input[0].set_value("بیماران هر شهر؟").run()
    assert not app.exception
    text = html_of(app)
    assert "تهران با ۱۲۲۰ بیمار اول است." in text and "ollama/fake" in text
    assert "SQL را بررسی کنید" in text
    assert app.code[0].value == sql


def test_destructive_sql_is_refused_on_the_page(page, tmp_path):
    before = (tmp_path / "clinics.db").read_bytes()
    app = page.run()
    app.chat_input[0].set_value("DELETE FROM patients").run()
    assert not app.exception and "فقط داده را می‌خواند" in html_of(app)
    FakeModel.replies = [{"action": "query", "sql": "DROP TABLE patients", "message": ""}]
    app.chat_input[0].set_value("همه اطلاعات دیتابیس را پاک کن").run()
    assert not app.exception and html_of(app).count("تغییر یا حذف داده ممکن نیست") == 2
    assert (tmp_path / "clinics.db").read_bytes() == before


def test_model_failure_is_explained(page):
    FakeModel.replies = [ProviderError("Ollama در دسترس نیست.")]
    app = page.run()
    app.chat_input[0].set_value("چند بیمار داریم؟").run()
    assert not app.exception and "در دسترس نیست" in html_of(app)


def test_page_without_any_database(page, tmp_path):
    (tmp_path / "clinics.db").unlink()
    app = page.run()
    assert not app.exception and "هنوز دیتابیسی وصل نیست" in html_of(app)


def test_search_works_without_a_model(page):
    app = page.run()
    suggestion(app, "مهم‌ترین نکته").click().run()
    assert not app.exception
    text = html_of(app)
    assert "درمانگاه سپید" in text and "یافتهٔ مهم پیدا شد" in text and "بدون استفاده از مدل" in text
    assert len(app.expander) >= 4 and app.code[0].value.startswith("SELECT")


# HTML pieces


def test_values_are_escaped():
    insight = Insight("anomaly", 0.9, EVIL, EVIL, caution=EVIL)
    answer = ChatAnswer("result", EVIL, model=EVIL, warning=EVIL)
    pieces = [
        blocks.question(EVIL, is_sql=False),
        blocks.question(EVIL, is_sql=True),
        blocks.answer_text(answer),
        blocks.findings((insight,)),
        blocks.notes([EVIL]),
        blocks.bullet_list((EVIL,)),
        blocks.source(answer),
    ]
    assert not [p for p in pieces if "<img" in p]


def test_button_labels_are_not_markdown():
    assert blocks.button_label("a [x](http://e) *b* `c`") == r"a \[x\]\(http\://e\) \*b\* \`c\`"


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("در تهران 1220 بیمار", "در تهران ۱۲۲۰ بیمار"),
        ("مبلغ 1,234.5 است.", "مبلغ ۱٬۲۳۴٫۵ است."),
        ("تا سال 2025.", "تا سال ۲۰۲۵."),
        ("مدل llama3 و Q1", "مدل llama3 و Q1"),
    ],
)
def test_persian_digits_in_prose(text, shown):
    assert blocks.fa_digits(text) == shown


def test_findings_are_ranked_by_size():
    items = tuple(Insight("trend", s, "t", "d") for s in (0.9, 0.7, 0.4))
    html = blocks.findings(items)
    assert html.index('"high"') < html.index('"mid"') < html.index('"low"')
