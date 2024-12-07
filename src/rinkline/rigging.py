"""Event rigging: points, loads, and safety factors.

Rules unique to this slice:
- Every rigging point has a rated capacity in kilograms. A hung
  load may use at most half the rating (a 2:1 factor on the point
  itself, before the equipment's own factors), so a 500 kg point
  carries 250 kg of lighting, not 499.
- Loads are exact kilograms in tenths, summed per point across
  every item hung on it; adding a speaker that takes the point
  past its working limit is refused with the overage stated.
- Points are inspected yearly and after any shock load; a point
  past inspection cannot take a new load.
- The rigger is named and their qualification expiry recorded; an
  expired qualification cannot sign a load.
- Load registers name contractors and weights: manager reads,
  operator records under a manager-approved plan.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SAFETY_DIVISOR = 2
INSPECTION_DAYS = 365
EQUIPMENT = ("lighting_truss", "speaker_array", "banner", "scoreboard_rig", "camera", "other")


def working_limit_tenths_kg(rated_kg: int) -> int:
    if rated_kg < 1:
        raise ValidationError("rated_kg must be at least 1")
    return rated_kg * 10 // SAFETY_DIVISOR


def utilisation_bps(rated_kg: int, load_tenths_kg: int) -> int:
    limit = working_limit_tenths_kg(rated_kg)
    if load_tenths_kg < 0:
        raise ValidationError("load must not be negative")
    return load_tenths_kg * 10_000 // limit


def _point(store: Store, point_id: int) -> Record:
    return store.get("rigging_points", point_id)


def current_load_tenths_kg(store: Store, point_id: int) -> int:
    return sum(
        int(row["load_tenths_kg"])
        for row in store.list("rigging_loads", where={"point_id": point_id})
        if row["status"] == "hung"
    )


def _validate_point(_store: Store, values: Record) -> None:
    if int(values["rated_kg"]) < 50:
        raise ValidationError("a rigging point is rated at least 50 kg")


def _validate_load(store: Store, values: Record) -> None:
    if not creating(values):
        return
    point = _point(store, int(values["point_id"]))
    if point["status"] != "in_service":
        raise ConflictError(f"point #{point['id']} is {point['status']}")
    hung_at = parse_ts(str(values["hung_at"]), "hung_at")
    inspected = parse_ts(str(point["inspected_at"]))
    if hung_at > inspected + timedelta(days=INSPECTION_DAYS):
        raise ConflictError(f"point #{point['id']} inspection lapsed before this load")
    if hung_at > parse_ts(str(values["rigger_qualified_until"])):
        raise ConflictError("the rigger's qualification has expired")
    limit = working_limit_tenths_kg(int(point["rated_kg"]))
    total = current_load_tenths_kg(store, int(point["id"])) + int(values["load_tenths_kg"])
    if total > limit:
        raise ValidationError(
            f"point working limit is {limit} tenths kg; this load takes it to "
            f"{total}, over by {total - limit}"
        )


def _validate_inspection(store: Store, values: Record) -> None:
    point = _point(store, int(values["point_id"]))
    if parse_ts(str(values["inspected_at"])) < parse_ts(str(point["installed_at"])):
        raise ValidationError("inspected_at cannot precede installed_at")
    if values["result"] == "fail" and not str(values["defect"]).strip():
        raise ValidationError("a failed inspection names the defect")


POINT_SPEC = spec(
    "rigging_points",
    code=text(max_length=20),
    location=text(max_length=80),
    rated_kg=count(minimum=50, maximum=10_000),
    installed_at=stamp(),
    inspected_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_point,
)

LOAD_SPEC = spec(
    "rigging_loads",
    point_id=ref(),
    equipment=text(choices=EQUIPMENT),
    description=text(max_length=120),
    load_tenths_kg=count(minimum=1, maximum=100_000),
    hung_at=stamp(),
    struck_at=stamp(required=False),
    rigger_name=text(),
    rigger_qualified_until=stamp(),
    status=status("hung", ("hung", "struck")),
    transitions={"hung": ("struck",)},
    validate=_validate_load,
)

INSPECTION_SPEC = spec(
    "rigging_inspections",
    point_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    result=text(choices=("pass", "fail")),
    defect=text(max_length=300, required=False, default=""),
    shock_load=count(minimum=0, maximum=1, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

SPECS = {s.table: s for s in (POINT_SPEC, LOAD_SPEC, INSPECTION_SPEC)}


# -- service layer ---------------------------------------------------
def inspect_point(
    store: Store,
    point_id: int,
    inspected_at: str,
    inspector_name: str,
    result: str,
    defect: str = "",
    shock_load: bool = False,
) -> Record:
    """Inspect a point; failure removes it, pass re-dates it."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        row = store.create(
            "rigging_inspections",
            {
                "point_id": point_id,
                "inspected_at": inspected_at,
                "inspector_name": inspector_name,
                "result": result,
                "defect": defect,
                "shock_load": 1 if shock_load else 0,
            },
        )
        point = _point(store, point_id)
        if result == "fail" and point["status"] == "in_service":
            store.transition("rigging_points", point_id, "out_of_service")
        elif result == "pass":
            store.update("rigging_points", point_id, {"inspected_at": inspected_at})
            if point["status"] == "out_of_service":
                store.transition("rigging_points", point_id, "in_service")
    row["point_status"] = _point(store, point_id)["status"]
    return row


