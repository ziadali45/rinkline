"""Coaches, group lessons, waitlists, and level progression.

Rules unique to this slice:
- Skaters progress through levels 1-8. A student may enrol in a lesson
  at their own level (consolidation) or exactly one above (stretch);
  skipping a level is how ankles get broken, so it is refused.
- A coach may only teach at or below their certified level, and a
  lesson's capacity may not exceed the coach's safe group size.
- Promotion is earned, not attended: an assessment score of 75+ at the
  stretch level promotes; 60-74 means repeat the level, below 60 the
  outcome is remedial work before another assessment.
- Lesson price is the coach's hourly rate scaled by duration and a
  10% uplift per level above 1, split across the capacity, rounded up
  to the next 50 cents per student.
Availability, waitlists, and milestones live in
``rinkline.progression``; withdrawing here reports the waitlist head
so the freed place can be offered without a second look-up.
"""

from __future__ import annotations

import math

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import (
    Record,
    Spec,
    Store,
    clash_in,
    count,
    money,
    ref,
    stamp,
    status,
    text,
)
from rinkline.store_spec import specs_of

MIN_LEVEL = 1
MAX_LEVEL = 8
PROMOTION_SCORE = 75
REPEAT_SCORE = 60
MIN_LESSON_MINUTES = 30.0
MAX_LESSON_MINUTES = 120.0


def lesson_price_cents(hourly_rate_cents: int, level: int, minutes: float, capacity: int) -> int:
    """Per-student price: coach cost with level uplift, split, rounded up."""
    if capacity < 1:
        raise ValidationError("capacity must be at least 1")
    coach_cost = hourly_rate_cents * (minutes / 60.0) * (1 + 0.10 * (level - 1))
    return int(math.ceil(coach_cost / capacity / 50.0) * 50)


def promotion_outcome(current_level: int, lesson_level: int, score: int) -> tuple[str, int]:
    """Return (outcome, new_level) for an assessed enrolment."""
    if not 0 <= score <= 100:
        raise ValidationError(f"assessment_score must be 0-100: {score}")
    if lesson_level == current_level + 1 and score >= PROMOTION_SCORE:
        return "promoted", min(MAX_LEVEL, current_level + 1)
    if score >= REPEAT_SCORE:
        return "repeat", current_level
    return "remedial", current_level


def level_window_ok(current_level: int, lesson_level: int) -> bool:
    """Consolidation at own level or one stretch level; never a skip."""
    return lesson_level in (current_level, current_level + 1)


def _require_level_window(current_level: int, lesson_level: int) -> None:
    if not level_window_ok(current_level, lesson_level):
        raise ValidationError(
            f"level {lesson_level} lesson needs a level {lesson_level - 1} or "
            f"{lesson_level} student, not level {current_level}"
        )


def _validate_coach(_store: Store, values: Record) -> None:
    safe_group = 4 + 2 * int(values["certified_level"])
    if int(values["max_students"]) > safe_group:
        raise ValidationError("max_students exceeds the safe group size for this certified level")


COACH_SPEC = Spec(
    table="coaches",
    fields=(
        text("name"),
        count("certified_level", minimum=MIN_LEVEL, maximum=MAX_LEVEL),
        money("hourly_rate_cents", maximum=100_000),
        count("max_students", minimum=1, maximum=20),
        status("active", ("active", "on_leave", "retired")),
    ),
    unique=("name",),
    transitions={"active": ("on_leave", "retired"), "on_leave": ("active", "retired")},
    validate=_validate_coach,
)


def _validate_lesson(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if coach["status"] != "active":
        raise ConflictError(f"coach {coach['name']!r} is {coach['status']}")
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    if int(values["level"]) > int(coach["certified_level"]):
        raise ValidationError(
            f"level {values['level']} exceeds coach certification {coach['certified_level']}"
        )
    if int(values["capacity"]) > int(coach["max_students"]):
        raise ValidationError(
            f"capacity {values['capacity']} exceeds coach group size {coach['max_students']}"
        )
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "lesson")
    minutes = minutes_between(starts, ends)
    if not MIN_LESSON_MINUTES <= minutes <= MAX_LESSON_MINUTES:
        raise ValidationError(
            f"lesson must last {MIN_LESSON_MINUTES:g}-{MAX_LESSON_MINUTES:g} minutes"
        )
    clash = clash_in(
        store.list("lessons", where={"coach_id": values["coach_id"]}),
        starts,
        ends,
        exclude_id=values.get("id"),
    )
    if clash is not None:
        raise ConflictError(f"coach already teaches lesson #{clash['id']} then")
    values["price_cents"] = lesson_price_cents(
        int(coach["hourly_rate_cents"]), int(values["level"]), minutes, int(values["capacity"])
    )


LESSON_SPEC = Spec(
    table="lessons",
    fields=(
        ref("coach_id"),
        ref("sheet_id"),
        text("title", 120),
        count("level", minimum=MIN_LEVEL, maximum=MAX_LEVEL),
        stamp("starts_at"),
        stamp("ends_at"),
        count("capacity", minimum=1, maximum=20),
        money("price_cents", default=0),
        status("scheduled", ("scheduled", "cancelled", "completed")),
    ),
    transitions={"scheduled": ("cancelled", "completed")},
    validate=_validate_lesson,
)


def enrolled_count(store: Store, lesson_id: int) -> int:
    return store.count("lesson_enrolments", {"lesson_id": lesson_id, "status": "enrolled"})


