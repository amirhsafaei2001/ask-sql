"""One conversation: question -> SQL -> safe execution -> findings, chart and explanation.

The model proposes; code decides. SQL passes the gate, chart specs are checked against the
real result, and sentences with unknown numbers are replaced by the computed findings.
"""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd
import sqlglot
from pandas.api.types import is_number
from pydantic import ValidationError
from sqlglot import exp
from sqlglot.errors import SqlglotError

from ask_sql.charts import ChartSpec, check_spec
from ask_sql.db.joins import join_path, join_problems
from ask_sql.providers import Message, ModelProvider, ProviderError, UnusableAnswer
from ask_sql.security import QueryFailed, QueryRejected, Reason
from ask_sql.security.aggregation import is_aggregated
from ask_sql.security.validator import validate_select
from ask_sql.services.workspace import QueryOutcome, Workspace
from ask_sql.text import fa_number, isolate

from . import prompts
from .verify import problem_with

HISTORY = 3
LOCAL_ROWS, CLOUD_ROWS = 15, 60
SQL_START = re.compile(
    r"\s*(select|with|insert|update|delete|drop|create|alter|replace|pragma|attach|vacuum"
    r"|truncate|explain)\b",
    re.IGNORECASE,
)
# The model may try once more after these; the others mean the request itself is not allowed.
REPAIRABLE = {
    *(Reason.EMPTY, Reason.SYNTAX, Reason.PARAMETERS, Reason.TOO_LONG),
    *(Reason.FORBIDDEN_DATA, Reason.FORBIDDEN_FUNCTION),
}
REFUSALS = {
    Reason.NOT_SELECT: "این ابزار فقط داده را می‌خواند؛ تغییر یا حذف داده ممکن نیست.",
    Reason.FORBIDDEN_ACTION: "این عملیات مجاز نیست؛ فقط خواندن داده ممکن است.",
    Reason.MULTIPLE_STATEMENTS: "در هر بار فقط یک دستور SELECT اجرا می‌شود.",
    Reason.FORBIDDEN_DATA: "این پرسش به داده‌ای نیاز دارد که دسترسی به آن بسته است.",
    Reason.FORBIDDEN_FUNCTION: "در این SQL تابعی هست که اجازهٔ اجرا ندارد.",
    Reason.SYNTAX: "این متن SQL معتبری نیست.",
    Reason.EMPTY: "سؤال یا SQL خالی است.",
    Reason.TOO_LONG: "این SQL بیش از حد طولانی است.",
    Reason.PARAMETERS: "پارامتر در SQL پشتیبانی نمی‌شود.",
}


@dataclass
class ChatAnswer:
    kind: str  # "result", "message", "refused" or "failed"
    text: str
    sql: str | None = None
    outcome: QueryOutcome | None = None
    chart: ChartSpec | None = None
    chart_from_model: bool = False
    warning: str | None = None  # the numbers themselves are doubtful
    notes: list[str] = field(default_factory=list)  # what the model could not do
    detail: str | None = None  # technical reason, for the query details
    model: str | None = None  # None: no model was involved
    attempts: int = 0
    seconds: float = 0


