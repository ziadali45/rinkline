"""One shared record store: validation, transitions, and CRUD live here.

Domain slices declare a :class:`Spec` (fields, choices, ranges, unique
columns, status lifecycle) plus small hooks for their own rules. No slice
re-implements type coercion, required checks, uniqueness, immutability,
or transition legality — that logic exists exactly once, in this module.
"""

from __future__ import annotations

import builtins
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from rinkline.dates import format_ts, now_text, overlaps, parse_ts
from rinkline.db import all_table_columns
from rinkline.db import quote_identifier as _q
from rinkline.errors import ConflictError, NotFoundError, TransitionError, ValidationError
from rinkline.store_aggregates import AggregateQueries
from rinkline.store_spec import (
    Field,
    Hook,
    Record,
    Spec,
    TransitionHook,
    _coerce,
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


class Store(AggregateQueries):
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

    # -- reads ---------------------------------------------------------
    def get(self, table: str, record_id: int) -> Record:
        self.spec(table)  # refuse unknown tables before any SQL is built
        row = self.conn.execute(f"SELECT * FROM {_q(table)} WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{table} #{record_id} does not exist")
        return dict(row)

    def find(self, table: str, **where: Any) -> Record | None:
        rows = self.list(table, where=where, limit=1)
        return rows[0] if rows else None

    def _where(
        self,
        table: str,
        where: Mapping[str, Any] | None,
        exclude: Mapping[str, Any] | None = None,
    ) -> tuple[builtins.list[str], builtins.list[Any]]:
        """Bound-parameter clauses; column names are whitelisted+quoted.

        Values are always bound parameters. Identifiers cannot be
        bound, so they are checked against the spec's column list
        and double-quoted — input never reaches SQL as an identifier.
        """
        spec = self.spec(table)
        clauses: list[str] = []
        params: list[Any] = []
        for key, value in (where or {}).items():
            if key not in spec.columns:
                raise ValidationError(f"cannot filter {table} by {key!r}")
            clauses.append(f"{_q(key)} = ?")
            params.append(value)
        for key, value in (exclude or {}).items():
            if key not in spec.columns:
                raise ValidationError(f"cannot filter {table} by {key!r}")
            clauses.append(f"{_q(key)} != ?")
            params.append(value)
        return clauses, params

    def list(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
        limit: int | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
        descending: bool = False,
    ) -> list[Record]:
        spec = self.spec(table)
        clauses, params = self._where(table, where, exclude)
        if order not in spec.columns:
            raise ValidationError(f"cannot order {table} by {order!r}")
        if limit is not None and limit < 0:
            raise ValidationError(f"limit must be >= 0: {limit}")
        sql = f"SELECT * FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {_q(order)} {'DESC' if descending else 'ASC'}"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(row) for row in self.conn.execute(sql, params)]

    # ``list`` above shadows the builtin in this class body, so the
    # return annotation below must spell it ``builtins.list``.
    def list_between(
        self,
        table: str,
        field: str,
        start: str,
        end: str,
        *,
        where: Mapping[str, Any] | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> builtins.list[Record]:
        """Rows with ``start <= field < end``, filtered in SQL.

        Timestamps are stored as UTC ISO-8601 text, so the half-open
        window is a bound-parameter range scan ordered by the field,
        not a whole-table load filtered in Python. Callers pass
        explicit operator dates; nothing here reads the clock.
        """
        spec = self.spec(table)
        if field not in spec.columns:
            raise ValidationError(f"cannot window {table} by {field!r}")
        clauses, params = self._where(table, where, exclude)
        clauses.append(f"{_q(field)} >= ?")
        params.append(start)
        clauses.append(f"{_q(field)} < ?")
        params.append(end)
        sql = f"SELECT * FROM {_q(table)} WHERE " + " AND ".join(clauses) + f" ORDER BY {_q(field)}"
        return [dict(row) for row in self.conn.execute(sql, params)]

    def between(
        self,
        table: str,
        field: str,
        start: datetime,
        end: datetime,
        *,
        where: Mapping[str, Any] | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> builtins.list[Record]:
        """``list_between`` for callers holding datetimes, not text.

        Summary services receive an explicit operator window as
        datetimes; spelling ``format_ts(start), format_ts(end)`` at
        every call site (and occasionally formatting one bound
        differently) was pure noise. The half-open SQL window and
        its bound parameters are exactly ``list_between``'s.
        """
        return self.list_between(
            table, field, format_ts(start), format_ts(end), where=where, exclude=exclude
        )

    def overlapping(
        self,
        table: str,
        starts: datetime,
        ends: datetime,
        *,
        where: Mapping[str, Any] | None = None,
        exclude_id: Any = None,
        skip_statuses: tuple[str, ...] = ("cancelled",),
    ) -> Record | None:
        """First row whose window overlaps ``[starts, ends)``, in SQL.

        Clash checks used to load every row for a sheet into Python
        and compare timestamps there; the overlap predicate is two
        bound comparisons (``starts_at < ? AND ends_at > ?``) over
        UTC ISO-8601 text, so only clashing rows ever leave the
        database. Back-to-back windows do not clash, skipped
        statuses never block, and a row being updated never clashes
        with itself — the same contract ``clash_in`` documents for
        rows already in hand.
        """
        spec = self.spec(table)
        for field in ("starts_at", "ends_at"):
            if field not in spec.columns:
                raise ValidationError(f"cannot clash-check {table} by {field!r}")
        clauses, params = self._where(table, where)
        clauses.append(f"{_q('starts_at')} < ?")
        params.append(format_ts(ends))
        clauses.append(f"{_q('ends_at')} > ?")
        params.append(format_ts(starts))
        if skip_statuses and "status" in spec.columns:
            marks = ", ".join("?" for _ in skip_statuses)
            clauses.append(f"{_q('status')} NOT IN ({marks})")
            params.extend(skip_statuses)
        if exclude_id is not None:
            clauses.append(f"{_q('id')} != ?")
            params.append(exclude_id)
        sql = (
            f"SELECT * FROM {_q(table)} WHERE "
            + " AND ".join(clauses)
            + f" ORDER BY {_q('starts_at')} LIMIT 1"
        )
        row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def latest_by(
        self,
        table: str,
        group_field: str,
        order_field: str,
        *,
        where: Mapping[str, Any] | None = None,
    ) -> dict[Any, Record]:
        """Latest row per ``group_field`` value, picked in SQL.

        A window function ranks rows inside each group by
        ``order_field`` (id breaks ties, so a same-stamp pair still
        resolves to the later insert); only the winning row per
        group leaves the database instead of the whole history
        being folded down in Python.
        """
        spec = self.spec(table)
        for field in (group_field, order_field):
            if field not in spec.columns:
                raise ValidationError(f"cannot rank {table} by {field!r}")
        clauses, params = self._where(table, where)
        inner = f"SELECT *, ROW_NUMBER() OVER (PARTITION BY {_q(group_field)}"
        inner += f" ORDER BY {_q(order_field)} DESC, {_q('id')} DESC) AS _rank"
        inner += f" FROM {_q(table)}"
        if clauses:
            inner += " WHERE " + " AND ".join(clauses)
        sql = f"SELECT * FROM ({inner}) WHERE _rank = 1"
        latest: dict[Any, Record] = {}
        for row in self.conn.execute(sql, params):
            record = dict(row)
            record.pop("_rank", None)
            latest[record[group_field]] = record
        return latest

    def get_in(self, table: str, record_id: int, allowed: tuple[str, ...], label: str) -> Record:
        """Fetch a parent row and refuse unless its status allows use.

        Validation hooks kept spelling "get the parent, compare its
        status, raise a conflict naming it" per slice. The label is
        the slice's own noun (``"credential"``, ``"sled"``), so the
        refusal still reads in domain terms, and the check runs
        inside the caller's write transaction like any other hook.
        """
        row = self.get(table, record_id)
        if row["status"] not in allowed:
            raise ConflictError(f"{label} #{record_id} is {row['status']}")
        return row

    def latest(
        self,
        table: str,
        *,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
        exclude: Mapping[str, Any] | None = None,
    ) -> Record | None:
        """The last row by ``order`` matching the filters, or None."""
        rows = self.list(table, where=where, order=order, limit=1, exclude=exclude, descending=True)
        return rows[0] if rows else None

    def count(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
    ) -> int:
        clauses, params = self._where(table, where, exclude)
        sql = f"SELECT COUNT(*) FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

    def sum_field(
        self,
        table: str,
        field: str,
        where: Mapping[str, Any] | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
    ) -> int:
        """Exact integer sum of one column, aggregated in SQL."""
        spec = self.spec(table)
        if field not in spec.columns:
            raise ValidationError(f"cannot sum {table} by {field!r}")
        clauses, params = self._where(table, where, exclude)
        sql = f"SELECT COALESCE(SUM({_q(field)}), 0) FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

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

    # -- writes --------------------------------------------------------
    def _prepare(self, spec: Spec, values: Mapping[str, Any], partial: bool) -> Record:
        unknown = set(values) - set(spec.field_map)
        if unknown:
            raise ValidationError(f"{spec.table} has no field(s): {', '.join(sorted(unknown))}")
        prepared: Record = {}
        for spec_field in spec.fields:
            if spec_field.name in values:
                prepared[spec_field.name] = _coerce(spec_field, values[spec_field.name])
            elif not partial:
                if spec_field.default is not None:
                    prepared[spec_field.name] = _coerce(spec_field, spec_field.default)
                elif spec_field.required:
                    raise ValidationError(f"{spec_field.name} is required")
                else:
                    prepared[spec_field.name] = None
        return prepared

    def _check_unique(self, spec: Spec, values: Record, exclude_id: int | None) -> None:
        for column in spec.unique:
            if values.get(column) is None:
                continue
            clash = self.find(spec.table, **{column: values[column]})
            if clash is not None and clash["id"] != exclude_id:
                raise ConflictError(f"{spec.table} {column}={values[column]!r} already exists")

    def create(self, table: str, values: Mapping[str, Any]) -> Record:
        with self.transaction():
            return self._create(table, values)

    def add(self, table: str, **values: Any) -> Record:
        """Create one record from keyword fields.

        Service functions spell every column once as a keyword
        instead of building a dict literal whose braces carried no
        meaning; validation, hooks, and the transaction are exactly
        :meth:`create`'s, so the two spellings cannot drift apart.
        """
        return self.create(table, values)

    def patch(self, table: str, record_id: int, **values: Any) -> Record:
        """Update named fields of one record; see :meth:`add`."""
        return self.update(table, record_id, values)

    def _create(self, table: str, values: Mapping[str, Any]) -> Record:
        spec = self.spec(table)
        prepared = self._prepare(spec, values, partial=False)
        if spec.before_create is not None:
            spec.before_create(self, prepared)
            prepared = self._prepare(spec, prepared, partial=False)
        self._check_unique(spec, prepared, exclude_id=None)
        stamp = now_text()
        columns = [item.name for item in spec.fields]
        placeholders = ", ".join("?" for _ in columns)
        quoted = ", ".join(_q(name) for name in columns)
        cursor = self.conn.execute(
            f"INSERT INTO {_q(table)} ({quoted}, created_at, updated_at)"
            f" VALUES ({placeholders}, ?, ?)",
            [prepared[name] for name in columns] + [stamp, stamp],
        )
        return self.get(table, int(cursor.lastrowid or 0))

    def update(self, table: str, record_id: int, values: Mapping[str, Any]) -> Record:
        with self.transaction():
            return self._update(table, record_id, values)

    def _update(self, table: str, record_id: int, values: Mapping[str, Any]) -> Record:
        spec = self.spec(table)
        current = self.get(table, record_id)
        changes = self._prepare(spec, values, partial=True)
        for name, value in changes.items():
            if spec.field_map[name].immutable and value != current[name]:
                raise ValidationError(f"{name} cannot be changed after creation")
            if name == spec.status_field and value != current[name]:
                self._assert_transition(spec, str(current[name]), str(value))
        merged = {**{item.name: current[item.name] for item in spec.fields}, **changes}
        if spec.before_update is not None:
            merged["id"] = record_id  # hooks may need to exclude self
            spec.before_update(self, merged)
            merged.pop("id", None)
            merged = self._prepare(spec, merged, partial=False)
        self._check_unique(spec, merged, exclude_id=record_id)
        assignments = ", ".join(f"{_q(name)} = ?" for name in merged)
        self.conn.execute(
            f"UPDATE {_q(table)} SET {assignments}, updated_at = ? WHERE id = ?",
            [*merged.values(), now_text(), record_id],
        )
        return self.get(table, record_id)

    def _assert_transition(self, spec: Spec, current: str, target: str) -> None:
        allowed = spec.transitions.get(current, ())
        if target not in allowed:
            raise TransitionError(
                f"{spec.table} cannot move from {current!r} to {target!r}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )

    def transition(
        self, table: str, record_id: int, target: str, extra: Mapping[str, Any] | None = None
    ) -> Record:
        spec = self.spec(table)
        if spec.status_field is None:
            raise ValidationError(f"{table} has no status lifecycle")
        current = self.get(table, record_id)
        self._assert_transition(spec, str(current[spec.status_field]), target)
        if spec.before_transition is not None:
            spec.before_transition(self, current, target)
        return self.update(table, record_id, {spec.status_field: target, **(extra or {})})


def clash_in(
    rows: list[Record],
    starts: Any,
    ends: Any,
    *,
    skip_statuses: tuple[str, ...] = ("cancelled",),
    exclude_id: Any = None,
) -> Record | None:
    """First row whose starts_at/ends_at window clashes with the given one.

    The one home for the sheet/coach/party clash scan: cancelled rows
    never block, back-to-back windows never clash, and a row being
    updated never clashes with itself.
    """
    for row in rows:
        if row.get("status") in skip_statuses or row["id"] == exclude_id:
            continue
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"]))):
            return row
    return None
