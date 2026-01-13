"""Coding club scoring: XP, grade bands, and cohort fees.

Difficulty points, late decay, level thresholds, mentor load,
and session minutes, split from submission validators and specs.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ValidationError
from rinkline.units import basis_points as basis_points

LANGUAGES = ("python", "javascript", "rust", "go", "scratch", "sql")
LEVELS = ("beginner", "intermediate", "advanced")
DIFFICULTIES = ("starter", "core", "stretch", "capstone")
# Experience points a project of each difficulty can award at a
# perfect score, before lateness takes its share.
DIFFICULTY_POINTS = {"starter": 50, "core": 120, "stretch": 250, "capstone": 500}
VERDICTS = ("approved", "changes_requested", "rejected")
COHORT_STATUSES = ("enrolling", "running", "completed", "cancelled")
MENTOR_STATUSES = ("active", "on_leave", "left")
LEARNER_STATUSES = ("enrolled", "active", "graduated", "withdrawn")
PROJECT_STATUSES = ("open", "closed", "archived")
SUBMISSION_STATUSES = ("submitted", "approved", "changes_requested", "rejected")
SESSION_STATUSES = ("scheduled", "held", "cancelled")
LATE_DECAY_BP_DAY = 500
PASS_SCORE_BP = 6_000
# Level thresholds in experience points, stated once so the
# learner position and the catalogue cannot drift apart.
LEVEL_XP = (("beginner", 0), ("intermediate", 400), ("advanced", 1_200))


def score_bp(tests_passed: int, tests_total: int) -> int:
    """Passed share of a submission's tests, exact basis points."""
    return basis_points(tests_passed, tests_total, "tests total")


def grade_band(score: int) -> str:
    """Band a score falls in, from distinction down to retry."""
    if not 0 <= score <= 10_000:
        raise ValidationError("score must sit 0-10000")
    if score >= 9_000:
        return "distinction"
    if score >= 7_500:
        return "merit"
    if score >= PASS_SCORE_BP:
        return "pass"
    return "retry"


def late_days(due_at: str, submitted_at: str) -> int:
    """Whole calendar days a submission sits past its due date."""
    due_date = parse_ts(due_at, "due_at").date()
    submitted_date = parse_ts(submitted_at, "submitted_at").date()
    return max(0, (submitted_date - due_date).days)


def xp_for_submission(difficulty: str, score: int, days_late: int) -> int:
    """Experience points earned, scaled by score and lateness.

    A perfect capstone on time earns its full 500; each late day
    sheds five percent of what the score earned, and a score
    under the pass line earns nothing until it is resubmitted.
    """
    if difficulty not in DIFFICULTY_POINTS:
        raise ValidationError(
            f"difficulty must be one of {', '.join(DIFFICULTIES)}: {difficulty!r}"
        )
    if not 0 <= score <= 10_000:
        raise ValidationError("score must sit 0-10000")
    if days_late < 0:
        raise ValidationError("days_late must not be negative")
    if score < PASS_SCORE_BP:
        return 0
    earned = DIFFICULTY_POINTS[difficulty] * score // 10_000
    kept_bp = max(0, 10_000 - days_late * LATE_DECAY_BP_DAY)
    return earned * kept_bp // 10_000


def level_for_xp(xp: int) -> str:
    """Learner level a total of experience points has reached."""
    if xp < 0:
        raise ValidationError("xp must not be negative")
    level = LEVEL_XP[0][0]
    for name, threshold in LEVEL_XP:
        if xp >= threshold:
            level = name
    return level


def mentor_load_bp(learners: int, max_learners: int) -> int:
    """Share of a mentor's learner cap already taken, basis points."""
    if learners < 0 or max_learners < 1:
        raise ValidationError("learners not negative and max_learners positive")
    return min(10_000, learners * 10_000 // max_learners)


def cohort_fee_cents(base_cents: int, weeks: int, concession: bool) -> int:
    """Cohort fee from a weekly base, halved for concessions."""
    if base_cents < 0 or weeks < 1:
        raise ValidationError("base_cents not negative and weeks positive")
    total = base_cents * weeks
    return total // 2 if concession else total


def session_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a club session runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "coding session")
    return int((ends - starts).total_seconds()) // 60
