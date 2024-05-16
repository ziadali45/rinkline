"""Ammonia plant safety: detector checks, levels, and actions.

The refrigeration plant runs on ammonia, so detector readings are
a safety record, not telemetry trivia.

Rules unique to this slice:
- A reading classifies by parts per million against fixed lines:
  under 25 normal, 25-34 warning (ventilate and investigate),
  35-299 alarm (evacuate the plant room), 300 and over emergency
  (the IDLH line; call it in). The level is derived on the record,
  never typed, and non-normal checks open as ``action_required``.
- The checker is the authenticated actor. A check whose detector
  calibration due date has passed at the explicit check date is
  refused: an uncalibrated detector reading is worse than none,
  because it looks like evidence.
- Actions (ventilated, isolated, evacuated, called out) attach to
  a check with their own explicit stamps and actor attribution.
  Clearing a check needs a manager and a recorded action, so an
  alarm cannot be waved away with no trail.
- Alerts are the latest non-normal check per plant zone that has
  not been cleared. Calibration due lists zones whose latest
  check shows calibration expiring within N days.
- Safety data is not sensitive: reads are viewer-safe, recording
  needs an operator, clearing needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, ref, stamp, status, text

ZONES = ("plant_room", "compressor_hall", "pit", "roof_plant", "loading_bay")
WARNING_PPM = 25.0
ALARM_PPM = 35.0
EMERGENCY_PPM = 300.0
MAX_PPM = 5_000.0
ACTIONS = ("ventilated", "isolated", "evacuated", "called_out", "rechecked")
LEVELS = ("normal", "warning", "alarm", "emergency")


def classify_ppm(detector_ppm: float) -> str:
    """Safety level for one detector reading, exact thresholds."""
    if detector_ppm < 0 or detector_ppm > MAX_PPM:
        raise ValidationError(f"detector_ppm must be 0-{MAX_PPM:g}: {detector_ppm:g}")
    if detector_ppm >= EMERGENCY_PPM:
        return "emergency"
    if detector_ppm >= ALARM_PPM:
        return "alarm"
    if detector_ppm >= WARNING_PPM:
        return "warning"
    return "normal"


def _validate_check(_store: Store, values: Record) -> None:
    level = classify_ppm(float(values["detector_ppm"]))
    values["level"] = level
    if values["status"] == "recorded" and level != "normal":
        values["status"] = "action_required"
    checked = parse_ts(str(values["checked_at"]), "checked_at")
    due = parse_ts(str(values["calibration_due_at"]), "calibration_due_at")
    if checked > due:
        raise ConflictError(
            f"detector calibration expired at {values['calibration_due_at']}; reading refused"
        )


def _validate_action(store: Store, values: Record) -> None:
    check = store.get("ammonia_checks", int(values["check_id"]))
    if parse_ts(str(values["acted_at"])) < parse_ts(str(check["checked_at"])):
        raise ValidationError("acted_at is before the check it answers")


CHECK_SPEC = Spec(
    table="ammonia_checks",
    fields=(
        text("plant_zone", choices=ZONES),
        stamp("checked_at"),
        Field("detector_ppm", "float", minimum=0, maximum=MAX_PPM),
        text("level", choices=LEVELS, default="normal"),
        text("checker_name"),
        stamp("calibration_due_at"),
        status("recorded", ("recorded", "action_required", "cleared")),
    ),
    transitions={"action_required": ("cleared",), "recorded": ("cleared",)},
    before_create=_validate_check,
)

ACTION_SPEC = Spec(
    table="ammonia_actions",
    fields=(
        ref("check_id"),
        text("action", choices=ACTIONS),
        stamp("acted_at"),
        text("actor_name"),
        status("recorded", ("recorded",)),
    ),
    before_create=_validate_action,
)

SPECS = {spec.table: spec for spec in (CHECK_SPEC, ACTION_SPEC)}

list_checks = commands.lister(
    "ammonia_checks", order="checked_at", filters=("plant_zone", "level", "status")
)
list_actions = commands.lister(
    "ammonia_actions", order="acted_at", filters=("action",), int_filters=("check_id",)
)


@commands.options("plant_zone", "checked_at", "detector_ppm", "calibration_due_at")
def record_check(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "ammonia_checks",
        {
            "plant_zone": commands.require(args, "plant_zone"),
            "checked_at": commands.require(args, "checked_at"),
            "detector_ppm": commands.require_float(args, "detector_ppm"),
            "checker_name": ctx.actor.name,
            "calibration_due_at": commands.require(args, "calibration_due_at"),
        },
    )


@commands.options("check_id", "action", "acted_at")
def record_action(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "ammonia_actions",
        {
            "check_id": commands.require_int(args, "check_id"),
            "action": commands.require(args, "action"),
            "acted_at": commands.require(args, "acted_at"),
            "actor_name": ctx.actor.name,
        },
    )


@commands.options("id", "at")
def clear_check(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a check (manager) once an action is on record."""
    check = commands.get_guarded(
        ctx,
        "ammonia_checks",
        args,
        ("recorded", "action_required"),
        "check #{id} is {status}",
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(check["checked_at"])):
        raise ValidationError("clear date is before the check")
    actions = ctx.store.list("ammonia_actions", where={"check_id": check["id"]})
    if check["level"] != "normal" and not actions:
        raise ConflictError(
            f"{check['level']} check #{check['id']} needs a recorded action before clearing"
        )
    done = ctx.store.transition("ammonia_checks", int(check["id"]), "cleared")
    done["actions_recorded"] = len(actions)
    return done


