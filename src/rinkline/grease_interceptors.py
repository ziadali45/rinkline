"""Grease interceptors: fat depth, servicing, and disposal proof.

Rules unique to this slice:
- A trap is serviced on measured fat depth, not on hope: when
  the fat and solids layer passes a quarter of the working
  depth in basis points, the trap is due, and a reading at or
  over that line moves it out of service until it is emptied.
- Emptying is weighed in whole grams of waste removed and
  priced per kilogram with a call-out floor; the waste leaves
  under a manifest reference, because fat poured into a drain
  at midnight is still the rink's fat in the morning.
- A service that removes more waste than the trap can hold is
  refused, as is a manifest reference already used, so one
  tanker visit cannot paper over two traps.
- Kitchen discharge is sampled for fat in milligrams per litre;
  a sample over the consent limit records a breach and the
  surcharge is exact cents per milligram over, per day sampled,
  so a dirty kitchen pays by measurement, not by argument.
- Servicing intervals are explicit: the next due date is the
  service date plus the trap's interval days, and an overdue
  list is judged against a stated date, never the wall clock.
- Contractor contacts, manifests, and surcharge money are
  sensitive: traps, services, samples, and the summary need a
  manager. Recording a depth reading is operator work; the
  catalogue and the fill quote are viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.grease_interceptors_services import (
    CALLOUT_FLOOR_CENTS,
    CONSENT_LIMIT_MG_PER_LITRE,
    DUE_FILL_BASIS_POINTS,
    LOCATIONS,
    READING_SPEC,
    SAMPLE_SPEC,
    SERVICE_SPEC,
    SPECS,
    SURCHARGE_CENTS_PER_MG,
    TRAP_KINDS,
    TRAP_SPEC,
    TRAP_STATUSES,
    breach_surcharge_cents,
    emptying_fee_cents,
    fill_basis_points,
    grease_summary,
    location_position,
    overdue_traps,
    quote_fill,
    record_reading,
    record_sample,
    sample_trend,
    service_due,
    service_trap,
    trap_position,
)

__all__ = (
    "CALLOUT_FLOOR_CENTS",
    "COMMANDS",
    "CONSENT_LIMIT_MG_PER_LITRE",
    "DUE_FILL_BASIS_POINTS",
    "LOCATIONS",
    "READING_SPEC",
    "SAMPLE_SPEC",
    "SERVICE_SPEC",
    "SPECS",
    "SURCHARGE_CENTS_PER_MG",
    "TRAP_KINDS",
    "TRAP_SPEC",
    "TRAP_STATUSES",
    "add_trap",
    "breach_surcharge_cents",
    "catalogue",
    "emptying_fee_cents",
    "fill_basis_points",
    "grease_summary",
    "list_readings",
    "list_services",
    "list_traps",
    "location",
    "location_position",
    "overdue",
    "overdue_traps",
    "position",
    "quote",
    "quote_fill",
    "reading",
    "record_reading",
    "record_sample",
    "retire_trap",
    "sample",
    "sample_trend",
    "service",
    "service_due",
    "service_trap",
    "summary",
    "trap_position",
    "trend",
)

catalogue = commands.catalogue_of(
    trap_kinds=TRAP_KINDS,
    locations=LOCATIONS,
    due_fill_basis_points=DUE_FILL_BASIS_POINTS,
    consent_limit_mg_per_litre=CONSENT_LIMIT_MG_PER_LITRE,
)
quote = commands.calculator(quote_fill, "fat_depth_mm:int", "working_depth_mm:int")
list_traps = commands.lister("grease_traps", order="label", filters=("location", "status"))
add_trap = commands.creator(
    "grease_traps",
    (
        "label",
        "kind",
        "location",
        "capacity_litres",
        "working_depth_mm",
        "interval_days",
        "price_per_kg_cents",
        "contractor_email",
        "installed_at",
    ),
)
retire_trap = commands.transitioner("grease_traps", "retired")
reading = commands.delegate(
    record_reading, "trap_id:int", "read_at:datestr", "fat_depth_mm:int", "@actor"
)
list_readings = commands.lister(
    "grease_readings", order="read_at", filters=("status",), int_filters=("trap_id",)
)
service = commands.delegate(
    service_trap, "trap_id:int", "serviced_at:datestr", "waste_grams:int", "manifest_ref"
)
list_services = commands.lister(
    "grease_services", order="serviced_at", filters=("status",), int_filters=("trap_id",)
)
sample = commands.delegate(
    record_sample, "trap_id:int", "sampled_at:datestr", "fat_mg_per_litre:int", "lab_ref"
)
overdue = commands.delegate(overdue_traps, "at:date")
trend = commands.delegate(sample_trend, "trap_id:int")
position = commands.delegate(trap_position, "trap_id:int")
location = commands.delegate(location_position, "location")
summary = commands.delegate(grease_summary, "window")

COMMANDS = commands.registry(
    "greasetraps",
    ("catalogue", "Trap kinds, locations, consent limit.", catalogue),
    ("quote", "Fill share and due answer by depth.", quote),
    ("traps", "Grease trap register (manager).", list_traps),
    ("trap-add", "Register a grease trap (manager).", add_trap),
    ("trap-retire", "Retire a grease trap (manager).", retire_trap),
    ("reading", "Record a fat depth reading.", reading),
    ("readings", "Reading register (manager).", list_readings),
    ("service", "Empty a trap under a manifest (manager).", service),
    ("services", "Service and manifest register (manager).", list_services),
    ("sample", "Record a discharge sample (manager).", sample),
    ("overdue", "Traps past interval at a date (manager).", overdue),
    ("trend", "Discharge sample trend for a trap (manager).", trend),
    ("position", "One trap's readings and waste (manager).", position),
    ("location", "One location's traps and surcharges (manager).", location),
    ("summary", "Grease summary over a window (manager).", summary),
)
