"""Ice quality: checks, hardness readings, and temperature points.

Complete, due, overdue, sweep-missed, and summary for resurfacing
plans live in ``resurfacing_ops``; this module owns judging the
surface those plans produced. Quality rules unique to this slice:
- A check records smoothness out of 100, a crack count, and the
  surface temperature in exact tenths of a degree Celsius. The
  result is derived, never typed: pass needs smoothness 75+, at
  most 2 cracks, and a surface between -7.0 and -2.0 C; fail is
  smoothness under 50, more than 10 cracks, or a surface warmer
  than -1.0 C; everything between is advisory.
- A failing check books its own remedy: a deep-cut resurfacing
  plan two hours later, in the same transaction. If that window
  clashes with an existing plan the check still records and says
  the rework was blocked, rather than pretending it was booked.
- Hardness is measured in Shore D at a named location, and the
  band is derived: soft under 55 (edges dig in), sound 55-75,
  brittle over 75 (edges chatter and chip). The measurer is the
  authenticated actor, so a soft reading has an owner.
- Temperature points are taken per zone — centre, goal crease,
  boards, faceoff — at an exact depth in millimetres, in tenths
  of a degree. A point warmer than -1.0 C at the surface is
  flagged in the summary by zone, because one warm crease melts
  while the centre still reads fine.
- The latest check per sheet is viewer-safe because it carries
  no names; the full log, hardness, and temperature registers
  need an operator, and summaries need a manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.ice_quality_services import (
    BRITTLE_HARDNESS_SHORE_D,
    CHECK_SPEC,
    EARLY_COMPLETION_MINUTES,
    FAIL_CRACKS,
    FAIL_SMOOTHNESS,
    FAIL_TEMP_TENTHS_C,
    HARDNESS_SPEC,
    LIVE_STATUSES,
    PASS_MAX_CRACKS,
    PASS_SMOOTHNESS,
    PASS_TEMP_MAX_TENTHS_C,
    PASS_TEMP_MIN_TENTHS_C,
    REWORK_DELAY_HOURS,
    REWORK_WINDOW_MINUTES,
    SOFT_HARDNESS_SHORE_D,
    SPECS,
    TEMP_POINT_SPEC,
    TEMP_ZONES,
    WARM_POINT_TENTHS_C,
    hardness_band,
    record_hardness,
    record_temp_point,
    result_for,
    surface_summary,
    window_end,
)
from rinkline.store import Record

__all__ = [
    "BRITTLE_HARDNESS_SHORE_D",
    "CHECK_SPEC",
    "COMMANDS",
    "EARLY_COMPLETION_MINUTES",
    "FAIL_CRACKS",
    "FAIL_SMOOTHNESS",
    "FAIL_TEMP_TENTHS_C",
    "HARDNESS_SPEC",
    "LIVE_STATUSES",
    "PASS_MAX_CRACKS",
    "PASS_SMOOTHNESS",
    "PASS_TEMP_MAX_TENTHS_C",
    "PASS_TEMP_MIN_TENTHS_C",
    "REWORK_DELAY_HOURS",
    "REWORK_WINDOW_MINUTES",
    "SOFT_HARDNESS_SHORE_D",
    "SPECS",
    "TEMP_POINT_SPEC",
    "TEMP_ZONES",
    "WARM_POINT_TENTHS_C",
    "hardness_band",
    "record_hardness",
    "record_temp_point",
    "result_for",
    "surface_summary",
    "window_end",
]

# -- CLI layer -------------------------------------------------------
list_checks = commands.lister(
    "ice_quality_checks", order="checked_at", filters=("result",), int_filters=("sheet_id",)
)
list_hardness = commands.lister(
    "surface_hardness_readings", order="measured_at", filters=("status",), int_filters=("sheet_id",)
)
list_temp_points = commands.lister(
    "ice_temperature_points", order="measured_at", filters=("zone",), int_filters=("sheet_id",)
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
    rows = commands.window_rows(ctx.store, "ice_quality_checks", "checked_at", args)
    by_result = commands.counts_by(rows, "result", ("pass", "advisory", "fail"))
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


hardness_record = commands.delegate(
    record_hardness,
    "sheet_id:int",
    "measured_at",
    "@actor",
    "hardness_shore_d:int",
    "location",
)


temp_record = commands.delegate(
    record_temp_point,
    "sheet_id:int",
    "measured_at",
    "zone",
    "temp_tenths_c:int",
    "depth_mm:int",
)


surface = commands.delegate(surface_summary, "window")


COMMANDS = commands.registry(
    "ice-quality",
    ("check", "Check ice; failure books rework.", check_ice),
    ("list", "List quality checks by date.", list_checks),
    ("latest", "Latest result per sheet, no names.", latest_checks),
    ("summary", "Quality outcomes over a window.", quality_summary),
    ("hardness-record", "Record a hardness reading.", hardness_record),
    ("hardness", "Hardness readings.", list_hardness),
    ("temp-record", "Record a zone temperature point.", temp_record),
    ("temp-points", "Temperature points by zone.", list_temp_points),
    ("surface-summary", "Hardness and temperature summary (manager).", surface),
)


_MOVED = ("complete", "due", "overdue", "sweep_missed", "summary")


def __getattr__(name: str) -> Any:
    """Re-export handlers moved to resurfacing_ops without a cycle."""
    if name in _MOVED:
        from rinkline import resurfacing_ops

        return getattr(resurfacing_ops, name)
    raise AttributeError(name)
