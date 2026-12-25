"""Look for noteworthy facts with many small queries, without a model.

The schema decides what to ask: counts over time for each group, and which factors go with
an outcome. Every query passes the workspace's gate. Statistics decide what is reported.
"""

import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import permutations

from ask_sql.analysis import Insight
from ask_sql.charts import ChartSpec, ChartType
from ask_sql.db import Column, Role, Schema, Table
from ask_sql.db.dialects import DIALECTS
from ask_sql.db.sqlite import quote
from ask_sql.security import QueryFailed, QueryRejected
from ask_sql.text import format_number, format_percent, isolate, tr

from .workspace import QueryOutcome, Workspace

MIN_ROWS = 200
MIN_GROUP = 30
MAX_GROUPS = 20
PER_KIND = {"anomaly": 3, "driver": 3, "season": 1, "trend": 1}
MAX_QUERIES = 150
SECONDS = 40
MIN_EFFECT = 0.01  # share of variance explained
TOO_PERFECT = 0.9  # such a factor defines the outcome rather than influencing it
DATES = {"iso_date", "iso_datetime"}
DAYS = (
    *(("یکشنبه", "Sunday"), ("دوشنبه", "Monday"), ("سه‌شنبه", "Tuesday")),
    *(("چهارشنبه", "Wednesday"), ("پنجشنبه", "Thursday"), ("جمعه", "Friday")),
    ("شنبه", "Saturday"),
)
CAUSE = (
    "این یک ارتباط آماری است و به‌تنهایی علت را ثابت نمی‌کند.",
    "This is a statistical link; on its own it does not prove a cause.",
)


@dataclass(frozen=True)
class Target:
    """An outcome to explain: the average of a measure, or the share of one category value."""

    table: str
    column: str
    value: str | None = None

    @property
    def name(self) -> str:
        return f"{self.table}.{self.column}" + (f" = {self.value}" if self.value else "")


@dataclass(frozen=True)
class Finding:
    insight: Insight
    outcome: QueryOutcome
    chart: ChartSpec | None


@dataclass(frozen=True)
class Exploration:
    findings: tuple[Finding, ...]
    queries: int
    tested: tuple[str, ...] = ()  # factors examined for one target
    complete: bool = True  # False when a limit stopped the search


@dataclass(frozen=True)
class Factor:
    label: str
    expression: str
    joins: tuple[str, ...] = ()
    numeric: bool = False
    is_name: bool = False
    is_weekday: bool = False


class _Stop(Exception):
    pass


