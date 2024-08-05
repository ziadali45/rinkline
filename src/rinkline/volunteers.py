"""Volunteers: background checks, induction, and duty discipline.

Rules unique to this slice:
- Nobody is assigned before their induction, and nobody works a
  duty that ends after their background check expires. Both are
  checked against the assignment's explicit dates, in the same
  transaction as the write, so a lapsed check cannot slip through
  on a stale read.
- Duties are fixed kinds (steward, scorekeeper, skate_guard,
  fundraiser, driver). A volunteer registers for one home duty but
  may cover another; covering is recorded as the assignment's duty,
  so hours by duty stay honest.
- One volunteer cannot hold overlapping live assignments, cannot
  be scheduled past eight hours in a day, and cannot pass twenty
  scheduled hours in a calendar week (Monday-start, UTC). The caps
  protect volunteers from being rostered like unpaid staff.
- Completion records actual minutes, at most the scheduled span
  plus sixty minutes of overrun; a no-show is its own status and
  earns no hours. Hours reports count completed actual minutes
  only, never scheduled hope.
- Names and emails are personal data: the register, assignment
  lists, expiring-check list, and hours report need a manager.
  Assigning and completing need an operator; the duty catalogue
  with its caps is viewer-safe.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import (
    format_ts,
    minutes_between,
    overlaps,
    parse_ts,
    record_window,
    require_order,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, ref, stamp, status, text

DUTIES = ("steward", "scorekeeper", "skate_guard", "fundraiser", "driver")
MAX_DAY_MINUTES = 8 * 60
MAX_WEEK_MINUTES = 20 * 60
MAX_OVERRUN_MINUTES = 60
LIVE_STATUSES = ("scheduled", "completed")


def week_start_text(at: str) -> str:
    """Monday 00:00 UTC of the week containing an explicit date."""
    moment = parse_ts(at, "at")
    monday = (moment - timedelta(days=moment.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return format_ts(monday)


def _validate_volunteer(_store: Store, values: Record) -> None:
    induction = parse_ts(str(values["induction_at"]), "induction_at")
    expires = parse_ts(str(values["background_check_expires_at"]), "background_check_expires_at")
    if expires <= induction:
        raise ValidationError("background check must expire after induction")


def _live_assignments(store: Store, volunteer_id: int) -> list[Record]:
    rows = store.list("volunteer_assignments", where={"volunteer_id": volunteer_id})
    return [row for row in rows if row["status"] in LIVE_STATUSES]


def _validate_assignment(store: Store, values: Record) -> None:
    volunteer = store.get("volunteers", int(values["volunteer_id"]))
    if values["status"] == "scheduled" and volunteer["status"] != "active":
        raise ConflictError(f"volunteer #{volunteer['id']} is {volunteer['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "volunteer assignment")
    if starts < parse_ts(str(volunteer["induction_at"])):
        raise ConflictError("assignment starts before the volunteer's induction")
    if ends > parse_ts(str(volunteer["background_check_expires_at"])):
        raise ConflictError("assignment ends after the background check expires")
    span = minutes_between(starts, ends)
    if span > MAX_DAY_MINUTES:
        raise ValidationError(f"one assignment runs at most {MAX_DAY_MINUTES} minutes")
    day_minutes = span
    week_minutes = span
    monday = parse_ts(week_start_text(str(values["starts_at"])))
    for other in _live_assignments(store, int(values["volunteer_id"])):
        if values.get("id") == other["id"]:
            continue
        other_start, other_end = record_window(other)
        if overlaps(starts, ends, other_start, other_end):
            raise ConflictError(f"overlaps assignment #{other['id']}")
        if other_start.date() == starts.date():
            day_minutes += minutes_between(other_start, other_end)
        if monday <= other_start < monday + timedelta(days=7):
            week_minutes += minutes_between(other_start, other_end)
    if day_minutes > MAX_DAY_MINUTES:
        raise ValidationError(f"scheduled day would pass {MAX_DAY_MINUTES} minutes")
    if week_minutes > MAX_WEEK_MINUTES:
        raise ValidationError(f"scheduled week would pass {MAX_WEEK_MINUTES} minutes")


VOLUNTEER_SPEC = Spec(
    table="volunteers",
    fields=(
        text("name"),
        email("email"),
        text("duty", choices=DUTIES),
        stamp("background_check_expires_at"),
        stamp("induction_at"),
        status("active", ("active", "suspended", "retired")),
    ),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_validate_volunteer,
)

ASSIGNMENT_SPEC = Spec(
    table="volunteer_assignments",
    fields=(
        ref("volunteer_id"),
        text("duty", choices=DUTIES),
        stamp("starts_at"),
        stamp("ends_at"),
        count("actual_minutes", maximum=MAX_DAY_MINUTES + MAX_OVERRUN_MINUTES, default=0),
        status("scheduled", ("scheduled", "completed", "no_show", "cancelled")),
    ),
    transitions={"scheduled": ("completed", "no_show", "cancelled")},
    validate=_validate_assignment,
)

SPECS = {spec.table: spec for spec in (VOLUNTEER_SPEC, ASSIGNMENT_SPEC)}


@commands.options()
def duties(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Duty catalogue with caps; no names, viewer-safe."""
    return {
        "duties": list(DUTIES),
        "max_day_minutes": MAX_DAY_MINUTES,
        "max_week_minutes": MAX_WEEK_MINUTES,
        "max_overrun_minutes": MAX_OVERRUN_MINUTES,
    }


