"""Para ice hockey sleds: fitting, blades, and maintenance.

Rules unique to this slice:
- A sled bucket is fitted to the athlete: bucket width in
  millimetres must clear hip width by 10-40 mm — tighter traps,
  wider slides — and the fitting records both measurements.
- Blades sit 30-40 mm apart under the bucket; spacing outside
  that band is refused at fitting, not discovered on the ice.
- Sticks come in pairs with picks; a pair is issued together and
  returned together, and a broken pick takes the pair out of
  service until repaired.
- Sled frames are inspected monthly for cracks at the welds; a
  cracked frame is retired, never welded back into service.
- Athlete measurements are sensitive: manager-only registers,
  public catalogue.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.sleds_domain import (
    BLADE_SPACING_MAX_MM,
    BLADE_SPACING_MIN_MM,
    BUCKET_CLEARANCE_MAX_MM,
    BUCKET_CLEARANCE_MIN_MM,
    FITTING_SPEC,
    FRAME_MATERIALS,
    INSPECTION_DAYS,
    INSPECTION_SPEC,
    SLED_SPEC,
    SPECS,
    blade_spacing_legal,
    bucket_fits,
)
from rinkline.sleds_services import (
    fit_sled,
    inspect_sled,
    sled_position,
    sleds_summary,
)
from rinkline.store import Record

__all__ = [
    "BLADE_SPACING_MAX_MM",
    "BLADE_SPACING_MIN_MM",
    "BUCKET_CLEARANCE_MAX_MM",
    "BUCKET_CLEARANCE_MIN_MM",
    "COMMANDS",
    "FITTING_SPEC",
    "FRAME_MATERIALS",
    "INSPECTION_DAYS",
    "INSPECTION_SPEC",
    "SLED_SPEC",
    "SPECS",
    "blade_spacing_legal",
    "bucket_fits",
    "fit_sled",
    "inspect_sled",
    "sled_position",
    "sleds_summary",
]


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    frame_materials=FRAME_MATERIALS,
    bucket_clearance_mm=[BUCKET_CLEARANCE_MIN_MM, BUCKET_CLEARANCE_MAX_MM],
    blade_spacing_mm=[BLADE_SPACING_MIN_MM, BLADE_SPACING_MAX_MM],
    inspection_days=INSPECTION_DAYS,
)
list_sleds = commands.lister("para_sleds", order="code", filters=("status", "frame_material"))
add_sled = commands.creator(
    "para_sleds",
    ("code", "frame_material", "bucket_width_mm", "blade_spacing_mm", "acquired_at"),
)
list_fittings = commands.lister(
    "sled_fittings",
    order="fitted_at",
    filters=("athlete_name", "status"),
    int_filters=("sled_id",),
)
list_inspections = commands.lister(
    "sled_inspections",
    order="inspected_at",
    filters=("result",),
    int_filters=("sled_id",),
)
return_sled = commands.dated_transitioner("para_sleds", "available")


fit = commands.delegate(
    fit_sled,
    "sled_id:int",
    "athlete_name",
    "hip_width_mm:int",
    "fitted_at",
    "@actor",
)


inspect = commands.delegate(
    inspect_sled,
    "sled_id:int",
    "inspected_at",
    "@actor",
    "result",
    "notes?",
)


position = commands.delegate(sled_position, "sled_id:int", "at:date")


@commands.options("hip_width_mm", "bucket_width_mm")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    hip = commands.require_int(args, "hip_width_mm")
    bucket = commands.require_int(args, "bucket_width_mm")
    return {
        "hip_width_mm": hip,
        "bucket_width_mm": bucket,
        "clearance_mm": bucket - hip,
        "fits": bucket_fits(hip, bucket),
    }


summary = commands.delegate(sleds_summary, "window")


COMMANDS = commands.registry(
    "sleds",
    ("catalogue", "Clearance and blade spacing bands.", catalogue),
    ("quote", "Whether a bucket fits a hip width.", quote),
    ("list", "Sled register (manager).", list_sleds),
    ("add", "Register a sled (manager).", add_sled),
    ("fit", "Fit and issue a sled (manager).", fit),
    ("fittings", "Fitting register (manager).", list_fittings),
    ("return", "Return an issued sled (manager).", return_sled),
    ("inspect", "Inspect a sled frame (manager).", inspect),
    ("inspections", "Inspection register (manager).", list_inspections),
    ("position", "Sled position at a date (manager).", position),
    ("summary", "Sled summary over a window (manager).", summary),
)
