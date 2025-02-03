"""Lesson waitlist offers and progression readiness reporting.

Split from ``progression`` (coach availability and milestone specs):
offer promotion/acceptance and the readiness computation live here.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL, level_window_ok, places_left
from rinkline.store import Record

OFFER_WINDOW_HOURS = 48
READINESS_MILESTONES = 3
READINESS_AVERAGE = 75.0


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
    # Case-insensitive match in SQL; the milestones table is no
    # longer loaded whole to find one student.
    name = commands.require(args, "student_name")
    rows = ctx.store.list_lower("skill_milestones", "student_name", name, order="achieved_at")
    return progress_report(name, rows)
