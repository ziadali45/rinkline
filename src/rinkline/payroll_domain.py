"""Payroll domain: constants, pure rules, validators, and specs.

Split from ``payroll`` so the declarative half reads separately
from the service and CLI layer; ``payroll`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from fractions import Fraction

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

MAX_PERIOD_DAYS = 31.0
MAX_MINUTES_PER_LINE = 31 * 16 * 60
# (band width in cents or None for the rest, rate percent)
TAX_BANDS: tuple[tuple[int | None, int], ...] = (
    (100_000, 0),
    (200_000, 20),
    (None, 40),
)


def gross_cents(regular_minutes: int, overtime_minutes: int, hourly_wage_cents: int) -> int:
    """Exact gross: overtime at 3/2, rounded half-up to the cent."""
    if regular_minutes < 0 or overtime_minutes < 0:
        raise ValidationError("payroll minutes must be >= 0")
    if hourly_wage_cents < 1:
        raise ValidationError("hourly_wage_cents must be at least 1")
    exact = Fraction((2 * regular_minutes + 3 * overtime_minutes) * hourly_wage_cents, 120)
    return int(exact + Fraction(1, 2))


def tax_cents(gross: int) -> int:
    """Progressive tax on one line's gross, band by band."""
    if gross < 0:
        raise ValidationError(f"gross must be >= 0: {gross}")
    remaining = gross
    tax = 0
    for width, rate in TAX_BANDS:
        if remaining <= 0:
            break
        in_band = remaining if width is None else min(remaining, width)
        tax += in_band * rate // 100
        remaining -= in_band
    return tax


def _validate_run(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["period_starts_at"]), "period_starts_at")
    ends = parse_ts(str(values["period_ends_at"]), "period_ends_at")
    require_order(starts, ends, "payroll period")
    days = (ends - starts).total_seconds() / 86_400
    if days > MAX_PERIOD_DAYS:
        raise ValidationError(f"payroll period may not pass {MAX_PERIOD_DAYS:g} days: {days:g}")
    # Half-open overlap against finalised/paid runs only, decided by
    # two bound comparisons in SQL (back-to-back periods do not
    # clash); only the first clashing run, in id order as before,
    # ever leaves the database instead of the whole run history.
    clash = store.conn.execute(
        "SELECT id, status FROM payroll_runs"
        " WHERE status IN (?, ?) AND period_starts_at < ?"
        " AND period_ends_at > ? AND id != ? ORDER BY id LIMIT 1",
        ("finalised", "paid", format_ts(ends), format_ts(starts), values.get("id") or -1),
    ).fetchone()
    if clash is not None:
        raise ConflictError(f"period overlaps {clash['status']} payroll run #{clash['id']}")


def _validate_line(store: Store, values: Record) -> None:
    run = store.get("payroll_runs", int(values["run_id"]))
    if run["status"] != "draft":
        raise ConflictError(f"payroll run #{run['id']} is {run['status']}; lines are frozen")
    member = store.get("staff_members", int(values["staff_id"]))
    if member["status"] == "inactive":
        raise ConflictError(f"staff member {member['name']!r} is inactive")
    regular = int(values["regular_minutes"])
    overtime = int(values["overtime_minutes"])
    if regular + overtime < 1:
        raise ValidationError("a payroll line needs some minutes")
    if regular + overtime > MAX_MINUTES_PER_LINE:
        raise ValidationError(f"minutes pass the {MAX_MINUTES_PER_LINE} line cap")
    duplicates = [
        row
        for row in store.list("payroll_lines", where={"run_id": run["id"]})
        if row["staff_id"] == values["staff_id"]
        and row["status"] == "calculated"
        and row["id"] != values.get("id")
    ]
    if duplicates:
        raise ConflictError(f"staff #{values['staff_id']} already has a line in this run")
    wage = int(member["hourly_wage_cents"])
    gross = gross_cents(regular, overtime, wage)
    tax = tax_cents(gross)
    values["hourly_wage_cents"] = wage
    values["gross_cents"] = gross
    values["tax_cents"] = tax
    values["net_cents"] = gross - tax


RUN_SPEC = Spec(
    table="payroll_runs",
    fields=(
        stamp("period_starts_at"),
        stamp("period_ends_at"),
        money("total_gross_cents", default=0, maximum=100_000_000),
        money("total_tax_cents", default=0, maximum=100_000_000),
        money("total_net_cents", default=0, maximum=100_000_000),
        text("created_by"),
        status("draft", ("draft", "finalised", "paid", "void")),
    ),
    transitions={"draft": ("finalised", "void"), "finalised": ("paid",)},
    before_create=_validate_run,
)

LINE_SPEC = Spec(
    table="payroll_lines",
    fields=(
        ref("run_id"),
        ref("staff_id"),
        count("regular_minutes", maximum=MAX_MINUTES_PER_LINE, default=0),
        count("overtime_minutes", maximum=MAX_MINUTES_PER_LINE, default=0),
        money("hourly_wage_cents", default=0, maximum=20_000),
        money("gross_cents", default=0, maximum=100_000_000),
        money("tax_cents", default=0, maximum=100_000_000),
        money("net_cents", default=0, maximum=100_000_000),
        status("calculated", ("calculated", "paid", "void")),
    ),
    transitions={"calculated": ("paid", "void")},
    before_create=_validate_line,
)

SPECS = {spec.table: spec for spec in (RUN_SPEC, LINE_SPEC)}
