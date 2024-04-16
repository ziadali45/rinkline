"""Planned resurfacing: the schedule the ice crew works to.

The sheets slice logs passes that already happened; this slice
plans them. Rules unique to planning:
- A plan owns a window (planned-at plus ``window_minutes``) on one
  sheet, and two live plans on that sheet may not overlap, so the
  resurfacer is never double-booked against itself. Back-to-back
  windows are fine; cancelled and missed plans free their slot.
- The reason sets a minimum window: a deep cut needs 45 minutes
  and a flood build 60, because rushing either ruins the surface
  the pass exists to fix. Routine passes may be as short as 15.
- Completing a plan is one transaction: the resurfacing log row
  (with the sheets slice's shave and flood rules), the sheet's
  new thickness, and the plan's completion with the log's id.
  A plan completed more than 60 minutes early is refused as
  almost certainly the wrong plan being closed.
- Plans whose window has fully passed at an explicit date are
  swept to ``missed`` rather than silently lingering as planned,
  and the summary reports the completion rate over a window so
  missed ice work is visible instead of anecdotal.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, stamp, status, text

REASONS = ("routine", "pre_session", "post_game", "deep_cut", "flood_build")
MIN_WINDOW_MINUTES = {
    "routine": 15,
    "pre_session": 15,
    "post_game": 20,
    "deep_cut": 45,
    "flood_build": 60,
}
MAX_WINDOW_MINUTES = 120
EARLY_COMPLETION_MINUTES = 60
LIVE_STATUSES = ("planned", "in_progress")


def window_end(plan: Record) -> str:
    starts = parse_ts(str(plan["planned_at"]))
    return format_ts(starts + timedelta(minutes=int(plan["window_minutes"])))


def _validate_plan(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; reopen it before planning")
    reason = str(values["reason"])
    window = int(values["window_minutes"])
    minimum = MIN_WINDOW_MINUTES[reason]
    if window < minimum:
        raise ValidationError(f"{reason} needs a window of at least {minimum} minutes")
    starts = parse_ts(str(values["planned_at"]), "planned_at")
    ends = starts + timedelta(minutes=window)
    for other in store.list("resurfacing_schedules", where={"sheet_id": sheet["id"]}):
        if other["status"] not in LIVE_STATUSES or other["id"] == values.get("id"):
            continue
        other_start = parse_ts(str(other["planned_at"]))
        other_end = other_start + timedelta(minutes=int(other["window_minutes"]))
        if starts < other_end and other_start < ends:
            raise ConflictError(f"sheet already has plan #{other['id']} in that window")


PLAN_SPEC = Spec(
    table="resurfacing_schedules",
    fields=(
        count("sheet_id", minimum=1),
        stamp("planned_at"),
        count("window_minutes", minimum=15, maximum=MAX_WINDOW_MINUTES, default=30),
        text("reason", choices=REASONS, default="routine"),
        text("assigned_operator", required=False),
        status(
            "planned",
            ("planned", "in_progress", "completed", "cancelled", "missed"),
        ),
        stamp("completed_at", required=False),
        count("log_id", minimum=1, required=False),
        text("notes", 300, required=False, default=""),
    ),
    transitions={
        "planned": ("in_progress", "completed", "cancelled", "missed"),
        "in_progress": ("completed", "cancelled", "missed"),
    },
    before_create=_validate_plan,
)

SPECS = {PLAN_SPEC.table: PLAN_SPEC}

plan_pass = commands.creator(
    "resurfacing_schedules",
    ("sheet_id", "planned_at", "window_minutes", "reason", "assigned_operator", "notes"),
)
list_plans = commands.lister(
    "resurfacing_schedules",
    order="planned_at",
    filters=("reason", "status"),
    int_filters=("sheet_id",),
)
show_plan = commands.shower("resurfacing_schedules")
cancel_plan = commands.transitioner("resurfacing_schedules", "cancelled")
start_plan = commands.transitioner("resurfacing_schedules", "in_progress")


@commands.options("id", "assigned_operator")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    plan = commands.get_guarded(
        ctx, "resurfacing_schedules", args, LIVE_STATUSES, "plan #{id} is {status}"
    )
    operator = commands.require(args, "assigned_operator")
    return ctx.store.update(
        "resurfacing_schedules", int(plan["id"]), {"assigned_operator": operator}
    )


@commands.options(
    "id",
    "completed_at",
    "thickness_before_mm",
    "thickness_after_mm",
    "water_litres",
    "blade_changed",
    "notes",
)
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a plan with its log row and sheet update, atomically."""
    plan = commands.get_guarded(
        ctx, "resurfacing_schedules", args, LIVE_STATUSES, "plan #{id} is {status}"
    )
    completed = commands.require_date(args, "completed_at")
    planned = parse_ts(str(plan["planned_at"]))
    if completed < planned - timedelta(minutes=EARLY_COMPLETION_MINUTES):
        raise ValidationError(
            f"completion is over {EARLY_COMPLETION_MINUTES} minutes before the plan"
        )
    with ctx.store.transaction():
        log = ctx.store.create(
            "resurfacing_logs",
            {
                "sheet_id": plan["sheet_id"],
                "operator": ctx.actor.name,
                "thickness_before_mm": commands.require(args, "thickness_before_mm"),
                "thickness_after_mm": commands.require(args, "thickness_after_mm"),
                "water_litres": commands.require(args, "water_litres"),
                "blade_changed": args.get("blade_changed", "false"),
                "notes": args.get("notes", ""),
            },
        )
        ctx.store.update(
            "ice_sheets",
            int(plan["sheet_id"]),
            {
                "current_thickness_mm": log["thickness_after_mm"],
                "last_resurfaced_at": format_ts(completed),
            },
        )
        done = ctx.store.transition(
            "resurfacing_schedules",
            int(plan["id"]),
            "completed",
            {"completed_at": format_ts(completed), "log_id": log["id"]},
        )
    done["log"] = log
    done["window_end"] = window_end(plan)
    return done