class Explorer:
    def __init__(self, workspace: Workspace, on_query: Callable[[int], None] = lambda n: None):
        self._workspace = workspace
        self._schema: Schema = workspace.schema
        self._sql = DIALECTS[self._schema.dialect]
        self._on_query = on_query
        self._queries = 0
        self._deadline = time.monotonic() + SECONDS

    # What a caller may ask for

    def overview(self, table: str | None = None) -> Exploration:
        """The most notable facts in the database, or around one table."""
        found: list[Finding] = []
        complete = not self._schema.unread
        tables = [t for t in self._tables() if table in (None, t.name)]
        try:
            for item in tables:
                found += self._over_time(item)
            for item in tables:
                for target in self._targets(item):
                    drivers, _ = self._drivers(target, own_only=True)
                    # A share of zero in some group usually follows from the rules of the data.
                    found += [d for d in drivers if d.insight.facts["lowest"] > 0][:1]
        except _Stop:
            complete = False
        return Exploration(_best(found), self._queries, complete=complete)

    def anomalies(self, table: str | None = None) -> Exploration:
        """Sudden changes over time only."""
        return self.changes(table, kinds=("anomaly",))

    def changes(
        self, table: str | None = None, kinds: tuple[str, ...] = ("anomaly", "season", "trend")
    ) -> Exploration:
        """How the data moves over time: trends, seasons and sudden changes."""
        found: list[Finding] = []
        complete = not self._schema.unread
        try:
            for item in self._tables():
                if table in (None, item.name):
                    found += [f for f in self._over_time(item) if f.insight.kind in kinds]
        except _Stop:
            complete = False
        return Exploration(_best(found), self._queries, complete=complete)

    def drivers(self, target: Target, limit: int = 3) -> Exploration:
        """Factors that go with the target, strongest first."""
        try:
            found, tested = self._drivers(target, own_only=False)
        except _Stop:
            return Exploration((), self._queries, complete=False)
        return Exploration(tuple(found[:limit]), self._queries, tuple(tested))

    def relation(self, target: Target, other: Target) -> Exploration:
        """How the target changes with one other column of the same table."""
        try:
            found, tested = self._drivers(target, own_only=True, only=other.column)
        except _Stop:
            return Exploration((), self._queries, complete=False)
        return Exploration(tuple(found[:1]), self._queries, tuple(tested))

    def targets(self) -> list[Target]:
        """Everything `drivers` can explain."""
        found = []
        for table in self._tables():
            for column in table.columns:
                if column.sensitive or not column.profile:
                    continue
                if _is_measure(column):
                    found.append(Target(table.name, column.name))
                elif column.role is Role.CATEGORY and 2 <= column.profile.distinct <= 10:
                    found += [Target(table.name, column.name, v) for v in column.profile.values]
        return found

    # Counts and averages over time

    def _over_time(self, table: Table) -> Iterator[Finding]:
        clock = self._clock(table)
        if clock is None:
            return
        month, joins, when = clock
        count = tr(f"تعداد {table.name}", f"Number of {table.name}")
        yield from self._monthly(table, month, joins, when, "count(*)", count, None)
        groups = [f for f in self._factors(table) if not f.numeric and not f.is_weekday]
        # Names first: "clinic X" says more than the city it happens to be alone in.
        groups.sort(key=lambda f: not f.is_name)
        for factor in groups[:8]:
            yield from self._monthly(table, month, joins, when, "count(*)", count, factor)
        for column in table.columns:
            if _is_measure(column) and not column.sensitive:
                value = f"avg(t.{quote(column.name)})"
                name = tr(f"میانگین {column.name}", f"Average {column.name}")
                yield from self._monthly(table, month, joins, when, value, name, None)

    def _monthly(self, table, month, joins, when, value, name, factor) -> list[Finding]:
        group = f", {factor.expression} AS {quote(factor.label)}" if factor else ""
        joined = dict.fromkeys([*joins, *(factor.joins if factor else ())])
        sql = "\n".join(
            [
                f'SELECT {month} AS "{tr("ماه", "Month")}"{group}, {value} AS {quote(name)}',
                f"FROM {quote(table.name)} AS t",
                *joined,
                f"WHERE {when} IS NOT NULL",
                f"GROUP BY {'1, 2' if factor else '1'}",
                f"ORDER BY {'1, 2' if factor else '1'}",
            ]
        )
        outcome = self._run(sql)
        if outcome is None or len(outcome.frame) < 8:
            return []
        series = factor.label if factor else None
        chart = next((c for c in outcome.charts if c.series == series), None)
        keep = ("anomaly", "season", "trend")
        return [
            Finding(insight, outcome, chart)
            for insight in outcome.analysis.insights
            if insight.kind in keep
            and (insight.kind != "anomaly" or _is_solid(insight, outcome, value == "count(*)"))
        ]

    def _clock(self, table: Table) -> tuple[str, list[str], str] | None:
        """(month expression, joins, time column): the table's own time, or its parent's."""
        for alias, owner, joins in self._family(table, depth=1):
            times = [
                c
                for c in owner.columns
                if c.role is Role.TIME and self._sql.month("", c) and not c.sensitive and c.profile
            ]
            if times:
                # The event itself: always filled in, and later than bookings or orders for it.
                column = max(times, key=lambda c: (c.profile.non_null, str(c.profile.minimum)))
                name = f"{alias}.{quote(column.name)}"
                return self._sql.month(name, column), joins, name
        return None

    # Factors that go with an outcome

    def _targets(self, table: Table) -> list[Target]:
        found = []
        for target in self.targets():
            if target.table != table.name:
                continue
            if target.value is None:
                found.append(target)
                continue
            column = table.column(target.column)
            if column.profile.distinct <= 6:
                name = f"t.{quote(target.column)}"
                share = self._run(
                    f"SELECT avg({self._sql.equals(name, _literal(target.value))}) AS share "
                    f"FROM {quote(table.name)} AS t"
                )
                # A minority outcome is the interesting side.
                if share and 0.02 <= (share.result.rows[0][0] or 0) <= 0.4:
                    found.append(target)
        return found

    def _drivers(
        self, target: Target, *, own_only: bool, only: str | None = None
    ) -> tuple[list[Finding], list[str]]:
        table = self._schema.table(target.table)
        column = f"t.{quote(target.column)}"
        outcome = self._outcome(target)
        factors = [
            f
            for f in self._factors(table)
            if f.expression != column and not (own_only and f.joins) and only in (None, f.label)
        ]
        scored = []
        tested = []
        for factor in factors:
            measured = self._effect(table, outcome, factor)
            if measured is None:
                continue
            tested.append(factor.label)
            effect, chance, grouping, step = measured
            clear = chance * len(factors) < 0.001 and MIN_EFFECT <= effect < TOO_PERFECT
            if clear:
                scored.append((effect, factor, grouping, step))
        scored.sort(key=lambda item: -item[0])
        found = []
        for effect, factor, grouping, step in scored:
            finding = self._explain(table, target, factor, grouping, step, effect)
            if finding:
                found.append(finding)
        return found, tested

    def _effect(self, table, outcome, factor) -> tuple[float, float, str, float] | None:
        """(share of variance explained, probability of chance, grouping expression, bin size)."""
        grouping, step = factor.expression, 0
        source = "\n".join([f"FROM {quote(table.name)} AS t", *factor.joins])
        if factor.numeric:
            spread = self._run(
                f"SELECT min({factor.expression}) AS low, max({factor.expression}) AS high, "
                f"count(DISTINCT {factor.expression}) AS n\n{source}\nWHERE {outcome} IS NOT NULL"
            )
            low, high, distinct = spread.result.rows[0] if spread else (None, None, 0)
            if low is None or distinct < 3:
                return None
            if distinct > 12:
                step = _round_step((high - low) / 10)
                grouping = self._sql.binned(factor.expression, step)
        groups = self._run(
            f"SELECT {grouping} AS g, count(*) AS n, avg({outcome}) AS m, "
            f"avg(1.0 * {outcome} * {outcome}) AS s\n{source}\n"
            f"WHERE {factor.expression} IS NOT NULL AND {outcome} IS NOT NULL\nGROUP BY 1"
        )
        if groups is None:
            return None
        rows = [r for r in groups.result.rows if r[1] >= MIN_GROUP]
        if len(rows) < 2:
            return None
        if len({round(m, 9) for _, _, m, _ in rows}) == 1 and all(
            abs(s - m * m) < 1e-9 for _, _, m, s in rows
        ):
            return None  # the factor is only recorded for one outcome, so it cannot be tested
        effect, chance = explained_variance([(n, m, s) for _, n, m, s in rows])
        return effect, chance, grouping, step

    def _explain(self, table, target, factor, grouping, step, effect) -> Finding | None:
        outcome = self._outcome(target)
        share = target.value is not None
        average = tr(f"میانگین {target.column}", f"Average {target.column}")
        name = tr(f"سهم {target.value} (٪)", f"Share of {target.value} (%)") if share else average
        rounded = self._sql.rounded
        value = rounded(f"100.0 * avg({outcome})", 1) if share else rounded(f"avg({outcome})", 2)
        sql = "\n".join(
            [
                f"SELECT {grouping} AS {quote(factor.label)}, {value} AS {quote(name)}, "
                f'count(*) AS "{tr("تعداد", "Count")}"',
                f"FROM {quote(table.name)} AS t",
                *factor.joins,
                f"WHERE {factor.expression} IS NOT NULL AND {outcome} IS NOT NULL",
                "GROUP BY 1",
                f"HAVING count(*) >= {MIN_GROUP}",
                "ORDER BY 1" if factor.numeric else "ORDER BY 2 DESC",
            ]
        )
        result = self._run(sql)
        if result is None or len(result.result.rows) < 2:
            return None
        rows = result.result.rows
        if factor.numeric:
            first, last = rows[0], rows[-1]
        else:
            first, last = max(rows, key=_second), min(rows, key=_second)
        a, b = first[1], last[1]
        if max(a, b) <= 0 or abs(a - b) < 0.1 * max(abs(a), abs(b)):
            return None  # real but too small to matter
        unit = tr("٪", "%") if share else ""
        subject = (
            tr(f"سهم {isolate(target.value)}", f"Share of {isolate(target.value)}")
            if share
            else tr(f"میانگین {isolate(target.column)}", f"Average {isolate(target.column)}")
        )
        shown = [isolate(_group_name(row[0], step)) for row in (first, last)]
        insight = Insight(
            "driver",
            min(0.95, 0.55 + math.sqrt(effect)),
            tr(
                f"{subject} با {isolate(factor.label)} تغییر می‌کند",
                f"{subject} changes with {isolate(factor.label)}",
            ),
            tr(
                f"از {format_number(a)}{unit} در {shown[0]} تا {format_number(b)}{unit} "
                f"در {shown[1]}. این عامل {format_percent(effect)} از تفاوت‌ها را توضیح می‌دهد.",
                f"From {format_number(a)}{unit} at {shown[0]} to {format_number(b)}{unit} "
                f"at {shown[1]}. This factor explains {format_percent(effect)} of the variation.",
            ),
            {"target": target.name, "factor": factor.label, "effect": effect, "lowest": min(a, b)},
            tr(*CAUSE),
        )
        kind = ChartType.LINE if factor.numeric else ChartType.BAR
        title = tr(f"{name} بر حسب {factor.label}", f"{name} by {factor.label}")[:120]
        chart = ChartSpec(type=kind, x=factor.label, y=name, title=title)
        return Finding(insight, result, chart)

    def _outcome(self, target: Target) -> str:
        column = f"t.{quote(target.column)}"
        if target.value is None:
            return column
        return f"({self._sql.equals(column, _literal(target.value))})"

    def _factors(self, table: Table) -> list[Factor]:
        """Columns of the table and its parents, plus weekday and time between two dates."""
        found = []
        for alias, owner, joins in self._family(table, depth=2):
            for column in owner.columns:
                if column.sensitive or not column.profile:
                    continue
                name = f"{alias}.{quote(column.name)}"
                label = column.name if alias == "t" else f"{owner.name}.{column.name}"
                groups = column.role in (Role.CATEGORY, Role.LABEL, Role.BOOLEAN)
                if groups and 2 <= column.profile.distinct <= MAX_GROUPS:
                    is_name = column.role is Role.LABEL
                    found.append(Factor(label, name, tuple(joins), is_name=is_name))
                elif _is_measure(column):
                    found.append(Factor(label, name, tuple(joins), numeric=True))
        dates = [
            c
            for c in table.columns
            if c.role is Role.TIME and c.format in DATES and not c.sensitive and c.profile
        ]
        for start, end in permutations(dates, 2):
            if (start.profile.minimum, start.name) < (end.profile.minimum, end.name):
                days = self._sql.days_between(f"t.{quote(start.name)}", f"t.{quote(end.name)}")
                label = tr(
                    f"روز بین {start.name} و {end.name}",
                    f"days from {start.name} to {end.name}",
                )
                found.append(Factor(label, days, numeric=True))
        for column in dates[:1]:
            cases = " ".join(f"WHEN '{n}' THEN '{tr(*day)}'" for n, day in enumerate(DAYS))
            weekday = f"CASE {self._sql.weekday(f't.{quote(column.name)}')} {cases} END"
            found.append(Factor(tr("روز هفته", "weekday"), weekday, is_weekday=True))
        return found

    def _family(self, table: Table, depth: int) -> list[tuple[str, Table, list[str]]]:
        """The table and the parents its foreign keys lead to: (alias, table, joins)."""
        family = [("t", table, [])]
        level = list(family)
        for _ in range(depth):
            following = []
            for alias, owner, joins in level:
                for link in self._schema.relationships:
                    if link.table != owner.name or len(link.columns) != 1:
                        continue
                    if link.ref_table == table.name:
                        continue
                    new = f"p{len(family) + len(following)}"
                    key = f"{new}.{quote(link.ref_columns[0])}"
                    join = (
                        f"JOIN {quote(link.ref_table)} AS {new} "
                        f"ON {key} = {alias}.{quote(link.columns[0])}"
                    )
                    following.append((new, self._schema.table(link.ref_table), [*joins, join]))
            family += following
            level = following
        return family

    def _tables(self) -> list[Table]:
        large = [
            t for t in self._schema.tables if t.kind != "view" and (t.row_count or 0) >= MIN_ROWS
        ]
        return sorted(large, key=lambda t: t.row_count, reverse=True)

    def _run(self, sql: str) -> QueryOutcome | None:
        if self._queries >= MAX_QUERIES or time.monotonic() > self._deadline:
            raise _Stop
        self._queries += 1
        self._on_query(self._queries)
        try:
            return self._workspace.query(sql)
        except (QueryRejected, QueryFailed):
            return None  # one impossible question does not end the search


