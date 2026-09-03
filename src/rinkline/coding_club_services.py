"""Service layer for the coding club: transactional logic.

Constants, pure scoring rules, validators, and specs live in
``coding_club_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.coding_club_domain import (
    COHORT_STATUSES,
    DIFFICULTIES,
    LANGUAGES,
    LEARNER_STATUSES,
    LEVELS,
    SUBMISSION_STATUSES,
    VERDICTS,
    cohort_fee_cents,
    grade_band,
    late_days,
    level_for_xp,
    mentor_load_bp,
    score_bp,
    session_minutes,
    xp_for_submission,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def enrol_learner(
    store: Store, cohort_id: int, name: str, email: str, level: str, joined_at: str
) -> Record:
    """Enrol a learner; cohort capacity checked live."""
    cohort = store.get("code_cohorts", cohort_id)
    row = store.add(
        "code_learners",
        cohort_id=cohort_id,
        name=name,
        email=email,
        level=level,
        joined_at=joined_at,
    )
    enrolled = store.count(
        "code_learners", {"cohort_id": cohort_id, "status": ("enrolled", "active")}
    )
    row["places_left"] = int(cohort["capacity"]) - enrolled
    row["cohort_code"] = cohort["code"]
    return row


def activate_learner(store: Store, learner_id: int) -> Record:
    """Mark an enrolled learner as actively attending."""
    return store.transition("code_learners", learner_id, "active")


def graduate_learner(store: Store, learner_id: int) -> Record:
    """Graduate an active learner at the cohort's end."""
    return store.transition("code_learners", learner_id, "graduated")


def submit_project(
    store: Store,
    project_id: int,
    learner_id: int,
    submitted_at: str,
    tests_passed: int,
    tests_total: int,
) -> Record:
    """Submit a project; score and experience computed exact."""
    project = store.get("code_projects", project_id)
    score = score_bp(tests_passed, tests_total)
    days = late_days(str(project["due_at"]), submitted_at)
    earned = xp_for_submission(str(project["difficulty"]), score, days)
    row = store.add(
        "code_submissions",
        project_id=project_id,
        learner_id=learner_id,
        submitted_at=submitted_at,
        tests_passed=tests_passed,
        tests_total=tests_total,
        score_bp=score,
        xp=earned,
    )
    row["score_bp"] = score
    row["xp"] = earned
    row["grade_band"] = grade_band(score)
    row["days_late"] = days
    return row


def review_submission(
    store: Store, submission_id: int, mentor_id: int, reviewed_at: str, verdict: str
) -> Record:
    """Review a submission; the verdict moves its status with it."""
    if verdict not in VERDICTS:
        raise ValidationError(f"verdict must be one of {', '.join(VERDICTS)}")
    store.get_in("code_submissions", submission_id, ("submitted",), "submission")
    with store.transaction():
        row = store.add(
            "code_reviews",
            submission_id=submission_id,
            mentor_id=mentor_id,
            reviewed_at=reviewed_at,
            verdict=verdict,
        )
        store.transition("code_submissions", submission_id, verdict)
    row["verdict"] = verdict
    row["submission_status"] = store.get("code_submissions", submission_id)["status"]
    return row


def resubmit_project(store: Store, submission_id: int) -> Record:
    """Send a changes-requested submission back for another review."""
    return store.transition("code_submissions", submission_id, "submitted")


def schedule_session(
    store: Store, cohort_id: int, mentor_id: int, starts_at: str, ends_at: str, topic: str
) -> Record:
    """Schedule a session; mentor and cohort clashes refused."""
    row = store.add(
        "code_sessions",
        cohort_id=cohort_id,
        mentor_id=mentor_id,
        starts_at=starts_at,
        ends_at=ends_at,
        topic=topic,
    )
    row["minutes"] = session_minutes(starts_at, ends_at)
    return row


def hold_session(store: Store, session_id: int) -> Record:
    """Mark a scheduled session as held."""
    return store.transition("code_sessions", session_id, "held")


