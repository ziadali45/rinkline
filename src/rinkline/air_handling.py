"""Air handling units: filters, fans, dampers, and fog control.

Rules unique to this slice:
- Warm moist air over cold ice makes fog, and fog stops games.
  The air handler's job is a dew point below the ice surface,
  so supply dew point is stated in tenths of a degree and a
  reading above the ice temperature is a fog warning, computed.
- Filters load with dust and their pressure drop climbs in exact
  pascals. At twice the clean drop the filter is spent; the
  change is recorded with the grade fitted, never just "done".
- Fan energy follows the cube law: a fan at 80 percent speed
  draws about half the power. Speed is basis points, power is
  watts, and the expected draw is computed so a slipping belt
  or a fouled coil shows up as a number that will not reconcile.
- Fresh-air dampers state their opening in basis points; a
  damper shut during occupancy starves the hall of ventilation
  and the carbon dioxide reading is where that gets caught.
- The catalogue and unit list are viewer-safe. Readings need an
  operator; filter money, commissioning, and the summary need
  a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

FILTER_GRADES = ("g4_panel", "m5_bag", "f7_bag", "f9_compact", "h13_hepa")
ZONES = ("ice_hall", "changing_rooms", "cafe", "plant_room", "offices")
FOG_MARGIN_TENTHS_C = 10
MIN_DAMPER_BPS = 1500


def fan_power_watts(rated_watts: int, speed_bps: int) -> int:
    """Cube-law fan draw at a stated speed, exact watts."""
    if rated_watts <= 0 or rated_watts > 200_000:
        raise ValidationError("rated_watts must sit between 1 and 200000")
    if speed_bps < 0 or speed_bps > 10_000:
        raise ValidationError("speed_bps must sit between 0 and 10000")
    return rated_watts * speed_bps**3 // 10_000**3


def fog_risk(dew_point_tenths_c: int, ice_tenths_c: int) -> bool:
    """True when supply dew point nears the ice surface temperature."""
    return dew_point_tenths_c >= ice_tenths_c - FOG_MARGIN_TENTHS_C


def filter_spent(clean_drop_pa: int, current_drop_pa: int) -> bool:
    """True at twice the clean pressure drop."""
    if clean_drop_pa <= 0:
        raise ValidationError("clean_drop_pa must be positive")
    return current_drop_pa >= 2 * clean_drop_pa


AHU_SPEC = spec(
    "air_handlers",
    code=text(max_length=20),
    zone=text(choices=ZONES),
    rated_fan_watts=count(minimum=100, maximum=200_000),
    clean_drop_pa=count(minimum=10, maximum=1000),
    filter_grade=text(choices=FILTER_GRADES),
    status=status("running", ("running", "stopped", "filter_due", "fault", "retired")),
    unique=("code",),
    transitions={
        "running": ("stopped", "filter_due", "fault", "retired"),
        "stopped": ("running", "retired"),
        "filter_due": ("running", "retired"),
        "fault": ("running", "retired"),
    },
)

READING_SPEC = spec(
    "ahu_readings",
    ahu_id=ref(),
    read_at=stamp(),
    dew_point_tenths_c=count(minimum=-200, maximum=400),
    ice_tenths_c=count(minimum=-200, maximum=100),
    drop_pa=count(maximum=2000),
    fan_speed_bps=count(maximum=10_000),
    damper_bps=count(maximum=10_000),
    co2_ppm=count(maximum=5000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

FILTER_SPEC = spec(
    "ahu_filter_changes",
    ahu_id=ref(),
    changed_at=stamp(),
    grade=text(choices=FILTER_GRADES),
    cost_cents=money(),
    fitter_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (AHU_SPEC, READING_SPEC, FILTER_SPEC)}


# -- service layer ---------------------------------------------------
def commission_ahu(
    store: Store, code: str, zone: str, rated_fan_watts: int, clean_drop_pa: int, filter_grade: str
) -> Record:
    """Commission an air handler with its clean-filter baseline."""
    return store.create(
        "air_handlers",
        {
            "code": code,
            "zone": zone,
            "rated_fan_watts": rated_fan_watts,
            "clean_drop_pa": clean_drop_pa,
            "filter_grade": filter_grade,
        },
    )


def record_reading(
    store: Store,
    ahu_id: int,
    read_at: str,
    dew_point_tenths_c: int,
    ice_tenths_c: int,
    drop_pa: int,
    fan_speed_bps: int,
    damper_bps: int,
    co2_ppm: int,
) -> Record:
    """Record one AHU reading; a spent filter moves the status."""
    parse_ts(read_at, "read_at")
    with store.transaction():
        unit = store.get("air_handlers", ahu_id)
        if unit["status"] in ("stopped", "retired"):
            raise ConflictError(f"air handler {unit['code']} is {unit['status']}")
        entry = store.create(
            "ahu_readings",
            {
                "ahu_id": ahu_id,
                "read_at": read_at,
                "dew_point_tenths_c": dew_point_tenths_c,
                "ice_tenths_c": ice_tenths_c,
                "drop_pa": drop_pa,
                "fan_speed_bps": fan_speed_bps,
                "damper_bps": damper_bps,
                "co2_ppm": co2_ppm,
            },
        )
        spent = filter_spent(int(unit["clean_drop_pa"]), drop_pa)
        if spent and unit["status"] == "running":
            store.update("air_handlers", ahu_id, {"status": "filter_due"})
    entry["fog_risk"] = fog_risk(dew_point_tenths_c, ice_tenths_c)
    entry["filter_spent"] = spent
    entry["expected_fan_watts"] = fan_power_watts(int(unit["rated_fan_watts"]), fan_speed_bps)
    entry["ventilation_low"] = damper_bps < MIN_DAMPER_BPS and co2_ppm > 1000
    return entry


def change_filter(
    store: Store, ahu_id: int, changed_at: str, grade: str, cost_cents: int, fitter_name: str
) -> Record:
    """Fit a fresh filter and return the unit to running."""
    parse_ts(changed_at, "changed_at")
    with store.transaction():
        unit = store.get("air_handlers", ahu_id)
        if unit["status"] == "retired":
            raise ConflictError(f"air handler {unit['code']} is retired")
        entry = store.create(
            "ahu_filter_changes",
            {
                "ahu_id": ahu_id,
                "changed_at": changed_at,
                "grade": grade,
                "cost_cents": cost_cents,
                "fitter_name": fitter_name,
            },
        )
        store.update("air_handlers", ahu_id, {"filter_grade": grade, "status": "running"})
    entry["clean_drop_pa"] = int(unit["clean_drop_pa"])
    return entry


def set_ahu_status(store: Store, ahu_id: int, target: str, at: str) -> Record:
    """Stop, fault, or restart a unit at an explicit stamp."""
    parse_ts(at, "at")
    if target not in ("running", "stopped", "fault", "retired"):
        raise ValidationError("target must be running, stopped, fault, or retired")
    return store.transition("air_handlers", ahu_id, target)


def ahu_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Readings, fog warnings, and filter money over a window."""
    readings = store.between("ahu_readings", "read_at", start, end)
    return {
        "readings": len(readings),
        "fog_warnings": sum(
            1
            for row in readings
            if fog_risk(int(row["dew_point_tenths_c"]), int(row["ice_tenths_c"]))
        ),
        "high_co2_readings": sum(1 for row in readings if int(row["co2_ppm"]) > 1000),
        "filter_changes": store.count_between("ahu_filter_changes", "changed_at", start, end),
        "filter_cost_cents": store.sum_between(
            "ahu_filter_changes", "cost_cents", "changed_at", start, end
        ),
        "changes_by_grade": store.group_counts(
            "ahu_filter_changes", "grade", window=("changed_at", start, end), choices=FILTER_GRADES
        ),
        "units_by_zone": store.group_counts("air_handlers", "zone", choices=ZONES),
        "units_filter_due": store.count("air_handlers", {"status": "filter_due"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    filter_grades=FILTER_GRADES,
    zones=ZONES,
    fog_margin_tenths_c=FOG_MARGIN_TENTHS_C,
    min_damper_bps=MIN_DAMPER_BPS,
)
list_units = commands.lister("air_handlers", order="code", filters=("zone", "status"))
commission = commands.delegate(
    commission_ahu, "code", "zone", "rated_fan_watts:int", "clean_drop_pa:int", "filter_grade"
)
reading = commands.delegate(
    record_reading,
    "ahu_id:int",
    "read_at",
    "dew_point_tenths_c:int",
    "ice_tenths_c:int",
    "drop_pa:int",
    "fan_speed_bps:int",
    "damper_bps:int",
    "co2_ppm:int",
)
filter_change = commands.delegate(
    change_filter, "ahu_id:int", "changed_at", "grade", "cost_cents:int", "fitter_name"
)
unit_status = commands.delegate(set_ahu_status, "id:int", "target", "at")
summary = commands.delegate(ahu_summary, "window")

COMMANDS = commands.registry(
    "ahu",
    ("catalogue", "Filter grades, zones, fog margin.", catalogue),
    ("units", "Air handling units.", list_units),
    ("commission", "Commission an AHU (manager).", commission),
    ("reading", "Record dew point, drop, fan, damper.", reading),
    ("filter-change", "Fit a fresh filter (manager).", filter_change),
    ("unit-status", "Stop, fault, or restart a unit.", unit_status),
    ("summary", "Air handling summary (manager).", summary),
)
