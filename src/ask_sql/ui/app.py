"""The chat page. It only draws: data access, safety and analysis live in the core."""

import logging
import sys

import pandas as pd
import streamlit as st

from ask_sql.analysis import available_presets, starter_questions
from ask_sql.charts import LIGHT, ChartSpec, render
from ask_sql.chat import ChatAnswer, ChatEngine, probe_chart_ability
from ask_sql.config import Settings, load_settings
from ask_sql.db import DatabaseError
from ask_sql.providers import available_providers, create_provider
from ask_sql.security import RedactingFormatter
from ask_sql.services import SessionManager, TooManyQuestions, UploadError, UserSession
from ask_sql.text import fa_number
from ask_sql.ui import blocks
from ask_sql.ui.styles import CSS

# An answer is read from its start. The second step corrects for charts that load late.
SHOW_LAST_QUESTION = """<script>
for (const delay of [100, 900]) {
  setTimeout(() => {
    const questions = document.querySelectorAll(".question");
    if (questions.length) questions[questions.length - 1].scrollIntoView({ block: "start" });
  }, delay);
}
</script>"""
EXPLORE = "مهم‌ترین نکته‌های این داده‌ها چیست؟"
PROVIDER_NAMES = {"ollama": "مدل محلی", "claude": "Claude"}
STEPS = {
    "plan": "مدل در حال نوشتن SQL است",
    "repair": "SQL ایراد داشت؛ مدل آن را اصلاح می‌کند",
    "run": "کوئری در حال اجراست",
    "choose": "مدل تشخیص می‌دهد سؤال دربارهٔ چیست",
    "explore": "داده‌ها با چند ده کوئری امن کاویده می‌شوند",
    "explain": "نتیجه آماده است؛ مدل آن را توضیح می‌دهد",
}


@st.cache_resource
def shared() -> tuple[Settings, SessionManager]:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger("ask_sql")
    logger.handlers, logger.propagate = [handler], False
    logger.setLevel(logging.INFO)
    settings = load_settings()
    return settings, SessionManager(settings)


@st.cache_data(show_spinner="توانایی مدل سنجیده می‌شود")
def chart_ability(provider: str, model: str) -> str:
    return probe_chart_ability(create_provider(provider, shared()[0])).message


def current_session(manager: SessionManager) -> UserSession:
    state = st.session_state
    session = manager.get(state.get("session_id", ""))
    if session is None:
        session = manager.create()
        state.session_id = session.id
        state.turns = []
        state.pop("engine", None)
    return session


def header(settings: Settings, session: UserSession) -> tuple[str | None, str, bool]:
    state = st.session_state
    with st.container(
        horizontal=True,
        vertical_alignment="center",
        horizontal_alignment="distribute",
        key="header",
    ):
        st.html(blocks.WORDMARK, width="content")
        with st.container(horizontal=True, width="content"):
            with st.popover("دیتابیس"):
                uploaded = st.file_uploader(
                    f"فایل SQLite خودتان را اضافه کنید (حداکثر {fa_number(settings.max_upload_mb)} "
                    "مگابایت)",
                    type=["db", "sqlite", "sqlite3"],
                    key=f"upload-{state.get('uploads', 0)}",
                )
                if uploaded:
                    add_upload(session, uploaded)
                names = list(session.databases())
                database = st.radio("دیتابیس فعال", names, key="database") if names else None
                st.caption(
                    "فایل شما فقط در نشست خودتان دیده می‌شود و پس از "
                    f"{fa_number(settings.session_hours)} ساعت استفاده‌نکردن قابل پاک‌شدن است."
                )
            with st.popover("مدل"):
                options = list(available_providers(settings))
                provider = st.radio(
                    "پاسخ‌دهنده",
                    options,
                    format_func=lambda name: f"{PROVIDER_NAMES[name]} ({model_of(name, settings)})",
                    key="provider",
                )
                share = False
                if provider == "claude":
                    st.caption(
                        "Claude ساختار جدول‌ها، بازهٔ عددها و تاریخ‌ها، مقدار ستون‌های دسته‌ای و نتایج "
                        "تجمیعی را می‌بیند. ستون‌هایی که حساس تشخیص داده شوند بسته‌اند."
                    )
                    share = st.toggle(
                        "ردیف‌های تکی هم برای Claude فرستاده شود",
                        value=settings.share_rows_with_cloud,
                    )
                else:
                    st.caption(
                        "داده فقط به سرور Ollama همین برنامه فرستاده می‌شود. "
                        "پاسخ ممکن است چند دقیقه طول بکشد."
                    )
                if "claude" not in options:
                    st.caption(
                        "برای Claude، کلید ANTHROPIC_API_KEY را در فایل ‎~/.ask_sql/.env بنویسید."
                    )
                if st.button("سنجش توانایی نمودار"):
                    st.info(chart_ability(provider, model_of(provider, settings)))
    return database, provider, share


