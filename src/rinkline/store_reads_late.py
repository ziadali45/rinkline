"""Late read half: latest-per-group, counts, sums, clash scan.

Split from ``store_reads`` so each read file stays reviewable:
the window-function latest pick, the status-guarded fetch, the
SQL count and sum, and the in-hand clash scan live here as a
mixin the main read class inherits. Identifiers are whitelisted
against the declared spec and double-quoted; values are always
bound parameters, exactly as in ``store_reads``.
"""

from __future__ import annotations

import builtins
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from rinkline.dates import overlaps, parse_ts
from rinkline.db import quote_identifier as _q
from rinkline.errors import ConflictError, ValidationError
from rinkline.store_spec import Record, Spec


class LateReadQueries:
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
