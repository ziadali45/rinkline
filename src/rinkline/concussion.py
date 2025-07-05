"""Concussion protocol: assessment, staged return, clearance.

Rules unique to this slice:
- A suspected concussion is assessed on the day with a symptom
  score: 22 symptoms rated 0-6, so 0-132. The score is recorded
  exactly; nobody rounds a head injury into a band.
- Return to play is six stages (rest, light aerobic, sport-specific,
  non-contact training, full-contact practice, match play). Each
  stage needs at least 24 hours symptom-free before the next, so
  the earliest match return is six days after the incident, and
  for under-18s the minimum is fourteen days whatever the stages
  say.
- A stage recorded out of order, or inside 24 hours of the
  previous stage, is refused in the transaction. Symptoms
  recurring at a stage send the player back one stage, recorded
  as its own row rather than an edit.
- Only a named clinician clears a player, and clearance before
  the minimum date for their age group is refused even if every
  stage is complete.
- Assessments, stages, and clearances are medical records: every
  register here is manager-only, and clearance needs a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.concussion_services import (
    ADULT_MIN_DAYS,
    ASSESSMENT_SPEC,
    CLEARANCE_SPEC,
    SPECS,
    STAGE_MIN_HOURS,
    STAGE_SPEC,
    STAGES,
    SYMPTOM_COUNT,
    SYMPTOM_MAX_EACH,
    SYMPTOM_SCORE_MAX,
    YOUTH_AGE_LIMIT,
    YOUTH_MIN_DAYS,
    clear_player,
    concussion_summary,
    earliest_return,
    minimum_return_days,
    next_stage,
    protocol_position,
    record_stage,
)

__all__ = (
    "ADULT_MIN_DAYS",
    "ASSESSMENT_SPEC",
    "CLEARANCE_SPEC",
    "COMMANDS",
    "SPECS",
    "STAGES",
    "STAGE_MIN_HOURS",
    "STAGE_SPEC",
    "SYMPTOM_COUNT",
    "SYMPTOM_MAX_EACH",
    "SYMPTOM_SCORE_MAX",
    "YOUTH_AGE_LIMIT",
    "YOUTH_MIN_DAYS",
    "assess",
    "catalogue",
    "clear",
    "clear_player",
    "concussion_summary",
    "earliest_return",
    "list_assessments",
    "list_clearances",
    "list_stages",
    "minimum_return_days",
    "next_stage",
    "position",
    "protocol_position",
    "record_stage",
    "show_assessment",
    "stage",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    stages=STAGES,
    symptom_score_max=SYMPTOM_SCORE_MAX,
    stage_min_hours=STAGE_MIN_HOURS,
    adult_min_days=ADULT_MIN_DAYS,
    youth_min_days=YOUTH_MIN_DAYS,
)
list_assessments = commands.lister(
    "concussion_assessments", order="incident_at", filters=("status",)
)
show_assessment = commands.shower("concussion_assessments")
assess = commands.creator(
    "concussion_assessments",
    (
        "player_name",
        "age_years",
        "incident_at",
        "assessed_at",
        "assessor_name",
        "symptom_score",
        "red_flags",
    ),
)
list_stages = commands.lister(
    "concussion_stages", order="completed_at", int_filters=("assessment_id",)
)
list_clearances = commands.lister(
    "concussion_clearances", order="cleared_at", int_filters=("assessment_id",)
)


position = commands.delegate(protocol_position, "assessment_id:int")


stage = commands.delegate(
    record_stage,
    "assessment_id:int",
    "stage",
    "completed_at",
    "supervised_by",
    "symptom_free:flag=true",
)


clear = commands.delegate(
    clear_player,
    "assessment_id:int",
    "cleared_at",
    "clinician_name",
    "clinician_registration",
    "notes?",
)


summary = commands.delegate(concussion_summary, "window")


COMMANDS = commands.registry(
    "concussion",
    ("catalogue", "Stages and minimum return periods.", catalogue),
    ("assess", "Record a concussion assessment (manager).", assess),
    ("assessments", "Assessment register (manager).", list_assessments),
    ("show", "Show one assessment (manager).", show_assessment),
    ("position", "Protocol position for a player (manager).", position),
    ("stage", "Record a return stage (manager).", stage),
    ("stages", "Stage register (manager).", list_stages),
    ("clear", "Clinician clearance (manager).", clear),
    ("clearances", "Clearance register (manager).", list_clearances),
    ("summary", "Concussion summary over a window (manager).", summary),
)