def _is_solid(insight: Insight, outcome: QueryOutcome, is_count: bool) -> bool:
    """Leave out two common false alarms: the edges of the data, and noise in small counts."""
    facts = insight.facts
    periods = sorted(outcome.frame.iloc[:, 0].dropna().unique())
    edge = max(2, round(0.15 * len(periods)))
    if facts["time"] in periods[:edge] or facts["time"] in periods[-1:]:
        return False
    if is_count:
        # Random counts vary by about the square root of their size.
        return abs(facts["value"] - facts["expected"]) >= 4 * math.sqrt(max(facts["expected"], 1))
    return True


def explained_variance(groups: list[tuple[int, float, float]]) -> tuple[float, float]:
    """From (count, mean, mean of squares) per group: adjusted eta squared and its p-value."""
    total = sum(n for n, _, _ in groups)
    k = len(groups)
    mean = sum(n * m for n, m, _ in groups) / total
    between = sum(n * (m - mean) ** 2 for n, m, _ in groups)
    overall = sum(n * s for n, _, s in groups) - total * mean**2
    if overall <= 1e-12 or total <= k:
        return 0.0, 1.0
    within = max(overall - between, 1e-12)
    adjusted = 1 - (within / (total - k)) / (overall / (total - 1))
    # For large samples (k - 1) * F follows chi-squared; Wilson-Hilferty makes it normal.
    chi = between / (within / (total - k))
    spread = 2 / (9 * (k - 1))
    z = ((chi / (k - 1)) ** (1 / 3) - (1 - spread)) / math.sqrt(spread)
    return max(0.0, adjusted), 0.5 * math.erfc(z / math.sqrt(2))


