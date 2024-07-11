"""Food safety: cold-chain temperatures and probe calibration.

Rules unique to this slice:
- Temperatures are integer tenths of a degree Celsius, so a fridge
  at 5.0 C and one at 5.1 C are different facts and the limit
  comparison is exact, never a float wobble.
- Each probe point declares its own band by kind: chillers hold at
  or below 50 tenths, freezers at or below -180, hot holding at
  or above 630. A reading outside the band is a breach and must
  carry a corrective action; a breach without one refuses to save.
- Three breaches at one point inside seven days escalate the point
  to quarantined: it accepts no further readings until a manager
  returns it to service, because repeated warm fridges are a
  pattern, not bad luck.
- Probes themselves are calibrated on an interval; a reading taken
  with an overdue probe records but flags, and the calibration-due
  list names the probe, not the person who used it.
- Readings are operational: latest status per point is
  viewer-safe, recording needs an operator, quarantine release and
  the breach report need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, ref, stamp, status, text

POINT_KINDS = ("chiller", "freezer", "hot_hold", "ambient_store")
BANDS_TENTHS_C = {
    "chiller": (None, 50),
    "freezer": (None, -180),
    "hot_hold": (630, None),
    "ambient_store": (None, 250),
}
BREACH_ESCALATION_COUNT = 3
BREACH_WINDOW_DAYS = 7


def in_band(kind: str, tenths_c: int) -> bool:
    """Exact band check in integer tenths of a degree."""
    if kind not in BANDS_TENTHS_C:
        raise ValidationError(f"unknown probe point kind {kind!r}")
    low, high = BANDS_TENTHS_C[kind]
    if low is not None and tenths_c < low:
        return False
    return high is None or tenths_c <= high


def _validate_point(_store: Store, values: Record) -> None:
    if int(values["calibration_interval_days"]) < 7:
        raise ValidationError("probe calibration interval is at least 7 days")


def _validate_reading(store: Store, values: Record) -> None:
    point = store.get("probe_points", int(values["point_id"]))
    if values["status"] == "recorded" and point["status"] == "quarantined":
        raise ConflictError(f"probe point {point['code']} is quarantined")
    if values["status"] == "recorded" and point["status"] == "retired":
        raise ConflictError(f"probe point {point['code']} is retired")
    breach = not in_band(str(point["kind"]), int(values["temp_tenths_c"]))
    if breach and not str(values.get("corrective_action") or "").strip():
        raise ValidationError("a temperature breach needs a corrective_action")


def _classify_reading(store: Store, values: Record) -> None:
    _validate_reading(store, values)
    point = store.get("probe_points", int(values["point_id"]))
    values["breach"] = 0 if in_band(str(point["kind"]), int(values["temp_tenths_c"])) else 1
    read_at = parse_ts(str(values["read_at"]))
    calibrated = parse_ts(str(point["probe_calibrated_at"]))
    due = calibrated + timedelta(days=int(point["calibration_interval_days"]))
    values["probe_overdue"] = 1 if read_at > due else 0


POINT_SPEC = Spec(
    table="probe_points",
    fields=(
        text("code", max_length=24),
        text("kind", choices=POINT_KINDS),
        text("location", max_length=60),
        stamp("probe_calibrated_at"),
        count("calibration_interval_days", minimum=1, maximum=730),
        status("in_service", ("in_service", "quarantined", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("quarantined", "retired"),
        "quarantined": ("in_service", "retired"),
    },
    validate=_validate_point,
)

READING_SPEC = Spec(
    table="temperature_readings",
    fields=(
        ref("point_id"),
        stamp("read_at"),
        Field("temp_tenths_c", "int", minimum=-500, maximum=1_200),
        count("breach", maximum=1, default=0),
        count("probe_overdue", maximum=1, default=0),
        text("corrective_action", max_length=200, required=False),
        text("reader_name", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_classify_reading,
    before_update=_validate_reading,
)

SPECS = {spec.table: spec for spec in (POINT_SPEC, READING_SPEC)}


@commands.options()
def bands(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Temperature bands in tenths of a degree; viewer-safe."""
    return {
        "bands_tenths_c": {
            kind: {"min": low, "max": high} for kind, (low, high) in BANDS_TENTHS_C.items()
        },
        "breach_escalation": {
            "count": BREACH_ESCALATION_COUNT,
            "window_days": BREACH_WINDOW_DAYS,
        },
    }


add_point = commands.creator(
    "probe_points",
    ("code", "kind", "location", "probe_calibrated_at", "calibration_interval_days"),
)
list_points = commands.lister("probe_points", order="code", filters=("kind", "status"))


@commands.options("point_id", "read_at", "temp_tenths_c", "corrective_action", "reader_name")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "point_id": commands.require_int(args, "point_id"),
        "read_at": commands.require(args, "read_at"),
        "temp_tenths_c": commands.require_int(args, "temp_tenths_c"),
        "reader_name": commands.require(args, "reader_name"),
    }
    if args.get("corrective_action"):
        values["corrective_action"] = args["corrective_action"]
    with ctx.store.transaction():
        reading = ctx.store.create("temperature_readings", values)
        if int(reading["breach"]):
            _maybe_quarantine(ctx, int(values["point_id"]), parse_ts(str(values["read_at"])))
        return reading


