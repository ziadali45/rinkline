"""Grouped reads: latest-per-group, counts, sums, clash scan.

The window-function latest pick, the status-guarded fetch, the
SQL count and sum, and the in-hand clash scan live here as a
mixin the main read class inherits. Identifiers are whitelisted
against the declared spec and double-quoted; values are always
bound parameters, exactly as in ``store_reads``.
"""

from __future__ import annotations

import builtins
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from rinkline.dates import format_ts, overlaps, parse_ts
from rinkline.db import quote_identifier as _q
from rinkline.errors import ConflictError, ValidationError
from rinkline.store_spec import Record, Spec


class GroupedReadQueries:
    """Latest/count/sum SELECTs mixed into the record store."""

    conn: sqlite3.Connection

    def spec(self, table: str) -> Spec:  # pragma: no cover - host provides
        raise NotImplementedError

    # Host-provided reads, declared once so the mixin type-checks
    # without restating their signatures here.
    _where: Callable[..., tuple[builtins.list[str], builtins.list[Any]]]
    get: Callable[[str, int], Record]
    list: Callable[..., builtins.list[Record]]

    def latest_by(
        self,
        table: str,
        group_field: str,
        order_field: str,
        *,
        where: Mapping[str, Any] | None = None,
        exclude: Mapping[str, Any] | None = None,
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
        clauses, params = self._where(table, where, exclude)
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

    def max_field(
        self,
        table: str,
        field: str,
        where: Mapping[str, Any] | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
    ) -> int:
        """Largest integer value of one column, aggregated in SQL.

        The ``max`` twin of :meth:`sum_field`: a position that only
        needs the best score never loads every row to fold it down
        in Python. No matching row reads as ``0``, like the sum.
        """
        spec = self.spec(table)
        if field not in spec.columns:
            raise ValidationError(f"cannot max {table} by {field!r}")
        clauses, params = self._where(table, where, exclude)
        sql = f"SELECT COALESCE(MAX({_q(field)}), 0) FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

    def list_aged_over(
        self,
        table: str,
        stamp_field: str,
        days_field: str,
        at: datetime,
        order: str = "id",
        *,
        exclude: Mapping[str, Any] | None = None,
    ) -> builtins.list[Record]:
        """Rows whose whole-day age at ``at`` exceeds ``days_field``.

        Retention reports compared each row's age against its own
        stored allowance in Python, loading the whole register;
        the age is whole days (floor, as ``timedelta.days`` counts,
        including for stamps after ``at``) computed in SQL from
        bound epoch seconds, and only overdue rows leave the
        database, each carrying its ``age_days``. Identifiers are
        spec-checked and quoted; ``at`` is a bound explicit stamp.
        """
        columns = self.spec(table).columns
        if stamp_field not in columns or days_field not in columns or order not in columns:
            raise ValidationError(f"cannot age-check {table} by {stamp_field!r}")
        clauses, params = self._where(table, None, exclude)
        span = f"unixepoch(?) - unixepoch({_q(stamp_field)})"
        age = (
            f"CASE WHEN {span} >= 0 THEN ({span}) / 86400"
            f" ELSE -((0 - ({span}) + 86399) / 86400) END"
        )
        clauses.append(f"{age} > {_q(days_field)}")
        stamp = format_ts(at)
        sql = f"SELECT *, {age} AS age_days FROM {_q(table)} WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {_q(order)}"
        bound = [stamp, stamp, stamp, *params, stamp, stamp, stamp]
        return [dict(row) for row in self.conn.execute(sql, bound)]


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