@commands.options("at", "within_hours")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Live plans starting within a horizon from an explicit date."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_hours", 12)
    if within < 0:
        raise ValidationError("within_hours must not be negative")
    horizon = at + timedelta(hours=within)
    rows = []
    for plan in ctx.store.list("resurfacing_schedules", order="planned_at"):
        if plan["status"] not in LIVE_STATUSES:
            continue
        planned = parse_ts(str(plan["planned_at"]))
        if at <= planned <= horizon:
            plan["window_end"] = window_end(plan)
            rows.append(plan)
    return rows


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Live plans whose whole window has passed at an explicit date."""
    at = commands.require_date(args, "at")
    rows = []
    for plan in ctx.store.list("resurfacing_schedules", order="planned_at"):
        if plan["status"] not in LIVE_STATUSES:
            continue
        if parse_ts(window_end(plan)) < at:
            plan["window_end"] = window_end(plan)
            rows.append(plan)
    return rows


@commands.options("at")
def sweep_missed(ctx: commands.Context, args: commands.Args) -> Record:
    """Move every overdue live plan to missed, in one transaction."""
    at = commands.require_date(args, "at")
    missed_ids: list[int] = []
    with ctx.store.transaction():
        for plan in ctx.store.list("resurfacing_schedules", order="planned_at"):
            if plan["status"] not in LIVE_STATUSES:
                continue
            if parse_ts(window_end(plan)) < at:
                ctx.store.transition("resurfacing_schedules", int(plan["id"]), "missed")
                missed_ids.append(int(plan["id"]))
    return {"at": format_ts(at), "missed_ids": missed_ids, "missed": len(missed_ids)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Completion rate and reason mix over an explicit window."""
    start, end = commands.date_window(args)
    rows = [
        plan
        for plan in ctx.store.list("resurfacing_schedules")
        if start <= parse_ts(str(plan["planned_at"])) < end
    ]
    by_status = commands.by_status(rows)
    settled = by_status.get("completed", 0) + by_status.get("missed", 0)
    rate = round(by_status.get("completed", 0) / settled, 4) if settled else None
    by_reason: dict[str, int] = {}
    for plan in rows:
        by_reason[str(plan["reason"])] = by_reason.get(str(plan["reason"]), 0) + 1
    return {
        "plans": len(rows),
        "by_status": by_status,
        "by_reason": by_reason,
        "completion_rate": rate,
    }


COMMANDS = (
    commands.cmd("resurfacing plan", "Plan a pass in a sheet window.", plan_pass),
    commands.cmd("resurfacing list", "List planned passes by time.", list_plans),
    commands.cmd("resurfacing show", "Show one planned pass.", show_plan),
    commands.cmd("resurfacing start", "Start a planned pass.", start_plan),
    commands.cmd("resurfacing complete", "Complete with log and sheet update.", complete),
    commands.cmd("resurfacing cancel", "Cancel a planned pass.", cancel_plan),
    commands.cmd("resurfacing assign", "Assign an operator to a plan.", assign),
    commands.cmd("resurfacing due", "Plans due within a horizon.", due),
    commands.cmd("resurfacing overdue", "Plans past their whole window.", overdue),
    commands.cmd("resurfacing sweep-missed", "Mark overdue plans missed.", sweep_missed),
    commands.cmd("resurfacing summary", "Completion rate over a window.", summary),
)
