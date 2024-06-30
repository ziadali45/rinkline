"""Staff clocking, paid hours, swaps, and coverage.

Split from ``staff_timeoff`` so that module keeps leave requests
and allowances; this module owns time actually worked. Paid
minutes and pay arithmetic stay in ``staff_timeoff``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts
from rinkline.errors import ValidationError
from rinkline.staff_timeoff import AREAS, EARLY_CLOCK_MINUTES, MIN_COVERAGE, paid_minutes, pay_cents
from rinkline.store import Record, Spec


@commands.options("id", "at")
def clock_in(ctx: commands.Context, args: commands.Args) -> Record:
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("scheduled",), "shift #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    starts = parse_ts(str(shift["starts_at"]))
    ends = parse_ts(str(shift["ends_at"]))
    if at < starts - timedelta(minutes=EARLY_CLOCK_MINUTES):
        raise ValidationError(f"clock-in opens {EARLY_CLOCK_MINUTES} minutes before the shift")
    if at >= ends:
        raise ValidationError("clock-in is after the shift ends")
    return ctx.store.transition(
        "staff_shifts", int(shift["id"]), "in_progress", {"clocked_in_at": format_ts(at)}
    )


@commands.options("id", "at", "break_minutes")
def clock_out(ctx: commands.Context, args: commands.Args) -> Record:
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("in_progress",), "shift #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    clocked_in = parse_ts(str(shift["clocked_in_at"]))
    if at <= clocked_in:
        raise ValidationError("clock-out must follow clock-in")
    break_minutes = commands.optional_int(args, "break_minutes", 0)
    if break_minutes >= minutes_between(clocked_in, at):
        raise ValidationError("break_minutes must fit inside the clocked span")
    done = ctx.store.transition(
        "staff_shifts",
        int(shift["id"]),
        "completed",
        {"clocked_out_at": format_ts(at), "break_minutes": break_minutes},
    )
    member = ctx.store.get("staff_members", int(done["staff_id"]))
    done["paid_minutes"] = paid_minutes(done)
    done["pay_cents"] = pay_cents(int(member["hourly_wage_cents"]), done["paid_minutes"])
    return done


@commands.options("id", "to_staff_id")
def swap_shift(ctx: commands.Context, args: commands.Args) -> Record:
    """Reassign a scheduled shift; overlap and cap rules re-run."""
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("scheduled",), "shift #{id} is {status}"
    )
    target = commands.require_int(args, "to_staff_id")
    if target == int(shift["staff_id"]):
        raise ValidationError("to_staff_id already holds this shift")
    return ctx.store.update("staff_shifts", int(shift["id"]), {"staff_id": target})


@commands.options("from", "to")
def hours(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Paid minutes and exact pay per person over an explicit window."""
    start, end = commands.date_window(args)
    rows: dict[int, Record] = {}
    for shift in ctx.store.list("staff_shifts", order="starts_at"):
        if shift["status"] != "completed":
            continue
        starts = parse_ts(str(shift["starts_at"]))
        if not start <= starts < end:
            continue
        member = ctx.store.get("staff_members", int(shift["staff_id"]))
        row = rows.setdefault(
            int(member["id"]),
            {
                "staff_id": member["id"],
                "name": member["name"],
                "shifts": 0,
                "paid_minutes": 0,
                "pay_cents": 0,
            },
        )
        paid = paid_minutes(shift)
        row["shifts"] += 1
        row["paid_minutes"] += paid
        row["pay_cents"] += pay_cents(int(member["hourly_wage_cents"]), paid)
    return sorted(rows.values(), key=lambda row: str(row["name"]))


@commands.options("at")
def coverage(ctx: commands.Context, args: commands.Args) -> Record:
    """Scheduled heads per area on the UTC day containing ``--at``."""
    day = commands.require_date(args, "at").replace(hour=0, minute=0, second=0, microsecond=0)
    counts = dict.fromkeys(AREAS, 0)
    for shift in ctx.store.list("staff_shifts"):
        if shift["status"] in ("cancelled", "no_show"):
            continue
        starts = parse_ts(str(shift["starts_at"]))
        if day <= starts < day + timedelta(days=1):
            counts[str(shift["area"])] += 1
    understaffed = [area for area in AREAS if counts[area] < MIN_COVERAGE[area]]
    return {
        "date": format_ts(day),
        "scheduled_by_area": counts,
        "understaffed_areas": understaffed,
    }


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("shifts clock-in", "Clock in near the shift start.", clock_in),
    commands.cmd("shifts clock-out", "Clock out; exact pay computed.", clock_out),
    commands.cmd("shifts swap", "Reassign a shift to another member.", swap_shift),
    commands.cmd("staff hours", "Paid minutes and pay over a window (manager).", hours),
    commands.cmd("shifts coverage", "Scheduled heads per area for a day.", coverage),
)
