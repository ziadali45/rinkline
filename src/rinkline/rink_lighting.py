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

from rinkline import commands
from rinkline.rink_lighting_services import (
    MARGINAL_BPS,
    MEASUREMENT_SPEC,
    PURPOSES,
    RIG_SPEC,
    SCENE_SPEC,
    SPECS,
    TARGET_LUX,
    USAGE_SPEC,
    VERDICTS,
    ZONES,
    expected_lux,
    lighting_summary,
    lux_verdict,
    quote_lux,
    record_measurement,
    record_usage,
    rig_position,
    usage_cost_cents,
    usage_watt_hours,
)

__all__ = (
    "COMMANDS",
    "MARGINAL_BPS",
    "MEASUREMENT_SPEC",
    "PURPOSES",
    "RIG_SPEC",
    "SCENE_SPEC",
    "SPECS",
    "TARGET_LUX",
    "USAGE_SPEC",
    "VERDICTS",
    "ZONES",
    "add_rig",
    "add_scene",
    "catalogue",
    "expected_lux",
    "lighting_summary",
    "list_measurements",
    "list_rigs",
    "list_scenes",
    "list_usage",
    "lux_verdict",
    "measure",
    "position",
    "quote",
    "quote_lux",
    "record_measurement",
    "record_usage",
    "retire_rig",
    "rig_position",
    "summary",
    "usage",
    "usage_cost_cents",
    "usage_watt_hours",
)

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
