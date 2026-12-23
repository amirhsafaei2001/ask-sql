"""Detect joins that multiply rows and so make totals wrong without any error.

Four patterns, all common in SQL written by models:
- two tables joined on columns that are unique in neither (doctors and services that share a
  specialty);
- two child tables joined to the same parent and then summed (payments and line items of one
  appointment);
- a foreign key compared with the key of the wrong table (doctor_id = clinics.id);
- a table joined but never used, which silently drops or repeats rows.
"""

from collections import defaultdict, deque

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from .schema import Relationship, Schema


def join_problems(sql: str, schema: Schema) -> list[str]:
    """Explain each suspicious join. Empty when none is found or the SQL is not understood."""
    try:
        scopes = traverse_scope(sqlglot.parse_one(sql, read=schema.dialect))
    except (SqlglotError, RecursionError):
        return []
    found: list[str] = []
    for scope in scopes:
        found += _scope_problems(scope, schema)
    return list(dict.fromkeys(found))


def _scope_problems(scope: Scope, schema: Schema) -> list[str]:
    tables = {t.name.lower(): t for t in schema.tables}
    sources = {
        alias.lower(): tables[source.name.lower()]
        for alias, source in scope.sources.items()
        if isinstance(source, exp.Table) and source.name.lower() in tables
    }
    if len(sources) < 2 or not isinstance(scope.expression, exp.Select):
        return []

    def unique(table, column: str) -> bool:
        if table.primary_key and tuple(k.lower() for k in table.primary_key) == (column,):
            return True
        profile = next((c.profile for c in table.columns if c.name.lower() == column), None)
        return bool(
            profile
            and table.row_count
            and not table.sampled
            and profile.distinct == profile.non_null
        )

    linked = {
        frozenset({(r.table.lower(), a.lower()), (r.ref_table.lower(), b.lower())})
        for r in schema.relationships
        for a, b in zip(r.columns, r.ref_columns, strict=True)
    }
    targets = defaultdict(set)
    for r in schema.relationships:
        for a, b in zip(r.columns, r.ref_columns, strict=True):
            targets[r.table.lower(), a.lower()].add((r.ref_table.lower(), b.lower()))
    problems, children = [], defaultdict(set)
    for equality in scope.find_all(exp.EQ):
        left, right = equality.left, equality.right
        if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
            continue
        sides = [(c.table.lower(), c.name.lower()) for c in (left, right)]
        if sides[0][0] == sides[1][0] or any(alias not in sources for alias, _ in sides):
            continue
        (a, a_col), (b, b_col) = sides
        a_unique, b_unique = unique(sources[a], a_col), unique(sources[b], b_col)
        pair = frozenset({(sources[a].name.lower(), a_col), (sources[b].name.lower(), b_col)})
        if pair not in linked and (wrong := _wrong_target(pair, targets)):
            problems.append(wrong)
            continue
        if a_unique and not b_unique:
            children[a].add(b)
        elif b_unique and not a_unique:
            children[b].add(a)
        elif not a_unique and not b_unique and pair not in linked:
            problems.append(
                f"{sources[a].name}.{a_col} = {sources[b].name}.{b_col} joins columns that are "
                "not unique in either table, so rows are multiplied and totals are wrong."
            )
    counted = set().union(*children.values()) if _counts_rows(scope.expression) else set()
    if unused := _unused_joins(scope, sources, counted):
        problems.append(
            f"{', '.join(unused)} is joined but not used for the answer, which drops or repeats "
            "rows. Remove tables that are not needed."
        )
    if _adds_up(scope.expression):
        for parent, many in children.items():
            if len(many) > 1:
                names = " and ".join(sorted(sources[c].name for c in many))
                problems.append(
                    f"{names} are both joined to {sources[parent].name}, so their rows multiply "
                    "each other and totals are wrong. Aggregate one of them first in a CTE."
                )
    return problems


