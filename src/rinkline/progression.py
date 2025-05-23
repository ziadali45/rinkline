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

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL
from rinkline.progression_services import (
    ASSESSMENT_DISTINCTION_AVERAGE,
    ASSESSMENT_PASS_AVERAGE,
    ASSESSMENT_SPEC,
    ASSESSMENT_STRAND_FLOOR,
    AVAILABILITY_SPEC,
    BADGE_MIN_SCORE,
    BADGE_SPEC,
    MAX_AVAILABILITY_MINUTES,
    MILESTONE_SPEC,
    SKILLS,
    SPECS,
    WAITLIST_SPEC,
    assessment_result,
    award_badge,
    progression_summary,
    record_assessment,
)
from rinkline.progression_waitlist import (
    accept_offer,
    list_waitlist,
    progress,
    progress_report,
    promote_waitlist,
)
from rinkline.store import Record, clash_in

__all__ = (
    "ASSESSMENT_DISTINCTION_AVERAGE",
    "ASSESSMENT_PASS_AVERAGE",
    "ASSESSMENT_SPEC",
    "ASSESSMENT_STRAND_FLOOR",
    "AVAILABILITY_SPEC",
    "BADGE_MIN_SCORE",
    "BADGE_SPEC",
    "COMMANDS",
    "MAX_AVAILABILITY_MINUTES",
    "MILESTONE_SPEC",
    "SKILLS",
    "SPECS",
    "WAITLIST_SPEC",
    "accept_offer",
    "assessment_result",
    "award_badge",
    "list_waitlist",
    "progress",
    "progress_report",
    "progression_summary",
    "promote_waitlist",
    "record_assessment",
)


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


badge_award = commands.delegate(
    award_badge,
    "student_name",
    "level:int",
    "skill",
    "awarded_at",
    "coach_id:int",
    "score:int",
)


skill_assess = commands.delegate(
    record_assessment,
    "student_name",
    "coach_id:int",
    "level:int",
    "assessed_at",
    "technique_score:int",
    "edges_score:int",
    "control_score:int",
)


summary = commands.delegate(progression_summary, "window")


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
