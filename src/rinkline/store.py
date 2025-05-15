"""One shared record store: validation, transitions, and CRUD live here.

Domain slices declare a :class:`Spec` (fields, choices, ranges, unique
columns, status lifecycle) plus small hooks for their own rules. No slice
re-implements type coercion, required checks, uniqueness, immutability,
or transition legality — that logic exists exactly once, split by seam:
reads in ``store_reads``, validated writes in ``store_writes``,
aggregates in ``store_aggregates``, and the savepoint transaction
that binds validation to the write here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from rinkline.db import all_table_columns
from rinkline.errors import ValidationError
from rinkline.store_aggregates import AggregateQueries
from rinkline.store_reads import ReadQueries, clash_in
from rinkline.store_spec import (
    Field,
    Hook,
    Record,
    Spec,
    TransitionHook,
    count,
    email,
    flag,
    money,
    recorded_spec,
    ref,
    spec,
    specs_of,
    stamp,
    status,
    text,
)
from rinkline.store_writes import WriteQueries

__all__ = [
    "Field",
    "Hook",
    "Record",
    "Spec",
    "Store",
    "TransitionHook",
    "clash_in",
    "count",
    "email",
    "flag",
    "money",
    "recorded_spec",
    "ref",
    "spec",
    "specs_of",
    "stamp",
    "status",
    "text",
]


class Store(ReadQueries, WriteQueries, AggregateQueries):
    """Generic CRUD over spec'd tables on one SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, specs: Mapping[str, Spec]) -> None:
        self.conn = conn
        self.specs = dict(specs)
        # Nesting depth is per execution context, not plain instance
        # state: two threads (or async tasks) sharing one Store must
        # not mint the same savepoint name or commit each other's
        # outermost transaction. The connection itself still belongs
        # to one caller at a time; this removes the shared counter
        # that made even sequential interleaving corrupt depth.
        self._depth: ContextVar[int] = ContextVar(f"rinkline_depth_{id(self)}", default=0)
        # One schema query for every spec, not a PRAGMA per table.
        live = all_table_columns(conn)
        for table_spec in self.specs.values():
            actual = live.get(table_spec.table, [])
            if actual != table_spec.columns:
                raise ValidationError(
                    f"table {table_spec.table} columns {actual}"
                    f" do not match spec {table_spec.columns}"
                )

    def spec(self, table: str) -> Spec:
        try:
            return self.specs[table]
        except KeyError:
            raise ValidationError(f"unknown table {table!r}") from None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Savepoint transaction: validation and writes commit together.

        Nested use (a handler wrapping several store writes, each of
        which transacts itself) rolls back to the innermost savepoint
        on failure; only the outermost exit commits. Depth lives in a
        ContextVar (see ``__init__``) and is restored by token, so a
        failed inner block cannot leave the counter inflated.
        """
        depth = self._depth.get() + 1
        token = self._depth.set(depth)
        name = f"rinkline_sp_{depth}"
        self.conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self.conn.execute(f"ROLLBACK TO {name}")
            self.conn.execute(f"RELEASE {name}")
            self._depth.reset(token)
            raise
        self.conn.execute(f"RELEASE {name}")
        self._depth.reset(token)
        if depth == 1:
            self.conn.commit()