add_volunteer = commands.creator(
    "volunteers", ("name", "email", "duty", "background_check_expires_at", "induction_at")
)
list_volunteers = commands.lister("volunteers", order="name", filters=("duty", "status"))
show_volunteer = commands.shower("volunteers")
list_assignments = commands.lister(
    "volunteer_assignments", order="starts_at", filters=("duty", "status")
)


@commands.options("volunteer_id", "duty", "starts_at", "ends_at")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "volunteer_assignments",
        {
            "volunteer_id": commands.require_int(args, "volunteer_id"),
            "duty": commands.require(args, "duty"),
            "starts_at": commands.require(args, "starts_at"),
            "ends_at": commands.require(args, "ends_at"),
        },
    )


@commands.options("id", "actual_minutes", "at")
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "volunteer_assignments", args, ("scheduled",), "assignment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["starts_at"])):
        raise ValidationError("completion is before the assignment starts")
    actual = commands.require_int(args, "actual_minutes")
    scheduled = minutes_between(parse_ts(str(entry["starts_at"])), parse_ts(str(entry["ends_at"])))
    if actual < 1 or actual > scheduled + MAX_OVERRUN_MINUTES:
        raise ValidationError(
            f"actual_minutes must be 1-{int(scheduled) + MAX_OVERRUN_MINUTES}: {actual}"
        )
    return ctx.store.transition(
        "volunteer_assignments", int(entry["id"]), "completed", {"actual_minutes": actual}
    )


@commands.options("id", "at")
def no_show(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "volunteer_assignments", args, ("scheduled",), "assignment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["ends_at"])):
        raise ConflictError("assignment has not ended; it cannot be a no-show yet")
    return ctx.store.transition("volunteer_assignments", int(entry["id"]), "no_show")


@commands.options("id", "at")
def cancel(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "volunteer_assignments", args, ("scheduled",), "assignment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(entry["starts_at"])):
        raise ConflictError("assignment has started; complete or no-show it instead")
    return ctx.store.transition("volunteer_assignments", int(entry["id"]), "cancelled")


@commands.options("id", "status", "at")
def set_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("active", "suspended", "retired"):
        raise ValidationError(f"status must be active, suspended, or retired: {target!r}")
    return ctx.store.transition("volunteers", commands.require_int(args, "id"), target)


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active volunteers whose check expires within N days (manager)."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    for row in ctx.store.list("volunteers", where={"status": "active"}, order="name"):
        expires = parse_ts(str(row["background_check_expires_at"]))
        if at <= expires <= horizon:
            row["days_left"] = (expires - at).days
            rows.append(row)
    return rows


@commands.options("from", "to")
def hours(ctx: commands.Context, args: commands.Args) -> Record:
    """Completed actual minutes per volunteer and duty (manager)."""
    rows = commands.window_rows(ctx.store, "volunteer_assignments", "starts_at", args)
    done = [row for row in rows if row["status"] == "completed"]
    names = {int(row["id"]): str(row["name"]) for row in ctx.store.list("volunteers")}
    by_volunteer: dict[str, Record] = {}
    by_duty: dict[str, int] = {}
    for row in done:
        name = names.get(int(row["volunteer_id"]), f"#{row['volunteer_id']}")
        bucket = by_volunteer.setdefault(name, {"assignments": 0, "actual_minutes": 0})
        bucket["assignments"] += 1
        bucket["actual_minutes"] += int(row["actual_minutes"])
        by_duty[str(row["duty"])] = by_duty.get(str(row["duty"]), 0) + int(row["actual_minutes"])
    return {
        "completed": len(done),
        "no_shows": sum(1 for row in rows if row["status"] == "no_show"),
        "actual_minutes": sum(int(row["actual_minutes"]) for row in done),
        "by_volunteer": by_volunteer,
        "by_duty_minutes": by_duty,
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "volunteer_assignments", "starts_at", args)
    return {
        "assignments": len(rows),
        "by_status": commands.by_status(rows),
        "volunteers_active": ctx.store.count("volunteers", where={"status": "active"}),
        "scheduled_minutes": round(
            sum(
                minutes_between(parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"])))
                for row in rows
                if row["status"] in LIVE_STATUSES
            )
        ),
    }


COMMANDS = (
    commands.cmd("volunteers duties", "Duty catalogue and caps, no names.", duties),
    commands.cmd("volunteers add", "Register a volunteer (manager).", add_volunteer),
    commands.cmd("volunteers list", "List volunteers (names, manager).", list_volunteers),
    commands.cmd("volunteers show", "Show one volunteer (manager).", show_volunteer),
    commands.cmd("volunteers assign", "Assign a duty within caps.", assign),
    commands.cmd("volunteers assignments", "List assignments (manager).", list_assignments),
    commands.cmd("volunteers complete", "Complete with actual minutes.", complete),
    commands.cmd("volunteers no-show", "Mark a missed assignment.", no_show),
    commands.cmd("volunteers cancel", "Cancel before it starts.", cancel),
    commands.cmd("volunteers status", "Suspend, reinstate, or retire (manager).", set_status),
    commands.cmd("volunteers expiring", "Checks expiring within N days (manager).", expiring),
    commands.cmd("volunteers hours", "Completed minutes by person (manager).", hours),
    commands.cmd("volunteers summary", "Assignment totals over a window (manager).", summary),
)