def _best(found: list[Finding]) -> tuple[Finding, ...]:
    """Highest scores first, each fact once, and not too many of one kind."""
    kept: list[Finding] = []
    seen: set = set()
    for finding in sorted(found, key=lambda f: -f.insight.score):
        kind, facts = finding.insight.kind, finding.insight.facts
        if kind == "driver":
            # The same pair seen from both sides is one fact.
            table = facts["target"].split(".")[0]
            marks = {(kind, frozenset({facts["target"], f"{table}.{facts['factor']}"}))}
        else:
            # One event shows up in several tables and in several groupings.
            moment = str(facts.get("time") or facts.get("peak_months") or facts.get("column"))
            marks = {(kind, moment, "series", str(facts.get("series")))}
            if kind == "anomaly":
                drop = facts["value"] < facts["expected"]
                marks.add((kind, moment, "direction", str(drop)))
        if marks & seen or sum(k.insight.kind == kind for k in kept) >= PER_KIND[kind]:
            continue
        seen |= marks
        kept.append(finding)
    return tuple(kept)


def _is_measure(column: Column) -> bool:
    return (
        column.role is Role.MEASURE
        and column.format is None
        and column.profile is not None
        and column.profile.distinct > 2
    )


def _group_name(value: object, step: float) -> str:
    if not isinstance(value, int | float):
        return str(value)
    if not step:
        return format_number(value)
    return f"{format_number(value)} {tr('تا', 'to')} {format_number(value + step)}"


def _literal(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'" if isinstance(value, str) else str(value)


def _round_step(raw: float) -> float | int:
    size = 10 ** math.floor(math.log10(raw))
    step = next(s * size for s in (1, 2, 5, 10) if s * size >= raw)
    return int(step) if step >= 1 else step


def _second(row: tuple) -> float:
    return row[1]
