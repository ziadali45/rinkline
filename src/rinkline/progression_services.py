"""Service layer for progression: specs, pure rules, and domain logic.

Split from ``progression`` so the declarative and transactional
half reads separately from the CLI wiring; ``progression``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL, level_window_ok, places_left
from rinkline.store import Record, Store, clash_in, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

MAX_AVAILABILITY_MINUTES = 12 * 60.0
SKILLS = (
    "glides",
    "stops",
    "edges",
    "turns",
    "crossovers",
    "backwards",
    "jumps",
    "spins",
)
BADGE_MIN_SCORE = 75
ASSESSMENT_PASS_AVERAGE = 70
ASSESSMENT_DISTINCTION_AVERAGE = 85
ASSESSMENT_STRAND_FLOOR = 50


def assessment_result(technique: int, edges: int, control: int) -> str:
    """Derived assessment result from the three exact strand scores."""
    for name, value in (("technique", technique), ("edges", edges), ("control", control)):
        if not 0 <= value <= 100:
            raise ValidationError(f"{name}_score must be 0-100: {value}")
    average = (technique + edges + control) / 3
    if min(technique, edges, control) < ASSESSMENT_STRAND_FLOOR:
        return "retry"
    if average >= ASSESSMENT_DISTINCTION_AVERAGE:
        return "distinction"
    return "pass" if average >= ASSESSMENT_PASS_AVERAGE else "retry"


def _coach_for_level(store: Store, coach_id: int, level: int, what: str) -> Record:
    coach = store.get("coaches", coach_id)
    if int(coach["certified_level"]) < level:
        raise ValidationError(f"level {level} {what} needs a coach certified to that level")
    return coach


def _validate_availability(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    if coach["status"] == "retired":
        raise ConflictError(f"coach {coach['name']!r} is retired")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "availability window")
    if minutes_between(starts, ends) > MAX_AVAILABILITY_MINUTES:
        raise ValidationError("availability window must be at most 12 hours")
    windows = store.list("coach_availability", where={"coach_id": values["coach_id"]})
    clash = clash_in(windows, starts, ends, exclude_id=values.get("id"))
    if clash is not None:
        raise ConflictError(f"availability overlaps window #{clash['id']}")


def _validate_waitlist(store: Store, values: Record) -> None:
    lesson = store.get("lessons", int(values["lesson_id"]))
    commands.guard_status(lesson, ("scheduled",), "lesson #{id} is {status}")
    if not level_window_ok(int(values["current_level"]), int(lesson["level"])):
        raise ValidationError(
            f"level {lesson['level']} lesson needs a level {int(lesson['level']) - 1} or "
            f"{lesson['level']} student, not level {values['current_level']}"
        )
    if places_left(store, lesson) > 0:
        raise ConflictError(f"lesson #{lesson['id']} still has places; enrol directly")
    for other in store.list("lesson_waitlist", where={"lesson_id": lesson["id"]}):
        same_student = str(other["student_name"]).lower() == str(values["student_name"]).lower()
        if same_student and other["status"] in ("waiting", "offered"):
            raise ConflictError(f"{values['student_name']!r} is already on the waitlist")


def _validate_milestone(store: Store, values: Record) -> None:
    _coach_for_level(store, int(values["coach_id"]), int(values["level"]), "milestone")
    for other in store.list("skill_milestones"):
        same = (
            str(other["student_name"]).lower() == str(values["student_name"]).lower()
            and other["skill"] == values["skill"]
            and int(other["level"]) == int(values["level"])
        )
        if same and other["status"] in ("recorded", "verified"):
            raise ConflictError(
                f"{values['student_name']!r} already has a {values['skill']} "
                f"milestone at level {values['level']}"
            )


def _validate_badge(store: Store, values: Record) -> None:
    _coach_for_level(store, int(values["coach_id"]), int(values["level"]), "badge")
    if int(values["score"]) < BADGE_MIN_SCORE:
        raise ValidationError(f"a badge needs a score of at least {BADGE_MIN_SCORE}")
    if creating(values):
        for other in store.list("badge_awards", where={"status": "awarded"}):
            same = (
                str(other["student_name"]).lower() == str(values["student_name"]).lower()
                and other["skill"] == values["skill"]
                and int(other["level"]) == int(values["level"])
            )
            if same:
                raise ConflictError(
                    f"{values['student_name']!r} already holds the level "
                    f"{values['level']} {values['skill']} badge"
                )


def _validate_assessment(store: Store, values: Record) -> None:
    _coach_for_level(store, int(values["coach_id"]), int(values["level"]), "assessment")
    if creating(values):
        values["result"] = assessment_result(
            int(values["technique_score"]),
            int(values["edges_score"]),
            int(values["control_score"]),
        )


AVAILABILITY_SPEC = spec(
    "coach_availability",
    coach_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    note=text(max_length=200, required=False, default=""),
    status=status("available", ("available", "cancelled")),
    transitions={"available": ("cancelled",)},
    before_create=_validate_availability,
)

WAITLIST_SPEC = spec(
    "lesson_waitlist",
    lesson_id=ref(),
    student_name=text(),
    current_level=count(minimum=MIN_LEVEL, maximum=MAX_LEVEL),
    joined_at=stamp(),
    status=status("waiting", ("waiting", "offered", "converted", "expired", "withdrawn")),
    offer_expires_at=stamp(required=False),
    transitions={
        "waiting": ("offered", "withdrawn", "expired"),
        "offered": ("converted", "expired", "withdrawn"),
    },
    before_create=_validate_waitlist,
)

MILESTONE_SPEC = spec(
    "skill_milestones",
    student_name=text(),
    coach_id=ref(),
    level=count(minimum=MIN_LEVEL, maximum=MAX_LEVEL),
    skill=text(choices=SKILLS),
    score=count(minimum=0, maximum=100),
    achieved_at=stamp(),
    status=status("recorded", ("recorded", "verified", "revoked")),
    verified_by=text(required=False),
    transitions={"recorded": ("verified", "revoked"), "verified": ("revoked",)},
    before_create=_validate_milestone,
)

BADGE_SPEC = spec(
    "badge_awards",
    student_name=text(),
    level=count(minimum=MIN_LEVEL, maximum=MAX_LEVEL),
    skill=text(choices=SKILLS),
    awarded_at=stamp(),
    coach_id=ref(),
    score=count(minimum=0, maximum=100),
    status=status("awarded", ("awarded", "revoked")),
    transitions={"awarded": ("revoked",)},
    validate=_validate_badge,
)

ASSESSMENT_SPEC = spec(
    "skill_assessments",
    student_name=text(),
    coach_id=ref(),
    level=count(minimum=MIN_LEVEL, maximum=MAX_LEVEL),
    assessed_at=stamp(),
    technique_score=count(maximum=100),
    edges_score=count(maximum=100),
    control_score=count(maximum=100),
    result=text(choices=("pass", "retry", "distinction"), default="retry"),
    status=status("recorded", ("recorded", "verified")),
    transitions={"recorded": ("verified",)},
    validate=_validate_assessment,
)

SPECS = {
    s.table: s
    for s in (AVAILABILITY_SPEC, WAITLIST_SPEC, MILESTONE_SPEC, BADGE_SPEC, ASSESSMENT_SPEC)
}


# -- service layer ---------------------------------------------------
def award_badge(
    store: Store,
    student_name: str,
    level: int,
    skill: str,
    awarded_at: str,
    coach_id: int,
    score: int,
) -> Record:
    """Award a badge on a qualifying score, coach level checked."""
    parse_ts(awarded_at, "awarded_at")
    return store.create(
        "badge_awards",
        {
            "student_name": student_name,
            "level": level,
            "skill": skill,
            "awarded_at": awarded_at,
            "coach_id": coach_id,
            "score": score,
        },
    )


def record_assessment(
    store: Store,
    student_name: str,
    coach_id: int,
    level: int,
    assessed_at: str,
    technique_score: int,
    edges_score: int,
    control_score: int,
) -> Record:
    """Record a three-strand assessment; result derived."""
    parse_ts(assessed_at, "assessed_at")
    entry = store.create(
        "skill_assessments",
        {
            "student_name": student_name,
            "coach_id": coach_id,
            "level": level,
            "assessed_at": assessed_at,
            "technique_score": technique_score,
            "edges_score": edges_score,
            "control_score": control_score,
        },
    )
    entry["average_score"] = round((technique_score + edges_score + control_score) / 3, 2)
    return entry


def progression_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Milestones, badges, and assessment outcomes over a window."""
    milestones = store.between("skill_milestones", "achieved_at", start, end)
    badges = store.between("badge_awards", "awarded_at", start, end)
    assessments = store.between("skill_assessments", "assessed_at", start, end)
    return {
        "milestones": len(milestones),
        "milestones_verified": commands.count_where(milestones, "status", "verified"),
        "badges_awarded": commands.count_where(badges, "status", "awarded"),
        "badges_by_skill": commands.counts_by(badges, "skill", SKILLS),
        "assessments": len(assessments),
        "assessments_by_result": commands.counts_by(
            assessments, "result", ("pass", "retry", "distinction")
        ),
        "students_assessed": len({row["student_name"] for row in assessments}),
    }
