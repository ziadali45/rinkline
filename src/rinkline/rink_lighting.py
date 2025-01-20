"""Rink lighting: rigs, scenes, measured lux, and energy use.

Rules unique to this slice:
- Each scene purpose carries a real illuminance target in lux:
  public skating, training, competition, and broadcast. A scene
  dims to a stated percent, so the expected lux is the target
  scaled by that percent, and a measurement verdict is derived
  against the expectation — pass at or over it, marginal within
  ten percent under, fail below that. A stored verdict that
  disagrees with its measurement is refused.
- Energy use is exact watt-hours from fittings, watts each,
  scene level, and the explicit start and end: the arithmetic
  is integer and floors, and the cost in cents applies the
  stated tariff per kilowatt-hour rounded half up, computed in
  the creating transaction rather than typed from a bill.
- A usage window may not overlap another usage of the same rig:
  one rig cannot burn two scenes at once, and the clash scan
  runs inside the transaction against recorded usages.
- Rig codes and usage costs are plant records: operators
  measure and record usage; registers, positions, and the
  summary need a manager. Catalogue and lux quote are public.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, clash_in, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

ZONES = ("rink_bowl", "warmup_area", "dressing_corridor", "cafe", "entrance", "car_park")
PURPOSES = ("public", "training", "competition", "broadcast")
TARGET_LUX = {"public": 300, "training": 500, "competition": 750, "broadcast": 1_000}
VERDICTS = ("pass", "marginal", "fail")
MARGINAL_BPS = 9_000


def expected_lux(purpose: str, level_pct: int) -> int:
    """Target lux scaled by scene level, exact integer arithmetic."""
    try:
        target = TARGET_LUX[purpose]
    except KeyError:
        raise ValidationError(f"unknown lighting purpose {purpose!r}") from None
    if not 1 <= level_pct <= 100:
        raise ValidationError("level_pct must be 1-100")
    return target * level_pct // 100


def lux_verdict(measured_lux: int, purpose: str, level_pct: int) -> str:
    """Derived verdict against the scene expectation."""
    if measured_lux < 0:
        raise ValidationError("measured_lux must not be negative")
    expected = expected_lux(purpose, level_pct)
    if measured_lux >= expected:
        return "pass"
    if measured_lux * 10_000 >= expected * MARGINAL_BPS:
        return "marginal"
    return "fail"


def usage_watt_hours(fittings: int, watts_each: int, level_pct: int, minutes: float) -> int:
    """Exact watt-hours for a rig at a scene level over minutes."""
    if fittings < 1 or watts_each < 1:
        raise ValidationError("fittings and watts_each must be at least 1")
    if not 1 <= level_pct <= 100:
        raise ValidationError("level_pct must be 1-100")
    if minutes <= 0:
        raise ValidationError("usage minutes must be positive")
    return int(fittings * watts_each * level_pct * minutes) // 6_000


def usage_cost_cents(watt_hours: int, tariff_cents_per_kwh: int) -> int:
    """Cost in cents at a tariff per kilowatt-hour, half up."""
    if watt_hours < 0 or tariff_cents_per_kwh < 0:
        raise ValidationError("watt_hours and tariff must not be negative")
    return (watt_hours * tariff_cents_per_kwh + 500) // 1_000


def _scene_facts(store: Store, scene_id: int) -> Record:
    return store.get_in("lighting_scenes", scene_id, ("active",), "lighting scene")


def _validate_rig(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("rig code must not be blank")


def _validate_measurement(store: Store, values: Record) -> None:
    if not creating(values):
        return
    store.get_in("lighting_rigs", int(values["rig_id"]), ("active",), "lighting rig")
    scene = _scene_facts(store, int(values["scene_id"]))
    expected = lux_verdict(
        int(values["measured_lux"]), str(scene["purpose"]), int(scene["level_pct"])
    )
    if values["verdict"] != expected:
        raise ValidationError(f"verdict must be the derived {expected!r}")


def _validate_usage(store: Store, values: Record) -> None:
    if not creating(values):
        return
    rig = store.get_in("lighting_rigs", int(values["rig_id"]), ("active",), "lighting rig")
    scene = _scene_facts(store, int(values["scene_id"]))
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    require_order(starts, ends, "lighting usage")
    siblings = store.list(
        "lighting_usage", where={"rig_id": values["rig_id"], "status": "recorded"}
    )
    clash = clash_in(siblings, starts, ends, skip_statuses=())
    if clash is not None:
        raise ConflictError(f"rig #{values['rig_id']} already burns usage #{clash['id']} then")
    minutes = minutes_between(starts, ends)
    expected_wh = usage_watt_hours(
        int(rig["fittings"]), int(rig["watts_each"]), int(scene["level_pct"]), minutes
    )
    if int(values["watt_hours"]) != expected_wh:
        raise ValidationError(f"watt_hours must be the computed {expected_wh}")
    expected_cost = usage_cost_cents(expected_wh, int(values["tariff_cents_per_kwh"]))
    if int(values["cost_cents"]) != expected_cost:
        raise ValidationError(f"cost_cents must be the computed {expected_cost}")


RIG_SPEC = spec(
    "lighting_rigs",
    code=text(max_length=20),
    zone=text(choices=ZONES),
    fittings=count(minimum=1, maximum=1_000),
    watts_each=count(minimum=1, maximum=2_000),
    installed_at=stamp(),
    status=status("active", ("active", "retired")),
    transitions={"active": ("retired",)},
    unique=("code",),
    validate=_validate_rig,
)

SCENE_SPEC = spec(
    "lighting_scenes",
    name=text(max_length=40),
    purpose=text(choices=PURPOSES),
    level_pct=count(minimum=1, maximum=100),
    status=status("active", ("active", "retired")),
    transitions={"active": ("retired",)},
    unique=("name",),
)

MEASUREMENT_SPEC = spec(
    "lighting_measurements",
    rig_id=ref(),
    scene_id=ref(),
    measured_at=stamp(),
    measured_lux=count(minimum=0, maximum=100_000),
    verdict=text(choices=VERDICTS, default="fail"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_measurement,
)

USAGE_SPEC = spec(
    "lighting_usage",
    rig_id=ref(),
    scene_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    tariff_cents_per_kwh=count(minimum=0, maximum=10_000),
    watt_hours=count(minimum=0, maximum=100_000_000, default=0),
    cost_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_usage,
)

SPECS = {s.table: s for s in (RIG_SPEC, SCENE_SPEC, MEASUREMENT_SPEC, USAGE_SPEC)}


# -- service layer ---------------------------------------------------
def record_measurement(
    store: Store, rig_id: int, scene_id: int, measured_at: str, measured_lux: int
) -> Record:
    """Measure a rig under a scene; the verdict derives."""
    parse_ts(measured_at, "measured_at")
    scene = _scene_facts(store, scene_id)
    verdict = lux_verdict(measured_lux, str(scene["purpose"]), int(scene["level_pct"]))
    row = store.create(
        "lighting_measurements",
        {
            "rig_id": rig_id,
            "scene_id": scene_id,
            "measured_at": measured_at,
            "measured_lux": measured_lux,
            "verdict": verdict,
        },
    )
    row["expected_lux"] = expected_lux(str(scene["purpose"]), int(scene["level_pct"]))
    row["purpose"] = scene["purpose"]
    return row


def record_usage(
    store: Store,
    rig_id: int,
    scene_id: int,
    starts_at: str,
    ends_at: str,
    tariff_cents_per_kwh: int,
) -> Record:
    """Record rig usage; watt-hours and cost compute together."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "lighting usage")
    rig = store.get("lighting_rigs", rig_id)
    scene = _scene_facts(store, scene_id)
    watt_hours = usage_watt_hours(
        int(rig["fittings"]),
        int(rig["watts_each"]),
        int(scene["level_pct"]),
        minutes_between(starts, ends),
    )
    row = store.create(
        "lighting_usage",
        {
            "rig_id": rig_id,
            "scene_id": scene_id,
            "starts_at": starts_at,
            "ends_at": ends_at,
            "tariff_cents_per_kwh": tariff_cents_per_kwh,
            "watt_hours": watt_hours,
            "cost_cents": usage_cost_cents(watt_hours, tariff_cents_per_kwh),
        },
    )
    row["minutes"] = minutes_between(starts, ends)
    row["scene_name"] = scene["name"]
    return row


