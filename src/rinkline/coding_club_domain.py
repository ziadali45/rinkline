"""Domain layer for the coding club: cohorts, projects, reviews.

Split from ``coding_club_services`` so the declarative half
reads separately from the transactional service functions;
``coding_club`` wires the CLI. Scores are basis points of the
tests passed, experience points whole counts, fees integer
cents, and every cohort, project, and session carries explicit
operator dates.
Scoring constants and arithmetic live in ``coding_club_scoring``.
"""

from __future__ import annotations

from rinkline.coding_club_scoring import COHORT_STATUSES as COHORT_STATUSES
from rinkline.coding_club_scoring import DIFFICULTIES as DIFFICULTIES
from rinkline.coding_club_scoring import DIFFICULTY_POINTS as DIFFICULTY_POINTS
from rinkline.coding_club_scoring import LANGUAGES as LANGUAGES
from rinkline.coding_club_scoring import LATE_DECAY_BP_DAY as LATE_DECAY_BP_DAY
from rinkline.coding_club_scoring import LEARNER_STATUSES as LEARNER_STATUSES
from rinkline.coding_club_scoring import LEVEL_XP as LEVEL_XP
from rinkline.coding_club_scoring import LEVELS as LEVELS
from rinkline.coding_club_scoring import MENTOR_STATUSES as MENTOR_STATUSES
from rinkline.coding_club_scoring import PASS_SCORE_BP as PASS_SCORE_BP
from rinkline.coding_club_scoring import PROJECT_STATUSES as PROJECT_STATUSES
from rinkline.coding_club_scoring import SESSION_STATUSES as SESSION_STATUSES
from rinkline.coding_club_scoring import SUBMISSION_STATUSES as SUBMISSION_STATUSES
from rinkline.coding_club_scoring import VERDICTS as VERDICTS
from rinkline.coding_club_scoring import cohort_fee_cents as cohort_fee_cents
from rinkline.coding_club_scoring import grade_band as grade_band
from rinkline.coding_club_scoring import late_days as late_days
from rinkline.coding_club_scoring import level_for_xp as level_for_xp
from rinkline.coding_club_scoring import mentor_load_bp as mentor_load_bp
from rinkline.coding_club_scoring import score_bp as score_bp
from rinkline.coding_club_scoring import session_minutes as session_minutes
from rinkline.coding_club_scoring import xp_for_submission as xp_for_submission
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg


def _check_cohort(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "coding cohort")


def _check_learner(store: Store, values: Record) -> None:
    cohort = store.get("code_cohorts", int(values["cohort_id"]))
    if not creating(values):
        return
    if cohort["status"] not in ("enrolling", "running"):
        raise ConflictError(f"cohort is {cohort['status']}")
    enrolled = store.count(
        "code_learners",
        {"cohort_id": cohort["id"], "status": ("enrolled", "active")},
    )
    if enrolled >= int(cohort["capacity"]):
        raise ConflictError(f"cohort is full at {cohort['capacity']} learners")
    same = store.count(
        "code_learners",
        {
            "cohort_id": cohort["id"],
            "email": values["email"],
            "status": ("enrolled", "active"),
        },
    )
    if same:
        raise ConflictError("learner already holds a place in this cohort")


def _check_project(store: Store, values: Record) -> None:
    cohort = store.get("code_cohorts", int(values["cohort_id"]))
    if creating(values) and cohort["status"] in ("completed", "cancelled"):
        raise ConflictError(f"cohort is {cohort['status']}")
    due = parse_ts(str(values["due_at"]), "due_at")
    if due > parse_ts(str(cohort["ends_at"])):
        raise ValidationError("a project falls due inside its cohort window")


def _check_submission(store: Store, values: Record) -> None:
    project = store.get("code_projects", int(values["project_id"]))
    learner = store.get("code_learners", int(values["learner_id"]))
    expected = score_bp(int(values["tests_passed"]), int(values["tests_total"]))
    require_computed(values, "score_bp", expected)
    days = late_days(str(project["due_at"]), str(values["submitted_at"]))
    earned = xp_for_submission(str(project["difficulty"]), expected, days)
    require_computed(values, "xp", earned)
    if not creating(values):
        return
    if project["status"] != "open":
        raise ConflictError(f"project is {project['status']}")
    if learner["status"] not in ("enrolled", "active"):
        raise ConflictError(f"learner is {learner['status']}")
    if int(learner["cohort_id"]) != int(project["cohort_id"]):
        raise ConflictError("learner belongs to a different cohort than the project")


