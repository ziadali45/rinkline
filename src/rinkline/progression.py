"""Coach availability, lesson waitlists, and skill progression.

- Coaches publish availability windows; ``coaches available`` only
  names coaches whose window covers the whole slot, who are
  certified for the level, and who are not already teaching then.
  Rates never leave the manager-only coach list.
- A waitlist exists only for a full lesson. When a place frees, the
  longest-waiting eligible student is offered it for 48 hours;
  accepting after the offer lapses, or into a lesson that filled
  again, is refused inside the same transaction as the enrolment.
- Skill milestones are the evidence behind progression: three
  verified milestones at a level averaging 75+ mark a student ready
  to be assessed for the next level. Student names are personal
  data, so progress and waitlist reads need an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL, level_window_ok, places_left
from rinkline.store import Record, Spec, Store, clash_in, count, ref, stamp, status, text

MAX_AVAILABILITY_MINUTES = 12 * 60.0
OFFER_WINDOW_HOURS = 48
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
READINESS_MILESTONES = 3
READINESS_AVERAGE = 75.0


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


AVAILABILITY_SPEC = Spec(
    table="coach_availability",
    fields=(
        ref("coach_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        text("note", 200, required=False, default=""),
        status("available", ("available", "cancelled")),
    ),
    transitions={"available": ("cancelled",)},
    before_create=_validate_availability,
)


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


WAITLIST_SPEC = Spec(
    table="lesson_waitlist",
    fields=(
        ref("lesson_id"),
        text("student_name"),
        count("current_level", minimum=MIN_LEVEL, maximum=MAX_LEVEL),
        stamp("joined_at"),
        status("waiting", ("waiting", "offered", "converted", "expired", "withdrawn")),
        stamp("offer_expires_at", required=False),
    ),
    transitions={
        "waiting": ("offered", "withdrawn", "expired"),
        "offered": ("converted", "expired", "withdrawn"),
    },
    before_create=_validate_waitlist,
)


def _validate_milestone(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    if int(values["level"]) > int(coach["certified_level"]):
        raise ValidationError(
            f"level {values['level']} milestone needs a coach certified to that level"
        )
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


MILESTONE_SPEC = Spec(
    table="skill_milestones",
    fields=(
        text("student_name"),
        ref("coach_id"),
        count("level", minimum=MIN_LEVEL, maximum=MAX_LEVEL),
        text("skill", choices=SKILLS),
        count("score", minimum=0, maximum=100),
        stamp("achieved_at"),
        status("recorded", ("recorded", "verified", "revoked")),
        text("verified_by", required=False),
    ),
    transitions={"recorded": ("verified", "revoked"), "verified": ("revoked",)},
    before_create=_validate_milestone,
)


SPECS = {spec.table: spec for spec in (AVAILABILITY_SPEC, WAITLIST_SPEC, MILESTONE_SPEC)}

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


@commands.options("lesson_id")
def list_waitlist(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Waitlist for one lesson in join order, with queue positions."""
    lesson_id = commands.require_int(args, "lesson_id")
    ctx.store.get("lessons", lesson_id)
    rows = ctx.store.list("lesson_waitlist", where={"lesson_id": lesson_id}, order="joined_at")
    position = 0
    for row in rows:
        if row["status"] == "waiting":
            position += 1
            row["position"] = position
    return rows


