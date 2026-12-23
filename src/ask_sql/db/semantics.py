"""Rules that infer what columns mean and how tables relate.

Pure functions over names, declared types and profiles: no database access, no model.
"""

import re
from collections.abc import Iterable
from dataclasses import replace

from .schema import Column, Relationship, Role, Table

MAX_CATEGORIES = 50
MATCH_SHARE = 0.95  # share of examples that must fit a format

ID_WORDS = {"id", "no", "code", "uuid", "guid", "key", "isbn", "sku", "barcode", "کد", "شناسه"}
NAME_WORDS = {"name", "نام"}
LABEL_WORDS = NAME_WORDS | {"title", "label", "عنوان"}
TIME_WORDS = {"at", "ts", "date", "time", "timestamp", "on", "created", "updated", "تاریخ", "زمان"}
YEAR_WORDS = {"year", "سال"}
PERSON_WORDS = {
    *("person", "patient", "customer", "user", "member", "employee", "student", "doctor"),
    *("contact", "client", "staff", "teacher", "بیمار", "مشتری", "کاربر", "کارمند", "عضو"),
}
SENSITIVE_WORDS = {
    *(
        "phone",
        "mobile",
        "tel",
        "telephone",
        "fax",
        "email",
        "mail",
        "ip",
        "address",
        "postal",
        "zip",
    ),
    *("password", "passwd", "pwd", "secret", "token", "salt", "ssn", "passport", "iban"),
    *("birth", "birthday", "birthdate", "dob", "surname", "firstname", "lastname", "fullname"),
    *("تلفن", "موبایل", "ایمیل", "آدرس", "نشانی", "رمز", "شبا", "تولد"),
}
SENSITIVE_PAIRS = {
    *(("full", "name"), ("first", "name"), ("last", "name"), ("national", "id")),
    *(("national", "code"), ("melli", "code"), ("card", "number"), ("account", "number")),
    *(("api", "key"), ("کد", "ملی"), ("نام", "خانوادگی"), ("شماره", "کارت"), ("شماره", "حساب")),
}

ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ISO_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?")
SLASH_DATE = re.compile(r"\d{4}/\d{1,2}/\d{1,2}")
JALALI_DATE = re.compile(r"1[34]\d{2}[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])")
NUMBER = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MOBILE = re.compile(r"(\+98|0098|0)9\d{9}")


