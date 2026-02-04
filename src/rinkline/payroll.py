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

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.payroll_domain import LINE_SPEC as LINE_SPEC
from rinkline.payroll_domain import MAX_MINUTES_PER_LINE as MAX_MINUTES_PER_LINE
from rinkline.payroll_domain import MAX_PERIOD_DAYS as MAX_PERIOD_DAYS
from rinkline.payroll_domain import RUN_SPEC as RUN_SPEC
from rinkline.payroll_domain import SPECS as SPECS
from rinkline.payroll_domain import TAX_BANDS as TAX_BANDS
from rinkline.payroll_domain import _validate_line as _validate_line
from rinkline.payroll_domain import _validate_run as _validate_run
from rinkline.payroll_domain import gross_cents as gross_cents
from rinkline.payroll_domain import tax_cents as tax_cents
from rinkline.store import Record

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
    # One bound-parameter join aggregate: paid lines whose run
    # starts in the half-open window, summed in SQL so neither the
    # run history nor the member's lines load into Python. Empty
    # windows aggregate to zeroes, exactly as the empty list did.
    totals = ctx.store.conn.execute(
        "SELECT COUNT(*) AS paid_lines,"
        " COALESCE(SUM(lines.regular_minutes), 0) AS regular_minutes,"
        " COALESCE(SUM(lines.overtime_minutes), 0) AS overtime_minutes,"
        " COALESCE(SUM(lines.gross_cents), 0) AS gross_cents,"
        " COALESCE(SUM(lines.tax_cents), 0) AS tax_cents,"
        " COALESCE(SUM(lines.net_cents), 0) AS net_cents"
        " FROM payroll_lines AS lines"
        " JOIN payroll_runs AS runs ON runs.id = lines.run_id"
        " WHERE lines.staff_id = ? AND lines.status = ?"
        " AND runs.period_starts_at >= ? AND runs.period_starts_at < ?",
        (member["id"], "paid", format_ts(start), format_ts(end)),
    ).fetchone()
    return {
        "staff_id": member["id"],
        "name": member["name"],
        **{
            key: int(totals[key])
            for key in (
                "paid_lines",
                "regular_minutes",
                "overtime_minutes",
                "gross_cents",
                "tax_cents",
                "net_cents",
            )
        },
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
