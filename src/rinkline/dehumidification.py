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

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.dehumidification_domain import (
    BANDS,
    FOG_RISK_RH_PCT,
    TARGET_RH_PCT,
    efficiency_litres_per_kwh,
)
from rinkline.dehumidification_domain import CYCLE_SPEC as CYCLE_SPEC
from rinkline.dehumidification_domain import READING_SPEC as READING_SPEC
from rinkline.dehumidification_domain import SPECS as SPECS
from rinkline.dehumidification_domain import UNIT_SPEC as UNIT_SPEC
from rinkline.dehumidification_domain import dew_point_tenths_c as dew_point_tenths_c
from rinkline.dehumidification_domain import humidity_band as humidity_band
from rinkline.errors import ValidationError
from rinkline.store import Record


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
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # The peak humidity is the one figure with no aggregate
    # helper; it reads the window's recorded readings only.
    readings = window.rows("humidity_readings", "recorded_at", status="recorded")
    water = window.total(
        "regeneration_cycles", "water_removed_litres", "started_at", status="completed"
    )
    energy = window.total(
        "regeneration_cycles", "energy_kwh_tenths", "started_at", status="completed"
    )
    return {
        "readings": len(readings),
        "fog_risk_readings": window.count(
            "humidity_readings", "recorded_at", status="recorded", band="fog_risk"
        ),
        "humid_readings": window.count(
            "humidity_readings", "recorded_at", status="recorded", band="humid"
        ),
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
