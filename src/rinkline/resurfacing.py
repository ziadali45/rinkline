"""Planned resurfacing: schedule, blades, and operator endorsements.

The sheets slice logs passes that already happened; this slice
plans them and owns the machine side of the work. Rules unique
to planning:
- A plan owns a window (planned-at plus ``window_minutes``) on one
  sheet, and two live plans on that sheet may not overlap, so the
  resurfacer is never double-booked against itself. Back-to-back
  windows are fine; cancelled and missed plans free their slot.
- The reason sets a minimum window: a deep cut needs 45 minutes
  and a flood build 60, because rushing either ruins the surface
  the pass exists to fix. Routine passes may be as short as 15.
- Completing a plan is one transaction: the resurfacing log row,
  the sheet's new thickness, and the plan's completion with the
  log's id. Plans whose window has fully passed at an explicit
  date are swept to ``missed`` rather than lingering as planned.
- A blade is a serialised part: one fitted blade per machine,
  fitting a new one removes the old in the same transaction, and
  the edge angle is exact tenths of a degree (70.0-110.0). Passes
  are counted against the fitted blade, and a blade past 400
  passes is flagged worn in the blade list, because a dull blade
  tears ice instead of shaving it.
- Driving the resurfacer, edger, or forklift needs a live
  endorsement: assessed by name, valid exactly 365 days, one live
  endorsement per person per machine kind, suspendable by a
  manager after an incident. The check answers for an explicit
  date and names why not — missing, expired, or suspended — so a
  duty manager never guesses who may drive.
- Endorsement registers carry staff names and need a manager;
  blade state carries none and stays operator-visible.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.ice_quality import (
    LIVE_STATUSES,
    complete,
    due,
    overdue,
    summary,
    sweep_missed,
    window_end,
)
from rinkline.resurfacing_services import (
    BLADE_REASONS,
    BLADE_SPEC,
    BLADE_WORN_PASSES,
    ENDORSEMENT_DAYS,
    ENDORSEMENT_SPEC,
    MACHINE_KINDS,
    MAX_EDGE_ANGLE_TENTHS_DEG,
    MAX_WINDOW_MINUTES,
    MIN_EDGE_ANGLE_TENTHS_DEG,
    MIN_WINDOW_MINUTES,
    PLAN_SPEC,
    REASONS,
    SPECS,
    blade_worn,
    endorse_operator,
    endorsement_check,
    endorsement_expiry,
    endorsements_expiring,
    fit_blade,
    record_blade_passes,
)
from rinkline.store import Record

__all__ = [
    "BLADE_REASONS",
    "BLADE_SPEC",
    "BLADE_WORN_PASSES",
    "COMMANDS",
    "ENDORSEMENT_DAYS",
    "ENDORSEMENT_SPEC",
    "LIVE_STATUSES",
    "MACHINE_KINDS",
    "MAX_EDGE_ANGLE_TENTHS_DEG",
    "MAX_WINDOW_MINUTES",
    "MIN_EDGE_ANGLE_TENTHS_DEG",
    "MIN_WINDOW_MINUTES",
    "PLAN_SPEC",
    "REASONS",
    "SPECS",
    "blade_worn",
    "complete",
    "due",
    "endorse_operator",
    "endorsement_check",
    "endorsement_expiry",
    "endorsements_expiring",
    "fit_blade",
    "overdue",
    "record_blade_passes",
    "summary",
    "sweep_missed",
    "window_end",
]

# -- CLI layer -------------------------------------------------------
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
list_blades = commands.lister(
    "blade_changes", order="changed_at", filters=("machine_name", "status")
)
list_endorsements = commands.lister(
    "operator_endorsements",
    order="expires_at",
    filters=("machine_kind", "status"),
    int_filters=("staff_id",),
)
suspend_endorsement = commands.transitioner("operator_endorsements", "suspended")
reinstate_endorsement = commands.transitioner("operator_endorsements", "active")


@commands.options("id", "assigned_operator")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    plan = commands.get_guarded(
        ctx, "resurfacing_schedules", args, LIVE_STATUSES, "plan #{id} is {status}"
    )
    operator = commands.require(args, "assigned_operator")
    return ctx.store.update(
        "resurfacing_schedules", int(plan["id"]), {"assigned_operator": operator}
    )


blade_fit = commands.delegate(
    fit_blade,
    "machine_name",
    "blade_serial",
    "changed_at",
    "@actor",
    "reason",
    "edge_angle_tenths_deg:int",
)


blade_passes = commands.delegate(record_blade_passes, "machine_name", "passes:int")


endorse = commands.delegate(
    endorse_operator,
    "staff_id:int",
    "machine_kind",
    "endorsed_at",
    "assessor_name",
)


endorsement_check_cmd = commands.delegate(
    endorsement_check,
    "staff_id:int",
    "machine_kind",
    "at:date",
)


endorsements_expiring_cmd = commands.delegate(
    endorsements_expiring,
    "at:date",
    "within_days:int=30",
)


COMMANDS = commands.registry(
    "resurfacing",
    ("plan", "Plan a pass in a sheet window.", plan_pass),
    ("list", "List planned passes by time.", list_plans),
    ("show", "Show one planned pass.", show_plan),
    ("start", "Start a planned pass.", start_plan),
    ("cancel", "Cancel a planned pass.", cancel_plan),
    ("assign", "Assign an operator to a plan.", assign),
    ("blade-fit", "Fit a blade; old blade removed.", blade_fit),
    ("blade-passes", "Count passes against the fitted blade.", blade_passes),
    ("blades", "Blade register by machine.", list_blades),
    ("endorse", "Endorse an operator (manager).", endorse),
    ("endorsements", "Operator endorsements (manager).", list_endorsements),
    ("endorsement-suspend", "Suspend an endorsement (manager).", suspend_endorsement),
    ("endorsement-reinstate", "Reinstate an endorsement (manager).", reinstate_endorsement),
    ("endorsement-check", "May this person drive at a date?", endorsement_check_cmd),
    ("endorsements-expiring", "Endorsements expiring soon (manager).", endorsements_expiring_cmd),
)
