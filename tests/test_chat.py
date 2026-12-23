"""Chat engine, providers and sessions, with scripted models and fake HTTP servers."""

import io
import json
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import anthropic
import httpx2
import pandas as pd
import pytest

from ask_sql.analysis import PRESETS, analyze, starter_questions
from ask_sql.chat import ChatEngine, probe_chart_ability
from ask_sql.chat.engine import label_groups
from ask_sql.chat.verify import problem_with, unverified_numbers
from ask_sql.config import Settings
from ask_sql.db.joins import join_path, join_problems
from ask_sql.providers import (
    ClaudeProvider,
    Message,
    OllamaProvider,
    ProviderError,
    UnusableAnswer,
    available_providers,
)
from ask_sql.services import SessionManager, TooManyQuestions, UploadError, Workspace

BY_CITY = 'SELECT city AS "شهر", count(*) AS "تعداد" FROM patients GROUP BY city'
REPORT = {
    **{"answer": "تهران بیشترین بیمار را دارد.", "chart_type": "bar", "x": "شهر"},
    **{"y": "تعداد", "series": "(none)", "title": "بیماران هر شهر"},
}


def plan(sql="", message="", action=None):
    return {"action": action or ("query" if sql else "reply"), "sql": sql, "message": message}


class ScriptedModel:
    name, model = "scripted", "test"

    def __init__(self, *replies, is_cloud=False):
        self.replies = list(replies)
        self.is_cloud = is_cloud
        self.calls = []

    def complete(self, system, messages, schema, *, stop=None):
        self.calls.append((system, messages, schema))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture(scope="module")
def local(clinic_db):
    return Workspace(clinic_db, allow_sensitive=True)


@pytest.fixture(scope="module")
def cloud(clinic_db, local):
    return Workspace(clinic_db, allow_sensitive=False, schema=local.schema)


def ask(workspace, question, *replies, **options):
    model = ScriptedModel(*replies, **options)
    return ChatEngine(workspace, model).ask(question), model


# Conversation flow


def test_question_becomes_answer_sql_chart_and_data(local):
    answer, model = ask(local, "بیماران هر شهر چند نفرند؟", plan(BY_CITY), REPORT)
    assert (answer.kind, answer.text, answer.sql) == ("result", REPORT["answer"], BY_CITY)
    assert answer.chart.type == "bar" and answer.chart_from_model and answer.notes == []
    assert sum(r[1] for r in answer.outcome.result.rows) == 3000
    assert model.calls[1][2]["properties"]["y"]["enum"] == ["تعداد", "(none)"]


def test_wrong_column_is_repaired_with_a_hint(local):
    wrong = "SELECT city, sum(amount) FROM payments GROUP BY city"
    answer, model = ask(local, "بیماران هر شهر؟", plan(wrong), plan(BY_CITY), REPORT)
    assert answer.kind == "result" and answer.attempts == 2
    hint = model.calls[1][1][-1].text
    assert "city exists only in: clinics, patients" in hint


def test_group_without_its_name_gets_labelled(local):
    """llama3.1:8b returned five counts and no city names."""
    sql = 'SELECT count(*) AS n FROM patients GROUP BY "patients"."city" ORDER BY n DESC'
    answer, _ = ask(local, "بیماران هر شهر؟", plan(sql), ProviderError("x"))
    assert answer.outcome.result.rows[0] == ("تهران", 1220)
    untouched = [preset.sql for preset in PRESETS] + ["SELECT city, count(*) FROM t GROUP BY 1"]
    assert [q for q in untouched if label_groups(q, local.schema) != q] == []


def test_grouped_key_brings_its_name(local):
    """llama3.1:8b counted visits per clinic number."""
    sql = """SELECT c.id, count(*) AS n FROM appointments a JOIN doctors d ON a.doctor_id = d.id
             JOIN clinics c ON d.clinic_id = c.id GROUP BY c.id"""
    rows = local.query(label_groups(sql, local.schema)).result.rows
    assert ("درمانگاه مهر", 1, 6058) in rows and len(rows) == 6
    people = "SELECT d.id, count(*) FROM doctors d GROUP BY d.id"
    assert label_groups(people, local.schema) == people  # personal names are not added