def places_left(store: Store, lesson: Record) -> int:
    return int(lesson["capacity"]) - enrolled_count(store, int(lesson["id"]))


def _validate_enrolment(store: Store, values: Record) -> None:
    lesson = store.get("lessons", int(values["lesson_id"]))
    commands.guard_status(lesson, ("scheduled",), "lesson #{id} is {status}")
    _require_level_window(int(values["current_level"]), int(lesson["level"]))
    if places_left(store, lesson) < 1:
        raise ConflictError(f"lesson #{lesson['id']} is full ({lesson['capacity']} students)")
    for other in store.list("lesson_enrolments", where={"lesson_id": lesson["id"]}):
        same_student = str(other["student_name"]).lower() == str(values["student_name"]).lower()
        if same_student and other["status"] == "enrolled":
            raise ConflictError(f"{values['student_name']!r} is already enrolled")


ENROLMENT_SPEC = Spec(
    table="lesson_enrolments",
    fields=(
        ref("lesson_id"),
        text("student_name"),
        count("current_level", minimum=MIN_LEVEL, maximum=MAX_LEVEL),
        status("enrolled", ("enrolled", "assessed", "withdrawn")),
        count("assessment_score", minimum=0, maximum=100, required=False),
        count("promoted_to_level", minimum=MIN_LEVEL, maximum=MAX_LEVEL, required=False),
    ),
    transitions={"enrolled": ("assessed", "withdrawn")},
    before_create=_validate_enrolment,
)


SPECS = specs_of(COACH_SPEC, LESSON_SPEC, ENROLMENT_SPEC)

add_coach = commands.creator(
    "coaches", ("name", "certified_level", "hourly_rate_cents", "max_students")
)
list_coaches = commands.lister("coaches", order="name", filters=("status",))
add_lesson = commands.creator(
    "lessons",
    ("coach_id", "sheet_id", "title", "level", "starts_at", "ends_at", "capacity"),
)
cancel_lesson = commands.transitioner("lessons", "cancelled")
enrol = commands.creator("lesson_enrolments", ("lesson_id", "student_name", "current_level"))


def _enrich_lesson(ctx: commands.Context, lesson: Record) -> None:
    taken = enrolled_count(ctx.store, int(lesson["id"]))
    lesson["enrolled"] = taken
    lesson["places_left"] = int(lesson["capacity"]) - taken
    lesson["waitlisted"] = ctx.store.count(
        "lesson_waitlist", {"lesson_id": lesson["id"], "status": "waiting"}
    )


list_lessons = commands.lister(
    "lessons", order="starts_at", int_filters=("coach_id", "level"), enrich=_enrich_lesson
)


def _enrich_show(ctx: commands.Context, lesson: Record) -> None:
    _enrich_lesson(ctx, lesson)
    lesson["enrolments"] = ctx.store.list("lesson_enrolments", where={"lesson_id": lesson["id"]})


show_lesson = commands.shower("lessons", enrich=_enrich_show)


@commands.options("id", "assessment_score")
def assess(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an assessment and apply the promotion rule exactly."""
    enrolment = ctx.store.get("lesson_enrolments", commands.require_int(args, "id"))
    lesson = ctx.store.get("lessons", int(enrolment["lesson_id"]))
    score = commands.require_int(args, "assessment_score")
    outcome, new_level = promotion_outcome(
        int(enrolment["current_level"]), int(lesson["level"]), score
    )
    updated = ctx.store.transition(
        "lesson_enrolments",
        int(enrolment["id"]),
        "assessed",
        {
            "assessment_score": score,
            "promoted_to_level": new_level if outcome == "promoted" else None,
        },
    )
    updated["outcome"] = outcome
    updated["new_level"] = new_level
    return updated


@commands.options("id")
def withdraw(ctx: commands.Context, args: commands.Args) -> Record:
    """Withdraw an enrolment and report who is next on the waitlist."""
    enrolment = commands.get_guarded(
        ctx, "lesson_enrolments", args, ("enrolled",), "enrolment #{id} is already {status}"
    )
    with ctx.store.transaction():
        updated = ctx.store.transition("lesson_enrolments", int(enrolment["id"]), "withdrawn")
        lesson = ctx.store.get("lessons", int(enrolment["lesson_id"]))
        waiting = [
            row
            for row in ctx.store.list(
                "lesson_waitlist", where={"lesson_id": lesson["id"]}, order="joined_at"
            )
            if row["status"] == "waiting"
        ]
    updated["places_left"] = places_left(ctx.store, lesson)
    updated["waitlist_head"] = waiting[0]["student_name"] if waiting else None
    return updated


COMMANDS = (
    commands.cmd("coaches add", "Register a coach (rate is sensitive).", add_coach),
    commands.cmd("coaches list", "List coaches with rates.", list_coaches),
    commands.cmd("lessons add", "Schedule a group lesson.", add_lesson),
    commands.cmd("lessons list", "List lessons with places left.", list_lessons),
    commands.cmd("lessons show", "Show a lesson and its enrolments.", show_lesson),
    commands.cmd("lessons cancel", "Cancel a scheduled lesson.", cancel_lesson),
    commands.cmd("lessons enrol", "Enrol a student (level-checked).", enrol),
    commands.cmd("lessons assess", "Assess an enrolment; promotion rule applies.", assess),
    commands.cmd("lessons withdraw", "Withdraw an enrolment; report waitlist head.", withdraw),
)
