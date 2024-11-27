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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SYMPTOM_COUNT = 22
SYMPTOM_MAX_EACH = 6
SYMPTOM_SCORE_MAX = SYMPTOM_COUNT * SYMPTOM_MAX_EACH
STAGES = (
    "rest",
    "light_aerobic",
    "sport_specific",
    "non_contact",
    "full_contact",
    "match_play",
)
STAGE_MIN_HOURS = 24
ADULT_MIN_DAYS = 6
YOUTH_MIN_DAYS = 14
YOUTH_AGE_LIMIT = 18


def minimum_return_days(age_years: int) -> int:
    if not 4 <= age_years <= 99:
        raise ValidationError(f"age_years must be 4-99: {age_years}")
    return YOUTH_MIN_DAYS if age_years < YOUTH_AGE_LIMIT else ADULT_MIN_DAYS


def earliest_return(incident_at: str, age_years: int) -> str:
    start = parse_ts(incident_at, "incident_at")
    return format_ts(start + timedelta(days=minimum_return_days(age_years)))


def next_stage(completed: list[str]) -> str | None:
    """The only stage that may be recorded next, or None when done."""
    done = [stage for stage in STAGES if stage in completed]
    if len(done) == len(STAGES):
        return None
    return STAGES[len(done)]


def _assessment(store: Store, assessment_id: int) -> Record:
    return store.get("concussion_assessments", assessment_id)


def _completed_stages(store: Store, assessment_id: int) -> list[Record]:
    rows = store.list(
        "concussion_stages", where={"assessment_id": assessment_id}, order="completed_at"
    )
    return [row for row in rows if row["status"] == "completed"]


def _validate_assessment(_store: Store, values: Record) -> None:
    minimum_return_days(int(values["age_years"]))
    if parse_ts(str(values["assessed_at"])) < parse_ts(str(values["incident_at"])):
        raise ValidationError("assessed_at cannot precede incident_at")
    if int(values["symptom_score"]) > SYMPTOM_SCORE_MAX:
        raise ValidationError(f"symptom_score must be 0-{SYMPTOM_SCORE_MAX}")


def _validate_stage(store: Store, values: Record) -> None:
    if not creating(values):
        return
    assessment = _assessment(store, int(values["assessment_id"]))
    if assessment["status"] in ("cleared", "withdrawn"):
        raise ConflictError(f"assessment #{assessment['id']} is {assessment['status']}")
    done = _completed_stages(store, int(assessment["id"]))
    expected = next_stage([str(row["stage"]) for row in done])
    if values["status"] == "completed" and values["stage"] != expected:
        raise ConflictError(f"next stage is {expected!r}, not {values['stage']!r}")
    completed_at = parse_ts(str(values["completed_at"]), "completed_at")
    if done:
        last = parse_ts(str(done[-1]["completed_at"]))
        if completed_at < last + timedelta(hours=STAGE_MIN_HOURS):
            raise ConflictError(f"stages need {STAGE_MIN_HOURS} hours symptom-free between them")
    elif completed_at < parse_ts(str(assessment["incident_at"])):
        raise ValidationError("completed_at cannot precede the incident")


def _validate_clearance(store: Store, values: Record) -> None:
    if not creating(values):
        return
    assessment = _assessment(store, int(values["assessment_id"]))
    if assessment["status"] != "in_protocol":
        raise ConflictError(f"assessment #{assessment['id']} is {assessment['status']}")
    done = [str(row["stage"]) for row in _completed_stages(store, int(assessment["id"]))]
    if next_stage(done) is not None:
        raise ConflictError(f"stage {next_stage(done)!r} is still outstanding")
    earliest = parse_ts(
        earliest_return(str(assessment["incident_at"]), int(assessment["age_years"]))
    )
    if parse_ts(str(values["cleared_at"]), "cleared_at") < earliest:
        raise ConflictError(f"clearance cannot precede {format_ts(earliest)} for this age group")


ASSESSMENT_SPEC = spec(
    "concussion_assessments",
    player_name=text(),
    age_years=count(minimum=4, maximum=99),
    incident_at=stamp(),
    assessed_at=stamp(),
    assessor_name=text(),
    symptom_score=count(minimum=0, maximum=SYMPTOM_SCORE_MAX),
    red_flags=flag(),
    status=status("in_protocol", ("in_protocol", "cleared", "withdrawn")),
    transitions={"in_protocol": ("cleared", "withdrawn")},
    validate=_validate_assessment,
)

STAGE_SPEC = spec(
    "concussion_stages",
    assessment_id=ref(),
    stage=text(choices=STAGES),
    completed_at=stamp(),
    symptom_free=flag(),
    supervised_by=text(),
    status=status("completed", ("completed", "symptoms_recurred", "void")),
    transitions={"completed": ("void",), "symptoms_recurred": ("void",)},
    validate=_validate_stage,
)