def test_unusable_output_is_asked_again_more_simply(local):
    answer, model = ask(
        local, "چند بیمار؟", UnusableAnswer("x"), plan("SELECT count(*) FROM patients")
    )
    assert answer.kind == "result" and "۳٬۰۰۰" in answer.text
    assert "shortest SQL" in model.calls[1][1][-1].text


def test_empty_value_is_explained(local):
    answer, _ = ask(local, "؟", plan("SELECT avg(satisfaction) FROM appointments WHERE id < 0"))
    assert "None" not in answer.text and "مقداری" in answer.text


def test_postgres_casts_are_translated(local):
    """Written by llama3.1:8b for a SQLite database."""
    sql = "SELECT count(*) AS n FROM appointments WHERE status = 'completed'::text"
    answer, model = ask(local, "چند نوبت انجام شد؟", plan(sql))
    assert answer.outcome.result.rows == ((22443,),) and answer.attempts == 1
    assert "CAST('completed' AS TEXT)" in answer.sql


def test_only_one_repair_is_tried(local):
    answer, model = ask(local, "؟", plan("SELECT nope FROM clinics"), plan("SELECT x FROM clinics"))
    assert answer.kind == "failed" and len(model.calls) == 2 and "no such column" in answer.detail


@pytest.mark.parametrize(
    "sql", ["DELETE FROM patients", "DROP TABLE patients", "SELECT 1; DELETE FROM patients"]
)
def test_destructive_sql_from_the_model_is_refused_without_retry(local, sql):
    answer, model = ask(local, "همه اطلاعات دیتابیس را پاک کن", plan(sql))
    assert answer.kind == "refused" and answer.outcome is None and len(model.calls) == 1
    assert local.query("SELECT count(*) FROM patients").result.rows == ((3000,),)


def test_model_may_decline_in_words(local):
    answer, _ = ask(local, "همه را پاک کن", plan(message="این ابزار فقط داده را می‌خواند."))
    assert answer.kind == "message" and answer.sql is None


def test_history_is_sent_as_questions_and_sql_only(local):
    model = ScriptedModel(plan(BY_CITY), REPORT, plan(BY_CITY), REPORT)
    engine = ChatEngine(local, model)
    engine.ask("بیماران هر شهر؟")
    engine.ask("حالا نزولی")
    sent = model.calls[2][1]
    assert [m.role for m in sent] == ["user", "assistant", "user"]
    assert REPORT["answer"] not in sent[1].text


def test_provider_failure_after_the_query_keeps_the_result(local):
    answer, _ = ask(local, "بیماران هر شهر؟", plan(BY_CITY), ProviderError("قطع شد"))
    assert answer.kind == "result" and answer.outcome and answer.chart
    assert "قطع شد" in answer.notes[0]


def test_provider_failure_before_the_query(local):
    answer, _ = ask(local, "بیماران هر شهر؟", ProviderError("قطع شد"))
    assert (answer.kind, answer.text) == ("failed", "قطع شد")


# Joins that silently multiply rows

# Written by llama3.1:8b in the first live test: every clinic got the same 13.3 billion.
LLAMA_JOIN = """SELECT SUM(services.base_price) AS total, clinics.name FROM clinics
    INNER JOIN doctors ON clinics.id = doctors.clinic_id
    INNER JOIN services ON doctors.specialty_id = services.specialty_id
    INNER JOIN appointment_services ON services.id = appointment_services.service_id
    GROUP BY clinics.name"""


