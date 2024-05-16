"""Resurfacing completion, schedule reports, and ice quality checks.

Complete, due, overdue, sweep-missed, and summary moved here from
``resurfacing`` so that module keeps planning; this module owns
closing plans out and judging the surface they produced.

Quality rules unique to this slice:
- A check records smoothness out of 100, a crack count, and the
  surface temperature in exact tenths of a degree Celsius. The
  result is derived, never typed: pass needs smoothness 75+,
  at most 2 cracks, and a surface between -7.0 and -2.0 C; fail
  is smoothness under 50, more than 10 cracks, or a surface
  warmer than -1.0 C; everything between is advisory.
- A failing check books its own remedy: a deep-cut resurfacing
  plan two hours later, in the same transaction. If that window
  clashes with an existing plan the check still records and says
  the rework was blocked, rather than pretending it was booked.
- A check may name the plan it inspected, and then the plan must
  belong to the same sheet, so quality history cannot be attached
  to the wrong ice. The latest check per sheet is viewer-safe
  because it carries no names; the full log needs an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, ref, stamp, status, text

LIVE_STATUSES = ("planned", "in_progress")
EARLY_COMPLETION_MINUTES = 60

PASS_SMOOTHNESS = 75
FAIL_SMOOTHNESS = 50
PASS_MAX_CRACKS = 2
FAIL_CRACKS = 10
PASS_TEMP_MIN_TENTHS_C = -70
PASS_TEMP_MAX_TENTHS_C = -20
FAIL_TEMP_TENTHS_C = -10
REWORK_DELAY_HOURS = 2
REWORK_WINDOW_MINUTES = 45


def window_end(plan: Record) -> str:
    starts = parse_ts(str(plan["planned_at"]))
    return format_ts(starts + timedelta(minutes=int(plan["window_minutes"])))


def result_for(smoothness_score: int, crack_count: int, surface_temp_tenths_c: int) -> str:
    """Derived quality result from the three exact measurements."""
    if not 0 <= smoothness_score <= 100:
        raise ValidationError(f"smoothness_score must be 0-100: {smoothness_score}")
    if crack_count < 0:
        raise ValidationError("crack_count must not be negative")
    if (
        smoothness_score < FAIL_SMOOTHNESS
        or crack_count > FAIL_CRACKS
        or surface_temp_tenths_c > FAIL_TEMP_TENTHS_C
    ):
        return "fail"
    if (
        smoothness_score >= PASS_SMOOTHNESS
        and crack_count <= PASS_MAX_CRACKS
        and PASS_TEMP_MIN_TENTHS_C <= surface_temp_tenths_c <= PASS_TEMP_MAX_TENTHS_C
    ):
        return "pass"
    return "advisory"


def _validate_check(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if values.get("plan_id") is not None:
        plan = store.get("resurfacing_schedules", int(values["plan_id"]))
        if int(plan["sheet_id"]) != int(sheet["id"]):
            raise ValidationError(
                f"plan #{plan['id']} is for sheet #{plan['sheet_id']}, not #{sheet['id']}"
            )
    values["result"] = result_for(
        int(values["smoothness_score"]),
        int(values["crack_count"]),
        int(values["surface_temp_tenths_c"]),
    )


CHECK_SPEC = Spec(
    table="ice_quality_checks",
    fields=(
        ref("sheet_id"),
        count("plan_id", minimum=1, required=False),
        stamp("checked_at"),
        text("checker_name"),
        count("smoothness_score", maximum=100),
        count("crack_count", maximum=1_000, default=0),
        Field("surface_temp_tenths_c", "int", minimum=-100, maximum=50),
        text("result", choices=("pass", "advisory", "fail"), default="pass"),
        text("notes", 300, required=False, default=""),
        status("recorded", ("recorded",)),
    ),
    before_create=_validate_check,
)

SPECS = {CHECK_SPEC.table: CHECK_SPEC}

list_checks = commands.lister(
    "ice_quality_checks", order="checked_at", filters=("result",), int_filters=("sheet_id",)
)


@commands.options(
    "sheet_id",
    "plan_id",
    "checked_at",
    "smoothness_score",
    "crack_count",
    "surface_temp_tenths_c",
    "notes",
)
def check_ice(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a quality check; failure books a deep-cut rework plan."""
    values: dict[str, object] = {
        "sheet_id": commands.require_int(args, "sheet_id"),
        "checked_at": commands.require(args, "checked_at"),
        "checker_name": ctx.actor.name,
        "smoothness_score": commands.require_int(args, "smoothness_score"),
        "crack_count": commands.optional_int(args, "crack_count", 0),
        "surface_temp_tenths_c": commands.require_int(args, "surface_temp_tenths_c"),
        "notes": args.get("notes", ""),
    }
    if "plan_id" in args:
        values["plan_id"] = commands.require_int(args, "plan_id")
    with ctx.store.transaction():
        entry = ctx.store.create("ice_quality_checks", values)
        entry["rework_plan_id"] = None
        if entry["result"] == "fail":
            planned_at = parse_ts(str(entry["checked_at"])) + timedelta(hours=REWORK_DELAY_HOURS)
            try:
                with ctx.store.transaction():
                    plan = ctx.store.create(
                        "resurfacing_schedules",
                        {
                            "sheet_id": entry["sheet_id"],
                            "planned_at": format_ts(planned_at),
                            "window_minutes": REWORK_WINDOW_MINUTES,
                            "reason": "deep_cut",
                            "notes": f"rework for failed quality check #{entry['id']}",
                        },
                    )
                entry["rework_plan_id"] = plan["id"]
                entry["rework_planned_at"] = plan["planned_at"]
            except ConflictError as exc:
                entry["rework_blocked"] = exc.message
    return entry


