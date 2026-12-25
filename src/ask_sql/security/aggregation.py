"""Tell summaries apart from queries that return individual rows.

This decides what is shown to a cloud model. It is a privacy default, not an access
control: grouping by a unique key still yields one line per row. Sensitive columns are
blocked separately, by the access policy.
"""

import sqlglot
from sqlglot import exp


def is_aggregated(sql: str, dialect: str) -> bool:
    return _summarised(sqlglot.parse_one(sql, read=dialect), {})


def _summarised(query: exp.Expression, ctes: dict[str, bool]) -> bool:
    ctes = dict(ctes)
    # sqlglot has named this argument both "with" and "with_".
    clause = query.args.get("with_") or query.args.get("with")
    for cte in clause.expressions if clause else ():
        ctes[cte.alias.lower()] = _summarised(cte.this, ctes)
    if isinstance(query, exp.Subquery):
        return _summarised(query.this, ctes)
    if isinstance(query, exp.SetOperation):
        return _summarised(query.left, ctes) and _summarised(query.right, ctes)
    if not isinstance(query, exp.Select):
        return False
    distinct = query.args.get("distinct")
    # DISTINCT ON keeps one whole row per key, so its rows are still individual ones.
    if query.args.get("group") or (distinct and not distinct.args.get("on")):
        return True
    if any(_aggregates(column) for column in query.expressions):
        return True
    source = query.args.get("from_") or query.args.get("from")
    if source is None:
        return True  # constants only
    sources = [source.this, *(join.this for join in query.args.get("joins") or ())]
    return all(
        ctes.get(s.name.lower(), False) if isinstance(s, exp.Table) else _summarised(s, ctes)
        for s in sources
    )


def _aggregates(column: exp.Expression) -> bool:
    """Has an aggregate that is not a window function and not inside a nested query."""
    select = column.parent_select
    return any(
        node.find_ancestor(exp.Window, exp.Query) is select for node in column.find_all(exp.AggFunc)
    )
