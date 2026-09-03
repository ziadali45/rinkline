"""Coding club: scores, experience, cohorts, reviews, sessions (domain half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import coding_club as code
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
APR = datetime(2027, 4, 1, tzinfo=UTC)


def _cohort(store: Store, capacity: int = 2) -> Record:
    return store.create(
        "code_cohorts",
        {
            "code": "PY-27",
            "name": "Python Spring",
            "language": "python",
            "starts_at": "2027-01-11T18:00:00Z",
            "ends_at": "2027-04-05T20:00:00Z",
            "capacity": capacity,
            "weekly_fee_cents": 1_500,
        },
    )


def _mentor(store: Store) -> Record:
    return store.create(
        "code_mentors",
        {
            "name": "Mentor Meg",
            "email": "meg@example.org",
            "specialty": "python",
            "max_learners": 12,
        },
    )


def _project(store: Store, cohort_id: int, difficulty: str = "core") -> Record:
    return store.create(
        "code_projects",
        {
            "cohort_id": cohort_id,
            "title": "Ledger CLI",
            "difficulty": difficulty,
            "due_at": "2027-02-01T18:00:00Z",
        },
    )


def _enrol_lou(store: Store, cohort_id: int) -> Record:
    return code.enrol_learner(
        store, cohort_id, "Learner Lou", "lou@example.org", "beginner", "2027-01-05T09:00:00Z"
    )


def test_scores_bands_experience_and_fees_exact() -> None:
    assert code.score_bp(17, 20) == 8_500
    assert code.score_bp(0, 20) == 0
    assert code.grade_band(9_500) == "distinction"
    assert code.grade_band(8_000) == "merit"
    assert code.grade_band(6_000) == "pass"
    assert code.grade_band(5_999) == "retry"
    assert code.late_days("2027-02-01T18:00:00Z", "2027-02-04T09:00:00Z") == 3
    assert code.late_days("2027-02-01T18:00:00Z", "2027-01-30T09:00:00Z") == 0
    assert code.xp_for_submission("core", 10_000, 0) == 120
    assert code.xp_for_submission("core", 8_500, 0) == 102
    assert code.xp_for_submission("core", 8_500, 2) == 91
    assert code.xp_for_submission("capstone", 9_000, 0) == 450
    assert code.xp_for_submission("starter", 5_000, 0) == 0
    assert code.xp_for_submission("core", 10_000, 30) == 0
    assert code.level_for_xp(0) == "beginner"
    assert code.level_for_xp(400) == "intermediate"
    assert code.level_for_xp(1_500) == "advanced"
    assert code.mentor_load_bp(6, 12) == 5_000
    assert code.cohort_fee_cents(1_500, 12, False) == 18_000
    assert code.cohort_fee_cents(1_500, 12, True) == 9_000
    assert code.session_minutes("2027-01-11T18:00:00Z", "2027-01-11T20:00:00Z") == 120
    assert code.grams_from_kg(Decimal("1.2")) == 1_200
    quote = code.quote_coding("core", 17, 20, 2, 1_500)
    assert quote["score_bp"] == 8_500
    assert quote["xp"] == 91
    assert quote["fee_concession_cents"] == 9_000
    with pytest.raises(ValidationError, match="difficulty must be"):
        code.xp_for_submission("impossible", 9_000, 0)
    with pytest.raises(ValidationError, match="score must sit"):
        code.grade_band(10_001)


def test_enrolment_capacity_and_duplicates(store: Store) -> None:
    cohort = _cohort(store, capacity=2)
    first = _enrol_lou(store, int(cohort["id"]))
    assert first["places_left"] == 1
    with pytest.raises(ConflictError, match="already holds"):
        _enrol_lou(store, int(cohort["id"]))
    code.enrol_learner(
        store,
        int(cohort["id"]),
        "Learner Bea",
        "bea@example.org",
        "intermediate",
        "2027-01-06T09:00:00Z",
    )
    with pytest.raises(ConflictError, match="full at 2"):
        code.enrol_learner(
            store,
            int(cohort["id"]),
            "Learner Cy",
            "cy@example.org",
            "beginner",
            "2027-01-07T09:00:00Z",
        )
    activated = code.activate_learner(store, int(first["id"]))
    assert activated["status"] == "active"
    position = code.cohort_position(store, int(cohort["id"]))
    assert position["enrolled"] == 2
    assert position["places_left"] == 0
    assert position["fee_12_weeks_cents"] == 18_000


def test_submission_review_and_learner_position(store: Store) -> None:
    cohort = _cohort(store, capacity=10)
    mentor = _mentor(store)
    learner = _enrol_lou(store, int(cohort["id"]))
    empty = code.learner_position(store, int(learner["id"]))
    assert empty["submissions"] == 0
    assert empty["approved"] == 0
    assert empty["best_score_bp"] == 0
    assert empty["best_band"] == "retry"
    project = _project(store, int(cohort["id"]))
    submission = code.submit_project(
        store, int(project["id"]), int(learner["id"]), "2027-02-03T09:00:00Z", 17, 20
    )
    assert submission["score_bp"] == 8_500
    assert submission["days_late"] == 2
    assert submission["xp"] == 91
    assert submission["grade_band"] == "merit"
    reviewed = code.review_submission(
        store, int(submission["id"]), int(mentor["id"]), "2027-02-05T09:00:00Z", "approved"
    )
    assert reviewed["submission_status"] == "approved"
    position = code.learner_position(store, int(learner["id"]))
    assert position["submissions"] == 1
    assert position["approved"] == 1
    assert position["xp_approved"] == 91
    assert position["level_earned"] == "beginner"
    assert position["best_band"] == "merit"
    mentor_pos = code.mentor_position(store, int(mentor["id"]), int(cohort["id"]))
    assert mentor_pos["reviews"] == 1
    assert mentor_pos["load_bp"] == 833


def test_changes_requested_resubmit_and_wrong_cohort(store: Store) -> None:
    cohort = _cohort(store, capacity=10)
    other = store.create(
        "code_cohorts",
        {
            "code": "JS-27",
            "name": "JavaScript Spring",
            "language": "javascript",
            "starts_at": "2027-01-12T18:00:00Z",
            "ends_at": "2027-04-06T20:00:00Z",
            "capacity": 10,
            "weekly_fee_cents": 1_500,
        },
    )
    mentor = _mentor(store)
    learner = _enrol_lou(store, int(cohort["id"]))
    outsider = code.enrol_learner(
        store,
        int(other["id"]),
        "Learner Bea",
        "bea@example.org",
        "beginner",
        "2027-01-05T09:00:00Z",
    )
    project = _project(store, int(cohort["id"]), difficulty="starter")
    with pytest.raises(ConflictError, match="different cohort"):
        code.submit_project(
            store, int(project["id"]), int(outsider["id"]), "2027-01-30T09:00:00Z", 10, 10
        )
    submission = code.submit_project(
        store, int(project["id"]), int(learner["id"]), "2027-01-30T09:00:00Z", 8, 10
    )
    assert submission["xp"] == 40
    code.review_submission(
        store,
        int(submission["id"]),
        int(mentor["id"]),
        "2027-02-02T09:00:00Z",
        "changes_requested",
    )
    assert store.get("code_submissions", int(submission["id"]))["status"] == "changes_requested"
    resubmitted = code.resubmit_project(store, int(submission["id"]))
    assert resubmitted["status"] == "submitted"
    code.review_submission(
        store, int(submission["id"]), int(mentor["id"]), "2027-02-04T09:00:00Z", "approved"
    )
    code.activate_learner(store, int(learner["id"]))
    graduated = code.graduate_learner(store, int(learner["id"]))
    assert graduated["status"] == "graduated"