def _wrong_target(pair: frozenset, targets: dict) -> str | None:
    """A foreign key joined to something other than the key it refers to."""
    for column in pair:
        other = next(iter(pair - {column}), column)
        # Two keys that point at the same parent may be compared with each other.
        if targets.get(column) and not targets[column] & (targets.get(other) or set()):
            right = " or ".join(f"{t}.{c}" for t, c in sorted(targets[column]))
            return (
                f"{column[0]}.{column[1]} = {other[0]}.{other[1]} compares unrelated keys: "
                f"{column[0]}.{column[1]} refers to {right}."
            )
    return None


def _counts_rows(select: exp.Select) -> bool:
    """COUNT(*) counts the rows of joined child tables without naming them."""
    return any(isinstance(count.this, exp.Star) for count in select.find_all(exp.Count))


def _unused_joins(scope: Scope, sources: dict, counted: set[str]) -> list[str]:
    """Inner-joined tables that no column, filter or other needed table refers to."""
    select = scope.expression
    joins = {
        join.alias_or_name.lower(): join
        for join in select.args.get("joins") or ()
        if (join.side or "") == "" and join.args.get("on")
    }
    if select.find(exp.Star) and not select.find(exp.Count):
        return []  # SELECT * uses everything
    if any(not column.table for column in scope.columns):
        return []  # cannot tell which table an unqualified column belongs to
    needed = {
        column.table.lower()
        for column in scope.columns
        if not any(column.find_ancestor(exp.Join) is join for join in joins.values())
    }
    needed |= counted
    if select.args.get("from_") is not None:
        needed.add(select.args["from_"].this.alias_or_name.lower())
    # A join between two needed tables is needed too: drop unused tables from the ends inwards.
    links = {
        name: {c.table.lower() for c in join.args["on"].find_all(exp.Column)} - {name}
        for name, join in joins.items()
    }
    unused: list[str] = []
    changed = True
    while changed:
        changed = False
        for name in list(links):
            used_by_other = any(name in others for others in links.values())
            if name not in needed and not used_by_other:
                del links[name]
                if name in sources:
                    unused.append(sources[name].name)
                changed = True
    return unused


def _adds_up(select: exp.Select) -> bool:
    """Has a sum, count or average that repeated rows would change."""
    return any(
        isinstance(node, exp.Sum | exp.Count | exp.Avg) and not isinstance(node.this, exp.Distinct)
        for column in select.expressions
        for node in column.find_all(exp.AggFunc)
    )


def join_path(sql: str, schema: Schema) -> list[str]:
    """Join conditions that connect the query's tables without multiplying rows.

    Starts from the most detailed table from which every other table can be reached by
    following foreign keys.
    """
    try:
        used = {
            t.name.lower() for t in sqlglot.parse_one(sql, read=schema.dialect).find_all(exp.Table)
        }
    except (SqlglotError, RecursionError):
        return []
    wanted = {t.name for t in schema.tables if t.name.lower() in used}
    best: list[Relationship] | None = None
    for root in schema.tables:
        steps = _follow_keys(root.name, schema)
        if wanted <= steps.keys():
            needed: dict[int, Relationship] = {}
            for table in wanted:
                needed |= {id(r): r for r in steps[table]}
            if best is None or len(needed) < len(best):
                best = list(needed.values())
    return [
        " AND ".join(
            f"{r.table}.{a} = {r.ref_table}.{b}"
            for a, b in zip(r.columns, r.ref_columns, strict=True)
        )
        for r in best or ()
    ]


def _follow_keys(root: str, schema: Schema) -> dict[str, list[Relationship]]:
    reached: dict[str, list[Relationship]] = {root: []}
    queue = deque([root])
    while queue:
        table = queue.popleft()
        for link in schema.relationships:
            if link.table == table and link.ref_table not in reached:
                reached[link.ref_table] = [*reached[table], link]
                queue.append(link.ref_table)
    return reached