@commands.options()
def latest_checks(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest result per sheet, no checker names: viewer-safe."""
    latest: dict[int, Record] = {}
    for row in ctx.store.list("ice_quality_checks", order="checked_at"):
        latest[int(row["sheet_id"])] = row
    rows: list[Record] = []
    for sheet in ctx.store.list("ice_sheets", order="name"):
        latest_row: Record | None = latest.get(int(sheet["id"]))
        rows.append(
            {
                "sheet_id": sheet["id"],
                "sheet_name": sheet["name"],
                "result": latest_row["result"] if latest_row else None,
                "smoothness_score": latest_row["smoothness_score"] if latest_row else None,
                "crack_count": latest_row["crack_count"] if latest_row else None,
                "surface_temp_tenths_c": latest_row["surface_temp_tenths_c"]
                if latest_row
                else None,
                "checked_at": latest_row["checked_at"] if latest_row else None,
            }
        )
    return rows


@commands.options("from", "to")
def quality_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Quality outcomes over an explicit window (manager)."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("ice_quality_checks", order="checked_at")
        if start <= parse_ts(str(row["checked_at"])) < end
    ]
    by_result = {"pass": 0, "advisory": 0, "fail": 0}
    for row in rows:
        by_result[str(row["result"])] += 1
    return {
        "checks": len(rows),
        "by_result": by_result,
        "pass_rate": round(by_result["pass"] / len(rows), 4) if rows else None,
        "average_smoothness": (
            round(sum(int(row["smoothness_score"]) for row in rows) / len(rows), 2)
            if rows
            else None
        ),
        "total_cracks": sum(int(row["crack_count"]) for row in rows),
        "warmest_tenths_c": (
            max(int(row["surface_temp_tenths_c"]) for row in rows) if rows else None
        ),
    }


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
    commands.cmd("resurfacing complete", "Complete with log and sheet update.", complete),
    commands.cmd("resurfacing due", "Plans due within a horizon.", due),
    commands.cmd("resurfacing overdue", "Plans past their whole window.", overdue),
    commands.cmd("resurfacing sweep-missed", "Mark overdue plans missed.", sweep_missed),
    commands.cmd("resurfacing summary", "Completion rate over a window.", summary),
    commands.cmd("ice-quality check", "Check ice; failure books rework.", check_ice),
    commands.cmd("ice-quality list", "List quality checks by date.", list_checks),
    commands.cmd("ice-quality latest", "Latest result per sheet, no names.", latest_checks),
    commands.cmd("ice-quality summary", "Quality outcomes over a window.", quality_summary),
)