@commands.options("lesson_id", "offered_at")
def promote_waitlist(ctx: commands.Context, args: commands.Args) -> Record:
    """Offer a freed place to the longest-waiting eligible student."""
    lesson = ctx.store.get("lessons", commands.require_int(args, "lesson_id"))
    commands.guard_status(lesson, ("scheduled",), "lesson #{id} is {status}")
    if places_left(ctx.store, lesson) < 1:
        raise ConflictError(f"lesson #{lesson['id']} has no free place to offer")
    offered_at = commands.require_date(args, "offered_at")
    queue = ctx.store.list(
        "lesson_waitlist",
        where={"lesson_id": lesson["id"], "status": "waiting"},
        order="joined_at",
    )
    for entry in queue:
        if not level_window_ok(int(entry["current_level"]), int(lesson["level"])):
            continue
        return ctx.store.transition(
            "lesson_waitlist",
            int(entry["id"]),
            "offered",
            {"offer_expires_at": format_ts(offered_at + timedelta(hours=OFFER_WINDOW_HOURS))},
        )
    raise ConflictError(f"nobody eligible is waiting for lesson #{lesson['id']}")


@commands.options("id", "at")
def accept_offer(ctx: commands.Context, args: commands.Args) -> Record:
    """Accept a waitlist offer; enrolment and conversion commit together."""
    entry = commands.get_guarded(
        ctx, "lesson_waitlist", args, ("offered",), "waitlist entry #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at > parse_ts(str(entry["offer_expires_at"])):
        raise ConflictError(
            f"offer for entry #{entry['id']} expired at {entry['offer_expires_at']}"
        )
    with ctx.store.transaction():
        enrolment = ctx.store.create(
            "lesson_enrolments",
            {
                "lesson_id": entry["lesson_id"],
                "student_name": entry["student_name"],
                "current_level": entry["current_level"],
            },
        )
        ctx.store.transition("lesson_waitlist", int(entry["id"]), "converted")
    enrolment["waitlist_id"] = entry["id"]
    return enrolment


def progress_report(student_name: str, milestones: list[Record]) -> Record:
    """Readiness from verified milestones; pure so it is exactly testable."""
    verified = [row for row in milestones if row["status"] == "verified"]
    by_level: dict[int, list[int]] = {}
    for row in verified:
        by_level.setdefault(int(row["level"]), []).append(int(row["score"]))
    current = max(by_level, default=MIN_LEVEL)
    scores = by_level.get(current, [])
    average = round(sum(scores) / len(scores), 2) if scores else 0.0
    ready = (
        current < MAX_LEVEL and len(scores) >= READINESS_MILESTONES and average >= READINESS_AVERAGE
    )
    return {
        "student_name": student_name,
        "current_level": current,
        "verified_milestones": len(verified),
        "recorded_milestones": sum(1 for row in milestones if row["status"] == "recorded"),
        "average_score_at_level": average,
        "skills_at_level": sorted(
            str(row["skill"]) for row in verified if int(row["level"]) == current
        ),
        "ready_for_assessment": ready,
        "next_level": current + 1 if ready else None,
    }


@commands.options("student_name")
def progress(ctx: commands.Context, args: commands.Args) -> Record:
    name = commands.require(args, "student_name")
    rows = [
        row
        for row in ctx.store.list("skill_milestones", order="achieved_at")
        if str(row["student_name"]).lower() == name.lower()
    ]
    return progress_report(name, rows)


COMMANDS = (
    commands.cmd(
        "coaches availability-add", "Publish a coach availability window.", add_availability
    ),
    commands.cmd("coaches availability-list", "List availability windows.", list_availability),
    commands.cmd("coaches available", "Coaches free and certified for a slot.", available_coaches),
    commands.cmd("lessons waitlist-join", "Join the waitlist of a full lesson.", join_waitlist),
    commands.cmd(
        "lessons waitlist-list", "Waitlist in join order (names sensitive).", list_waitlist
    ),
    commands.cmd("lessons waitlist-promote", "Offer a freed place for 48 hours.", promote_waitlist),
    commands.cmd(
        "lessons waitlist-accept", "Accept a waitlist offer before it lapses.", accept_offer
    ),
    commands.cmd("lessons milestone-record", "Record a skill milestone.", record_milestone),
    commands.cmd("lessons milestone-verify", "Verify a milestone (manager).", verify_milestone),
    commands.cmd("lessons progress", "Progression readiness for a student.", progress),
)
