"""Pest control: bait stations, activity scores, and treatments.

Rules unique to this slice:
- Every bait station is numbered and mapped; a visit records
  take in grams per station, and the activity score for a visit
  is computed from stations with take over stations checked, in
  basis points, so trends are numbers not adjectives. A stored
  score that disagrees with its counts is refused.
- Per-station readings sit under a visit: take in exact grams
  and bait remaining in exact percent per station, so the one
  hot station in a quiet visit is visible instead of averaged
  away. A reading restarts that station's check clock in the
  same transaction, and a station reading cannot be recorded
  twice for the same visit.
- A station not checked within its interval is overdue against
  an explicit date; food areas carry the shorter interval, and
  a station never checked is overdue with no date invented.
- Treatment follows evidence: a chemical treatment can only be
  recorded against a visit whose activity score passes the
  threshold, or with a manager's recorded justification, so
  routine spraying without activity is refused.
- Proofing defects (gaps, broken mesh) open with a remedy clock
  and close only with the fix recorded; open defects past their
  deadline are counted in the summary against the window end.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Station locations near food are manager-only. Visits and
  station readings need an operator; stations, readings
  register, treatments, and summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.pest_control_services import (
    AREAS,
    BAIT_REFILL_PCT,
    CHECK_INTERVAL_DAYS,
    DEFAULT_INTERVAL_DAYS,
    PESTS,
    PROOFING_REMEDY_DAYS,
    PROOFING_SPEC,
    READING_SPEC,
    SPECS,
    STATION_SPEC,
    TREATMENT_SPEC,
    TREATMENT_THRESHOLD_BPS,
    VISIT_SPEC,
    activity_bps,
    bait_needs_refill,
    check_due,
    open_proofing,
    overdue_stations,
    pest_summary,
    record_station_reading,
    record_treatment,
    record_visit,
)

__all__ = (
    "AREAS",
    "BAIT_REFILL_PCT",
    "CHECK_INTERVAL_DAYS",
    "COMMANDS",
    "DEFAULT_INTERVAL_DAYS",
    "PESTS",
    "PROOFING_REMEDY_DAYS",
    "PROOFING_SPEC",
    "READING_SPEC",
    "SPECS",
    "STATION_SPEC",
    "TREATMENT_SPEC",
    "TREATMENT_THRESHOLD_BPS",
    "VISIT_SPEC",
    "activity_bps",
    "bait_needs_refill",
    "check_due",
    "open_proofing",
    "overdue_stations",
    "pest_summary",
    "record_station_reading",
    "record_treatment",
    "record_visit",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    pests=PESTS,
    areas=AREAS,
    treatment_threshold_bps=TREATMENT_THRESHOLD_BPS,
    bait_refill_pct=BAIT_REFILL_PCT,
)
add_station = commands.creator("pest_stations", ("code", "area", "location", "target_pest"))
list_stations = commands.lister("pest_stations", order="code", filters=("area", "status"))
list_readings = commands.lister(
    "pest_station_readings", order="read_at", filters=("status",), int_filters=("station_id",)
)


visit = commands.delegate(
    record_visit,
    "visited_at:datestr",
    "technician",
    "stations_checked:int",
    "stations_with_take:int=0",
    "take_grams:int=0",
    "station_codes:csv",
)


station_reading = commands.delegate(
    record_station_reading,
    "station_id:int",
    "visit_id:int",
    "read_at:datestr",
    "take_grams:int=0",
    "bait_remaining_pct:int=100",
)


treat = commands.delegate(
    record_treatment,
    "visit_id:int",
    "treated_at:datestr",
    "method",
    "justification?",
    "cost_cents:int=0",
)


proofing = commands.delegate(open_proofing, "area", "defect", "found_at:datestr")


close_proofing = commands.dated_transitioner("pest_proofing", "closed", extra_keys=("fix",))


overdue = commands.delegate(overdue_stations, "at:date")


summary = commands.delegate(pest_summary, "window")


COMMANDS = commands.registry(
    "pests",
    ("catalogue", "Pests, areas, threshold.", catalogue),
    ("station-add", "Add a station (manager).", add_station),
    ("stations", "Station map (manager).", list_stations),
    ("visit", "Record a technician visit.", visit),
    ("station-reading", "Read one bait station.", station_reading),
    ("readings", "Station readings (manager).", list_readings),
    ("treat", "Record a treatment (manager).", treat),
    ("proofing", "Open a proofing defect.", proofing),
    ("close-proofing", "Close proofing (manager).", close_proofing),
    ("overdue", "Stations past check interval.", overdue),
    ("summary", "Pest summary (manager).", summary),
)
