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
from ask_sql.db import Role, Schema
from ask_sql.db.joins import join_path, join_problems
from ask_sql.providers import Message, ModelProvider, ProviderError, UnusableAnswer
from ask_sql.security import QueryFailed, QueryRejected, Reason
from ask_sql.security.aggregation import is_aggregated
from ask_sql.security.validator import validate_select
from ask_sql.services.explorer import Exploration, Explorer, Finding, Target
from ask_sql.services.workspace import QueryOutcome, Workspace
from ask_sql.text import count_of, format_number, isolate, tr

from . import prompts
from .intent import Search, search_kind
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
    Reason.NOT_SELECT: (
        "این ابزار فقط داده را می‌خواند؛ تغییر یا حذف داده ممکن نیست.",
        "This tool only reads data; changing or deleting data is not possible.",
    ),
    Reason.FORBIDDEN_ACTION: (
        "این عملیات مجاز نیست؛ فقط خواندن داده ممکن است.",
        "This operation is not allowed; data can only be read.",
    ),
    Reason.MULTIPLE_STATEMENTS: (
        "در هر بار فقط یک دستور SELECT اجرا می‌شود.",
        "Only one SELECT statement can run at a time.",
    ),
    Reason.FORBIDDEN_DATA: (
        "این پرسش به داده‌ای نیاز دارد که دسترسی به آن بسته است.",
        "This question needs data that access is closed to.",
    ),
    Reason.FORBIDDEN_FUNCTION: (
        "در این SQL تابعی هست که اجازهٔ اجرا ندارد.",
        "This SQL uses a function that is not allowed.",
    ),
    Reason.SYNTAX: (
        "این متن SQL معتبری نیست.",
        "This is not valid SQL.",
    ),
    Reason.EMPTY: (
        "سؤال یا SQL خالی است.",
        "The question or SQL is empty.",
    ),
    Reason.TOO_LONG: (
        "این SQL بیش از حد طولانی است.",
        "This SQL is too long.",
    ),
    Reason.PARAMETERS: (
        "پارامتر در SQL پشتیبانی نمی‌شود.",
        "Parameters in SQL are not supported.",
    ),
}


