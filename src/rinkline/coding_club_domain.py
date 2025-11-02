"""Domain layer for the coding club: cohorts, projects, reviews.

Split from ``coding_club_services`` so the declarative half
reads separately from the transactional service functions;
``coding_club`` wires the CLI. Scores are basis points of the
tests passed, experience points whole counts, fees integer
cents, and every cohort, project, and session carries explicit
operator dates.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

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
