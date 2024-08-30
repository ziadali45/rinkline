"""Dehumidification: keeping fog off the ice and rust off the steel.

Rules unique to this slice:
- Temperatures are stored in tenths of a degree Celsius and
  relative humidity in whole percent, so readings are exact
  integers. The dew point is derived with the Magnus formula and
  stored in tenths beside the reading; a reading whose stored dew
  point disagrees with the formula is refused, not filed.
- Humidity bands are policy, not opinion: at or below 45 percent
  is dry, to 55 is target, to 65 is humid, above that is fog risk
  over cold ice. The classification is computed at record time and
  pinned on the reading, so later policy edits do not rewrite
  history.
- Regeneration cycles account water and energy exactly: litres
  removed and kilowatt-hours in tenths, giving an exact
  litres-per-kilowatt-hour efficiency for the summary.
- A unit in fault or maintenance takes no readings; a reading
  against a dead unit is a data error, not a flat line.
- Bands and latest readings are viewer-safe. Recording readings
  and regeneration needs an operator; adding units and the energy
  summary need a manager.
"""

from __future__ import annotations

import math

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

BANDS = (("dry", 45), ("target", 55), ("humid", 65), ("fog_risk", 100))
TARGET_RH_PCT = 55
FOG_RISK_RH_PCT = 66


def dew_point_tenths_c(temp_tenths_c: int, rh_pct: int) -> int:
    """Magnus dew point in tenths of a degree, rounded half away."""
    if not 1 <= rh_pct <= 100:
        raise ValidationError(f"rh_pct must be 1-100: {rh_pct}")
    temp_c = temp_tenths_c / 10.0
    alpha = math.log(rh_pct / 100.0) + (17.625 * temp_c) / (243.04 + temp_c)
    dew_c = 243.04 * alpha / (17.625 - alpha)
    scaled = dew_c * 10.0
    return math.floor(scaled + 0.5) if scaled >= 0 else math.ceil(scaled - 0.5)


def humidity_band(rh_pct: int) -> str:
    """Policy band for a relative humidity percent."""
    if not 0 <= rh_pct <= 100:
        raise ValidationError(f"rh_pct must be 0-100: {rh_pct}")
    for name, ceiling in BANDS:
        if rh_pct <= ceiling:
            return name
    return "fog_risk"


def efficiency_litres_per_kwh(water_litres: int, energy_kwh_tenths: int) -> int:
    """Exact milli-litres per kilowatt-hour, floored."""
    if energy_kwh_tenths <= 0:
        return 0
    return water_litres * 10_000 // energy_kwh_tenths


def _validate_unit(_store: Store, values: Record) -> None:
    if int(values["capacity_litres_per_day"]) < 1:
        raise ValidationError("capacity_litres_per_day must be at least 1")


def _validate_reading(store: Store, values: Record) -> None:
    unit = store.get("dehumidifiers", int(values["unit_id"]))
    if unit["status"] != "running" and "id" not in values:
        raise ConflictError(f"dehumidifier {unit['code']} is {unit['status']}")
    expected_dew = dew_point_tenths_c(int(values["temp_tenths_c"]), int(values["rh_pct"]))
    if abs(int(values["dew_point_tenths_c"]) - expected_dew) > 1:
        raise ValidationError(f"dew_point_tenths_c must be {expected_dew} for this reading")
    if values["band"] != humidity_band(int(values["rh_pct"])):
        raise ValidationError("band does not match the humidity policy")


def _validate_cycle(store: Store, values: Record) -> None:
    unit = store.get("dehumidifiers", int(values["unit_id"]))
    if values["status"] == "running" and unit["status"] != "running" and "id" not in values:
        raise ConflictError(f"dehumidifier {unit['code']} is {unit['status']}")
    if values.get("ended_at") and parse_ts(str(values["ended_at"])) <= parse_ts(
        str(values["started_at"])
    ):
        raise ValidationError("cycle ended_at must be after started_at")
    if values["status"] == "completed" and not values.get("ended_at"):
        raise ValidationError("completed cycles need ended_at")