class ChatEngine:
    """`workspace` is what the model may query; `owner_workspace` runs the user's own SQL."""

    def __init__(
        self,
        workspace: Workspace,
        provider: ModelProvider | None,
        *,
        owner_workspace: Workspace | None = None,
        share_rows: bool = False,
    ):
        self.workspace = workspace
        self.provider = provider
        self.owner_workspace = owner_workspace or workspace
        self._show_all_rows = share_rows or not (provider and provider.is_cloud)
        self._history: list[tuple[str, dict]] = []
        self._on_step: Callable[[str], None] = lambda step: None

    def ask(self, text: str, on_step: Callable[[str], None] = lambda step: None) -> ChatAnswer:
        """`on_step` hears "plan", "repair", "run" and "explain" as the work moves on."""
        started = time.monotonic()
        self._on_step = on_step
        text = text.strip()
        if not text:
            answer = ChatAnswer("refused", REFUSALS[Reason.EMPTY])
        elif self._is_sql(text):
            answer = self.run_sql(text)
        elif self.provider is None:
            answer = ChatAnswer(
                "failed", "برای پرسش به زبان طبیعی یک مدل انتخاب کنید، یا SQL بنویسید."
            )
        else:
            answer = self._ask_model(text)
            answer.model = f"{self.provider.name}/{self.provider.model}"
        answer.seconds = time.monotonic() - started
        return answer

    def run_sql(self, sql: str) -> ChatAnswer:
        """The user's own SQL. No model sees it or its result."""
        warning = None
        if problems := join_problems(sql, self.owner_workspace.schema):
            warning = "پیوند جدول‌ها در این SQL ممکن است ردیف‌ها را تکرار کند؛ جمع‌ها را بررسی کنید."
        try:
            outcome = self.owner_workspace.query(sql)
        except QueryRejected as error:
            return ChatAnswer("refused", REFUSALS[error.reason], sql, detail=str(error))
        except QueryFailed as error:
            return ChatAnswer("failed", _failure_text(error), sql, detail=str(error))
        return ChatAnswer(
            "result",
            computed_text(outcome),
            sql,
            outcome,
            next(iter(outcome.charts), None),
            warning=warning,
            detail=" ".join(problems) or None,
        )

    @staticmethod
    def _is_sql(text: str) -> bool:
        if not SQL_START.match(text):
            return False
        try:
            validate_select(text, "sqlite", 20_000)
        except QueryRejected as error:
            # "Select the best clinics" is a sentence, "DROP TABLE x" is not.
            return error.reason is not Reason.SYNTAX
        return True

    def _ask_model(self, question: str) -> ChatAnswer:
        system = prompts.planner_prompt(
            self.workspace.schema, cloud=self.provider.is_cloud, names=self._show_all_rows
        )
        messages = []
        for asked, plan in self._history[-HISTORY:]:
            messages += [
                Message("user", asked),
                Message("assistant", json.dumps(plan, ensure_ascii=False)),
            ]
        messages.append(Message("user", question))

        for attempt in (1, 2):
            self._on_step("plan" if attempt == 1 else "repair")
            try:
                plan = self.provider.complete(system, messages, prompts.PLAN_SCHEMA, stop=";")
            except UnusableAnswer as error:
                if attempt == 2:
                    return ChatAnswer("failed", str(error), attempts=attempt)
                messages[-1] = Message(
                    "user",
                    f"{question}\n\nWrite the shortest SQL that answers this. Filter only by "
                    "conditions stated above and use as few tables as possible.",
                )
                continue
            except ProviderError as error:
                return ChatAnswer("failed", str(error), attempts=attempt)
            sql = str(plan.get("sql") or "").strip().rstrip(";").strip()
            if plan.get("action") == "reply" or not sql:
                message = str(plan.get("message") or "").strip()
                self._history.append((question, {"action": "reply", "sql": "", "message": message}))
                return ChatAnswer(
                    "message",
                    message or "مدل نتوانست این پرسش را به کوئری تبدیل کند؛ آن را دقیق‌تر بنویسید.",
                    attempts=attempt,
                )
            sql = label_groups(to_dialect(sql, self.workspace.schema.dialect), "sqlite")
            suspicious = join_problems(sql, self.workspace.schema)
            if suspicious and attempt == 1:
                messages += [
                    Message("assistant", json.dumps(plan, ensure_ascii=False)),
                    Message("user", self._join_request(sql, suspicious)),
                ]
                continue
            self._on_step("run")
            try:
                outcome = self.workspace.query(sql)
                break
            except (QueryRejected, QueryFailed) as error:
                rejected = isinstance(error, QueryRejected)
                if attempt == 2 or (rejected and error.reason not in REPAIRABLE):
                    return ChatAnswer(
                        "refused" if rejected else "failed",
                        REFUSALS[error.reason] if rejected else _failure_text(error),
                        sql,
                        detail=str(error),
                        attempts=attempt,
                    )
                messages += [
                    Message("assistant", json.dumps(plan, ensure_ascii=False)),
                    Message("user", self._repair_request(str(error))),
                ]

        self._history.append((question, {"action": "query", "sql": sql, "message": ""}))
        answer = ChatAnswer("result", computed_text(outcome), sql, outcome, attempts=attempt)
        if suspicious:
            answer.warning = (
                "پیوند جدول‌ها در این SQL مشکوک است و عددها احتمالاً نادرست‌اند؛ به آن‌ها تکیه نکنید."
            )
            answer.detail = " ".join(suspicious)
        self._explain(question, answer)
        return answer

    def _join_request(self, sql: str, problems: list[str]) -> str:
        request = "That query may give wrong numbers: " + " ".join(problems)
        if path := join_path(sql, self.workspace.schema):
            request += "\nConnect the tables with exactly these joins: " + "; ".join(path) + "."
        return request + "\nAnswer the same question again with corrected SQL."

    def _repair_request(self, error: str) -> str:
        request = f"That query did not work: {error}\n"
        if match := re.search(r"no such column: (?:\S+\.)?(\S+)", error):
            column = match[1].strip('"').lower()
            owners = [
                t.name
                for t in self.workspace.schema.tables
                if any(c.name.lower() == column for c in t.columns)
            ]
            request += (
                f"The column {column} exists only in: {', '.join(owners)}. JOIN that table "
                "along the relationships.\n"
                if owners
                else f"No table has a column {column}. Choose from the listed columns.\n"
            )
        return request + "Answer the same question again with corrected SQL."

    def _explain(self, question: str, answer: ChatAnswer) -> None:
        """Add the model's words and chart where they pass the checks."""
        outcome = answer.outcome
        answer.chart = next(iter(outcome.charts), None)
        frame = outcome.frame
        if frame.empty or frame.size == 1:
            return  # the computed text already says everything
        show_rows = self._show_all_rows or is_aggregated(answer.sql, "sqlite")
        limit = CLOUD_ROWS if self.provider.is_cloud else LOCAL_ROWS
        request = prompts.report_request(
            question, frame, outcome.analysis, show_rows=show_rows, limit=limit
        )
        self._on_step("explain")
        try:
            report = self.provider.complete(
                prompts.reporter_prompt(prompts.language_of(question)),
                [Message("user", request)],
                prompts.report_schema(frame),
            )
        except ProviderError as error:
            answer.notes.append(f"توضیح مدل دریافت نشد ({error}) و یافته‌های محاسبه‌شده آمده است.")
            return

        text = str(report.get("answer") or "").strip()
        if problem := problem_with(text, question, frame, outcome.analysis):
            answer.notes.append(f"توضیح مدل {problem}؛ یافته‌های محاسبه‌شده جای آن آمده است.")
        else:
            answer.text = text
        chart, problem = model_chart(report, frame)
        if chart:
            answer.chart, answer.chart_from_model = chart, True
        elif problem and answer.chart:
            answer.notes.append(
                "این مدل نمودار مناسبی پیشنهاد نداد؛ نمودار بر اساس نوع داده انتخاب شد."
            )


