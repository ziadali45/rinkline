"""Payroll runs: overtime, progressive tax, and finalisation locks.

Rules unique to this slice:
- A run covers an explicit period of at most 31 days and may not
  overlap a finalised or paid run, so nobody is paid twice for the
  same week by accident. Lines attach only to draft runs.
- Each line snapshots the staff member's hourly wage at calculation
  time; a later wage change never rewrites a calculated line.
  Regular minutes pay the wage, overtime minutes pay time-and-a
  half, and gross is exact rational arithmetic rounded half-up to
  the cent — never float money.
- Tax is progressive on the line's gross: 0% on the first 100000
  cents, 20% on the next 200000, 40% above that, each band rounded
  down to the cent. Net is gross minus tax, stated on the line.
- Finalising freezes the run's totals from its live lines; paying
  needs a finalised run and stamps every line paid in the same
  transaction. Voided lines drop out of the totals.
- Wages are among the most sensitive numbers in the building:
  every payroll command, including the tax quote, needs a manager.
"""

from __future__ import annotations

from fractions import Fraction

from rinkline import commands
from rinkline.dates import overlaps, parse_ts, require_order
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
    for row in store.list("payroll_runs"):
        if row["status"] not in ("finalised", "paid") or row["id"] == values.get("id"):
            continue
        if overlaps(
            starts,
            ends,
            parse_ts(str(row["period_starts_at"])),
            parse_ts(str(row["period_ends_at"])),
        ):
            raise ConflictError(f"period overlaps {row['status']} payroll run #{row['id']}")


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

list_runs = commands.lister("payroll_runs", order="period_starts_at", filters=("status",))
list_lines = commands.lister(
    "payroll_lines", order="id", filters=("status",), int_filters=("run_id", "staff_id")
)


@commands.options("period_starts_at", "period_ends_at")
def create_run(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "payroll_runs",
        {
            "period_starts_at": commands.require(args, "period_starts_at"),
            "period_ends_at": commands.require(args, "period_ends_at"),
            "created_by": ctx.actor.name,
        },
    )


@commands.options("gross_cents")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    gross = commands.require_int(args, "gross_cents")
    tax = tax_cents(gross)
    return {
        "gross_cents": gross,
        "tax_cents": tax,
        "net_cents": gross - tax,
        "effective_rate_pct": round(tax * 100 / gross, 2) if gross else 0.0,
    }


@commands.options("id")
def show_run(ctx: commands.Context, args: commands.Args) -> Record:
    run = ctx.store.get("payroll_runs", commands.require_int(args, "id"))
    lines = [
        row
        for row in ctx.store.list("payroll_lines", where={"run_id": run["id"]})
        if row["status"] != "void"
    ]
    run["lines"] = len(lines)
    run["live_gross_cents"] = commands.total_cents(lines, "gross_cents")
    run["live_tax_cents"] = commands.total_cents(lines, "tax_cents")
    run["live_net_cents"] = commands.total_cents(lines, "net_cents")
    return run


@commands.options("run_id", "staff_id", "regular_minutes", "overtime_minutes")
def add_line(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "payroll_lines",
        {
            "run_id": commands.require_int(args, "run_id"),
            "staff_id": commands.require_int(args, "staff_id"),
            "regular_minutes": commands.optional_int(args, "regular_minutes", 0),
            "overtime_minutes": commands.optional_int(args, "overtime_minutes", 0),
        },
    )


@commands.options("id")
def void_line(ctx: commands.Context, args: commands.Args) -> Record:
    line = commands.get_guarded(
        ctx, "payroll_lines", args, ("calculated",), "line #{id} is {status}"
    )
    run = ctx.store.get("payroll_runs", int(line["run_id"]))
    if run["status"] != "draft":
        raise ConflictError(f"payroll run #{run['id']} is {run['status']}; lines are frozen")
    return ctx.store.transition("payroll_lines", int(line["id"]), "void")


@commands.options("id")
def finalise_run(ctx: commands.Context, args: commands.Args) -> Record:
    run = commands.get_guarded(
        ctx, "payroll_runs", args, ("draft",), "payroll run #{id} is {status}"
    )
    lines = [
        row
        for row in ctx.store.list("payroll_lines", where={"run_id": run["id"]})
        if row["status"] == "calculated"
    ]
    if not lines:
        raise ConflictError("cannot finalise a run with no calculated lines")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "payroll_runs",
            int(run["id"]),
            "finalised",
            {
                "total_gross_cents": commands.total_cents(lines, "gross_cents"),
                "total_tax_cents": commands.total_cents(lines, "tax_cents"),
                "total_net_cents": commands.total_cents(lines, "net_cents"),
            },
        )
    done["lines"] = len(lines)
    return done


@commands.options("id", "at")
def pay_run(ctx: commands.Context, args: commands.Args) -> Record:
    run = commands.get_guarded(
        ctx, "payroll_runs", args, ("finalised",), "payroll run #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(run["period_ends_at"])):
        raise ValidationError("cannot pay before the period ends")
    paid_lines = 0
    with ctx.store.transaction():
        done = ctx.store.transition("payroll_runs", int(run["id"]), "paid")
        for row in ctx.store.list("payroll_lines", where={"run_id": run["id"]}):
            if row["status"] == "calculated":
                ctx.store.transition("payroll_lines", int(row["id"]), "paid")
                paid_lines += 1
    done["paid_lines"] = paid_lines
    return done


@commands.options("staff_id", "from", "to")
def staff_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """One staff member's paid totals over a period window."""
    member = ctx.store.get("staff_members", commands.require_int(args, "staff_id"))
    start, end = commands.date_window(args)
    runs = {
        int(row["id"]): row
        for row in ctx.store.list("payroll_runs")
        if start <= parse_ts(str(row["period_starts_at"])) < end
    }
    lines = [
        row
        for row in ctx.store.list("payroll_lines", where={"staff_id": member["id"]})
        if row["status"] == "paid" and int(row["run_id"]) in runs
    ]
    return {
        "staff_id": member["id"],
        "name": member["name"],
        "paid_lines": len(lines),
        "regular_minutes": sum(int(row["regular_minutes"]) for row in lines),
        "overtime_minutes": sum(int(row["overtime_minutes"]) for row in lines),
        "gross_cents": commands.total_cents(lines, "gross_cents"),
        "tax_cents": commands.total_cents(lines, "tax_cents"),
        "net_cents": commands.total_cents(lines, "net_cents"),
    }


COMMANDS = (
    commands.cmd("payroll create", "Open a payroll run (manager).", create_run),
    commands.cmd("payroll list", "List payroll runs (manager).", list_runs),
    commands.cmd("payroll show", "Show a run with live totals (manager).", show_run),
    commands.cmd("payroll quote", "Tax and net for a gross (manager).", quote),
    commands.cmd("payroll add-line", "Calculate a line (manager).", add_line),
    commands.cmd("payroll lines", "List payroll lines (manager).", list_lines),
    commands.cmd("payroll void-line", "Void a draft line (manager).", void_line),
    commands.cmd("payroll finalise", "Freeze run totals (manager).", finalise_run),
    commands.cmd("payroll pay", "Pay a finalised run (manager).", pay_run),
    commands.cmd("payroll summary", "Staff paid totals (manager).", staff_summary),
)