@dataclass
class ChatAnswer:
    kind: str  # "result", "explored", "message", "refused" or "failed"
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
    findings: tuple[Finding, ...] = ()  # of a search, each with its own query and chart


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
            answer = ChatAnswer("refused", tr(*REFUSALS[Reason.EMPTY]))
        elif self._is_sql(text):
            answer = self.run_sql(text)
        elif search := search_kind(text, self.workspace.schema):
            answer = self._search(search, text)
        elif self.provider is None:
            answer = ChatAnswer(
                "failed",
                tr(
                    "برای پرسش به زبان طبیعی یک مدل انتخاب کنید، یا SQL بنویسید.",
                    "Choose a model to ask in plain language, or write SQL.",
                ),
            )
        else:
            answer = self._ask_model(text)
            answer.model = f"{self.provider.name}/{self.provider.model}"
        answer.seconds = time.monotonic() - started
        return answer

    def close(self) -> None:
        """Release database connections until the next question."""
        self.workspace.close()
        self.owner_workspace.close()

    def explore(self) -> ChatAnswer:
        """The most notable facts in the database. Needs no model."""
        started = time.monotonic()
        answer = _describe(Explorer(self.owner_workspace).overview(), Search.OVERVIEW)
        answer.seconds = time.monotonic() - started
        return answer

    def _search(self, kind: Search, question: str) -> ChatAnswer:
        """Many small queries chosen by code. The model only says what the question is about."""
        explorer = Explorer(self.workspace)
        if kind is Search.OVERVIEW:
            self._on_step("explore")
            return _describe(explorer.overview(), kind)
        if kind is Search.CHANGES:
            self._on_step("explore")
            return _describe(explorer.changes(), kind)
        try:
            if kind is Search.ANOMALIES:
                tables = [t.name for t in self.workspace.schema.tables if t.kind != "view"]
                task = f'If it names no single table, answer "{prompts.NONE}".'
                (table,) = self._choose(question, task, tables, ("table",))
                self._on_step("explore")
                return self._signed(_describe(explorer.anomalies(table), kind))
            target, other = self._choose_target(question, explorer, kind)
        except ProviderError as error:
            return ChatAnswer("failed", str(error), attempts=1)
        if target is None:
            return ChatAnswer(
                "message",
                tr(
                    "نتوانستم تشخیص دهم سؤال دربارهٔ کدام ستون است؛ نام آن را دقیق‌تر بنویسید.",
                    "I could not tell which column the question is about; name it more exactly.",
                ),
            )
        self._on_step("explore")
        if other and other.table == target.table and other.column != target.column:
            found = explorer.relation(target, other)
            return self._signed(_describe(found, kind, target, other))
        return self._signed(_describe(explorer.drivers(target), Search.DRIVERS, target))

    def _choose_target(
        self, question: str, explorer: Explorer, kind: Search
    ) -> tuple[Target | None, Target | None]:
        """What to explain, and for a relation the other column. First columns, then a value:
        small models get lost in one long list."""
        columns: dict[str, list[Target]] = {}
        for item in explorer.targets():
            columns.setdefault(f"{item.table}.{item.column}", []).append(item)
        labels = {
            name if items[0].value is None else f"{name} ({', '.join(map(_value, items))})": items
            for name, items in columns.items()
        }
        if kind is Search.DRIVERS:
            task = "outcome: the column that holds what the question wants to explain."
            (chosen,) = self._choose(question, task, list(labels), ("outcome",))
            first = None
        else:
            task = "first and second: the two columns whose relationship is asked about."
            first, chosen = self._choose(question, task, list(labels), ("first", "second"))
        if chosen is None:
            return None, None
        items = labels[chosen]
        target = items[0]
        if target.value is not None:
            task = "value: the value that means what the question wants to explain."
            values = {_value(item): item for item in items}
            (value,) = self._choose(question, task, list(values), ("value",))
            if value is None:
                return None, None
            target = values[value]
        return target, labels[first][0] if first else None

    def _signed(self, answer: ChatAnswer) -> ChatAnswer:
        if self.provider:
            answer.model = f"{self.provider.name}/{self.provider.model}"
        return answer

    def _choose(
        self, question: str, task: str, options: list[str], names: tuple[str, ...]
    ) -> list[str | None]:
        """Ask the model to pick options. None stands for no answer."""
        if self.provider is None:
            if names == ("table",):
                return [None]
            raise ProviderError(
                tr(
                    "برای این پرسش یک مدل انتخاب کنید تا ستون موردنظر تشخیص داده شود.",
                    "Choose a model for this question, to work out which column it means.",
                )
            )
        self._on_step("choose")
        request = json.dumps({"question": question, "options": options}, ensure_ascii=False)
        reply = self.provider.complete(
            prompts.CHOOSER.format(task=task),
            [Message("user", request)],
            prompts.choice_schema(options, names),
        )
        return [reply.get(n) if reply.get(n) in options else None for n in names]

    def run_sql(self, sql: str) -> ChatAnswer:
        """The user's own SQL. No model sees it or its result."""
        warning = None
        if problems := join_problems(sql, self.owner_workspace.schema):
            warning = tr(
                "پیوند جدول‌ها در این SQL ممکن است ردیف‌ها را تکرار کند؛ جمع‌ها را بررسی کنید.",
                "The joins in this SQL may repeat rows; check the totals.",
            )
        try:
            outcome = self.owner_workspace.query(sql)
        except QueryRejected as error:
            return ChatAnswer("refused", tr(*REFUSALS[error.reason]), sql, detail=str(error))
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

    def _is_sql(self, text: str) -> bool:
        if not SQL_START.match(text):
            return False
        try:
            validate_select(text, self.workspace.schema.dialect, 20_000)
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
                    message
                    or tr(
                        "مدل نتوانست این پرسش را به کوئری تبدیل کند؛ آن را دقیق‌تر بنویسید.",
                        "The model could not turn this question into a query; be more specific.",
                    ),
                    attempts=attempt,
                )
            sql = label_groups(
                to_dialect(sql, self.workspace.schema.dialect), self.workspace.schema
            )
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
                        tr(*REFUSALS[error.reason]) if rejected else _failure_text(error),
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
            answer.warning = tr(
                "پیوند جدول‌ها در این SQL مشکوک است و عددها احتمالاً نادرست‌اند؛ به آن‌ها تکیه نکنید.",
                "The joins in this SQL look wrong and the numbers are probably incorrect; do "
                "not rely on them.",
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
        if match := re.search(
            r"(?:no such column: |column \"?)(?:[^\s\"]+\.)?([^\s\"]+)(?=$|\"? does not exist)",
            error,
        ):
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
        show_rows = self._show_all_rows or is_aggregated(answer.sql, self.workspace.schema.dialect)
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
            answer.notes.append(
                tr(
                    f"توضیح مدل دریافت نشد ({error}) و یافته‌های محاسبه‌شده آمده است.",
                    f"The model gave no explanation ({error}), so the computed findings are shown.",
                )
            )
            return

        text = str(report.get("answer") or "").strip()
        if problem := problem_with(text, question, frame, outcome.analysis):
            answer.notes.append(
                tr(
                    f"توضیح مدل {problem}؛ یافته‌های محاسبه‌شده جای آن آمده است.",
                    f"The model's explanation {problem}, so the computed findings are shown "
                    "instead.",
                )
            )
        else:
            answer.text = text
        chart, problem = model_chart(report, frame)
        if chart:
            answer.chart, answer.chart_from_model = chart, True
        elif problem and answer.chart:
            answer.notes.append(
                tr(
                    "این مدل نمودار مناسبی پیشنهاد نداد؛ نمودار بر اساس نوع داده انتخاب شد.",
                    "The model suggested no suitable chart, so one was chosen by type of data.",
                )
            )


def _describe(
    exploration: Exploration,
    kind: Search,
    target: Target | None = None,
    other: Target | None = None,
) -> ChatAnswer:
    """Say what a search found, and just as clearly what it did not find."""
    findings = exploration.findings
    searched = tr(
        f"{format_number(exploration.queries)} کوئری امن",
        count_of(exploration.queries, "safe query", "safe queries"),
    )
    if kind is Search.DRIVERS:
        weak = [
            isolate(name)
            for name in exploration.tested
            if name not in {f.insight.facts["factor"] for f in findings}
        ]
        if findings:
            count = "یک عامل" if len(findings) == 1 else f"{format_number(len(findings))} عامل"
            text = tr(
                f"از میان {format_number(len(exploration.tested))} عامل بررسی‌شده، {count} با "
                f"{isolate(target.name)} ارتباط روشن دارد.",
                f"Of {count_of(len(exploration.tested), 'factor')} tested, {len(findings)} "
                f"clearly {'goes' if len(findings) == 1 else 'go'} with {isolate(target.name)}.",
            )
        else:
            text = tr(
                f"هیچ عاملی ارتباط روشنی با {isolate(target.name)} نداشت.",
                f"No factor clearly goes with {isolate(target.name)}.",
            )
        if weak:
            text += tr(
                f" این‌ها اثر محسوسی نداشتند: {'، '.join(weak[:8])}.",
                f" These had no noticeable effect: {', '.join(weak[:8])}.",
            )
    elif kind is Search.RELATION:
        pair = tr(
            f"{isolate(other.name)} و {isolate(target.name)}",
            f"{isolate(other.name)} and {isolate(target.name)}",
        )
        text = (
            tr(f"بین {pair} ارتباط روشنی هست.", f"There is a clear link between {pair}.")
            if findings
            else tr(
                f"بین {pair} ارتباط روشنی دیده نشد.", f"No clear link between {pair} was found."
            )
        )
    elif findings:
        text = tr(
            f"با {searched}، {format_number(len(findings))} یافتهٔ مهم پیدا شد.",
            f"{searched} turned up {count_of(len(findings), 'notable finding')}.",
        )
    else:
        text = tr(
            f"با {searched} الگوی روشنی پیدا نشد؛ این داده‌ها تغییر ناگهانی یا رابطهٔ قوی ندارند.",
            f"{searched} found no clear pattern: this data has no sudden change or strong link.",
        )
    notes = []
    if not exploration.complete:
        notes.append(
            tr(
                "جست‌وجو به‌دلیل سقف زمان یا تعداد کوئری کامل نشد.",
                "Because of the time or query limit, not all of the data was searched.",
            )
        )
    return ChatAnswer("explored", text, findings=findings, notes=notes)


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
        return tr("هیچ ردیفی با این شرایط پیدا نشد.", "No rows match these conditions.")
    if frame.size == 1:
        value = frame.iat[0, 0]
        if pd.isna(value):
            return tr(
                "با این شرایط مقداری برای محاسبه وجود ندارد.",
                "There is no value to calculate under these conditions.",
            )
        shown = format_number(float(value)) if is_number(value) else isolate(value)
        return f"{isolate(frame.columns[0])}: {shown}"
    if outcome.analysis.insights:
        top = outcome.analysis.insights[0]
        return f"{top.title}. {top.detail}"
    cut = outcome.result.truncated
    return tr(
        f"نتیجه {format_number(len(frame))} ردیف{' یا بیشتر' if cut else ''} دارد.",
        f"The result has {count_of(len(frame), 'row')}{' or more' if cut else ''}.",
    )


def to_dialect(sql: str, dialect: str) -> str:
    """Rewrite PostgreSQL casts (x::text), a habit of many models, for other databases."""
    if "::" not in sql or dialect == "postgres":
        return sql
    try:
        return sqlglot.parse_one(sql, read=dialect).sql(dialect)
    except (SqlglotError, RecursionError):
        return sql  # the gate will explain what is wrong


def _value(target: Target) -> str:
    return str(target.value)


def label_groups(sql: str, schema: Schema) -> str:
    """Show what each row of a grouped result is about.

    Adds grouping columns the query left out, and the name that belongs to a grouped key:
    "clinic 3" means little without its name.
    """
    try:
        select = sqlglot.parse_one(sql, read=schema.dialect)
    except (SqlglotError, RecursionError):
        return sql
    group = select.args.get("group") if isinstance(select, exp.Select) else None
    ordered = select.args.get("order") if group else None
    positional = ordered and any(isinstance(o.this, exp.Literal) for o in ordered.expressions)
    # Positions would shift, and * already shows everything.
    if not group or positional or any(isinstance(c, exp.Star) for c in select.expressions):
        return sql
    shown = {c.unalias().sql() for c in select.expressions}
    shown |= {c.alias_or_name for c in select.expressions}
    shown |= {c.unalias().name for c in select.expressions if isinstance(c.unalias(), exp.Column)}
    keys = [g for g in group.expressions if isinstance(g, exp.Column)]
    added = [k for k in keys if k.sql() not in shown and k.name not in shown]
    names = [name for key in keys if (name := _name_of(key, select, schema))]
    names = [n for n in names if n.sql() not in shown and n.sql() not in {k.sql() for k in keys}]
    if not added and not names:
        return sql
    select.set("expressions", [*(c.copy() for c in (*names, *added)), *select.expressions])
    group.set("expressions", [*group.expressions, *(n.copy() for n in names)])
    return select.sql(schema.dialect)


def _name_of(key: exp.Column, select: exp.Select, schema: Schema) -> exp.Column | None:
    """The label column of the table whose primary key this is."""
    source = select.args.get("from_") or select.args.get("from")
    joined = [source.this, *(j.this for j in select.args.get("joins") or ())] if source else []
    tables = {t.name.lower(): t for t in schema.tables}
    for item in joined:
        if not isinstance(item, exp.Table) or item.alias_or_name.lower() != key.table.lower():
            continue
        table = tables.get(item.name.lower())
        if table is None or [k.lower() for k in table.primary_key] != [key.name.lower()]:
            return None
        label = next((c for c in table.columns if c.role is Role.LABEL and not c.sensitive), None)
        return label and exp.column(label.name, table=key.table, quoted=True)
    return None


def _failure_text(error: QueryFailed) -> str:
    if error.timed_out:
        return tr(
            "اجرای کوئری بیش از حد طول کشید و متوقف شد؛ بازه یا جزئیات را محدود کنید.",
            "The query took too long and was stopped; narrow the range or the detail.",
        )
    return tr("دیتابیس نتوانست این کوئری را اجرا کند.", "The database could not run this query.")