def model_chart(report: dict, frame: pd.DataFrame) -> tuple[ChartSpec | None, str | None]:
    """The model's chart if it fits the data, otherwise the reason it does not."""
    kind = report.get("chart_type")
    if kind == prompts.NONE:
        return None, None
    optional = {k: v for k in ("y", "series") if (v := report.get(k)) not in (None, prompts.NONE)}
    if kind == "histogram":
        optional = {}
    elif optional.get("series") in (report.get("x"), optional.get("y")):
        optional.pop("series", None)  # a repeated column adds nothing
    try:
        spec = ChartSpec(
            type=kind, x=report.get("x"), title=str(report.get("title") or "")[:120], **optional
        )
    except ValidationError:
        return None, "The chart description is incomplete."
    problems = check_spec(spec, frame)
    return (None, " ".join(problems)) if problems else (spec, None)


def computed_text(outcome: QueryOutcome) -> str:
    """An answer without a model, from the result itself."""
    frame = outcome.frame
    if frame.empty:
        return "هیچ ردیفی با این شرایط پیدا نشد."
    if frame.size == 1:
        value = frame.iat[0, 0]
        if pd.isna(value):
            return "با این شرایط مقداری برای محاسبه وجود ندارد."
        shown = fa_number(float(value)) if is_number(value) else isolate(value)
        return f"{isolate(frame.columns[0])}: {shown}"
    if outcome.analysis.insights:
        top = outcome.analysis.insights[0]
        return f"{top.title}. {top.detail}"
    more = " یا بیشتر" if outcome.result.truncated else ""
    return f"نتیجه {fa_number(len(frame))} ردیف{more} دارد."


def to_dialect(sql: str, dialect: str) -> str:
    """Rewrite PostgreSQL casts (x::text), a habit of many models, for other databases."""
    if "::" not in sql or dialect == "postgres":
        return sql
    try:
        return sqlglot.parse_one(sql, read=dialect).sql(dialect)
    except (SqlglotError, RecursionError):
        return sql  # the gate will explain what is wrong


def label_groups(sql: str, dialect: str) -> str:
    """Show the columns a query groups by; without them nobody can tell the rows apart."""
    try:
        select = sqlglot.parse_one(sql, read=dialect)
    except (SqlglotError, RecursionError):
        return sql
    group = select.args.get("group") if isinstance(select, exp.Select) else None
    if not group:
        return sql
    shown = {c.unalias().sql() for c in select.expressions} | {
        c.alias_or_name for c in select.expressions
    }
    names = {c.unalias().name for c in select.expressions if isinstance(c.unalias(), exp.Column)}
    missing = [
        g
        for g in group.expressions
        if isinstance(g, exp.Column) and g.sql() not in shown and g.name not in names
    ]
    # Positions in ORDER BY would shift if a column were added.
    ordered = select.args.get("order")
    positional = ordered and any(isinstance(o.this, exp.Literal) for o in ordered.expressions)
    if not missing or positional or select.find(exp.Star, bfs=True) in select.expressions:
        return sql
    select.set("expressions", [*(g.copy() for g in missing), *select.expressions])
    return select.sql(dialect)


def _failure_text(error: QueryFailed) -> str:
    if error.timed_out:
        return "اجرای کوئری بیش از حد طول کشید و متوقف شد؛ بازه یا جزئیات را محدود کنید."
    return "دیتابیس نتوانست این کوئری را اجرا کند."