def words(name: str) -> list[str]:
    """Split snake_case, kebab-case, spaced and CamelCase names into lowercase words."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return [w.lower() for w in re.split(r"[\W_]+", spaced) if w]


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _entity(parts: list[str]) -> str:
    return "".join([*parts[:-1], singular(parts[-1])]) if parts else ""


def candidate_links(
    tables: Iterable[Table], declared: Iterable[Relationship]
) -> list[Relationship]:
    """Guess undeclared single-column foreign keys from names. Values must confirm them."""
    linked = {(link.table, name) for link in declared for name in link.columns}
    tables = list(tables)
    parents = [t for t in tables if t.kind == "table" and len(t.primary_key) == 1]
    found = []
    for table in tables:
        if table.kind != "table":
            continue
        for column in table.columns:
            parts = words(column.name)
            if (table.name, column.name) in linked or len(parts) < 2 or parts[-1] not in ID_WORDS:
                continue
            stem, full = _entity(parts[:-1]), "".join(parts)
            is_own_key = table.primary_key == (column.name,)
            matches = []
            for parent in parents:
                entity = _entity(words(parent.name))
                key_words = words(parent.primary_key[0])
                key = "".join(key_words)
                by_table = entity and (
                    stem == entity or (len(entity) > 2 and stem.endswith(entity))
                )
                # e.g. dept_no and manager_emp_no, for keys that name their own entity
                by_key = len(key_words) > 1 and full.endswith(key)
                own = parent is table and (is_own_key or stem == entity)
                if (by_table or by_key) and not own:
                    matches.append((stem == entity, full == key, len(entity), parent))
            if matches:
                best = max(matches, key=lambda match: match[:3])[-1]
                found.append(Relationship(table.name, (column.name,), best.name, best.primary_key))
    return found


def interpret(table: Table, links: Iterable[Relationship]) -> Table:
    """Return the table with roles, formats, sensitivity and kind filled in."""
    foreign = {name for link in links if link.table == table.name for name in link.columns}
    key = table.primary_key
    columns = tuple(
        _interpret_column(column, table, is_key=column.name in foreign or key == (column.name,))
        for column in table.columns
    )
    is_bridge = table.kind == "table" and len(key) > 1 and set(key) <= foreign
    return replace(table, columns=columns, kind="bridge" if is_bridge else table.kind)


def _interpret_column(column: Column, table: Table, *, is_key: bool) -> Column:
    parts = words(column.name)
    if is_key:
        role, fmt = Role.IDENTIFIER, None
    else:
        role, fmt = _role(column, parts)
    return replace(
        column, role=role, format=fmt, sensitive=_is_sensitive(column, parts, table, role)
    )


def _share(examples: tuple, pattern: re.Pattern) -> float:
    if not examples:
        return 0.0
    hits = sum(isinstance(v, str) and pattern.fullmatch(v.strip()) is not None for v in examples)
    return hits / len(examples)


def _role(column: Column, parts: list[str]) -> tuple[Role, str | None]:
    profile = column.profile
    declared = column.declared_type.upper()
    if profile is None or profile.non_null == 0:
        return _role_without_values(parts, declared), None

    examples = profile.examples
    if not examples:  # only binary data
        return Role.UNKNOWN, None
    if fmt := _time_format(examples, parts, declared):
        return Role.TIME, fmt
    if parts and parts[-1] in ID_WORDS:
        return Role.IDENTIFIER, None

    if all(isinstance(v, int | float) for v in examples):
        # A constant 0 or 1 may just be a quantity, so it needs a hint from the name or type.
        hinted = "BOOL" in declared or parts[:1] in (["is"], ["has"])
        if set(profile.values) == {0, 1} or (hinted and set(profile.values) in ({0}, {1})):
            return Role.BOOLEAN, None
        return Role.MEASURE, None
    if _share(examples, NUMBER) >= MATCH_SHARE:
        return Role.MEASURE, "numeric_text"  # must be CAST before arithmetic

    longest = max((len(v) for v in examples if isinstance(v, str)), default=0)
    few = profile.distinct <= MAX_CATEGORIES and longest <= 60
    ends = {*parts[:1], *parts[-1:]}
    if ends & LABEL_WORDS:
        # Names may repeat, but a heavily repeated title (job_title) is a category.
        if ends & NAME_WORDS or not few or profile.distinct * 2 > profile.non_null:
            return Role.LABEL, None
    if few and profile.distinct < profile.non_null:
        return Role.CATEGORY, None
    return Role.TEXT, None


def _role_without_values(parts: list[str], declared: str) -> Role:
    last = parts[-1] if parts else ""
    if last in ID_WORDS:
        return Role.IDENTIFIER
    if "DATE" in declared or "TIME" in declared or last in TIME_WORDS | YEAR_WORDS:
        return Role.TIME
    if "BOOL" in declared:
        return Role.BOOLEAN
    if last in LABEL_WORDS:
        return Role.LABEL
    if any(t in declared for t in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC")):
        return Role.MEASURE
    if any(t in declared for t in ("CHAR", "TEXT", "CLOB")):
        return Role.TEXT
    return Role.UNKNOWN


def _time_format(examples: tuple, parts: list[str], declared: str) -> str | None:
    # Jalali first: 1403-05-12 also looks like an ISO date.
    for pattern, fmt in (
        (JALALI_DATE, "jalali_date"),
        (ISO_DATE, "iso_date"),
        (ISO_DATETIME, "iso_datetime"),
        (SLASH_DATE, "slash_date"),
    ):
        if _share(examples, pattern) >= MATCH_SHARE:
            return fmt

    if not examples or not all(isinstance(v, int | float) for v in examples):
        return None
    low, high = min(examples), max(examples)
    if YEAR_WORDS & set(parts):
        if 1300 <= low and high < 1500:
            return "jalali_year"
        if 1500 <= low and high <= 2200:
            return "year"
    if TIME_WORDS & set(parts) or "DATE" in declared or "TIME" in declared:
        if 1e8 <= low and high < 1e10:
            return "epoch_seconds"
        if 1e11 <= low and high < 1e13:
            return "epoch_milliseconds"
    return None


def _is_sensitive(column: Column, parts: list[str], table: Table, role: Role) -> bool:
    if set(parts) & SENSITIVE_WORDS or set(zip(parts, parts[1:], strict=False)) & SENSITIVE_PAIRS:
        return True
    if role is Role.LABEL and {singular(w) for w in words(table.name)} & PERSON_WORDS:
        return True
    examples = column.profile.examples if column.profile else ()
    return _share(examples, EMAIL) >= 0.5 or _share(examples, MOBILE) >= 0.5
