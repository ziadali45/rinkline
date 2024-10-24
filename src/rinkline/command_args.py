"""Command argument extraction: strict, explicit, fail-closed parsing.

Split from ``commands``; every ``--option`` a handler reads goes
through these helpers so missing or malformed input is a typed
validation error, never a silent default.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from rinkline.dates import format_ts as _format
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

if TYPE_CHECKING:
    from rinkline.commands import Context

Args = Mapping[str, str]


def guard_status(record: Record, allowed: tuple[str, ...], message: str) -> None:
    """Refuse an action on a record whose status forbids it."""
    if record["status"] not in allowed:
        raise ConflictError(message.format(status=record["status"], id=record["id"]))


def require(args: Args, key: str) -> str:
    value = args.get(key, "").strip()
    if not value:
        raise ValidationError(f"--{key} is required")
    return value


def optional(args: Args, key: str, default: str = "") -> str:
    return args.get(key, default).strip()


def require_int(args: Args, key: str) -> int:
    raw = require(args, key)
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"--{key} must be an integer: {raw!r}") from None


def optional_int(args: Args, key: str, default: int) -> int:
    return require_int(args, key) if key in args else default


def require_float(args: Args, key: str) -> float:
    raw = require(args, key)
    try:
        return float(raw)
    except ValueError:
        raise ValidationError(f"--{key} must be a number: {raw!r}") from None


def pick(args: Args, keys: tuple[str, ...]) -> dict[str, str]:
    """Forward only the named options that were actually supplied."""
    return {key: args[key] for key in keys if key in args}


def filters_from(
    args: Args, keys: tuple[str, ...] = (), int_keys: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Build a store ``where`` mapping from supplied filter options."""
    where: dict[str, Any] = {key: args[key] for key in keys if key in args}
    for key in int_keys:
        if key in args:
            where[key] = require_int(args, key)
    return where


def require_date(args: Args, key: str) -> datetime:
    """An explicit operator-supplied date; never silently 'now'."""
    return parse_ts(require(args, key), key)


def date_window(args: Args) -> tuple[datetime, datetime]:
    """A validated ``--from``/``--to`` window for report commands."""
    start = require_date(args, "from")
    end = require_date(args, "to")
    if end <= start:
        raise ValidationError("--to must be after --from")
    return start, end


def flag_value(args: Args, key: str, default: bool = False) -> bool:
    """Parse a boolean option strictly; anything unrecognised refuses."""
    raw = args.get(key)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in ("true", "yes", "1"):
        return True
    if lowered in ("false", "no", "0"):
        return False
    raise ValidationError(f"--{key} must be true or false: {raw!r}")


def horizon(args: Args, default_days: int = 30) -> tuple[datetime, int, datetime]:
    """Explicit --at plus a bounded --days horizon, one boundary rule."""
    at = require_date(args, "at")
    days = optional_int(args, "days", default_days)
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    return at, days, at + timedelta(days=days)


def window_rows(
    store: Store,
    table: str,
    field: str,
    args: Args,
    where: dict[str, object] | None = None,
    status: str | None = None,
    not_status: str | None = None,
) -> list[Record]:
    """Rows whose explicit timestamp falls in the --from/--to window.

    Half-open [from, to) on the named field, ordered by it, so every
    summary slice draws the same window boundary. The range and the
    status filters are bound SQL parameters (``Store.list_between``),
    not a whole-table load filtered in Python.
    """
    start, end = date_window(args)
    filters: dict[str, object] = dict(where or {})
    if status is not None:
        filters["status"] = status
    exclude = {"status": not_status} if not_status is not None else None
    return store.list_between(
        table, field, _format(start), _format(end), where=filters, exclude=exclude
    )


def require_payment_cents(args: Args) -> int:
    """A positive payment amount with its explicit payment date.

    The date is validated even though slices only accumulate the
    amount: a payment with no honest date is not recorded.
    """
    amount = require_int(args, "amount_cents")
    if amount < 1:
        raise ValidationError("amount_cents must be at least 1")
    require_date(args, "at")
    return amount


def paid_total_cents(entry: Record, amount_cents: int, total_field: str, label: str) -> int:
    """Accumulated paid amount, refusing to pass the exact total."""
    paid = int(entry["paid_cents"]) + amount_cents
    if paid > int(entry[total_field]):
        raise ValidationError(
            f"payment takes paid to {paid}, over the {entry[total_field]} {label}"
        )
    return paid


def total_cents(rows: list[Record], field: str) -> int:
    """Exact integer-cent sum over record rows; money never floats."""
    return sum(int(row[field]) for row in rows)


def by_status(rows: list[Record]) -> dict[str, int]:
    """Count rows per status value, for occupancy-style reports."""
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row["status"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def get_guarded(
    ctx: Context, table: str, args: Args, allowed: tuple[str, ...], message: str
) -> Record:
    """Fetch by ``--id`` and refuse unless the status allows the action."""
    record = ctx.store.get(table, require_int(args, "id"))
    guard_status(record, allowed, message)
    return record


def count_where(rows: list[Record], field: str, value: object) -> int:
    """Rows whose field equals a value; one home for summary counts."""
    return sum(1 for row in rows if row.get(field) == value)


def sum_where(rows: list[Record], field: str, match_field: str, value: object) -> int:
    """Exact integer sum over only the rows matching one field value."""
    return sum(int(row[field]) for row in rows if row.get(match_field) == value)


def counts_by(rows: list[Record], field: str, values: tuple[str, ...]) -> dict[str, int]:
    """Count rows per named value, zeroes included, in declared order.

    Summaries kept rebuilding ``{v: count_where(rows, f, v) for v in
    VALUES}`` inline; the zeroes matter, because a missing key in a
    report reads as "not measured" while an explicit zero is a fact.
    """
    return {value: count_where(rows, field, value) for value in values}


def group_totals(rows: list[Record], key_field: str, amount_field: str) -> dict[str, Record]:
    """Count and exact total per key, for payment/category breakdowns."""
    grouped: dict[str, Record] = {}
    for row in rows:
        bucket = grouped.setdefault(str(row[key_field]), {"count": 0, "total": 0})
        bucket["count"] += 1
        bucket["total"] += int(row[amount_field])
    return grouped