def model_of(provider: str, settings: Settings) -> str:
    return settings.claude_model if provider == "claude" else settings.ollama_model


def add_upload(session: UserSession, uploaded) -> None:
    state = st.session_state
    try:
        name = session.add_database(uploaded.name, uploaded)
    except UploadError as error:
        st.error(str(error))
        return
    # Select the new file and clear the uploader.
    state.database = name
    state.uploads = state.get("uploads", 0) + 1
    st.rerun()


def get_engine(session: UserSession, database: str, provider: str, share: bool) -> ChatEngine:
    state = st.session_state
    wanted = (database, provider, share)
    if state.get("engine_for") != wanted:
        if (state.get("engine_for") or wanted)[0] != database:
            state.turns = []  # a different database is a different conversation
        settings = shared()[0]
        model = create_provider(provider, settings)
        owner = session.workspace(database, allow_sensitive=True)
        workspace = session.workspace(database, allow_sensitive=False) if model.is_cloud else owner
        state.engine = ChatEngine(workspace, model, owner_workspace=owner, share_rows=share)
        state.engine_for = wanted
    return state.engine


def suggestions(engine: ChatEngine) -> list[tuple[str, str, ChartSpec | None]]:
    """(question, SQL, chart), leaving out what was already asked."""
    schema = engine.owner_workspace.schema
    ready = [(p.question, p.sql, p.chart) for p in available_presets(schema)]
    ready += [(s.question, s.sql, None) for s in starter_questions(schema)] if not ready else []
    asked = {question for question, _ in st.session_state.turns}
    return [item for item in ready if item[0] not in asked]


def show_suggestions(engine: ChatEngine, title: str, limit: int) -> None:
    items = suggestions(engine)[:limit]
    asked = {question for question, _ in st.session_state.turns}
    if EXPLORE not in asked:
        items = [(EXPLORE, "", None), *items[: limit - 1]]
    if not items:
        return
    st.html(f'<p class="section">{title}</p>')
    turn = len(st.session_state.turns)
    with st.container(gap=None):
        for index, (question, sql, chart) in enumerate(items):
            kind = "first" if index == 0 else "more"
            key = f"suggest-{kind}-{turn}-{index}"
            if st.button(blocks.button_label(question), key=key, width="stretch"):
                if question == EXPLORE:
                    with st.spinner(STEPS["explore"]):
                        add_turn(question, engine.explore())
                answer = engine.run_sql(sql)
                if chart and answer.outcome:
                    answer.chart = chart
                add_turn(question, answer)


def add_turn(question: str, answer: ChatAnswer) -> None:
    st.session_state.turns.append((question, answer))
    st.session_state.show_from_start = True
    st.rerun()


def show_answer(index: int, question: str, answer: ChatAnswer) -> None:
    st.html(blocks.question(question, is_sql=answer.sql == question))
    insights = answer.outcome.analysis.insights if answer.outcome else ()
    # Without a model the answer is the first finding, so show the findings in its place.
    findings_lead = bool(insights) and answer.text.startswith(insights[0].title)
    st.html(blocks.answer_text(answer, with_text=not findings_lead))
    if findings_lead:
        st.html(blocks.findings(insights))
    if answer.findings:
        show_search(index, answer)
    if answer.outcome:
        show_result(index, answer, with_findings=not findings_lead)
    if answer.notes:
        st.html(blocks.notes(answer.notes))
    if answer.sql and answer.sql != question:
        title = "SQL اجراشده" if answer.outcome else "SQL"
        st.html(f'<p class="section">{title}</p>')
        st.code(answer.sql, language="sql", wrap_lines=True)
    if answer.detail:
        with st.expander("جزئیات فنی"):
            st.code(answer.detail, language=None, wrap_lines=True)
    st.html(blocks.source(answer))