def _maybe_quarantine(ctx: commands.Context, point_id: int, at: object) -> None:
    from datetime import datetime

    assert isinstance(at, datetime)
    window_start = at - timedelta(days=BREACH_WINDOW_DAYS)
    breaches = [
        row
        for row in ctx.store.list("temperature_readings", where={"point_id": point_id})
        if row["status"] == "recorded"
        and int(row["breach"])
        and window_start <= parse_ts(str(row["read_at"])) <= at
    ]
    point = ctx.store.get("probe_points", point_id)
    if len(breaches) >= BREACH_ESCALATION_COUNT and point["status"] == "in_service":
        ctx.store.transition("probe_points", point_id, "quarantined")


@commands.options("id", "at", "probe_calibrated_at")
def calibrate(ctx: commands.Context, args: commands.Args) -> Record:
    point = commands.get_guarded(
        ctx,
        "probe_points",
        args,
        ("in_service", "quarantined"),
        "probe point #{id} is {status}",
    )
    at = commands.require_date(args, "at")
    calibrated = commands.require_date(args, "probe_calibrated_at")
    if calibrated > at:
        raise ValidationError("calibration cannot be dated in the future")
    return ctx.store.update(
        "probe_points", int(point["id"]), {"probe_calibrated_at": args["probe_calibrated_at"]}
    )


@commands.options("id", "at")
def release(ctx: commands.Context, args: commands.Args) -> Record:
    """Manager returns a quarantined point after a clean reading plan."""
    point = commands.get_guarded(
        ctx, "probe_points", args, ("quarantined",), "probe point #{id} is {status}"
    )
    commands.require_date(args, "at")
    return ctx.store.transition("probe_points", int(point["id"]), "in_service")


@commands.options("at")
def calibration_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for point in ctx.store.list("probe_points", order="code"):
        if point["status"] == "retired":
            continue
        due = parse_ts(str(point["probe_calibrated_at"])) + timedelta(
            days=int(point["calibration_interval_days"])
        )
        if at >= due:
            rows.append(
                {
                    "code": point["code"],
                    "kind": point["kind"],
                    "days_overdue": (at - due).days,
                }
            )
    return rows


@commands.options("at")
def latest(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Latest reading per point; viewer-safe operational status."""
    commands.require_date(args, "at")
    rows: list[Record] = []
    for point in ctx.store.list("probe_points", order="code"):
        readings = [
            row
            for row in ctx.store.list(
                "temperature_readings", where={"point_id": point["id"]}, order="read_at"
            )
            if row["status"] == "recorded"
        ]
        last = readings[-1] if readings else None
        rows.append(
            {
                "code": point["code"],
                "kind": point["kind"],
                "status": point["status"],
                "temp_tenths_c": last["temp_tenths_c"] if last else None,
                "breach": bool(int(last["breach"])) if last else False,
                "read_at": last["read_at"] if last else None,
            }
        )
    return rows


@commands.options("from", "to")
def breaches(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Breach readings with corrective actions (manager)."""
    rows = commands.window_rows(ctx.store, "temperature_readings", "read_at", args)
    codes = {int(row["id"]): str(row["code"]) for row in ctx.store.list("probe_points")}
    result: list[Record] = []
    for row in rows:
        if row["status"] == "recorded" and int(row["breach"]):
            row["point_code"] = codes.get(int(row["point_id"]), "?")
            result.append(row)
    return result


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = [
        row
        for row in commands.window_rows(ctx.store, "temperature_readings", "read_at", args)
        if row["status"] == "recorded"
    ]
    return {
        "readings": len(rows),
        "breaches": sum(int(row["breach"]) for row in rows),
        "probe_overdue_readings": sum(int(row["probe_overdue"]) for row in rows),
        "points_quarantined": ctx.store.count("probe_points", where={"status": "quarantined"}),
        "points_in_service": ctx.store.count("probe_points", where={"status": "in_service"}),
    }


COMMANDS = (
    commands.cmd("foodsafety bands", "Temperature bands by point kind.", bands),
    commands.cmd("foodsafety point-add", "Add a probe point (manager).", add_point),
    commands.cmd("foodsafety points", "List probe points.", list_points),
    commands.cmd("foodsafety record", "Record a temperature reading.", record),
    commands.cmd("foodsafety calibrate", "Record probe calibration.", calibrate),
    commands.cmd("foodsafety release", "Release a quarantined point (manager).", release),
    commands.cmd("foodsafety calibration-due", "Probes past calibration.", calibration_due),
    commands.cmd("foodsafety latest", "Latest reading per point.", latest),
    commands.cmd("foodsafety breaches", "Breach report (manager).", breaches),
    commands.cmd("foodsafety summary", "Reading totals (manager).", summary),
)
