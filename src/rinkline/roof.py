"""Roof and gutters: inspections, leaks, and snow load.

Rules unique to this slice:
- The roof is divided into zones with a declared fall direction
  and membrane kind; a zone with ponding water deeper than
  twenty-five millimetres at inspection is a defect, because
  standing water finds every seam eventually.
- Leaks are logged against a zone with a drip rate in whole
  drips per minute and a location note; a leak over the ice or
  over electrical rooms is urgent by location, whatever its rate,
  and urgent leaks need a make-safe record inside a day.
- Snow load is estimated from measured depth in whole
  millimetres and a density class, giving kilograms per square
  metre by exact integer arithmetic; past the zone limit the
  report flags clearance, and the estimate inputs stay on record
  so the number can be argued with.
- Gutter clearance runs on an interval per zone; a zone past its
  interval with an open leak is the first line of the report.
- Zone register and snow report are viewer-safe. Inspections and
  leaks need an operator; make-safe and repair sign-off need a
  manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

MEMBRANES = ("single_ply", "felt", "metal", "green")
FALLS = ("north", "south", "east", "west", "internal_drain")
LEAK_LOCATIONS = ("over_ice", "over_electrical", "concourse", "changing", "plant_room", "store")
URGENT_LOCATIONS = ("over_ice", "over_electrical")
DENSITY_KG_PER_M3 = {"fresh": 100, "settled": 250, "wet": 400, "ice_layer": 700}
PONDING_LIMIT_MM = 25


def snow_load_kg_per_m2(depth_mm: int, density_class: str) -> int:
    """Exact load: depth in metres times density, integer kg/m2."""
    if density_class not in DENSITY_KG_PER_M3:
        raise ValidationError(f"unknown snow density class {density_class!r}")
    if depth_mm < 0:
        raise ValidationError("snow depth must not be negative")
    return depth_mm * DENSITY_KG_PER_M3[density_class] // 1000


def _validate_zone(_store: Store, values: Record) -> None:
    if int(values["gutter_interval_days"]) > 365:
        raise ValidationError("gutters are cleared at least yearly")


def _validate_inspection(store: Store, values: Record) -> None:
    zone = store.get("roof_zones", int(values["zone_id"]))
    if values["status"] == "recorded" and zone["status"] == "retired":
        raise ConflictError(f"roof zone {zone['code']} is retired")


def _classify_inspection(store: Store, values: Record) -> None:
    _validate_inspection(store, values)
    zone = store.get("roof_zones", int(values["zone_id"]))
    load = snow_load_kg_per_m2(int(values["snow_depth_mm"]), str(values["snow_density"]))
    values["snow_load_kg_per_m2"] = load
    defects: list[str] = []
    if int(values["ponding_mm"]) > PONDING_LIMIT_MM:
        defects.append("ponding")
    if load > int(zone["snow_load_limit_kg_per_m2"]):
        defects.append("snow_load")
    if not int(values["gutters_clear"]):
        defects.append("gutters_blocked")
    values["defects"] = ",".join(defects)


ZONE_SPEC = Spec(
    table="roof_zones",
    fields=(
        text("code", max_length=24),
        text("membrane", choices=MEMBRANES),
        text("fall", choices=FALLS),
        count("area_m2", minimum=1, maximum=100_000),
        count("snow_load_limit_kg_per_m2", minimum=1, maximum=1_000),
        count("gutter_interval_days", minimum=1, maximum=730),
        status("in_service", ("in_service", "retired")),
    ),
    unique=("code",),
    transitions={"in_service": ("retired",)},
    validate=_validate_zone,
)

INSPECTION_SPEC = Spec(
    table="roof_inspections",
    fields=(
        ref("zone_id"),
        stamp("inspected_at"),
        count("ponding_mm", maximum=500, default=0),
        count("snow_depth_mm", maximum=3_000, default=0),
        text("snow_density", choices=tuple(DENSITY_KG_PER_M3)),
        count("snow_load_kg_per_m2", maximum=3_000, default=0),
        count("gutters_clear", maximum=1, default=1),
        text("defects", max_length=80, required=False),
        text("inspector_name", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_classify_inspection,
    before_update=_validate_inspection,
)

LEAK_SPEC = Spec(
    table="roof_leaks",
    fields=(
        ref("zone_id"),
        stamp("reported_at"),
        text("location", choices=LEAK_LOCATIONS),
        count("drips_per_minute", maximum=10_000, default=0),
        text("note", max_length=200),
        stamp("made_safe_at", required=False),
        stamp("repaired_at", required=False),
        status("open", ("open", "made_safe", "repaired")),
    ),
    transitions={"open": ("made_safe", "repaired"), "made_safe": ("repaired",)},
)

SPECS = {spec.table: spec for spec in (ZONE_SPEC, INSPECTION_SPEC, LEAK_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Membranes, densities, and defect limits; viewer-safe."""
    return {
        "membranes": list(MEMBRANES),
        "density_kg_per_m3": dict(DENSITY_KG_PER_M3),
        "ponding_limit_mm": PONDING_LIMIT_MM,
        "urgent_locations": list(URGENT_LOCATIONS),
    }


add_zone = commands.creator(
    "roof_zones",
    ("code", "membrane", "fall", "area_m2", "snow_load_limit_kg_per_m2", "gutter_interval_days"),
)
list_zones = commands.lister("roof_zones", order="code", filters=("membrane", "status"))
list_leaks = commands.lister("roof_leaks", order="reported_at", filters=("location", "status"))


