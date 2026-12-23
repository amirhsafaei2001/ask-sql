"""The search for notable facts: finds what was planted, and stays silent on noise."""

import random
import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest
from test_chat import ScriptedModel

from ask_sql.chat import ChatEngine
from ask_sql.chat.intent import Search, search_kind
from ask_sql.sample_data import generate
from ask_sql.services import Explorer, Target, Workspace
from ask_sql.services import explorer as module

NO_SHOW = Target("appointments", "status", "no_show")
LEAD = "روز بین booked_on و scheduled_at"


@pytest.fixture(scope="module")
def clinic(clinic_db):
    return Workspace(clinic_db, allow_sensitive=False)


@pytest.fixture(scope="module")
def overview(clinic):
    return Explorer(clinic).overview()


def of_kind(exploration, kind):
    return [f.insight for f in exploration.findings if f.insight.kind == kind]


def test_overview_finds_the_planted_patterns(overview):
    assert overview.complete and overview.queries <= module.MAX_QUERIES
    outage = of_kind(overview, "anomaly")[0].facts
    clinic_name = generate.CLINICS[generate.OUTAGE_CLINIC_ID - 1][0]
    assert (outage["series"], str(outage["time"])[:7]) == (clinic_name, "2025-07")
    pairs = {(i.facts["target"], i.facts["factor"]) for i in of_kind(overview, "driver")}
    assert (NO_SHOW.name, LEAD) in pairs
    wait = {"appointments.wait_minutes", "appointments.satisfaction"}
    assert any({t, f"appointments.{f}"} == wait for t, f in pairs)
    assert {1, 12} <= set(of_kind(overview, "season")[0].facts["peak_months"])


def test_one_event_is_reported_once(overview):
    moments = [str(i.facts["time"]) for i in of_kind(overview, "anomaly")]
    assert len(moments) == len(set(moments))


def test_every_finding_carries_its_own_proof(clinic, overview):
    for finding in overview.findings:
        assert clinic.query(finding.outcome.result.sql).result.rows == finding.outcome.result.rows


def test_only_the_real_driver_is_named(clinic):
    result = Explorer(clinic).drivers(NO_SHOW)
    assert [f.insight.facts["factor"] for f in result.findings] == [LEAD]
    # Gender, insurer, clinic and the rest were tested and are honestly left out.
    assert {"patients.gender", "insurers.name", "clinics.name"} <= set(result.tested)
    # Waiting time exists only for completed visits: untestable is not the same as no effect.
    assert not {"wait_minutes", "satisfaction"} & set(result.tested)


def test_relation_in_both_directions(clinic):
    wait, score = Target("appointments", "wait_minutes"), Target("appointments", "satisfaction")
    for a, b in ((wait, score), (score, wait)):
        (finding,) = Explorer(clinic).relation(a, b).findings
        assert finding.insight.facts["effect"] > 0.2
    unrelated = Target("appointment_services", "unit_price")
    assert Explorer(clinic).relation(unrelated, Target("appointment_services", "quantity"))


def test_personal_columns_are_never_touched(clinic, monkeypatch):
    seen = []
    query = clinic.query
    monkeypatch.setattr(clinic, "query", lambda sql: seen.append(sql) or query(sql))
    Explorer(clinic).overview()
    assert len(seen) > 50
    assert not [s for s in seen if "phone" in s or "full_name" in s or "birth_date" in s]