CLEARANCE_SPEC = spec(
    "concussion_clearances",
    assessment_id=ref(),
    cleared_at=stamp(),
    clinician_name=text(),
    clinician_registration=text(max_length=40),
    notes=text(max_length=500, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_clearance,
)

SPECS = {s.table: s for s in (ASSESSMENT_SPEC, STAGE_SPEC, CLEARANCE_SPEC)}


# -- service layer ---------------------------------------------------
def protocol_position(store: Store, assessment_id: int) -> Record:
    """Stages done, next stage, and the earliest lawful return."""
    assessment = _assessment(store, assessment_id)
    done = _completed_stages(store, assessment_id)
    return {
        "assessment_id": assessment_id,
        "player_name": assessment["player_name"],
        "status": assessment["status"],
        "symptom_score": assessment["symptom_score"],
        "stages_completed": [row["stage"] for row in done],
        "next_stage": next_stage([str(row["stage"]) for row in done]),
        "earliest_return_at": earliest_return(
            str(assessment["incident_at"]), int(assessment["age_years"])
        ),
        "minimum_days": minimum_return_days(int(assessment["age_years"])),
    }


def record_stage(
    store: Store,
    assessment_id: int,
    stage: str,
    completed_at: str,
    supervised_by: str,
    symptom_free: bool,
) -> Record:
    """Record a stage; recurring symptoms step the player back."""
    parse_ts(completed_at, "completed_at")
    if not symptom_free:
        # A recurrence voids the last completed stage in the same
        # transaction, so the player genuinely goes back one stage.
        with store.transaction():
            done = _completed_stages(store, assessment_id)
            row = store.create(
                "concussion_stages",
                {
                    "assessment_id": assessment_id,
                    "stage": stage,
                    "completed_at": completed_at,
                    "symptom_free": 0,
                    "supervised_by": supervised_by,
                    "status": "symptoms_recurred",
                },
            )
            if done:
                store.transition("concussion_stages", int(done[-1]["id"]), "void")
        row["stepped_back_to"] = protocol_position(store, assessment_id)["next_stage"]
        return row
    return store.create(
        "concussion_stages",
        {
            "assessment_id": assessment_id,
            "stage": stage,
            "completed_at": completed_at,
            "symptom_free": 1,
            "supervised_by": supervised_by,
            "status": "completed",
        },
    )


def clear_player(
    store: Store,
    assessment_id: int,
    cleared_at: str,
    clinician_name: str,
    clinician_registration: str,
    notes: str = "",
) -> Record:
    """Clinician clearance plus assessment closure, atomically."""
    parse_ts(cleared_at, "cleared_at")
    with store.transaction():
        clearance = store.create(
            "concussion_clearances",
            {
                "assessment_id": assessment_id,
                "cleared_at": cleared_at,
                "clinician_name": clinician_name,
                "clinician_registration": clinician_registration,
                "notes": notes,
            },
        )
        store.transition("concussion_assessments", assessment_id, "cleared")
    clearance["protocol"] = protocol_position(store, assessment_id)
    return clearance


def concussion_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Incidents and clearances over a window (manager)."""
    assessments = store.list_between(
        "concussion_assessments", "incident_at", format_ts(start), format_ts(end)
    )
    clearances = store.list_between(
        "concussion_clearances",
        "cleared_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    youth = [row for row in assessments if int(row["age_years"]) < YOUTH_AGE_LIMIT]
    return {
        "assessments": len(assessments),
        "youth_assessments": len(youth),
        "red_flag_assessments": commands.count_where(assessments, "red_flags", 1),
        "in_protocol": commands.count_where(assessments, "status", "in_protocol"),
        "clearances": len(clearances),
        "average_symptom_score": (
            round(sum(int(row["symptom_score"]) for row in assessments) / len(assessments), 2)
            if assessments
            else None
        ),
    }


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


@commands.options("assessment_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Protocol position for one player (manager)."""
    return protocol_position(ctx.store, commands.require_int(args, "assessment_id"))


@commands.options("assessment_id", "stage", "completed_at", "supervised_by", "symptom_free")
def stage(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a return-to-play stage (manager)."""
    return record_stage(
        ctx.store,
        commands.require_int(args, "assessment_id"),
        commands.require(args, "stage"),
        commands.require(args, "completed_at"),
        commands.require(args, "supervised_by"),
        commands.flag_value(args, "symptom_free", default=True),
    )


@commands.options(
    "assessment_id", "cleared_at", "clinician_name", "clinician_registration", "notes"
)
def clear(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a player back to match play (manager)."""
    return clear_player(
        ctx.store,
        commands.require_int(args, "assessment_id"),
        commands.require(args, "cleared_at"),
        commands.require(args, "clinician_name"),
        commands.require(args, "clinician_registration"),
        args.get("notes", ""),
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Concussion summary over a window (manager)."""
    start, end = commands.date_window(args)
    return concussion_summary(ctx.store, start, end)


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
