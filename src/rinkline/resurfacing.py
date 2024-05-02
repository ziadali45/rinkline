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
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.ice_quality import (
    LIVE_STATUSES,
    complete,
    due,
    overdue,
    summary,
    sweep_missed,
    window_end,
)
from rinkline.store import Record, Spec, Store, count, stamp, status, text

__all__ = [
    "LIVE_STATUSES",
    "complete",
    "due",
    "overdue",
    "summary",
    "sweep_missed",
    "window_end",
]

REASONS = ("routine", "pre_session", "post_game", "deep_cut", "flood_build")
MIN_WINDOW_MINUTES = {
    "routine": 15,
    "pre_session": 15,
    "post_game": 20,
    "deep_cut": 45,
    "flood_build": 60,
}
MAX_WINDOW_MINUTES = 120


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


COMMANDS = (
    commands.cmd("resurfacing plan", "Plan a pass in a sheet window.", plan_pass),
    commands.cmd("resurfacing list", "List planned passes by time.", list_plans),
    commands.cmd("resurfacing show", "Show one planned pass.", show_plan),
    commands.cmd("resurfacing start", "Start a planned pass.", start_plan),
    commands.cmd("resurfacing cancel", "Cancel a planned pass.", cancel_plan),
    commands.cmd("resurfacing assign", "Assign an operator to a plan.", assign),
)