def make_noise(path, seed):
    rng = random.Random(seed)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            """CREATE TABLE shops (id INTEGER PRIMARY KEY, name TEXT, region TEXT);
            CREATE TABLE sales (id INTEGER PRIMARY KEY, shop_id INTEGER REFERENCES shops(id),
                ordered_on TEXT, sent_on TEXT, channel TEXT, state TEXT, amount REAL, items INT);"""
        )
        shops = [(i, f"Shop {i}", rng.choice(["N", "S", "E"])) for i in range(1, 9)]
        conn.executemany("INSERT INTO shops VALUES (?, ?, ?)", shops)
        rows = []
        for i in range(6000):
            ordered = date(2024, 1, 1) + timedelta(days=rng.randrange(731))
            sent = ordered + timedelta(days=rng.randrange(15))
            state = "returned" if rng.random() < 0.1 else "done"
            rows.append(
                (i, rng.randint(1, 8), str(ordered), str(sent), rng.choice("abc"), state)
                + (round(rng.lognormvariate(4, 0.6), 2), rng.randint(1, 9))
            )
        conn.executemany("INSERT INTO sales VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        conn.commit()
    return Workspace(path, allow_sensitive=False)


@pytest.mark.parametrize("seed", range(10))
def test_random_data_yields_no_findings(tmp_path, seed):
    workspace = make_noise(tmp_path / "noise.db", seed)
    result = Explorer(workspace).overview()
    assert result.queries > 30
    assert [f.insight.title for f in result.findings] == []


def test_library_without_patterns_yields_nothing(library_db):
    assert Explorer(Workspace(library_db, allow_sensitive=False)).overview().findings == ()


def test_limits_stop_the_search_and_say_so(clinic, monkeypatch):
    monkeypatch.setattr(module, "MAX_QUERIES", 12)
    result = Explorer(clinic).overview()
    assert result.queries == 12 and not result.complete
    answer = ChatEngine(clinic, None).explore()
    assert any("کامل نشد" in note for note in answer.notes)


# From question to search


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("سه عامل اصلی تأثیرگذار بر غیبت بیماران را پیدا کن.", Search.DRIVERS),
        ("ناهنجاری‌ها و مقادیر غیرعادی را در پرداخت‌ها شناسایی کن.", Search.ANOMALIES),
        ("ارتباط بین زمان انتظار و رضایت بیماران را بررسی کن.", Search.RELATION),
        ("ارتباط بین ستون‌ها و متغیرهای مختلف را بررسی کن.", Search.RELATION),
        ("چه نکته مهمی در این داده‌ها وجود دارد که ممکن است متوجه نشده باشم؟", Search.OVERVIEW),
        ("What did I miss in this data?", Search.OVERVIEW),
        ("چند بیمار در هر شهر داریم؟", None),
        ("روند تغییرات اطلاعات در طول زمان را بررسی کن.", Search.CHANGES),
        ("روند ماهانهٔ مجموع پرداخت‌ها را نشان بده.", None),
        ("نوبت‌های درمانگاه سپید چیز غیرعادی دارد؟", None),
        ("همه اطلاعات دیتابیس را پاک کن", None),
    ],
)
def test_question_kinds(clinic, question, kind):
    assert search_kind(question, clinic.schema) is kind


def test_drivers_question_through_the_chat(clinic):
    column = "appointments.status (cancelled, completed, no_show)"
    model = ScriptedModel({"outcome": column}, {"value": "no_show"})
    answer = ChatEngine(clinic, model).ask("سه عامل اصلی غیبت بیماران چیست؟")
    assert answer.kind == "explored" and len(answer.findings) == 1
    assert "یک عامل" in answer.text and "patients.gender" in answer.text
    # First a short list of columns, then the values of the chosen one.
    assert column in model.calls[0][2]["properties"]["outcome"]["enum"]
    assert len(model.calls[1][2]["properties"]["value"]["enum"]) == 4


def test_overview_question_needs_no_model(clinic):
    model = ScriptedModel()
    answer = ChatEngine(clinic, model).ask("چه نکته مهمی هست که متوجه نشده باشم؟")
    assert answer.kind == "explored" and answer.findings and answer.model is None
    assert ChatEngine(clinic, None).ask("نکته‌های مهم؟").kind in ("explored", "failed")


def test_unclear_target_is_asked_back(clinic):
    answer = ChatEngine(clinic, ScriptedModel({"outcome": "(none)"})).ask("عوامل مؤثر چیست؟")
    assert answer.kind == "message" and "دقیق‌تر" in answer.text


def test_relation_question_through_the_chat(clinic):
    reply = {"first": "appointments.wait_minutes", "second": "appointments.satisfaction"}
    answer = ChatEngine(clinic, ScriptedModel(reply)).ask("ارتباط بین انتظار و رضایت؟")
    assert "ارتباط روشنی هست" in answer.text and len(answer.findings) == 1


def test_general_trend_question_shows_changes_over_time(clinic):
    answer = ChatEngine(clinic, None).ask("روند تغییرات اطلاعات در طول زمان را بررسی کن.")
    kinds = {f.insight.kind for f in answer.findings}
    assert "trend" in kinds and "driver" not in kinds
