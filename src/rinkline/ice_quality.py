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

from datetime import datetime, timedelta
from typing import Any

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Store, count, ref, spec, stamp, status, text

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
SOFT_HARDNESS_SHORE_D = 55
BRITTLE_HARDNESS_SHORE_D = 75
TEMP_ZONES = ("centre", "goal_crease", "boards", "faceoff")
WARM_POINT_TENTHS_C = -10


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


def hardness_band(hardness_shore_d: int) -> str:
    """Derived hardness band: soft, sound, or brittle."""
    if not 0 <= hardness_shore_d <= 100:
        raise ValidationError(f"hardness_shore_d must be 0-100: {hardness_shore_d}")
    if hardness_shore_d < SOFT_HARDNESS_SHORE_D:
        return "soft"
    return "brittle" if hardness_shore_d > BRITTLE_HARDNESS_SHORE_D else "sound"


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


def _validate_hardness(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    hardness_band(int(values["hardness_shore_d"]))


def _validate_temp_point(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    if int(values["depth_mm"]) > 60:
        raise ValidationError("depth_mm cannot pass the 60 mm ice slab")


CHECK_SPEC = spec(
    "ice_quality_checks",
    sheet_id=ref(),
    plan_id=count(minimum=1, required=False),
    checked_at=stamp(),
    checker_name=text(),
    smoothness_score=count(maximum=100),
    crack_count=count(maximum=1_000, default=0),
    surface_temp_tenths_c=Field("surface_temp_tenths_c", "int", minimum=-100, maximum=50),
    result=text(choices=("pass", "advisory", "fail"), default="pass"),
    notes=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded",)),
    before_create=_validate_check,
)

HARDNESS_SPEC = spec(
    "surface_hardness_readings",
    sheet_id=ref(),
    measured_at=stamp(),
    measured_by=text(),
    hardness_shore_d=count(maximum=100),
    location=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_hardness,
)

TEMP_POINT_SPEC = spec(
    "ice_temperature_points",
    sheet_id=ref(),
    measured_at=stamp(),
    zone=text(choices=TEMP_ZONES),
    temp_tenths_c=Field("temp_tenths_c", "int", minimum=-100, maximum=50),
    depth_mm=count(maximum=60),
    status=status("recorded", ("recorded",)),
    validate=_validate_temp_point,
)

SPECS = {s.table: s for s in (CHECK_SPEC, HARDNESS_SPEC, TEMP_POINT_SPEC)}


# -- service layer ---------------------------------------------------
def record_hardness(
    store: Store,
    sheet_id: int,
    measured_at: str,
    measured_by: str,
    hardness_shore_d: int,
    location: str,
) -> Record:
    """Record a hardness reading; band derived, measurer stamped."""
    parse_ts(measured_at, "measured_at")
    entry = store.create(
        "surface_hardness_readings",
        {
            "sheet_id": sheet_id,
            "measured_at": measured_at,
            "measured_by": measured_by,
            "hardness_shore_d": hardness_shore_d,
            "location": location,
        },
    )
    entry["band"] = hardness_band(hardness_shore_d)
    return entry


def record_temp_point(
    store: Store,
    sheet_id: int,
    measured_at: str,
    zone: str,
    temp_tenths_c: int,
    depth_mm: int,
) -> Record:
    """Record a zone temperature point at an exact depth."""
    parse_ts(measured_at, "measured_at")
    entry = store.create(
        "ice_temperature_points",
        {
            "sheet_id": sheet_id,
            "measured_at": measured_at,
            "zone": zone,
            "temp_tenths_c": temp_tenths_c,
            "depth_mm": depth_mm,
        },
    )
    entry["warm"] = temp_tenths_c > WARM_POINT_TENTHS_C
    return entry


def surface_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hardness bands and warm zones over a window (manager)."""
    hardness = store.list_between(
        "surface_hardness_readings",
        "measured_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    points = store.list_between(
        "ice_temperature_points", "measured_at", format_ts(start), format_ts(end)
    )
    warm = [row for row in points if int(row["temp_tenths_c"]) > WARM_POINT_TENTHS_C]
    return {
        "hardness_readings": len(hardness),
        "hardness_by_band": {
            band: sum(1 for row in hardness if hardness_band(int(row["hardness_shore_d"])) == band)
            for band in ("soft", "sound", "brittle")
        },
        "average_hardness_shore_d": (
            round(sum(int(row["hardness_shore_d"]) for row in hardness) / len(hardness), 2)
            if hardness
            else None
        ),
        "temp_points": len(points),
        "warm_points": len(warm),
        "warm_by_zone": commands.counts_by(warm, "zone", TEMP_ZONES),
        "warmest_tenths_c": max((int(row["temp_tenths_c"]) for row in points), default=None),
        "coldest_tenths_c": min((int(row["temp_tenths_c"]) for row in points), default=None),
    }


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


@commands.options("sheet_id", "measured_at", "hardness_shore_d", "location")
def hardness_record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a hardness reading; band derived."""
    return record_hardness(
        ctx.store,
        commands.require_int(args, "sheet_id"),
        commands.require(args, "measured_at"),
        ctx.actor.name,
        commands.require_int(args, "hardness_shore_d"),
        commands.require(args, "location"),
    )


@commands.options("sheet_id", "measured_at", "zone", "temp_tenths_c", "depth_mm")
def temp_record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a zone temperature point."""
    return record_temp_point(
        ctx.store,
        commands.require_int(args, "sheet_id"),
        commands.require(args, "measured_at"),
        commands.require(args, "zone"),
        commands.require_int(args, "temp_tenths_c"),
        commands.require_int(args, "depth_mm"),
    )


@commands.options("from", "to")
def surface(ctx: commands.Context, args: commands.Args) -> Record:
    """Hardness and temperature summary over a window (manager)."""
    start, end = commands.date_window(args)
    return surface_summary(ctx.store, start, end)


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
