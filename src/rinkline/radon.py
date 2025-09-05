"""Radon: detectors, long measurements, and remediation.

Rules unique to this slice:
- A measurement runs at least ninety days on a calibrated
  detector; a weekend reading is weather, not exposure, and is
  refused at placement rather than explained away later.
- Readings band against target and action levels in whole
  becquerels, with the band and action verdict computed and
  stored, and exposure scales by stated occupancy hours.
- Remediation follows an action-level reading only, once, and
  states its retest date; a room already at target does not
  get a sump because a contractor is on site.
- Room readings and contractor costs are sensitive: registers,
  positions, and the summary need a manager. Placements and
  readings are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.radon_services import (
    ACTION_LEVEL_BQ,
    DETECTOR_KINDS,
    DETECTOR_SPEC,
    MIN_MEASUREMENT_DAYS,
    PLACEMENT_SPEC,
    READING_SPEC,
    REMEDIATION_KINDS,
    REMEDIATION_SPEC,
    ROOM_KINDS,
    SPECS,
    TARGET_LEVEL_BQ,
    action_rooms,
    band_for,
    bq_from_decimal,
    dose_basis_points,
    measurement_valid,
    quote_exposure,
    radon_summary,
    record_reading,
    record_remediation,
    retest_due_at,
    retest_due_list,
    room_position,
)

__all__ = (
    "ACTION_LEVEL_BQ",
    "COMMANDS",
    "DETECTOR_KINDS",
    "DETECTOR_SPEC",
    "MIN_MEASUREMENT_DAYS",
    "PLACEMENT_SPEC",
    "READING_SPEC",
    "REMEDIATION_KINDS",
    "REMEDIATION_SPEC",
    "ROOM_KINDS",
    "SPECS",
    "TARGET_LEVEL_BQ",
    "action",
    "action_rooms",
    "band_for",
    "bq_from_decimal",
    "catalogue",
    "detector_add",
    "detectors",
    "dose_basis_points",
    "measurement_valid",
    "place",
    "placements",
    "position",
    "quote",
    "quote_exposure",
    "radon_summary",
    "read",
    "readings",
    "record_reading",
    "record_remediation",
    "remediate",
    "remediations",
    "retest_due",
    "retest_due_at",
    "retest_due_list",
    "room_position",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    detector_kinds=DETECTOR_KINDS,
    remediation_kinds=REMEDIATION_KINDS,
    room_kinds=ROOM_KINDS,
    action_level_bq=ACTION_LEVEL_BQ,
    min_measurement_days=MIN_MEASUREMENT_DAYS,
)
quote = commands.calculator(quote_exposure, "becquerels:int", "hours_per_week:int")
detectors = commands.lister("radon_detectors", order="code", filters=("kind", "status"))
detector_add = commands.creator("radon_detectors", ("code", "kind", "calibrated_at"))
place = commands.creator(
    "radon_placements",
    ("detector_id", "room_label", "room_kind", "placed_at", "collected_at", "placed_by"),
)
placements = commands.lister(
    "radon_placements", order="placed_at", filters=("room_kind",), int_filters=("detector_id",)
)
read = commands.delegate(
    record_reading, "placement_id:int", "read_at:datestr", "becquerels:int", "lab_name"
)
readings = commands.lister(
    "radon_readings", order="read_at", filters=("band",), int_filters=("placement_id",)
)
remediate = commands.delegate(
    record_remediation,
    "reading_id:int",
    "kind",
    "remediated_at:datestr",
    "contractor_name",
    "cost_cents:int",
)
remediations = commands.lister("radon_remediations", order="remediated_at", filters=("kind",))
action = commands.delegate(action_rooms)
retest_due = commands.delegate(retest_due_list, "at:date")
position = commands.delegate(room_position, "room_label")
summary = commands.delegate(radon_summary, "window")

COMMANDS = commands.registry(
    "radon",
    ("catalogue", "Detector, room, remediation kinds.", catalogue),
    ("quote", "Band and dose share for a reading.", quote),
    ("detectors", "Detector register (manager).", detectors),
    ("detector-add", "Add a calibrated detector (manager).", detector_add),
    ("place", "Place a detector for a long measurement.", place),
    ("placements", "Placement register (manager).", placements),
    ("read", "Record a lab reading, band computed.", read),
    ("readings", "Reading register (manager).", readings),
    ("remediate", "Remediate an action-level room (manager).", remediate),
    ("remediations", "Remediation register (manager).", remediations),
    ("action", "Rooms at the action level (manager).", action),
    ("retest-due", "Remediations past retest (manager).", retest_due),
    ("position", "One room's readings and band (manager).", position),
    ("summary", "Radon summary over a window (manager).", summary),
)