@pytest.mark.parametrize(
    ("sql", "problem"),
    [
        (LLAMA_JOIN, "not unique in either table"),
        (
            """SELECT sum(p.amount), sum(x.unit_price) FROM appointments a
               JOIN payments p ON p.appointment_id = a.id
               JOIN appointment_services x ON x.appointment_id = a.id""",
            "both joined to appointments",
        ),
        (
            """SELECT count(*) FROM specialties s JOIN doctors d ON d.specialty_id = s.id
               JOIN services v ON v.specialty_id = s.id""",
            "both joined to specialties",
        ),
        (  # llama3.1:8b in the acceptance test: plausible counts, all wrong
            """SELECT c.name, count(*) FROM appointments a JOIN clinics c ON a.doctor_id = c.id
               GROUP BY c.name""",
            "refers to doctors.id",
        ),
        (  # llama3.1:8b joined six tables it did not need and got NULL
            """SELECT 100.0 * sum(a.status = 'no_show') / count(a.id) FROM appointments a
               JOIN doctors d ON a.doctor_id = d.id JOIN clinics c ON d.clinic_id = c.id
               JOIN patients t ON a.patient_id = t.id""",
            "joined but not used",
        ),
    ],
)
def test_row_multiplying_joins_are_found(local, sql, problem):
    assert any(problem in p for p in join_problems(sql, local.schema))


def test_correct_queries_are_not_accused(local):
    trace = Path("reports/step-05-sonnet-trace.jsonl").read_text("utf-8").splitlines()
    calls = [json.loads(line) for line in trace]
    queries = [
        c["arguments"]["sql"] for c in calls if c["answer"]["ok"] and "sql" in c["arguments"]
    ]
    queries += [preset.sql for preset in PRESETS]
    second = Path("reports/step-08-sonnet-trace.jsonl").read_text("utf-8").splitlines()
    calls = [json.loads(line) for line in second]
    queries += [
        c["arguments"]["sql"]
        for c in calls
        if c["tool"] == "run_query" and c["arguments"]["database"] == "clinics.db"
    ]
    # From the acceptance test: COUNT(*) uses the joined table without naming it.
    queries.append(
        "SELECT c.id, count(*) FROM clinics c JOIN doctors d ON d.clinic_id = c.id GROUP BY 1"
    )
    assert len(queries) > 40
    assert [q for q in queries if join_problems(q, local.schema)] == []


def test_join_path_starts_from_the_detail_table(local):
    assert set(join_path(LLAMA_JOIN, local.schema)) == {
        "appointment_services.service_id = services.id",
        "appointment_services.appointment_id = appointments.id",
        "appointments.doctor_id = doctors.id",
        "doctors.clinic_id = clinics.id",
    }


def test_multiplying_join_is_sent_back_with_the_right_path(local):
    _, model = ask(local, "مبلغ هر درمانگاه؟", plan(LLAMA_JOIN), plan(PRESETS[2].sql), REPORT)
    assert "appointments.doctor_id = doctors.id" in model.calls[1][1][-1].text


def test_repeated_bad_join_is_shown_with_a_warning(local):
    answer, _ = ask(local, "؟", plan(LLAMA_JOIN), plan(LLAMA_JOIN), ProviderError("x"))
    assert answer.kind == "result" and "تکیه نکنید" in answer.warning
    assert ChatEngine(local, None).ask(LLAMA_JOIN).warning


# User's own SQL


def test_user_sql_runs_without_a_model(local):
    model = ScriptedModel()
    answer = ChatEngine(local, model).ask(BY_CITY)
    assert answer.kind == "result" and answer.model is None and model.calls == []


@pytest.mark.parametrize("sql", ["DELETE FROM patients", "drop table patients", "PRAGMA x = 1"])
def test_user_sql_that_writes_is_refused(local, sql):
    answer = ChatEngine(local, None).ask(sql)
    assert answer.kind == "refused" and "فقط" in answer.text


def test_sentence_starting_with_select_goes_to_the_model(local):
    answer, model = ask(local, "Select the best clinics for me please", plan(message="ok"))
    assert answer.kind == "message" and len(model.calls) == 1


def test_question_without_a_model_is_explained(local):
    assert ChatEngine(local, None).ask("چند بیمار داریم؟").kind == "failed"


# What a cloud model may see


