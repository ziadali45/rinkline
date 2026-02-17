"""Domain layer for roof.

Constants and rules: snow-load arithmetic, inspection validators, and specs.

Split from ``roof`` so the declarative half reads separately
from the service and CLI half; ``roof`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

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