def sessions_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled sessions starting inside a stated horizon."""
    rows = store.list_due(
        "code_sessions", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["cohort_code"] = store.get("code_cohorts", int(row["cohort_id"]))["code"]
        row["mentor_name"] = store.get("code_mentors", int(row["mentor_id"]))["name"]
        row["minutes"] = session_minutes(str(row["starts_at"]), str(row["ends_at"]))
    return rows


def learner_position(store: Store, learner_id: int) -> Record:
    """Submissions, experience, and level for one learner."""
    learner = store.get("code_learners", learner_id)
    approved_xp = store.sum_field(
        "code_submissions", "xp", {"learner_id": learner_id, "status": "approved"}
    )
    # Counts and the best score are bound SQL aggregates; loading
    # every submission for the learner just to fold them in Python
    # grew with the learner's whole history.
    submissions = store.count("code_submissions", {"learner_id": learner_id})
    best = store.max_field("code_submissions", "score_bp", {"learner_id": learner_id})
    return {
        "learner_id": learner_id,
        "name": learner["name"],
        "level_declared": learner["level"],
        "status": learner["status"],
        "cohort_code": store.get("code_cohorts", int(learner["cohort_id"]))["code"],
        "submissions": submissions,
        "approved": store.count(
            "code_submissions", {"learner_id": learner_id, "status": "approved"}
        ),
        "xp_approved": approved_xp,
        "level_earned": level_for_xp(approved_xp),
        "best_score_bp": best,
        "best_band": grade_band(best) if submissions else "retry",
    }


def cohort_position(store: Store, cohort_id: int) -> Record:
    """Learners, projects, submissions, and fees for one cohort."""
    cohort = store.get("code_cohorts", cohort_id)
    enrolled = store.count(
        "code_learners", {"cohort_id": cohort_id, "status": ("enrolled", "active")}
    )
    if enrolled > int(cohort["capacity"]):
        raise ConflictError("cohort holds more learners than its capacity")
    project_ids = tuple(
        int(row["id"]) for row in store.list("code_projects", where={"cohort_id": cohort_id})
    )
    return {
        "cohort_id": cohort_id,
        "code": cohort["code"],
        "language": cohort["language"],
        "status": cohort["status"],
        "capacity": cohort["capacity"],
        "enrolled": enrolled,
        "places_left": int(cohort["capacity"]) - enrolled,
        "projects": len(project_ids),
        "submissions": store.count("code_submissions", {"project_id": project_ids or (0,)}),
        "approved": store.count(
            "code_submissions", {"project_id": project_ids or (0,), "status": "approved"}
        ),
        "sessions": store.count("code_sessions", {"cohort_id": cohort_id}),
        "fee_12_weeks_cents": cohort_fee_cents(int(cohort["weekly_fee_cents"]), 12, False),
    }


def mentor_position(store: Store, mentor_id: int, cohort_id: int) -> Record:
    """Load and reviews for one mentor against one cohort."""
    mentor = store.get("code_mentors", mentor_id)
    learners = store.count(
        "code_learners", {"cohort_id": cohort_id, "status": ("enrolled", "active")}
    )
    return {
        "mentor_id": mentor_id,
        "name": mentor["name"],
        "specialty": mentor["specialty"],
        "status": mentor["status"],
        "max_learners": mentor["max_learners"],
        "cohort_learners": learners,
        "load_bp": mentor_load_bp(learners, int(mentor["max_learners"])),
        "reviews": store.count("code_reviews", {"mentor_id": mentor_id, "status": "recorded"}),
        "sessions_led": store.count("code_sessions", {"mentor_id": mentor_id}),
    }


def coding_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Cohorts, learners, submissions, and reviews in a window."""
    window = store.window(start, end)
    return {
        "cohorts_by_language": store.group_counts("code_cohorts", "language", choices=LANGUAGES),
        "cohorts_by_status": store.group_counts("code_cohorts", "status", choices=COHORT_STATUSES),
        "learners_by_level": store.group_counts("code_learners", "level", choices=LEVELS),
        "learners_by_status": store.group_counts(
            "code_learners", "status", choices=LEARNER_STATUSES
        ),
        "projects_by_difficulty": store.group_counts(
            "code_projects", "difficulty", choices=DIFFICULTIES
        ),
        "submissions": window.count("code_submissions", "submitted_at"),
        "submissions_by_status": store.group_counts(
            "code_submissions", "status", choices=SUBMISSION_STATUSES
        ),
        "xp_approved": store.sum_field("code_submissions", "xp", {"status": "approved"}),
        "reviews": window.count("code_reviews", "reviewed_at", status="recorded"),
        "reviews_by_verdict": store.group_counts("code_reviews", "verdict", choices=VERDICTS),
        "sessions": window.count("code_sessions", "starts_at"),
    }


def quote_coding(
    difficulty: str, tests_passed: int, tests_total: int, days_late: int, weekly_cents: int
) -> Record:
    """Score, band, experience, and fee for a submission shape."""
    score = score_bp(tests_passed, tests_total)
    return {
        "score_bp": score,
        "grade_band": grade_band(score),
        "xp": xp_for_submission(difficulty, score, days_late),
        "fee_12_weeks_cents": cohort_fee_cents(weekly_cents, 12, False),
        "fee_concession_cents": cohort_fee_cents(weekly_cents, 12, True),
    }