def show_search(index: int, answer: ChatAnswer) -> None:
    """Each finding with the chart and query that prove it; the first one is open."""
    for number, finding in enumerate(answer.findings):
        st.html(blocks.findings((finding.insight,), first=number == 0))
        with st.expander("نمودار و SQL", expanded=number == 0):
            if finding.chart:
                figure = render(
                    finding.chart, finding.outcome.frame, theme=LIGHT, insights=[finding.insight]
                )
                st.plotly_chart(
                    figure,
                    theme=None,
                    key=f"search-{index}-{number}",
                    config={"displayModeBar": False},
                    alt=finding.chart.title,
                )
            st.code(finding.outcome.result.sql, language="sql", wrap_lines=True)


def show_result(index: int, answer: ChatAnswer, *, with_findings: bool) -> None:
    outcome = answer.outcome
    table = pd.DataFrame(list(outcome.result.rows), columns=outcome.frame.columns)
    if table.size > 1:
        names = ["نمودار", "داده"] if answer.chart else ["داده"]
        tabs = st.tabs(names)
        if answer.chart:
            figure = render(
                answer.chart, outcome.frame, theme=LIGHT, insights=outcome.analysis.insights
            )
            with tabs[0]:
                st.plotly_chart(
                    figure,
                    theme=None,
                    key=f"chart-{index}",
                    config={"displayModeBar": False},
                    alt=answer.chart.title,
                )
        with tabs[-1]:
            st.dataframe(table, hide_index=True, key=f"data-{index}")
    analysis = outcome.analysis
    if analysis.insights and with_findings:
        st.html('<p class="section">یافته‌ها</p>' + blocks.findings(analysis.insights))
    if analysis.next_steps:
        st.html('<p class="section">قدم بعدی</p>' + blocks.bullet_list(analysis.next_steps))
    if analysis.limitations:
        st.html(blocks.notes(list(analysis.limitations)))


def ask(session: UserSession, engine: ChatEngine, text: str) -> None:
    try:
        session.count_question()
    except TooManyQuestions:
        st.warning("تعداد سؤال‌ها در این دقیقه زیاد است؛ کمی بعد دوباره بپرسید.")
        return
    st.html(blocks.question(text, is_sql=False))
    st.html(SHOW_LAST_QUESTION, unsafe_allow_javascript=True)
    with st.status(STEPS["plan"]) as status:
        answer = engine.ask(text, on_step=lambda step: status.update(label=STEPS[step]))
    add_turn(text, answer)


def main() -> None:
    st.set_page_config(page_title="Ask SQL", layout="centered", initial_sidebar_state="collapsed")
    st.html(CSS)
    settings, manager = shared()
    session = current_session(manager)
    database, provider, share = header(settings, session)
    if database is None:
        st.html(
            '<section class="opening"><h1>هنوز دیتابیسی وصل نیست</h1><p>از دکمهٔ «دیتابیس» یک فایل '
            "SQLite اضافه کنید تا ساختار آن شناخته شود.</p></section>"
        )
        return
    try:
        engine = get_engine(session, database, provider, share)
    except DatabaseError:
        st.error("این دیتابیس خوانده نشد. فایل دیگری انتخاب کنید.")
        return

    turns = st.session_state.turns
    if turns:
        for index, (question, answer) in enumerate(turns):
            show_answer(index, question, answer)
        show_suggestions(engine, "سؤال‌های پیشنهادی", 3)
        if st.session_state.pop("show_from_start", False):
            st.html(SHOW_LAST_QUESTION, unsafe_allow_javascript=True)
    else:
        st.html(blocks.opening(engine.owner_workspace.schema))
        show_suggestions(engine, "از اینجا شروع کنید", 6)
    progress = st.container()
    # Inside a container the input does not make Streamlit scroll to the end on its own;
    # the style sheet keeps it at the bottom of the window.
    with st.container(key="ask"):
        text = st.chat_input("سؤال یا SQL خود را بنویسید", max_chars=4000, submit_mode="disable")
    if text:
        with progress:
            ask(session, engine, text)


main()
