"""Read half of the record store: bound-parameter queries only.

Split from ``store`` at the read/write seam: everything here is a
SELECT whose identifiers are whitelisted against the declared spec
and double-quoted, and whose values are always bound parameters.
The mixin relies on the host store for ``conn`` and ``spec``; the
transactional write half lives in ``store_writes`` and aggregates
in ``store_aggregates``, so a reviewer can audit reads without
wading through mutation logic.
"""

from __future__ import annotations

import builtins
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from rinkline.dates import format_ts, parse_ts
from rinkline.db import quote_identifier as _q
from rinkline.errors import NotFoundError, ValidationError
from rinkline.store_grouped_reads import GroupedReadQueries, clash_in
from rinkline.store_spec import Record, Spec

__all__ = ["GroupedReadQueries", "ReadQueries", "clash_in"]


class ReadQueries(GroupedReadQueries):
    """Spec-checked SELECTs mixed into :class:`rinkline.store.Store`."""

    conn: sqlite3.Connection

    def spec(self, table: str) -> Spec:  # pragma: no cover - host provides
        raise NotImplementedError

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

    def get_many(self, table: str, record_ids: Any) -> dict[int, Record]:
        """Rows for many ids in one bound ``IN`` query, keyed by id.

        Report loops used to call :meth:`get` per referenced row
        (per player per game, per programme item); the ids a report
        already holds are one parameter set, duplicates collapse,
        and an empty id set runs no query at all. A missing id is
        simply absent from the mapping, so callers that must refuse
        a dangling reference check membership explicitly.
        """
        unique = sorted({int(record_id) for record_id in record_ids})
        if not unique:
            self.spec(table)  # still refuse unknown tables
            return {}
        rows = self.list(table, where={"id": tuple(unique)})
        return {int(row["id"]): row for row in rows}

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
        A tuple/list value is an ``IN`` set (empty matches nothing),
        so status-set filters run in SQL instead of loading rows to
        keep the ones whose status is in a Python tuple.
        """
        spec = self.spec(table)
        clauses: list[str] = []
        params: list[Any] = []
        for key, value in (where or {}).items():
            if key not in spec.columns:
                raise ValidationError(f"cannot filter {table} by {key!r}")
            if isinstance(value, (tuple, list)):
                if not value:
                    clauses.append("1 = 0")
                    continue
                marks = ", ".join("?" for _ in value)
                clauses.append(f"{_q(key)} IN ({marks})")
                params.extend(value)
            else:
                clauses.append(f"{_q(key)} = ?")
                params.append(value)
        for key, value in (exclude or {}).items():
            if key not in spec.columns:
                raise ValidationError(f"cannot filter {table} by {key!r}")
            clauses.append(f"{_q(key)} != ?")
            params.append(value)
        return clauses, params

    def _select(
        self,
        table: str,
        clauses: builtins.list[str],
        params: builtins.list[Any],
        order: str,
        *,
        limit: int | None = None,
        descending: bool = False,
    ) -> builtins.list[Record]:
        """The one SELECT assembly every list read shares.

        Callers build only their bound clauses; ordering, limit,
        and row materialisation live here so a new predicate
        cannot drift its own copy of the SQL frame.
        """
        if order not in self.spec(table).columns:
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
        clauses, params = self._where(table, where, exclude)
        return self._select(table, clauses, params, order, limit=limit, descending=descending)

    def list_compared(
        self,
        table: str,
        field: str,
        operator: str,
        value: Any,
        *,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
        limit: int | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> builtins.list[Record]:
        """Rows where ``field <operator> value``, compared in SQL.

        Threshold filters (severity at least N, due before an
        explicit date) must run before any ``LIMIT``: filtering a
        page in Python afterwards silently under-reports when the
        first page is full of rows below the threshold. The
        operator is whitelisted, identifiers are spec-checked and
        quoted, and the value is a bound parameter.
        """
        spec = self.spec(table)
        if operator not in (">=", "<=", ">", "<", "!="):
            raise ValidationError(f"cannot compare {table} with {operator!r}")
        if field not in spec.columns or order not in spec.columns:
            raise ValidationError(f"cannot compare {table} by {field!r} ordered by {order!r}")
        clauses, params = self._where(table, where, exclude)
        clauses.append(f"{_q(field)} {operator} ?")
        params.append(value)
        return self._select(table, clauses, params, order, limit=limit)

    def list_csv_contains(
        self,
        table: str,
        field: str,
        value: str,
        *,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
    ) -> builtins.list[Record]:
        """Rows whose comma-separated ``field`` holds ``value`` as an element.

        Element membership is one bound ``instr`` over the field
        wrapped in commas, so ``rink_side`` matches
        ``concourse,rink_side`` but a substring of a longer element
        never does, and the match stays case-sensitive with no
        ``LIKE`` wildcards for a value to smuggle in. Holders of a
        zone used to load every active credential and split its
        zones in Python; only holders leave the database now.
        """
        if field not in self.spec(table).columns or not value or "," in value:
            raise ValidationError(f"cannot match {table} element {value!r} in {field!r}")
        clauses, params = self._where(table, where)
        clauses.append(f"instr(',' || {_q(field)} || ',', ?) > 0")
        params.append(f",{value},")
        return self._select(table, clauses, params, order)

    def list_text_contains_any(
        self,
        table: str,
        fields: tuple[str, ...],
        needles: tuple[str, ...],
        *,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
    ) -> builtins.list[Record]:
        """Rows where any of ``fields`` contains any of ``needles``.

        The candidate bound for word search: a row can only score
        when a query word appears in one of the searched fields,
        so the ``OR`` of bound case-insensitive substring checks
        runs in SQL and Python scores only the candidates. It is a
        superset by design — ``glove`` inside ``gloves`` is a
        candidate the exact scorer then rejects — never a subset,
        so scored output is unchanged while non-candidates never
        leave the database.
        """
        columns = self.spec(table).columns
        if not fields or not needles or any(field not in columns for field in fields):
            raise ValidationError(f"cannot text-search {table} by {fields!r}")
        clauses, params = self._where(table, where)
        checks = []
        for field in fields:
            for needle in needles:
                checks.append(f"instr(lower({_q(field)}), lower(?)) > 0")
                params.append(needle)
        clauses.append("(" + " OR ".join(checks) + ")")
        return self._select(table, clauses, params, order)

    def count_compared(
        self,
        table: str,
        field: str,
        operator: str,
        value: Any,
        *,
        where: Mapping[str, Any] | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> int:
        """Count rows where ``field <operator> value``, counted in SQL.

        The counting twin of :meth:`list_compared`: a summary that
        only needs how many rows pass a threshold never loads them.
        """
        if operator not in (">=", "<=", ">", "<", "!="):
            raise ValidationError(f"cannot compare {table} with {operator!r}")
        if field not in self.spec(table).columns:
            raise ValidationError(f"cannot compare {table} by {field!r}")
        clauses, params = self._where(table, where, exclude)
        clauses.append(f"{_q(field)} {operator} ?")
        params.append(value)
        sql = f"SELECT COUNT(*) FROM {_q(table)} WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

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
        return self._select(table, clauses, params, field)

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

    def list_due(
        self,
        table: str,
        field: str,
        at: datetime,
        within_days: int,
        *,
        where: Mapping[str, Any] | None = None,
        max_days: int = 365,
    ) -> builtins.list[Record]:
        """Rows whose ``field`` lapses inside a stated horizon.

        Due lists across slices repeated the horizon validation,
        the half-open window, and the calendar days-left stamp;
        that shape lives here once. The window is bound-parameter
        SQL and ``days_left`` counts calendar dates, so a deadline
        at 09:00 is thirty days away on the morning thirty dates
        earlier, not twenty-nine whole spans.
        """
        if not 0 <= within_days <= max_days:
            raise ValidationError(f"within_days must be 0-{max_days}")
        rows = self.list_between(
            table,
            field,
            format_ts(at),
            format_ts(at + timedelta(days=within_days)),
            where=where,
        )
        for row in rows:
            row["days_left"] = (parse_ts(str(row[field])).date() - at.date()).days
        return rows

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