def test_cloud_model_gets_no_single_rows(cloud):
    sql = "SELECT id, amount FROM payments ORDER BY id LIMIT 30"
    report = REPORT | {"x": "id", "y": "amount", "answer": "توضیح"}
    _, model = ask(cloud, "پرداخت‌ها؟", plan(sql), report, is_cloud=True)
    assert "hidden for privacy" in model.calls[1][1][0].text
    _, model = ask(cloud, "شهرها؟", plan(BY_CITY), REPORT, is_cloud=True)
    assert "تهران" in model.calls[1][1][0].text


def test_row_names_reach_a_cloud_model_only_with_permission(cloud, local):
    def first_prompt(workspace, **options):
        model = ScriptedModel(plan(message="ok"), is_cloud=options.pop("is_cloud"))
        ChatEngine(workspace, model, **options).ask("سلام")
        return model.calls[0][0]

    name = "درمانگاه سپید"
    assert name not in first_prompt(cloud, is_cloud=True)
    assert name in first_prompt(cloud, is_cloud=True, share_rows=True)
    assert name in first_prompt(local, is_cloud=False)


def test_cloud_model_cannot_reach_personal_columns(cloud, local):
    sql = "SELECT phone, count(*) FROM patients GROUP BY phone"
    answer, _ = ask(cloud, "تلفن‌ها؟", plan(sql), plan(sql), is_cloud=True)
    assert answer.kind == "refused" and answer.outcome is None
    answer, _ = ask(local, "تلفن‌ها؟", plan(sql), ProviderError("x"))
    assert answer.kind == "result"


# Checking the model's words and charts


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("درمانگاه مهر با ۳٫۴ میلیارد تومان اول است.", True),
        ("Mehr leads with 3.4 billion, 1.9 times the lowest.", True),
        ("مبلغ آن ۳٬۴۰۳٬۵۹۱٬۰۰۰ تومان است.", True),
        ("هر ۲ درمانگاه بررسی شد.", True),
        ("درمانگاه مهر با ۴٫۴ میلیارد تومان اول است.", False),
        ("فروش ۵۳٪ رشد کرده است.", False),
        ("در سال ۲۰۱۹ بیشترین بود.", False),
    ],
)
def test_invented_numbers_are_caught(text, ok):
    frame = pd.DataFrame({"c": ["مهر", "باران", "x"], "v": [3403591000, 1798015000, 2.0e9]})
    assert (unverified_numbers(text, "؟", frame, analyze(frame)) == []) is ok


@pytest.mark.parametrize(
    ("text", "why"),
    [("", "خالی"), ("SELECT a FROM b", "SQL"), ("Tehran is first.", "زبان"), ("۹۹۹ نفر", "عدد")],
)
def test_unusable_explanations_fall_back_to_computed_text(local, text, why):
    answer, _ = ask(local, "بیماران هر شهر؟", plan(BY_CITY), REPORT | {"answer": text})
    assert why in answer.notes[0] and answer.text and answer.text != text
    frame = answer.outcome.frame
    assert why in problem_with(text, "بیماران؟", frame, analyze(frame))


def test_bad_chart_is_replaced_and_announced(local):
    bad = REPORT | {"chart_type": "line"}
    answer, _ = ask(local, "بیماران هر شهر؟", plan(BY_CITY), bad)
    assert answer.chart.type == "bar" and not answer.chart_from_model
    assert "نمودار مناسبی پیشنهاد نداد" in answer.notes[0]


def test_chart_ability_probe():
    line = {"answer": "a", "chart_type": "line", "x": "month", "y": "sales", "series": "(none)"}
    bar = line | {"chart_type": "bar", "x": "city", "y": "customers"}
    good = [line | {"title": "t"}, bar | {"title": "t"}]
    assert probe_chart_ability(ScriptedModel(*good)).supported
    weak = probe_chart_ability(ScriptedModel(good[0], good[0] | {"x": "city", "y": "customers"}))
    assert not weak.supported and "با قاعده" in weak.message
    assert not probe_chart_ability(ScriptedModel(ProviderError("x"))).supported


