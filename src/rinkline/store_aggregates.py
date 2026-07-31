"""SQL aggregate reads for the store: counts, sums, grouping.

Split from ``store`` so the transactional half stays reviewable.
Summaries aggregate here with bound parameters instead of loading
whole tables to filter or sum in Python. The mixin relies on the
host store for ``conn``, ``spec`` and ``_where``; identifiers are
checked against the declared spec and quoted, values are bound.
"""

from __future__ import annotations

import builtins
import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from rinkline.dates import format_ts
from rinkline.db import quote_identifier as _q
from rinkline.errors import ValidationError
from rinkline.store_fields import Record, Spec


def _group_key(value: Any) -> str:
    """Canonical group label: integral REALs read back as ``30``, not ``30.0``.

    SQLite returns a REAL column's whole values as floats, so a
    thickness of 30 grouped as ``"30.0"`` while the same value
    counted in Python grouped as ``"30"``. Normalising here keeps
    SQL grouping and Python grouping spelling one value one way;
    genuinely fractional values keep their exact float spelling.
    """
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


class AggregateQueries:
    """Bound-parameter aggregates mixed into :class:`rinkline.store.Store`."""

    conn: sqlite3.Connection

    def spec(self, table: str) -> Spec:  # pragma: no cover - host provides
        raise NotImplementedError

    # Host-provided clause builder, declared without restating
    # the signature the read half already owns.
    _where: Callable[..., tuple[builtins.list[str], builtins.list[Any]]]

    def _window_clauses(
        self,
        table: str,
        window: tuple[str, str, str] | None,
        where: Mapping[str, Any] | None,
    ) -> tuple[builtins.list[str], builtins.list[Any]]:
        """Equality clauses plus a half-open ``[start, end)`` window.

        The window field is checked against the spec like every
        other identifier; both bounds are bound parameters holding
        explicit operator timestamps, never the clock.
        """
        clauses, params = self._where(table, where)
        if window is not None:
            field, start, end = window
            if field not in self.spec(table).columns:
                raise ValidationError(f"cannot window {table} by {field!r}")
            clauses.append(f"{_q(field)} >= ?")
            params.append(start)
            clauses.append(f"{_q(field)} < ?")
            params.append(end)
        return clauses, params

    def count_between(
        self,
        table: str,
        field: str,
        start: datetime,
        end: datetime,
        where: Mapping[str, Any] | None = None,
    ) -> int:
        """Count rows in a half-open window, counted in SQL.

        Summary services used to load a window of rows and call
        ``len`` (or filter further in Python); the count is one
        bound-parameter aggregate and no row leaves the database.
        """
        clauses, params = self._window_clauses(
            table, (field, format_ts(start), format_ts(end)), where
        )
        sql = f"SELECT COUNT(*) FROM {_q(table)} WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

    def sum_between(
        self,
        table: str,
        field: str,
        window_field: str,
        start: datetime,
        end: datetime,
        where: Mapping[str, Any] | None = None,
    ) -> int:
        """Exact integer sum of ``field`` over a half-open window."""
        if field not in self.spec(table).columns:
            raise ValidationError(f"cannot sum {table} by {field!r}")
        clauses, params = self._window_clauses(
            table, (window_field, format_ts(start), format_ts(end)), where
        )
        sql = f"SELECT COALESCE(SUM({_q(field)}), 0) FROM {_q(table)} WHERE " + " AND ".join(
            clauses
        )
        return int(self.conn.execute(sql, params).fetchone()[0])

    def duration_minutes_between(
        self,
        table: str,
        starts_field: str,
        ends_field: str,
        start: datetime,
        end: datetime,
        where: Mapping[str, Any] | None = None,
    ) -> int:
        """Rounded whole minutes from ``starts_field`` to ``ends_field``.

        Rows are confined to the half-open window on the start
        stamp plus any equality filters, all bound parameters;
        the duration arithmetic runs in SQL over the canonical
        UTC text, so no live rows leave the database to be summed.
        """
        columns = self.spec(table).columns
        if starts_field not in columns or ends_field not in columns:
            raise ValidationError(f"cannot duration-sum {table} by {starts_field!r}")
        clauses, params = self._window_clauses(
            table, (starts_field, format_ts(start), format_ts(end)), where
        )
        sql = (
            f"SELECT CAST(ROUND(COALESCE(SUM((julianday({_q(ends_field)})"
            f" - julianday({_q(starts_field)})) * 1440), 0)) AS INTEGER)"
            f" FROM {_q(table)} WHERE " + " AND ".join(clauses)
        )
        return int(self.conn.execute(sql, params).fetchone()[0])

    def _text_window(
        self, window: tuple[str, datetime, datetime] | None
    ) -> tuple[str, str, str] | None:
        """A datetime window as the bound text ``_window_clauses`` takes."""
        if window is None:
            return None
        return (window[0], format_ts(window[1]), format_ts(window[2]))

    def _grouped(
        self,
        table: str,
        field: str,
        aggregate: str,
        clauses: builtins.list[str],
        params: builtins.list[Any],
        choices: tuple[str, ...],
    ) -> dict[str, int]:
        """One grouped aggregate query, seeded with every choice.

        Counts, totals, and compared counts differ only in the
        aggregate expression and the clauses; the SQL shape, the
        seeded zeroes, and the group-key spelling live here once.
        """
        sql = f"SELECT {_q(field)} AS grp, {aggregate} AS n FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" GROUP BY {_q(field)}"
        grouped = dict.fromkeys(choices, 0)
        for row in self.conn.execute(sql, params):
            grouped[_group_key(row["grp"])] = int(row["n"])
        return grouped

    def group_counts(
        self,
        table: str,
        field: str,
        where: Mapping[str, Any] | None = None,
        *,
        window: tuple[str, datetime, datetime] | None = None,
        choices: tuple[str, ...] = (),
    ) -> dict[str, int]:
        """Row counts per value of ``field``, grouped in SQL.

        ``choices`` seeds every declared value at zero so a summary
        reports the full catalogue, not only values that happened
        to occur — the shape ``counts_by`` over loaded rows gave,
        without loading the rows.
        """
        if field not in self.spec(table).columns:
            raise ValidationError(f"cannot group {table} by {field!r}")
        clauses, params = self._window_clauses(table, self._text_window(window), where)
        return self._grouped(table, field, "COUNT(*)", clauses, params, choices)

    def group_totals(
        self,
        table: str,
        field: str,
        sum_field: str,
        *,
        window: tuple[str, datetime, datetime] | None = None,
        choices: tuple[str, ...] = (),
        where: Mapping[str, Any] | None = None,
    ) -> dict[str, int]:
        """Exact integer sums of ``sum_field`` per ``field`` value.

        The quantity twin of :meth:`group_counts`: culls by reason
        must report pucks culled, not cull events, grouped in SQL
        with every declared choice seeded at zero.
        """
        columns = self.spec(table).columns
        if field not in columns or sum_field not in columns:
            raise ValidationError(f"cannot group {table} by {field!r}")
        clauses, params = self._window_clauses(table, self._text_window(window), where)
        aggregate = f"COALESCE(SUM({_q(sum_field)}), 0)"
        return self._grouped(table, field, aggregate, clauses, params, choices)

    def group_counts_by(
        self,
        table: str,
        fields: tuple[str, ...],
        where: Mapping[str, Any] | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
    ) -> dict[tuple[str, ...], int]:
        """Row counts per combination of ``fields``, grouped in SQL.

        A derived band over several columns (asbestos risk from
        type, condition, and access) needs the joint distribution,
        not one axis at a time; grouping by the combination in SQL
        returns at most one row per declared combination instead
        of every register row for Python to fold.
        """
        columns = self.spec(table).columns
        for field in fields:
            if field not in columns:
                raise ValidationError(f"cannot group {table} by {field!r}")
        clauses, params = self._window_clauses(table, None, where)
        if exclude:
            extra, extra_params = self._where(table, None, exclude)
            clauses.extend(extra)
            params.extend(extra_params)
        picked = ", ".join(_q(field) for field in fields)
        sql = f"SELECT {picked}, COUNT(*) AS n FROM {_q(table)}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" GROUP BY {picked}"
        return {
            tuple(_group_key(row[field]) for field in fields): int(row["n"])
            for row in self.conn.execute(sql, params)
        }

    def group_counts_compared(
        self,
        table: str,
        field: str,
        comparisons: tuple[tuple[str, str, Any], ...],
        where: Mapping[str, Any] | None = None,
        *,
        choices: tuple[str, ...] = (),
    ) -> dict[str, int]:
        """Counts per ``field`` under several bound comparisons.

        Cover checks need two comparisons at once (a roster row
        starting at or before the session and ending at or after
        it); one comparison at a time either loads the rows or
        counts a superset. Every operator is whitelisted, every
        identifier spec-checked and quoted, every value bound,
        and ``choices`` seeds the full catalogue at zero exactly
        as :meth:`group_counts` does.
        """
        columns = self.spec(table).columns
        if field not in columns:
            raise ValidationError(f"cannot group {table} by {field!r}")
        clauses, params = self._window_clauses(table, None, where)
        for compared, operator, value in comparisons:
            if compared not in columns or operator not in (">=", "<=", ">", "<", "!="):
                raise ValidationError(f"cannot compare {table} by {compared!r}")
            clauses.append(f"{_q(compared)} {operator} ?")
            params.append(value)
        return self._grouped(table, field, "COUNT(*)", clauses, params, choices)

    def group_counts_column_compared(
        self,
        table: str,
        field: str,
        left: str,
        operator: str,
        right: str,
        where: Mapping[str, Any] | None = None,
        *,
        choices: tuple[str, ...] = (),
    ) -> dict[str, int]:
        """Counts per ``field`` where one column beats another.

        Wins are a column-to-column comparison (home runs over
        away runs) that no bound value can state; grouping the
        comparison in SQL counts every team's wins in one query
        per side instead of loading finished fixtures to compare
        scores in Python. All three identifiers are spec-checked
        and quoted, the operator whitelisted, values bound.
        """
        columns = self.spec(table).columns
        if field not in columns or left not in columns or right not in columns:
            raise ValidationError(f"cannot group {table} by {field!r}")
        if operator not in (">=", "<=", ">", "<", "!="):
            raise ValidationError(f"cannot compare {table} with {operator!r}")
        clauses, params = self._window_clauses(table, None, where)
        clauses.append(f"{_q(left)} {operator} {_q(right)}")
        return self._grouped(table, field, "COUNT(*)", clauses, params, choices)

    def group_counts_joined(
        self,
        table: str,
        join_table: str,
        join_key: str,
        group_field: str,
        choices: tuple[str, ...] = (),
    ) -> dict[str, int]:
        """Counts of ``table`` rows per ``join_table`` group value.

        Matches by venue surface used to count per venue in a
        loop; one LEFT JOIN groups by the venue's surface in SQL,
        so venues with no matches still seed their surface at
        zero and the query count never grows with the register.
        Identifiers are spec-checked on both tables and quoted;
        the join itself carries no values to bind.
        """
        if join_key not in self.spec(table).columns:
            raise ValidationError(f"cannot join {table} by {join_key!r}")
        join_columns = self.spec(join_table).columns
        if group_field not in join_columns or "id" not in join_columns:
            raise ValidationError(f"cannot group {join_table} by {group_field!r}")
        sql = (
            f"SELECT j.{_q(group_field)} AS grp, COUNT(t.{_q('id')}) AS n"
            f" FROM {_q(join_table)} AS j"
            f" LEFT JOIN {_q(table)} AS t ON t.{_q(join_key)} = j.{_q('id')}"
            f" GROUP BY j.{_q(group_field)}"
        )
        counts = dict.fromkeys(choices, 0)
        for row in self.conn.execute(sql):
            counts[_group_key(row["grp"])] += int(row["n"])
        return counts

    def grouped(
        self, specs: tuple[tuple[str, str, str, tuple[str, ...]], ...]
    ) -> dict[str, dict[str, int]]:
        """Several standing group counts in one call, keyed by label.

        Summary services spelled ``group_counts`` per catalogue
        axis; naming each axis once as (label, table, field,
        choices) keeps the summary a table of what it reports,
        with the same seeded zeroes and bound-parameter SQL.
        """
        return {
            label: self.group_counts(table, field, choices=choices)
            for label, table, field, choices in specs
        }

    def list_lower(
        self,
        table: str,
        field: str,
        value: str,
        order: str = "id",
        *,
        where: Mapping[str, Any] | None = None,
    ) -> builtins.list[Record]:
        """Rows whose text ``field`` equals ``value``, case-insensitively.

        The comparison runs in SQL (``LOWER`` on both sides, value
        bound) instead of loading the table to fold case in Python;
        the stored spelling is returned untouched. ``where`` narrows
        to one parent (one incident's witnesses, one buyer's rows)
        in the same query.
        """
        spec = self.spec(table)
        if field not in spec.columns or order not in spec.columns:
            raise ValidationError(f"cannot match {table} by {field!r} ordered by {order!r}")
        clauses, params = self._where(table, where)
        clauses.append(f"LOWER({_q(field)}) = LOWER(?)")
        params.append(value)
        sql = f"SELECT * FROM {_q(table)} WHERE " + " AND ".join(clauses) + f" ORDER BY {_q(order)}"
        return [dict(row) for row in self.conn.execute(sql, params)]

    # Host-provided windowed read, as with ``_where`` above.
    between: Callable[..., builtins.list[Record]]

    def window(self, start: datetime, end: datetime) -> Window:
        """Bind one explicit half-open window for a summary service."""
        if end <= start:
            raise ValidationError("summary window end must sit after its start")
        return Window(self, start, end)


