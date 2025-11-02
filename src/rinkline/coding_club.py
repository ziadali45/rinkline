"""Coding club: cohorts, mentors, learners, projects, reviews.

Rules unique to this slice:
- A submission's score is the passed share of its tests and its
  experience points scale by difficulty, score, and lateness;
  under the pass line earns nothing until resubmitted.
- A learner enrols only into their own cohort's projects, cohort
  capacity counts live enrolments, and a mentor or cohort cannot
  be double-booked into overlapping sessions.
- A review verdict moves the submission status in the same
  transaction, so the register never shows a verdict the
  submission does not carry.
- Learner and mentor names and emails are sensitive: registers,
  positions, and the summary need a manager. Enrolling,
  submitting, reviewing, and sessions are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.coding_club_domain import (
    COHORT_SPEC,
    DIFFICULTIES,
    LANGUAGES,
    LEARNER_SPEC,
    LEVELS,
    MENTOR_SPEC,
    PROJECT_SPEC,
    REVIEW_SPEC,
    SESSION_SPEC,
    SPECS,
    SUBMISSION_SPEC,
    VERDICTS,
    basis_points,
    cohort_fee_cents,
    grade_band,
    grams_from_kg,
    late_days,
    level_for_xp,
    mentor_load_bp,
    score_bp,
    session_minutes,
    xp_for_submission,
)
from rinkline.coding_club_services import (
    activate_learner,
    coding_summary,
    cohort_position,
    enrol_learner,
    graduate_learner,
    hold_session,
    learner_position,
    mentor_position,
    quote_coding,
    resubmit_project,
    review_submission,
    schedule_session,
    sessions_due,
    submit_project,
)

__all__ = [
    "COHORT_SPEC",
    "DIFFICULTIES",
    "LANGUAGES",
    "LEARNER_SPEC",
    "LEVELS",
    "MENTOR_SPEC",
    "PROJECT_SPEC",
    "REVIEW_SPEC",
    "SESSION_SPEC",
    "SPECS",
    "SUBMISSION_SPEC",
    "VERDICTS",
    "activate_learner",
    "basis_points",
    "coding_summary",
    "cohort_fee_cents",
    "cohort_position",
    "enrol_learner",
    "grade_band",
    "graduate_learner",
    "grams_from_kg",
    "hold_session",
    "late_days",
    "learner_position",
    "level_for_xp",
    "mentor_load_bp",
    "mentor_position",
    "quote_coding",
    "resubmit_project",
    "review_submission",
    "schedule_session",
    "score_bp",
    "session_minutes",
    "sessions_due",
    "submit_project",
    "xp_for_submission",
]

# -- CLI layer -------------------------------------------------------
code_catalogue = commands.catalogue_of(languages=LANGUAGES, difficulties=DIFFICULTIES)
code_quote = commands.calculator(
    quote_coding,
    "difficulty",
    "tests_passed:int",
    "tests_total:int",
    "days_late:int",
    "weekly_cents:int",
)
code_cohorts = commands.lister("code_cohorts", order="starts_at", filters=("language", "status"))
code_cohort_add = commands.creator(
    "code_cohorts",
    ("code", "name", "language", "starts_at", "ends_at", "capacity", "weekly_fee_cents"),
)
code_mentors = commands.lister("code_mentors", order="name", filters=("specialty", "status"))
code_mentor_add = commands.creator("code_mentors", ("name", "email", "specialty", "max_learners"))
code_learners = commands.lister(
    "code_learners", order="name", filters=("level", "status"), int_filters=("cohort_id",)
)
code_enrol = commands.delegate(
    enrol_learner, "cohort_id:int", "name", "email", "level", "joined_at:datestr"
)
code_learner_activate = commands.delegate(activate_learner, "learner_id:int")
code_learner_graduate = commands.delegate(graduate_learner, "learner_id:int")
code_projects = commands.lister(
    "code_projects", order="due_at", filters=("difficulty", "status"), int_filters=("cohort_id",)
)
code_project_add = commands.creator("code_projects", ("cohort_id", "title", "difficulty", "due_at"))
code_submit = commands.delegate(
    submit_project,
    "project_id:int",
    "learner_id:int",
    "submitted_at:datestr",
    "tests_passed:int",
    "tests_total:int",
)
code_submissions = commands.lister(
    "code_submissions", order="submitted_at", filters=("status",), int_filters=("project_id",)
)
code_review = commands.delegate(
    review_submission, "submission_id:int", "mentor_id:int", "reviewed_at:datestr", "verdict"
)
code_resubmit = commands.delegate(resubmit_project, "submission_id:int")
code_reviews = commands.lister("code_reviews", order="reviewed_at", filters=("verdict",))
code_session_add = commands.delegate(
    schedule_session,
    "cohort_id:int",
    "mentor_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "topic",
)
code_sessions = commands.lister(
    "code_sessions", order="starts_at", filters=("status",), int_filters=("cohort_id",)
)
code_session_hold = commands.delegate(hold_session, "session_id:int")
code_sessions_due = commands.delegate(sessions_due, "at:date", "within_days:int=90")
code_learner_position = commands.delegate(learner_position, "learner_id:int")
code_cohort_position = commands.delegate(cohort_position, "cohort_id:int")
code_mentor_position = commands.delegate(mentor_position, "mentor_id:int", "cohort_id:int")
code_summary_cmd = commands.delegate(coding_summary, "window")

COMMANDS = commands.registry(
    "codingclub",
    ("catalogue", "Languages and difficulties.", code_catalogue),
    ("quote", "Score, band, experience, and fee.", code_quote),
    ("cohorts", "Cohort register (manager).", code_cohorts),
    ("cohort-add", "Add a cohort (manager).", code_cohort_add),
    ("mentors", "Mentor register (manager).", code_mentors),
    ("mentor-add", "Add a mentor (manager).", code_mentor_add),
    ("learners", "Learner register (manager).", code_learners),
    ("enrol", "Enrol a learner in a cohort.", code_enrol),
    ("learner-activate", "Activate an enrolled learner.", code_learner_activate),
    ("learner-graduate", "Graduate an active learner (manager).", code_learner_graduate),
    ("projects", "Project register (manager).", code_projects),
    ("project-add", "Add a project (manager).", code_project_add),
    ("submit", "Submit a project.", code_submit),
    ("submissions", "Submission register (manager).", code_submissions),
    ("review", "Review a submission.", code_review),
    ("resubmit", "Resubmit after changes requested.", code_resubmit),
    ("reviews", "Review register (manager).", code_reviews),
    ("session-add", "Schedule a session.", code_session_add),
    ("sessions", "Session register (manager).", code_sessions),
    ("session-hold", "Mark a session held.", code_session_hold),
    ("sessions-due", "Sessions starting soon (manager).", code_sessions_due),
    ("learner-position", "One learner's experience (manager).", code_learner_position),
    ("cohort-position", "One cohort's learners (manager).", code_cohort_position),
    ("mentor-position", "One mentor's load (manager).", code_mentor_position),
    ("summary", "Coding club summary over a window (manager).", code_summary_cmd),
)