def rig_position(store: Store, rig_id: int) -> Record:
    """Latest verdict and lifetime energy for one rig (manager)."""
    rig = store.get("lighting_rigs", rig_id)
    latest = store.latest(
        "lighting_measurements",
        where={"rig_id": rig_id, "status": "recorded"},
        order="measured_at",
    )
    usage = store.list("lighting_usage", where={"rig_id": rig_id, "status": "recorded"})
    return {
        "rig_id": rig_id,
        "code": rig["code"],
        "zone": rig["zone"],
        "status": rig["status"],
        "installed_watts": int(rig["fittings"]) * int(rig["watts_each"]),
        "latest_verdict": latest["verdict"] if latest else None,
        "latest_measured_lux": latest["measured_lux"] if latest else None,
        "usage_records": len(usage),
        "watt_hours_total": commands.total_cents(usage, "watt_hours"),
        "cost_cents_total": commands.total_cents(usage, "cost_cents"),
    }


def lighting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Measurements, verdicts, and energy over a window (manager)."""
    measurements = store.between(
        "lighting_measurements", "measured_at", start, end, where={"status": "recorded"}
    )
    usage = store.between("lighting_usage", "starts_at", start, end, where={"status": "recorded"})
    return {
        "measurements": len(measurements),
        "by_verdict": commands.counts_by(measurements, "verdict", VERDICTS),
        "usage_records": len(usage),
        "watt_hours": commands.total_cents(usage, "watt_hours"),
        "cost_cents": commands.total_cents(usage, "cost_cents"),
        "rigs_active": store.count("lighting_rigs", {"status": "active"}),
        "scenes_active": store.count("lighting_scenes", {"status": "active"}),
    }


def quote_lux(purpose: str, level_pct: int, measured_lux: int) -> Record:
    """Expected lux and verdict for a measurement (viewer)."""
    return {
        "purpose": purpose,
        "level_pct": level_pct,
        "target_lux": TARGET_LUX.get(purpose),
        "expected_lux": expected_lux(purpose, level_pct),
        "measured_lux": measured_lux,
        "verdict": lux_verdict(measured_lux, purpose, level_pct),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    purposes=PURPOSES,
    target_lux=TARGET_LUX,
    verdicts=VERDICTS,
)
quote = commands.calculator(quote_lux, "purpose", "level_pct:int", "measured_lux:int")
list_rigs = commands.lister("lighting_rigs", order="code", filters=("zone", "status"))
add_rig = commands.creator(
    "lighting_rigs", ("code", "zone", "fittings", "watts_each", "installed_at")
)
retire_rig = commands.transitioner("lighting_rigs", "retired")
list_scenes = commands.lister("lighting_scenes", order="name", filters=("purpose", "status"))
add_scene = commands.creator("lighting_scenes", ("name", "purpose", "level_pct"))
measure = commands.delegate(
    record_measurement, "rig_id:int", "scene_id:int", "measured_at:datestr", "measured_lux:int"
)
list_measurements = commands.lister(
    "lighting_measurements",
    order="measured_at",
    filters=("verdict", "status"),
    int_filters=("rig_id", "scene_id"),
)
usage = commands.delegate(
    record_usage,
    "rig_id:int",
    "scene_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "tariff_cents_per_kwh:int",
)
list_usage = commands.lister(
    "lighting_usage",
    order="starts_at",
    filters=("status",),
    int_filters=("rig_id", "scene_id"),
)
position = commands.delegate(rig_position, "rig_id:int")
summary = commands.delegate(lighting_summary, "window")

COMMANDS = commands.registry(
    "lux",
    ("catalogue", "Zones, purposes, lux targets.", catalogue),
    ("quote", "Expected lux and verdict.", quote),
    ("rigs", "Rig register (manager).", list_rigs),
    ("rig-add", "Add a lighting rig (manager).", add_rig),
    ("rig-retire", "Retire a rig (manager).", retire_rig),
    ("scenes", "Scene register (manager).", list_scenes),
    ("scene-add", "Add a lighting scene (manager).", add_scene),
    ("measure", "Measure lux under a scene (operator).", measure),
    ("measurements", "Measurement register (manager).", list_measurements),
    ("usage", "Record rig usage (operator).", usage),
    ("usages", "Usage register (manager).", list_usage),
    ("position", "Rig energy position (manager).", position),
    ("summary", "Lighting summary over a window (manager).", summary),
)
