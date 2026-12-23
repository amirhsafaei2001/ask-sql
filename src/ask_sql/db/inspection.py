"""Combine an engine-specific inspector with the generic semantic rules."""

from dataclasses import replace
from typing import Protocol

from . import semantics
from .schema import Relationship, Schema, Table

MIN_INFERRED_OVERLAP = 0.9


class DatabaseError(Exception):
    """The database cannot be read. The message is safe to show to users."""


class Inspector(Protocol):
    """What each database engine must provide. Used as a context manager."""

    dialect: str
    warnings: list[str]

    def __enter__(self) -> "Inspector": ...
    def __exit__(self, *exc_info: object) -> None: ...
    def read_structure(self) -> tuple[list[Table], list[Relationship]]: ...
    def profile(self, table: Table) -> Table: ...
    def overlap(self, link: Relationship) -> float | None: ...


def inspect_database(inspector: Inspector) -> Schema:
    with inspector:
        tables, links = inspector.read_structure()
        tables = [inspector.profile(t) if t.kind == "table" else t for t in tables]
        for candidate in semantics.candidate_links(tables, links):
            share = inspector.overlap(candidate)
            if share is not None and share >= MIN_INFERRED_OVERLAP:
                links.append(replace(candidate, inferred_overlap=share))
        return Schema(
            dialect=inspector.dialect,
            tables=tuple(semantics.interpret(t, links) for t in tables),
            relationships=tuple(links),
            warnings=tuple(inspector.warnings),
        )
