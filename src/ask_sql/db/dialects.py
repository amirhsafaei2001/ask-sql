"""The few SQL expressions the program writes itself, for each kind of database."""

from .schema import Column

SQLITE_MONTH = {
    "iso_date": "strftime('%Y-%m', {})",
    "iso_datetime": "strftime('%Y-%m', {})",
    "epoch_seconds": "strftime('%Y-%m', {}, 'unixepoch')",
    "epoch_milliseconds": "strftime('%Y-%m', {} / 1000, 'unixepoch')",
    "jalali_date": "substr({}, 1, 7)",
}
POSTGRES_MONTH = {
    "iso_date": "substr({}, 1, 7)",
    "iso_datetime": "substr({}, 1, 7)",
    "epoch_seconds": "to_char(to_timestamp({}), 'YYYY-MM')",
    "epoch_milliseconds": "to_char(to_timestamp({} / 1000.0), 'YYYY-MM')",
    "jalali_date": "substr({}, 1, 7)",
}


class SQLite:
    @staticmethod
    def month(name: str, column: Column) -> str | None:
        """The month as YYYY-MM text, or None when the format is not known."""
        form = SQLITE_MONTH.get(column.format)
        return form and form.format(name)

    @staticmethod
    def days_between(start: str, end: str) -> str:
        return f"(julianday(date({end})) - julianday(date({start})))"

    @staticmethod
    def weekday(name: str) -> str:
        """0 for Sunday to 6 for Saturday, as text."""
        return f"strftime('%w', {name})"

    @staticmethod
    def equals(name: str, literal: str) -> str:
        """1 when equal, 0 when not, NULL for NULL."""
        return f"{name} = {literal}"

    @staticmethod
    def rounded(expression: str, digits: int) -> str:
        return f"round({expression}, {digits})"

    @staticmethod
    def binned(name: str, step: float) -> str:
        return f"CAST({name} / {step} AS INTEGER) * {step}"


class Postgres:
    @staticmethod
    def month(name: str, column: Column) -> str | None:
        if _is_native_time(column):
            return f"to_char({name}, 'YYYY-MM')"
        form = POSTGRES_MONTH.get(column.format)
        return form and form.format(name)

    @staticmethod
    def days_between(start: str, end: str) -> str:
        return f"({end}::date - {start}::date)"

    @staticmethod
    def weekday(name: str) -> str:
        return f"extract(dow FROM {name}::date)::int::text"

    @staticmethod
    def equals(name: str, literal: str) -> str:
        return f"CASE WHEN {name} = {literal} THEN 1.0 WHEN {name} IS NOT NULL THEN 0.0 END"

    @staticmethod
    def rounded(expression: str, digits: int) -> str:
        return f"round(({expression})::numeric, {digits})"

    @staticmethod
    def binned(name: str, step: float) -> str:
        return f"floor({name} / {step}) * {step}"


def _is_native_time(column: Column) -> bool:
    return column.declared_type.lower().startswith(("date", "timestamp"))


DIALECTS = {"sqlite": SQLite, "postgres": Postgres}
