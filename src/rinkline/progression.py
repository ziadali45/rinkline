"""Progression: coach availability, waitlists, badges, assessments.

- Coaches publish availability windows; ``coaches available`` only
  names coaches whose window covers the whole slot, who are
  certified for the level, and who are not already teaching then.
  Rates never leave the manager-only coach list.
- A waitlist exists only for a full lesson. When a place frees,
  the longest-waiting eligible student is offered it for 48
  hours; accepting after the offer lapses, or into a lesson that
  filled again, is refused inside the same transaction.
- Skill milestones are the evidence behind progression: three
  verified milestones at a level averaging 75+ mark a student
  ready to be assessed for the next level.
- A badge is the public face of a milestone: awarded only on a
  score of 75+, by a coach certified to that level, one live
  badge per student, level, and skill. Revoking a badge keeps
  the row, because a badge that quietly vanishes teaches the
  wrong lesson about records.
- A skill assessment scores technique, edges, and control out of
  100 each; the result is derived from the exact average —
  distinction at 85+, pass at 70+, retry below — and no single
  strand under 50 can pass however strong the others are,
  because a skater who cannot stop is not ready to progress.
- Student names are personal data, so progress, waitlist, badge,
  and assessment reads need an operator; revocation and the
  progression summary need a manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL, level_window_ok, places_left
from rinkline.progression_waitlist import (
    accept_offer,
    list_waitlist,
    progress,
    progress_report,
    promote_waitlist,
)
from rinkline.store import Record, Store, clash_in, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "COMMANDS",
    "SPECS",
    "accept_offer",
    "list_waitlist",
    "progress",
    "progress_report",
    "promote_waitlist",
]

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
    milestones = store.list_between(
        "skill_milestones", "achieved_at", format_ts(start), format_ts(end)
    )
    badges = store.list_between("badge_awards", "awarded_at", format_ts(start), format_ts(end))
    assessments = store.list_between(
        "skill_assessments", "assessed_at", format_ts(start), format_ts(end)
    )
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


# -- CLI layer -------------------------------------------------------
add_availability = commands.creator(
    "coach_availability", ("coach_id", "starts_at", "ends_at", "note")
)
list_availability = commands.lister(
    "coach_availability", order="starts_at", int_filters=("coach_id",)
)
join_waitlist = commands.creator(
    "lesson_waitlist", ("lesson_id", "student_name", "current_level", "joined_at")
)
record_milestone = commands.creator(
    "skill_milestones", ("student_name", "coach_id", "level", "skill", "score", "achieved_at")
)
verify_milestone = commands.transitioner("skill_milestones", "verified", stamp_actor="verified_by")
list_badges = commands.lister(
    "badge_awards", order="awarded_at", filters=("skill", "status"), int_filters=("level",)
)
revoke_badge = commands.transitioner("badge_awards", "revoked")
list_assessments = commands.lister(
    "skill_assessments", order="assessed_at", filters=("result", "status"), int_filters=("level",)
)


@commands.options("starts_at", "ends_at", "level")
def available_coaches(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Coaches free and certified for a slot; rates stay manager-only."""
    starts = commands.require_date(args, "starts_at")
    ends = commands.require_date(args, "ends_at")
    require_order(starts, ends, "lesson slot")
    level = commands.require_int(args, "level")
    if not MIN_LEVEL <= level <= MAX_LEVEL:
        raise ValidationError(f"level must be {MIN_LEVEL}-{MAX_LEVEL}: {level}")
    free: list[Record] = []
    for coach in ctx.store.list("coaches", where={"status": "active"}, order="name"):
        if int(coach["certified_level"]) < level:
            continue
        windows = ctx.store.list(
            "coach_availability", where={"coach_id": coach["id"], "status": "available"}
        )
        covers = any(
            parse_ts(str(w["starts_at"])) <= starts and ends <= parse_ts(str(w["ends_at"]))
            for w in windows
        )
        if not covers:
            continue
        teaching = ctx.store.list("lessons", where={"coach_id": coach["id"]})
        if clash_in(teaching, starts, ends) is not None:
            continue
        free.append(
            {
                "coach_id": coach["id"],
                "name": coach["name"],
                "certified_level": coach["certified_level"],
                "max_students": coach["max_students"],
            }
        )
    return free


@commands.options("student_name", "level", "skill", "awarded_at", "coach_id", "score")
def badge_award(ctx: commands.Context, args: commands.Args) -> Record:
    """Award a skill badge on a qualifying score."""
    return award_badge(
        ctx.store,
        commands.require(args, "student_name"),
        commands.require_int(args, "level"),
        commands.require(args, "skill"),
        commands.require(args, "awarded_at"),
        commands.require_int(args, "coach_id"),
        commands.require_int(args, "score"),
    )


@commands.options(
    "student_name",
    "coach_id",
    "level",
    "assessed_at",
    "technique_score",
    "edges_score",
    "control_score",
)
def skill_assess(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a three-strand skill assessment; result derived."""
    return record_assessment(
        ctx.store,
        commands.require(args, "student_name"),
        commands.require_int(args, "coach_id"),
        commands.require_int(args, "level"),
        commands.require(args, "assessed_at"),
        commands.require_int(args, "technique_score"),
        commands.require_int(args, "edges_score"),
        commands.require_int(args, "control_score"),
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Progression summary over a window (manager)."""
    start, end = commands.date_window(args)
    return progression_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "coaches",
    ("availability-add", "Publish a coach availability window.", add_availability),
    ("availability-list", "List availability windows.", list_availability),
    ("available", "Coaches free and certified for a slot.", available_coaches),
) + commands.registry(
    "lessons",
    ("waitlist-join", "Join the waitlist of a full lesson.", join_waitlist),
    ("waitlist-list", "Waitlist in join order (names sensitive).", list_waitlist),
    ("waitlist-promote", "Offer a freed place for 48 hours.", promote_waitlist),
    ("waitlist-accept", "Accept a waitlist offer before it lapses.", accept_offer),
    ("milestone-record", "Record a skill milestone.", record_milestone),
    ("milestone-verify", "Verify a milestone (manager).", verify_milestone),
    ("progress", "Progression readiness for a student.", progress),
    ("badge-award", "Award a skill badge.", badge_award),
    ("badges", "Badge register (names sensitive).", list_badges),
    ("badge-revoke", "Revoke a badge (manager).", revoke_badge),
    ("skill-assess", "Record a skill assessment.", skill_assess),
    ("skill-assessments", "Skill assessments (names sensitive).", list_assessments),
    ("progression-summary", "Progression summary (manager).", summary),
)
