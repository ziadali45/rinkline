"""Power skating clinics: edge work, capacity, and assessments.

Rules unique to this slice:
- Clinic capacity is derived, never typed: the smaller of the
  coach-ratio limit for the age band and the sheet-area limit at
  forty square metres per skater. A stored capacity that
  disagrees with its sheet, coaches, and band is refused inside
  the creating transaction.
- Enrolment fills the derived capacity first and waitlists after
  it, in enrolment order. Withdrawing an enrolled skater
  promotes the earliest waitlisted skater in the same
  transaction, so a freed place is never sold twice or lost.
- An assessment scores stride length, edge quality, and speed
  in exact units, weighted into basis points with each
  component capped, so one huge stride cannot mask poor edges.
- Skater names and payments are sensitive: registers and the
  summary need a manager; enrolment and assessment are desk work
  for an operator, and the catalogue and capacity quote are
  viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.power_skating_services import (
    AGE_BANDS,
    AREA_PER_SKATER_M2,
    ASSESSMENT_SPEC,
    CLINIC_SPEC,
    EDGE_CAP,
    ENROLMENT_SPEC,
    FOCUSES,
    MAX_CLINIC_MINUTES,
    SKATERS_PER_COACH,
    SPECS,
    SPEED_CAP_TENTHS_KMH,
    STRIDE_CAP_CM,
    assess_skater,
    assessment_bps,
    clinic_capacity,
    clinic_position,
    enrol_skater,
    power_summary,
    quote_capacity,
    schedule_clinic,
    withdraw_skater,
)

__all__ = (
    "AGE_BANDS",
    "AREA_PER_SKATER_M2",
    "ASSESSMENT_SPEC",
    "CLINIC_SPEC",
    "COMMANDS",
    "EDGE_CAP",
    "ENROLMENT_SPEC",
    "FOCUSES",
    "MAX_CLINIC_MINUTES",
    "SKATERS_PER_COACH",
    "SPECS",
    "SPEED_CAP_TENTHS_KMH",
    "STRIDE_CAP_CM",
    "assess_skater",
    "assessment_bps",
    "clinic_capacity",
    "clinic_position",
    "enrol_skater",
    "power_summary",
    "quote_capacity",
    "schedule_clinic",
    "withdraw_skater",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    focuses=FOCUSES,
    age_bands=AGE_BANDS,
    skaters_per_coach=SKATERS_PER_COACH,
    area_per_skater_m2=AREA_PER_SKATER_M2,
    max_clinic_minutes=MAX_CLINIC_MINUTES,
)
quote = commands.calculator(quote_capacity, "age_band", "coaches:int", "area_m2:int")
schedule = commands.delegate(
    schedule_clinic,
    "sheet_id:int",
    "coach_name",
    "focus",
    "age_band",
    "starts_at:datestr",
    "ends_at:datestr",
    "coaches:int",
    "price_cents:int=0",
)
list_clinics = commands.lister(
    "power_clinics", order="starts_at", filters=("focus", "age_band", "status")
)
complete = commands.transitioner("power_clinics", "completed")
cancel = commands.transitioner("power_clinics", "cancelled")
enrol = commands.delegate(enrol_skater, "clinic_id:int", "skater_name", "paid_cents:int=0")
list_enrolments = commands.lister(
    "power_enrolments", order="id", filters=("status",), int_filters=("clinic_id",)
)
withdraw = commands.delegate(withdraw_skater, "id:int", "at:datestr")
assess = commands.delegate(
    assess_skater,
    "clinic_id:int",
    "skater_name",
    "assessed_at:datestr",
    "stride_cm:int",
    "edge_score:int",
    "speed_tenths_kmh:int",
)
list_assessments = commands.lister(
    "power_assessments",
    order="assessed_at",
    filters=("status",),
    int_filters=("clinic_id",),
)
position = commands.delegate(clinic_position, "clinic_id:int")
summary = commands.delegate(power_summary, "window")

COMMANDS = commands.registry(
    "powerskating",
    ("catalogue", "Focuses, bands, and ratios.", catalogue),
    ("quote", "Derived clinic capacity.", quote),
    ("clinic-add", "Schedule a clinic (manager).", schedule),
    ("clinics", "Clinic register (manager).", list_clinics),
    ("complete", "Complete a clinic (manager).", complete),
    ("cancel", "Cancel a clinic (manager).", cancel),
    ("enrol", "Enrol or waitlist a skater (operator).", enrol),
    ("enrolments", "Enrolment register (manager).", list_enrolments),
    ("withdraw", "Withdraw a place (operator).", withdraw),
    ("assess", "Record an assessment (operator).", assess),
    ("assessments", "Assessment register (manager).", list_assessments),
    ("position", "Clinic fill and money (manager).", position),
    ("summary", "Power skating summary (manager).", summary),
)