def _check_review(store: Store, values: Record) -> None:
    submission = store.get("code_submissions", int(values["submission_id"]))
    mentor = store.get("code_mentors", int(values["mentor_id"]))
    if creating(values) and submission["status"] != "submitted":
        raise ConflictError(f"submission is {submission['status']}")
    if creating(values) and mentor["status"] != "active":
        raise ConflictError(f"mentor is {mentor['status']}")


def _check_session(store: Store, values: Record) -> None:
    session_minutes(str(values["starts_at"]), str(values["ends_at"]))
    mentor = store.get("code_mentors", int(values["mentor_id"]))
    cohort = store.get("code_cohorts", int(values["cohort_id"]))
    if creating(values) and mentor["status"] != "active":
        raise ConflictError(f"mentor is {mentor['status']}")
    if creating(values):
        clash = store.overlapping(
            "code_sessions",
            parse_ts(str(values["starts_at"])),
            parse_ts(str(values["ends_at"])),
            where={"mentor_id": mentor["id"]},
        )
        if clash is not None:
            raise ConflictError(f"mentor already leads session #{clash['id']} then")
        room = store.overlapping(
            "code_sessions",
            parse_ts(str(values["starts_at"])),
            parse_ts(str(values["ends_at"])),
            where={"cohort_id": cohort["id"]},
        )
        if room is not None:
            raise ConflictError(f"cohort already meets in session #{room['id']} then")


COHORT_SPEC = spec(
    "code_cohorts",
    code=text(max_length=20),
    name=text(max_length=60),
    language=text(choices=LANGUAGES),
    starts_at=stamp(),
    ends_at=stamp(),
    capacity=count(minimum=1, maximum=200),
    weekly_fee_cents=money(),
    status=status("enrolling", COHORT_STATUSES),
    unique=("code",),
    transitions={
        "enrolling": ("running", "cancelled"),
        "running": ("completed", "cancelled"),
    },
    validate=_check_cohort,
)

MENTOR_SPEC = spec(
    "code_mentors",
    name=text(),
    email=email("email"),
    specialty=text(choices=LANGUAGES),
    max_learners=count(minimum=1, maximum=100),
    status=status("active", MENTOR_STATUSES),
    unique=("email",),
    transitions={"active": ("on_leave", "left"), "on_leave": ("active", "left")},
)

LEARNER_SPEC = spec(
    "code_learners",
    name=text(),
    email=email("email"),
    cohort_id=ref(),
    level=text(choices=LEVELS),
    joined_at=stamp(),
    status=status("enrolled", LEARNER_STATUSES),
    transitions={
        "enrolled": ("active", "withdrawn"),
        "active": ("graduated", "withdrawn"),
    },
    validate=_check_learner,
)

PROJECT_SPEC = spec(
    "code_projects",
    cohort_id=ref(),
    title=text(max_length=80),
    difficulty=text(choices=DIFFICULTIES),
    due_at=stamp(),
    status=status("open", PROJECT_STATUSES),
    transitions={"open": ("closed", "archived"), "closed": ("archived",)},
    validate=_check_project,
)

SUBMISSION_SPEC = spec(
    "code_submissions",
    project_id=ref(),
    learner_id=ref(),
    submitted_at=stamp(),
    tests_passed=count(minimum=0, maximum=100_000),
    tests_total=count(minimum=1, maximum=100_000),
    score_bp=count(minimum=0, maximum=10_000),
    xp=count(minimum=0, maximum=100_000),
    status=status("submitted", SUBMISSION_STATUSES),
    transitions={
        "submitted": ("approved", "changes_requested", "rejected"),
        "changes_requested": ("submitted",),
    },
    validate=_check_submission,
)

REVIEW_SPEC = recorded_spec(
    "code_reviews",
    submission_id=ref(),
    mentor_id=ref(),
    reviewed_at=stamp(),
    verdict=text(choices=VERDICTS),
    validate=_check_review,
)

SESSION_SPEC = spec(
    "code_sessions",
    cohort_id=ref(),
    mentor_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    topic=text(max_length=80),
    status=status("scheduled", SESSION_STATUSES),
    transitions={"scheduled": ("held", "cancelled")},
    validate=_check_session,
)

SPECS = specs_of(
    COHORT_SPEC, MENTOR_SPEC, LEARNER_SPEC, PROJECT_SPEC, SUBMISSION_SPEC, REVIEW_SPEC, SESSION_SPEC
)