def _latest_by_zone(ctx: commands.Context) -> dict[str, Record]:
    latest: dict[str, Record] = {}
    for row in ctx.store.list("ammonia_checks", order="checked_at"):
        latest[str(row["plant_zone"])] = row
    return latest


@commands.options()
def alerts(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest uncleared non-normal check per zone."""
    latest = _latest_by_zone(ctx)
    rows: list[Record] = []
    for zone in sorted(latest):
        row = latest[zone]
        if row["level"] != "normal" and row["status"] != "cleared":
            rows.append(row)
    return rows


@commands.options("at", "days")
def calibration_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Zones whose detector calibration expires within N days."""
    at = commands.require_date(args, "at")
    days = commands.optional_int(args, "days", 14)
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    horizon = at + timedelta(days=days)
    rows: list[Record] = []
    for zone, row in sorted(_latest_by_zone(ctx).items()):
        due = parse_ts(str(row["calibration_due_at"]))
        if due <= horizon:
            rows.append(
                {
                    "plant_zone": zone,
                    "calibration_due_at": row["calibration_due_at"],
                    "days_left": (due - at).days,
                    "overdue": due < at,
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Reading levels and peaks over an explicit window."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("ammonia_checks", order="checked_at")
        if start <= parse_ts(str(row["checked_at"])) < end
    ]
    by_level: dict[str, int] = {}
    peak_by_zone: dict[str, float] = {}
    for row in rows:
        by_level[str(row["level"])] = by_level.get(str(row["level"]), 0) + 1
        zone = str(row["plant_zone"])
        peak_by_zone[zone] = max(peak_by_zone.get(zone, 0.0), float(row["detector_ppm"]))
    return {
        "checks": len(rows),
        "by_level": by_level,
        "peak_ppm_by_zone": peak_by_zone,
        "uncleared": sum(1 for row in rows if row["status"] == "action_required"),
    }


COMMANDS = (
    commands.cmd("ammonia record", "Record a detector check; level derived.", record_check),
    commands.cmd("ammonia list", "List detector checks.", list_checks),
    commands.cmd("ammonia alerts", "Latest uncleared alert per zone.", alerts),
    commands.cmd("ammonia act", "Record an action against a check.", record_action),
    commands.cmd("ammonia actions", "List recorded actions.", list_actions),
    commands.cmd("ammonia clear", "Clear a check (manager, action needed).", clear_check),
    commands.cmd("ammonia calibration-due", "Calibration expiring within N days.", calibration_due),
    commands.cmd("ammonia summary", "Levels and peaks over a window.", summary),
)