class Window:
    """Aggregates over one bound ``[start, end)`` window.

    Summary services repeated ``start, end`` on every aggregate —
    a dozen chances per slice to swap the bounds or window one
    figure by a different month than its neighbours. Binding the
    window once makes every figure in a summary describe the same
    explicit period, and each method is the same bound-parameter
    SQL as the ``*_between`` call it replaces. Equality filters are
    keywords (``passed=0``), checked against the spec downstream.
    """

    def __init__(self, queries: AggregateQueries, start: datetime, end: datetime) -> None:
        self._queries = queries
        self.start = start
        self.end = end

    def rows(self, table: str, field: str, **where: Any) -> builtins.list[Record]:
        """Windowed rows for summaries that must inspect each record.

        Aggregates stay in SQL via :meth:`count` and :meth:`total`;
        this is for the figures only Python can derive (a loudest
        reading, an unidentified track), still one bound window.
        """
        return self._queries.between(table, field, self.start, self.end, where=where or None)

    def count(self, table: str, field: str, **where: Any) -> int:
        """Rows in the window, optionally matching equality filters."""
        return self._queries.count_between(table, field, self.start, self.end, where or None)

    def total(self, table: str, field: str, window_field: str, **where: Any) -> int:
        """Exact integer sum of ``field`` over the window."""
        return self._queries.sum_between(
            table, field, window_field, self.start, self.end, where or None
        )

    def groups(
        self,
        table: str,
        field: str,
        choices: tuple[str, ...],
        window_field: str = "",
        **where: Any,
    ) -> dict[str, int]:
        """Counts per ``field`` value, seeded with every declared choice.

        With ``window_field`` the grouping is confined to the bound
        window; without it the whole table is grouped, for standing
        catalogues (units by status) beside windowed event figures.
        """
        window = (window_field, self.start, self.end) if window_field else None
        return self._queries.group_counts(
            table, field, where=where or None, window=window, choices=choices
        )

    def totals_by(
        self,
        table: str,
        field: str,
        sum_field: str,
        choices: tuple[str, ...],
        window_field: str,
        **where: Any,
    ) -> dict[str, int]:
        """Windowed quantity sums per ``field`` value, seeded zeroes."""
        return self._queries.group_totals(
            table,
            field,
            sum_field,
            window=(window_field, self.start, self.end),
            choices=choices,
            where=where or None,
        )

    def duration_minutes(self, table: str, starts_field: str, ends_field: str, **where: Any) -> int:
        """Whole minutes between two stamps, summed in SQL.

        Summaries loaded every live row to add up scheduled spans
        in Python; the span sum is one bound aggregate over the
        window instead, rounded once at the end exactly as the
        Python sum was. Only rows starting in the window count.
        """
        return self._queries.duration_minutes_between(
            table, starts_field, ends_field, self.start, self.end, where or None
        )