UNIT_SPEC = Spec(
    table="dehumidifiers",
    fields=(
        text("code", max_length=20),
        ref("sheet_id"),
        count("capacity_litres_per_day", minimum=1, maximum=100_000),
        text("desiccant", choices=("silica_gel", "lithium_chloride", "refrigerant")),
        status("running", ("running", "maintenance", "fault", "retired")),
    ),
    unique=("code",),
    transitions={
        "running": ("maintenance", "fault", "retired"),
        "maintenance": ("running", "retired"),
        "fault": ("running", "maintenance", "retired"),
    },
    validate=_validate_unit,
)

READING_SPEC = Spec(
    table="humidity_readings",
    fields=(
        ref("unit_id"),
        stamp("recorded_at"),
        count("temp_tenths_c", minimum=-400, maximum=600),
        count("rh_pct", minimum=1, maximum=100),
        count("dew_point_tenths_c", minimum=-600, maximum=600),
        text("band", choices=tuple(name for name, _ceiling in BANDS)),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

CYCLE_SPEC = Spec(
    table="regeneration_cycles",
    fields=(
        ref("unit_id"),
        stamp("started_at"),
        stamp("ended_at", required=False),
        count("water_removed_litres", maximum=100_000, default=0),
        count("energy_kwh_tenths", maximum=1_000_000, default=0),
        status("running", ("running", "completed", "aborted")),
    ),
    transitions={"running": ("completed", "aborted")},
    validate=_validate_cycle,
)

SPECS = {spec.table: spec for spec in (UNIT_SPEC, READING_SPEC, CYCLE_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Humidity bands and targets; viewer-safe policy."""
    return {
        "bands": [{"name": name, "rh_pct_at_most": ceiling} for name, ceiling in BANDS],
        "target_rh_pct": TARGET_RH_PCT,
        "fog_risk_from_rh_pct": FOG_RISK_RH_PCT,
    }


add_unit = commands.creator(
    "dehumidifiers", ("code", "sheet_id", "capacity_litres_per_day", "desiccant")
)
list_units = commands.lister("dehumidifiers", order="code", filters=("status",))


@commands.options("temp_tenths_c", "rh_pct")
def dew_point(_ctx: commands.Context, args: commands.Args) -> Record:
    """Dew point and band for a reading; viewer-safe arithmetic."""
    temp = commands.require_int(args, "temp_tenths_c")
    rh = commands.require_int(args, "rh_pct")
    return {
        "temp_tenths_c": temp,
        "rh_pct": rh,
        "dew_point_tenths_c": dew_point_tenths_c(temp, rh),
        "band": humidity_band(rh),
    }


@commands.options("unit_id", "recorded_at", "temp_tenths_c", "rh_pct")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record one humidity reading with its derived dew point."""
    temp = commands.require_int(args, "temp_tenths_c")
    rh = commands.require_int(args, "rh_pct")
    commands.require_date(args, "recorded_at")
    return ctx.store.create(
        "humidity_readings",
        {
            "unit_id": commands.require_int(args, "unit_id"),
            "recorded_at": args["recorded_at"],
            "temp_tenths_c": temp,
            "rh_pct": rh,
            "dew_point_tenths_c": dew_point_tenths_c(temp, rh),
            "band": humidity_band(rh),
        },
    )


@commands.options()
def latest(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Latest reading per unit, with its band."""
    rows: list[Record] = []
    for unit in ctx.store.list("dehumidifiers", order="code"):
        reading = ctx.store.latest(
            "humidity_readings", where={"unit_id": unit["id"]}, order="recorded_at"
        )
        rows.append(
            {
                "unit": unit["code"],
                "status": unit["status"],
                "recorded_at": reading["recorded_at"] if reading else None,
                "rh_pct": reading["rh_pct"] if reading else None,
                "band": reading["band"] if reading else None,
                "dew_point_tenths_c": reading["dew_point_tenths_c"] if reading else None,
            }
        )
    return rows


@commands.options("at")
def alerts(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Units whose latest reading at a date is humid or fog risk."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for unit in ctx.store.list("dehumidifiers", order="code"):
        readings = [
            row
            for row in ctx.store.list(
                "humidity_readings", where={"unit_id": unit["id"]}, order="recorded_at"
            )
            if parse_ts(str(row["recorded_at"])) <= at and row["status"] == "recorded"
        ]
        if readings and readings[-1]["band"] in ("humid", "fog_risk"):
            rows.append(
                {
                    "unit": unit["code"],
                    "band": readings[-1]["band"],
                    "rh_pct": readings[-1]["rh_pct"],
                    "recorded_at": readings[-1]["recorded_at"],
                }
            )
    return rows


@commands.options("unit_id", "started_at")
def regen_start(ctx: commands.Context, args: commands.Args) -> Record:
    """Start a desiccant regeneration cycle."""
    commands.require_date(args, "started_at")
    return ctx.store.create(
        "regeneration_cycles",
        {"unit_id": commands.require_int(args, "unit_id"), "started_at": args["started_at"]},
    )


@commands.options("id", "ended_at", "water_removed_litres", "energy_kwh_tenths")
def regen_complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a cycle with exact water and energy accounting."""
    entry = commands.get_guarded(
        ctx, "regeneration_cycles", args, ("running",), "cycle #{id} is {status}"
    )
    commands.require_date(args, "ended_at")
    water = commands.require_int(args, "water_removed_litres")
    energy = commands.require_int(args, "energy_kwh_tenths")
    if water < 0 or energy < 0:
        raise ValidationError("water and energy must not be negative")
    done = ctx.store.transition(
        "regeneration_cycles",
        int(entry["id"]),
        "completed",
        {"ended_at": args["ended_at"], "water_removed_litres": water, "energy_kwh_tenths": energy},
    )
    done["efficiency_milli_litres_per_kwh"] = efficiency_litres_per_kwh(water, energy)
    return done


@commands.options("id", "status")
def unit_status(ctx: commands.Context, args: commands.Args) -> Record:
    """Move a unit to maintenance, fault, or back (manager)."""
    target = commands.require(args, "status")
    if target not in ("running", "maintenance", "fault", "retired"):
        raise ValidationError(f"unknown unit status {target!r}")
    return ctx.store.transition("dehumidifiers", commands.require_int(args, "id"), target)


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Humidity exposure and regeneration efficiency (manager)."""
    readings = [
        row
        for row in commands.window_rows(ctx.store, "humidity_readings", "recorded_at", args)
        if row["status"] == "recorded"
    ]
    cycles = commands.window_rows(ctx.store, "regeneration_cycles", "started_at", args)
    water = sum(int(row["water_removed_litres"]) for row in cycles if row["status"] == "completed")
    energy = sum(int(row["energy_kwh_tenths"]) for row in cycles if row["status"] == "completed")
    return {
        "readings": len(readings),
        "fog_risk_readings": sum(1 for row in readings if row["band"] == "fog_risk"),
        "humid_readings": sum(1 for row in readings if row["band"] == "humid"),
        "max_rh_pct": max((int(row["rh_pct"]) for row in readings), default=0),
        "water_removed_litres": water,
        "energy_kwh_tenths": energy,
        "efficiency_milli_litres_per_kwh": efficiency_litres_per_kwh(water, energy),
    }


COMMANDS = (
    commands.cmd("dehumidifiers catalogue", "Humidity bands and targets.", catalogue),
    commands.cmd("dehumidifiers units", "List units.", list_units),
    commands.cmd("dehumidifiers dew-point", "Dew point arithmetic.", dew_point),
    commands.cmd("dehumidifiers latest", "Latest reading per unit.", latest),
    commands.cmd("dehumidifiers alerts", "Humid and fog-risk units.", alerts),
    commands.cmd("dehumidifiers unit-add", "Add a unit (manager).", add_unit),
    commands.cmd("dehumidifiers record", "Record a humidity reading.", record),
    commands.cmd("dehumidifiers regen-start", "Start regeneration.", regen_start),
    commands.cmd("dehumidifiers regen-complete", "Complete regeneration.", regen_complete),
    commands.cmd("dehumidifiers unit-status", "Change unit status (manager).", unit_status),
    commands.cmd("dehumidifiers summary", "Humidity summary (manager).", summary),
)
