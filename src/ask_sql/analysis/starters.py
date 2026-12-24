"""First questions for any database, built from its schema. No model needed."""

from dataclasses import dataclass

from ask_sql.db.schema import Role, Schema, Table
from ask_sql.db.sqlite import quote
from ask_sql.text import isolate, tr

MONTH_OF = {
    "iso_date": "strftime('%Y-%m', {})",
    "iso_datetime": "strftime('%Y-%m', {})",
    "epoch_seconds": "strftime('%Y-%m', {}, 'unixepoch')",
    "epoch_milliseconds": "strftime('%Y-%m', {} / 1000, 'unixepoch')",
    "jalali_date": "substr({}, 1, 7)",
}
MIN_ROWS = 20


@dataclass(frozen=True)
class Starter:
    question: str
    sql: str


def starter_questions(schema: Schema, limit: int = 6) -> list[Starter]:
    """Trends, breakdowns and averages for the largest tables, one of each per table."""
    tables = sorted(
        (t for t in schema.tables if t.kind == "table" and (t.row_count or 0) >= MIN_ROWS),
        key=lambda t: -t.row_count,
    )
    by_kind = zip(*(_for_table(t) for t in tables), strict=True)
    # All trends first, then breakdowns, then averages.
    return [s for group in by_kind for s in group if s][:limit]


def _for_table(table: Table) -> tuple[Starter | None, Starter | None, Starter | None]:
    usable = [c for c in table.columns if not c.sensitive]
    time = next((c for c in usable if c.role is Role.TIME and c.format in MONTH_OF), None)
    groups = [c for c in usable if c.role is Role.CATEGORY and c.profile.distinct > 1]
    measure = next(
        (c for c in usable if c.role is Role.MEASURE and not c.format and c.profile.distinct > 1),
        None,
    )
    source, name = quote(table.name), isolate(table.name)
    trend = breakdown = average = None
    if time:
        month = MONTH_OF[time.format].format(quote(time.name))
        trend = Starter(
            tr(
                f"تعداد ردیف‌های {name} در طول زمان چه تغییری کرده است؟",
                f"How has the number of rows in {name} changed over time?",
            ),
            f'SELECT {month} AS "{tr("ماه", "Month")}", count(*) AS "{tr("تعداد", "Count")}"\n'
            f"FROM {source}\nWHERE {quote(time.name)} IS NOT NULL\nGROUP BY 1\nORDER BY 1",
        )
    if groups:
        group = quote(groups[0].name)
        breakdown = Starter(
            tr(
                f"ردیف‌های {name} بر حسب {isolate(groups[0].name)} چطور تقسیم شده‌اند؟",
                f"How do the rows in {name} split by {isolate(groups[0].name)}?",
            ),
            f'SELECT {group}, count(*) AS "{tr("تعداد", "Count")}"\n'
            f"FROM {source}\nGROUP BY 1\nORDER BY 2 DESC",
        )
        if measure:
            average = Starter(
                tr(
                    f"میانگین {isolate(measure.name)} در هر {isolate(groups[0].name)} چقدر است؟",
                    f"What is the average {isolate(measure.name)} for each "
                    f"{isolate(groups[0].name)}?",
                ),
                f"SELECT {group}, avg({quote(measure.name)}) AS "
                f'"{tr("میانگین", "Average")} {_plain(measure.name)}"\n'
                f"FROM {source}\nGROUP BY 1\nORDER BY 2 DESC",
            )
    return trend, breakdown, average


def _plain(name: str) -> str:
    return name.replace('"', "")