def strike_load(store: Store, load_id: int, struck_at: str) -> Record:
    """Strike (remove) a hung load, freeing point capacity."""
    moment = parse_ts(struck_at, "struck_at")
    load = store.get("rigging_loads", load_id)
    if moment < parse_ts(str(load["hung_at"])):
        raise ValidationError("struck_at cannot precede hung_at")
    updated = store.transition("rigging_loads", load_id, "struck", {"struck_at": struck_at})
    updated["point_load_tenths_kg"] = current_load_tenths_kg(store, int(load["point_id"]))
    return updated


def point_position(store: Store, point_id: int, at: datetime) -> Record:
    """Load, limit, and inspection state for one point."""
    point = _point(store, point_id)
    load = current_load_tenths_kg(store, point_id)
    limit = working_limit_tenths_kg(int(point["rated_kg"]))
    due = parse_ts(str(point["inspected_at"])) + timedelta(days=INSPECTION_DAYS)
    return {
        "point_id": point_id,
        "code": point["code"],
        "status": point["status"],
        "rated_kg": point["rated_kg"],
        "working_limit_tenths_kg": limit,
        "current_load_tenths_kg": load,
        "headroom_tenths_kg": limit - load,
        "utilisation_bps": utilisation_bps(int(point["rated_kg"]), load),
        "inspection_due_at": format_ts(due),
        "inspection_overdue": at > due,
    }


def rigging_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loads hung and inspections over a window (manager)."""
    loads = store.list_between("rigging_loads", "hung_at", format_ts(start), format_ts(end))
    inspections = store.list_between(
        "rigging_inspections",
        "inspected_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    points = store.list("rigging_points")
    return {
        "points": len(points),
        "out_of_service": commands.count_where(points, "status", "out_of_service"),
        "loads_hung": len(loads),
        "by_equipment": commands.counts_by(loads, "equipment", EQUIPMENT),
        "inspections": len(inspections),
        "inspection_failures": commands.count_where(inspections, "result", "fail"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    equipment=EQUIPMENT,
    safety_divisor=SAFETY_DIVISOR,
    inspection_days=INSPECTION_DAYS,
)
list_points = commands.lister("rigging_points", order="code", filters=("status", "location"))
add_point = commands.creator(
    "rigging_points", ("code", "location", "rated_kg", "installed_at", "inspected_at")
)
hang = commands.creator(
    "rigging_loads",
    (
        "point_id",
        "equipment",
        "description",
        "load_tenths_kg",
        "hung_at",
        "rigger_name",
        "rigger_qualified_until",
    ),
)
list_loads = commands.lister(
    "rigging_loads",
    order="hung_at",
    filters=("equipment", "status"),
    int_filters=("point_id",),
)
list_inspections = commands.lister(
    "rigging_inspections",
    order="inspected_at",
    filters=("result",),
    int_filters=("point_id",),
)


@commands.options("point_id", "at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Load position of one rigging point."""
    return point_position(
        ctx.store,
        commands.require_int(args, "point_id"),
        commands.require_date(args, "at"),
    )


@commands.options("load_id", "struck_at")
def strike(ctx: commands.Context, args: commands.Args) -> Record:
    """Strike a hung load."""
    return strike_load(
        ctx.store,
        commands.require_int(args, "load_id"),
        commands.require(args, "struck_at"),
    )


@commands.options("point_id", "inspected_at", "inspector_name", "result", "defect", "shock_load")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a rigging point (manager)."""
    return inspect_point(
        ctx.store,
        commands.require_int(args, "point_id"),
        commands.require(args, "inspected_at"),
        commands.require(args, "inspector_name"),
        commands.require(args, "result"),
        args.get("defect", ""),
        commands.flag_value(args, "shock_load"),
    )


@commands.options("rated_kg", "load_tenths_kg")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    rated = commands.require_int(args, "rated_kg")
    load = commands.require_int(args, "load_tenths_kg")
    return {
        "rated_kg": rated,
        "working_limit_tenths_kg": working_limit_tenths_kg(rated),
        "load_tenths_kg": load,
        "utilisation_bps": utilisation_bps(rated, load),
        "within_limit": load <= working_limit_tenths_kg(rated),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Rigging summary over a window (manager)."""
    start, end = commands.date_window(args)
    return rigging_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "rigging",
    ("catalogue", "Equipment kinds and safety factor.", catalogue),
    ("quote", "Working limit and utilisation for a point.", quote),
    ("points", "Rigging point register.", list_points),
    ("point-add", "Register a rigging point (manager).", add_point),
    ("position", "Load position of a point.", position),
    ("hang", "Hang a load on a point.", hang),
    ("loads", "Load register (manager).", list_loads),
    ("strike", "Strike a hung load.", strike),
    ("inspect", "Inspect a point (manager).", inspect),
    ("inspections", "Inspection register (manager).", list_inspections),
    ("summary", "Rigging summary over a window (manager).", summary),
)