@commands.options(
    "zone_id",
    "inspected_at",
    "ponding_mm",
    "snow_depth_mm",
    "snow_density",
    "gutters_clear",
    "inspector_name",
)
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "roof_inspections",
        {
            "zone_id": commands.require_int(args, "zone_id"),
            "inspected_at": commands.require(args, "inspected_at"),
            "ponding_mm": commands.optional_int(args, "ponding_mm", 0),
            "snow_depth_mm": commands.optional_int(args, "snow_depth_mm", 0),
            "snow_density": commands.optional(args, "snow_density", "fresh"),
            "gutters_clear": 1 if commands.flag_value(args, "gutters_clear", True) else 0,
            "inspector_name": commands.require(args, "inspector_name"),
        },
    )


@commands.options("zone_id", "reported_at", "location", "drips_per_minute", "note")
def report_leak(ctx: commands.Context, args: commands.Args) -> Record:
    zone = ctx.store.get("roof_zones", commands.require_int(args, "zone_id"))
    if zone["status"] == "retired":
        raise ConflictError(f"roof zone {zone['code']} is retired")
    return ctx.store.create(
        "roof_leaks",
        {
            "zone_id": int(zone["id"]),
            "reported_at": commands.require(args, "reported_at"),
            "location": commands.require(args, "location"),
            "drips_per_minute": commands.optional_int(args, "drips_per_minute", 0),
            "note": commands.require(args, "note"),
        },
    )


@commands.options("id", "at")
def make_safe(ctx: commands.Context, args: commands.Args) -> Record:
    leak = commands.get_guarded(ctx, "roof_leaks", args, ("open",), "leak #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(leak["reported_at"])):
        raise ValidationError("make-safe is before the leak was reported")
    return ctx.store.transition(
        "roof_leaks", int(leak["id"]), "made_safe", {"made_safe_at": args["at"]}
    )


@commands.options("id", "at")
def repair(ctx: commands.Context, args: commands.Args) -> Record:
    leak = commands.get_guarded(
        ctx, "roof_leaks", args, ("open", "made_safe"), "leak #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(leak["reported_at"])):
        raise ValidationError("repair is before the leak was reported")
    return ctx.store.transition(
        "roof_leaks", int(leak["id"]), "repaired", {"repaired_at": args["at"]}
    )


@commands.options("at")
def urgent(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Urgent leaks not made safe inside a day (viewer)."""
    at = commands.require_date(args, "at")
    codes = {int(row["id"]): str(row["code"]) for row in ctx.store.list("roof_zones")}
    rows: list[Record] = []
    for leak in ctx.store.list("roof_leaks", where={"status": "open"}, order="reported_at"):
        reported = parse_ts(str(leak["reported_at"]))
        is_urgent = str(leak["location"]) in URGENT_LOCATIONS
        if is_urgent and at > reported + timedelta(days=1):
            rows.append(
                {
                    "zone": codes.get(int(leak["zone_id"]), "?"),
                    "location": leak["location"],
                    "drips_per_minute": leak["drips_per_minute"],
                    "reported_at": leak["reported_at"],
                    "hours_open": round((at - reported).total_seconds() // 3600),
                }
            )
    return rows


@commands.options("at")
def gutter_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Zones past gutter interval, open leaks first (viewer)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for zone in ctx.store.list("roof_zones", order="code"):
        if zone["status"] == "retired":
            continue
        inspections = [
            row
            for row in ctx.store.list(
                "roof_inspections", where={"zone_id": zone["id"]}, order="inspected_at"
            )
            if row["status"] == "recorded" and int(row["gutters_clear"])
        ]
        last = parse_ts(str(inspections[-1]["inspected_at"])) if inspections else None
        due = last + timedelta(days=int(zone["gutter_interval_days"])) if last else None
        if due is None or at > due:
            open_leaks = [
                row
                for row in ctx.store.list("roof_leaks", where={"zone_id": zone["id"]})
                if row["status"] in ("open", "made_safe")
            ]
            rows.append(
                {
                    "code": zone["code"],
                    "open_leaks": len(open_leaks),
                    "days_overdue": (at - due).days if due else None,
                }
            )
    return sorted(rows, key=lambda row: (-int(row["open_leaks"]), str(row["code"])))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    inspections = [
        row
        for row in commands.window_rows(ctx.store, "roof_inspections", "inspected_at", args)
        if row["status"] == "recorded"
    ]
    leaks = commands.window_rows(ctx.store, "roof_leaks", "reported_at", args)
    return {
        "inspections": len(inspections),
        "inspections_with_defects": sum(1 for row in inspections if row["defects"]),
        "max_snow_load_kg_per_m2": max(
            (int(row["snow_load_kg_per_m2"]) for row in inspections), default=0
        ),
        "leaks": len(leaks),
        "leaks_open": sum(1 for row in leaks if row["status"] == "open"),
        "leaks_urgent": sum(1 for row in leaks if row["location"] in URGENT_LOCATIONS),
    }


COMMANDS = (
    commands.cmd("roof catalogue", "Membranes and snow densities.", catalogue),
    commands.cmd("roof zone-add", "Add a roof zone (manager).", add_zone),
    commands.cmd("roof zones", "List roof zones.", list_zones),
    commands.cmd("roof inspect", "Inspect a roof zone.", inspect),
    commands.cmd("roof leak", "Report a roof leak.", report_leak),
    commands.cmd("roof leaks", "List leaks (manager).", list_leaks),
    commands.cmd("roof make-safe", "Make a leak safe (manager).", make_safe),
    commands.cmd("roof repair", "Sign off a leak repair (manager).", repair),
    commands.cmd("roof urgent", "Urgent leaks past a day.", urgent),
    commands.cmd("roof gutter-due", "Zones past gutter interval.", gutter_due),
    commands.cmd("roof summary", "Inspection and leak totals (manager).", summary),
)
