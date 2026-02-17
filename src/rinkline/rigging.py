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

from rinkline import commands
from rinkline.rigging_domain import (
    EQUIPMENT,
    INSPECTION_DAYS,
    INSPECTION_SPEC,
    LOAD_SPEC,
    POINT_SPEC,
    SAFETY_DIVISOR,
    SPECS,
    current_load_tenths_kg,
    utilisation_bps,
    working_limit_tenths_kg,
)
from rinkline.rigging_services import (
    inspect_point,
    point_position,
    rigging_summary,
    strike_load,
)
from rinkline.store import Record

__all__ = [
    "COMMANDS",
    "EQUIPMENT",
    "INSPECTION_DAYS",
    "INSPECTION_SPEC",
    "LOAD_SPEC",
    "POINT_SPEC",
    "SAFETY_DIVISOR",
    "SPECS",
    "current_load_tenths_kg",
    "inspect_point",
    "point_position",
    "rigging_summary",
    "strike_load",
    "utilisation_bps",
    "working_limit_tenths_kg",
]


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


position = commands.delegate(point_position, "point_id:int", "at:date")


strike = commands.delegate(strike_load, "load_id:int", "struck_at")


inspect = commands.delegate(
    inspect_point,
    "point_id:int",
    "inspected_at",
    "inspector_name",
    "result",
    "defect?",
    "shock_load:flag",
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


summary = commands.delegate(rigging_summary, "window")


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
