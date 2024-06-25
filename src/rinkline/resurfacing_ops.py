"""Resurfacing plan completion, due lists, and sweeping.

Split from ``ice_quality`` so that module keeps ice checks; this
module owns executing resurfacing plans. Window arithmetic stays
in ``ice_quality``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.ice_quality import EARLY_COMPLETION_MINUTES, LIVE_STATUSES, window_end
from rinkline.store import Record, Spec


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


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("resurfacing complete", "Complete with log and sheet update.", complete),
    commands.cmd("resurfacing due", "Plans due within a horizon.", due),
    commands.cmd("resurfacing overdue", "Plans past their whole window.", overdue),
    commands.cmd("resurfacing sweep-missed", "Mark overdue plans missed.", sweep_missed),
    commands.cmd("resurfacing summary", "Completion rate over a window.", summary),
)