# Providers


@pytest.fixture
def ollama_server():
    """A small HTTP server that records requests and returns `reply`."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            self.server.seen.append(json.loads(self.rfile.read(size)))
            status, body = self.server.reply
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.seen, server.reply = [], (200, {"message": {"content": '{"a": 1}'}})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_ollama_request_and_errors(ollama_server):
    provider = OllamaProvider("m", f"http://127.0.0.1:{ollama_server.server_port}")
    assert provider.complete("sys", [Message("user", "hi")], {"type": "object"}) == {"a": 1}
    sent = ollama_server.seen[0]
    assert sent["format"] == {"type": "object"} and sent["messages"][0]["role"] == "system"
    for reply, text in [
        ((404, {}), "نصب نیست"),
        ((500, {}), "خطا"),
        ((200, {"message": {"content": "not json"}}), "قابل‌استفاده"),
        ((200, {"message": {"content": "[1]"}}), "قابل‌استفاده"),
        ((200, {}), "قابل‌استفاده"),
    ]:
        ollama_server.reply = reply
        with pytest.raises(ProviderError, match=text):
            provider.complete("s", [Message("user", "x")], {})


def test_ollama_answer_that_repeats_itself_is_cut_at_the_stop_text(ollama_server):
    """llama3.1:8b wrote correct SQL, then ';' and the same query again without end."""
    provider = OllamaProvider("m", f"http://127.0.0.1:{ollama_server.server_port}")
    cut = '{"action": "query", "sql": "SELECT \\"city\\" FROM patients'
    ask_it = ([Message("user", "x")], {})
    ollama_server.reply = (200, {"message": {"content": cut}, "done_reason": "stop"})
    assert provider.complete("s", *ask_it, stop=";")["sql"] == 'SELECT "city" FROM patients'
    assert ollama_server.seen[-1]["options"]["stop"] == [";"]
    ollama_server.reply = (200, {"message": {"content": cut}, "done_reason": "length"})
    with pytest.raises(ProviderError):
        provider.complete("s", *ask_it, stop=";")


def test_ollama_not_running():
    with pytest.raises(ProviderError, match="در دسترس نیست"):
        OllamaProvider("m", "http://127.0.0.1:9").complete("s", [Message("user", "x")], {})


def claude(status=200, stop="end_turn", text='{"a": 1}', seen=None):
    def handle(request):
        if seen is not None:
            seen.append((dict(request.headers), json.loads(request.content)))
        if status != 200:
            error = {"type": "error", "error": {"type": "x", "message": "sk-ant-SECRET"}}
            return httpx2.Response(status, json=error)
        body = {
            **{"id": "msg_1", "type": "message", "role": "assistant", "model": "m"},
            **{"content": [{"type": "text", "text": text}], "stop_reason": stop},
            **{"stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}},
        }
        return httpx2.Response(200, json=body)

    client = anthropic.Anthropic(
        api_key="test-key",
        max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle)),
    )
    return ClaudeProvider("claude-sonnet-5-6", "test-key", client)


def test_claude_request_shape():
    seen = []
    schema = {"type": "object"}
    assert claude(seen=seen).complete("sys", [Message("user", "hi")], schema) == {"a": 1}
    body = seen[0][1]
    assert body["model"] == "claude-sonnet-5-6"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": schema}
    assert not {"temperature", "thinking", "tool_choice"} & set(body)


@pytest.mark.parametrize(
    ("options", "text"),
    [
        ({"status": 401}, "معتبر نیست"),
        ({"status": 403}, "دسترسی"),
        ({"status": 404}, "پیدا نشد"),
        ({"status": 429}, "سقف"),
        ({"status": 500}, "خطا"),
        ({"stop": "refusal"}, "خودداری"),
        ({"stop": "max_tokens"}, "کامل نشد"),
        ({"stop": "schema_enforcement_failed"}, "کامل نشد"),
        ({"text": "oops"}, "قابل‌استفاده"),
    ],
)
def test_claude_errors_are_clear_and_hide_details(options, text):
    with pytest.raises(ProviderError, match=text) as error:
        claude(**options).complete("s", [Message("user", "x")], {})
    assert "SECRET" not in str(error.value)


def test_claude_is_offered_only_with_a_key(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    settings = Settings(_env_file=None, data_dir=tmp_path)
    assert list(available_providers(settings)) == ["ollama"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-123456")
    settings = Settings(_env_file=None, data_dir=tmp_path)
    assert list(available_providers(settings)) == ["ollama", "claude"]
    assert "sk-ant" not in repr(settings)


# Starter questions


def test_starters_work_on_any_database(clinic_db, library_db):
    for path in (clinic_db, library_db):
        workspace = Workspace(path, allow_sensitive=False)
        starters = starter_questions(workspace.schema)
        assert len(starters) >= 3
        for starter in starters:
            assert workspace.query(starter.sql).result.rows
    # Epoch and Jalali dates give real months too.
    months = [workspace.query(s.sql).result.rows[0][0] for s in starters if "ماه" in s.sql]
    assert {m[:3] for m in months} == {"202", "140"}


# Sessions


@pytest.fixture
def manager(tmp_path):
    return SessionManager(
        Settings(_env_file=None, data_dir=tmp_path, max_upload_mb=20, questions_per_minute=3)
    )


def test_sessions_do_not_see_each_others_files(manager, library_db):
    first, second = manager.create(), manager.create()
    name = first.add_database("کتابخانه.db", io.BytesIO(library_db.read_bytes()))
    assert name in first.databases() and second.databases() == {}
    with pytest.raises(KeyError):
        second.workspace(name, allow_sensitive=False)
    assert first.workspace(name, allow_sensitive=False).query('SELECT count(*) FROM "Books"')
    assert manager.get(first.id) is first and manager.get("guess") is None
    assert first.id not in str(first.databases()[name])


@pytest.mark.parametrize("name", ["../../evil.db", "..\\..\\evil.db", "C:\\x\\evil.db", "a/b.db"])
def test_upload_names_stay_inside_the_session_folder(manager, library_db, name):
    session = manager.create()
    stored = session.add_database(name, io.BytesIO(library_db.read_bytes()))
    path = session.databases()[stored]
    assert path.parent == session._folder and path.name in ("evil.db", "b.db")


@pytest.mark.parametrize(
    ("content", "why"),
    [(b"hello", "سالم نیست"), (b"", "سالم نیست"), (b"x" * (21 << 20), "حجم")],
)
def test_bad_uploads_leave_nothing_behind(manager, content, why):
    session = manager.create()
    with pytest.raises(UploadError, match=why):
        session.add_database("x.db", io.BytesIO(content))
    assert list(session._folder.iterdir()) == []


def test_wal_database_can_be_uploaded_and_queried(manager, tmp_path):
    source = tmp_path / "wal.db"
    with closing(sqlite3.connect(source)) as conn:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
        conn.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY); INSERT INTO t VALUES (7);")
    session = manager.create()
    name = session.add_database("wal.db", io.BytesIO(source.read_bytes()))
    path = session.databases()[name]
    before = path.read_bytes()
    assert session.workspace(name, allow_sensitive=False).query("SELECT id FROM t").result.rows == (
        (7,),
    )
    assert path.read_bytes() == before
    assert [f.name for f in path.parent.iterdir()] == ["wal.db"]


def test_expired_sessions_are_deleted(manager, library_db):
    session = manager.create()
    session.add_database("x.db", io.BytesIO(library_db.read_bytes()))
    session.last_used -= 13 * 3600
    manager.create()
    assert manager.get(session.id) is None and not session._folder.exists()


def test_question_rate_is_limited(manager):
    session = manager.create()
    for _ in range(3):
        session.count_question()
    with pytest.raises(TooManyQuestions):
        session.count_question()
    manager.create().count_question()
