"""Coding club: scores, experience, cohorts, reviews, sessions (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import coding_club as code
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Store
from test_coding_club_domain import _cohort, _mentor

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
APR = datetime(2027, 4, 1, tzinfo=UTC)


def test_sessions_clashes_due_and_summary(store: Store) -> None:
    cohort = _cohort(store, capacity=10)
    mentor = _mentor(store)
    session = code.schedule_session(
        store,
        int(cohort["id"]),
        int(mentor["id"]),
        "2027-01-11T18:00:00Z",
        "2027-01-11T20:00:00Z",
        "Functions and tests",
    )
    assert session["minutes"] == 120
    with pytest.raises(ConflictError, match="mentor already leads"):
        code.schedule_session(
            store,
            int(cohort["id"]),
            int(mentor["id"]),
            "2027-01-11T19:00:00Z",
            "2027-01-11T21:00:00Z",
            "Overlapping topic",
        )
    held = code.hold_session(store, int(session["id"]))
    assert held["status"] == "held"
    code.schedule_session(
        store,
        int(cohort["id"]),
        int(mentor["id"]),
        "2027-01-18T18:00:00Z",
        "2027-01-18T20:00:00Z",
        "Data structures",
    )
    due = code.sessions_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["mentor_name"] == "Mentor Meg"
    assert due[0]["minutes"] == 120
    summary = code.coding_summary(store, JAN, APR)
    assert summary["sessions"] == 2
    assert summary["cohorts_by_language"]["python"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "codingclub quote")
    require_permission(ctx_factory("operator").actor, "codingclub submit")
    require_permission(ctx_factory("operator").actor, "codingclub review")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "codingclub learners")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "codingclub learner-graduate")
    require_permission(ctx_factory("manager").actor, "codingclub summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = code.code_catalogue(ctx_factory("viewer"), {})
    assert "python" in catalogue["languages"]
    cohort = code.code_cohort_add(
        manager,
        {
            "code": "PY-27",
            "name": "Python Spring",
            "language": "python",
            "starts_at": "2027-01-11T18:00:00Z",
            "ends_at": "2027-04-05T20:00:00Z",
            "capacity": "12",
            "weekly_fee_cents": "1500",
        },
    )
    mentor = code.code_mentor_add(
        manager,
        {
            "name": "Mentor Meg",
            "email": "meg@example.org",
            "specialty": "python",
            "max_learners": "12",
        },
    )
    learner = code.code_enrol(
        operator,
        {
            "cohort_id": str(cohort["id"]),
            "name": "Learner Lou",
            "email": "lou@example.org",
            "level": "beginner",
            "joined_at": "2027-01-05T09:00:00Z",
        },
    )
    assert (
        code.code_learner_activate(operator, {"learner_id": str(learner["id"])})["status"]
        == "active"
    )
    project = code.code_project_add(
        manager,
        {
            "cohort_id": str(cohort["id"]),
            "title": "Ledger CLI",
            "difficulty": "core",
            "due_at": "2027-02-01T18:00:00Z",
        },
    )
    submission = code.code_submit(
        operator,
        {
            "project_id": str(project["id"]),
            "learner_id": str(learner["id"]),
            "submitted_at": "2027-02-03T09:00:00Z",
            "tests_passed": "17",
            "tests_total": "20",
        },
    )
    assert submission["xp"] == 91
    reviewed = code.code_review(
        operator,
        {
            "submission_id": str(submission["id"]),
            "mentor_id": str(mentor["id"]),
            "reviewed_at": "2027-02-05T09:00:00Z",
            "verdict": "changes_requested",
        },
    )
    assert reviewed["submission_status"] == "changes_requested"
    assert (
        code.code_resubmit(operator, {"submission_id": str(submission["id"])})["status"]
        == "submitted"
    )
    code.code_review(
        operator,
        {
            "submission_id": str(submission["id"]),
            "mentor_id": str(mentor["id"]),
            "reviewed_at": "2027-02-07T09:00:00Z",
            "verdict": "approved",
        },
    )
    session = code.code_session_add(
        operator,
        {
            "cohort_id": str(cohort["id"]),
            "mentor_id": str(mentor["id"]),
            "starts_at": "2027-01-11T18:00:00Z",
            "ends_at": "2027-01-11T20:00:00Z",
            "topic": "Functions and tests",
        },
    )
    assert session["minutes"] == 120
    assert code.code_session_hold(operator, {"session_id": str(session["id"])})["status"] == "held"
    assert len(code.code_cohorts(manager, {"language": "python"})) == 1
    assert len(code.code_mentors(manager, {"specialty": "python"})) == 1
    assert len(code.code_learners(manager, {"cohort_id": str(cohort["id"])})) == 1
    assert len(code.code_projects(manager, {"cohort_id": str(cohort["id"])})) == 1
    assert len(code.code_submissions(manager, {"project_id": str(project["id"])})) == 1
    assert len(code.code_reviews(manager, {"verdict": "approved"})) == 1
    assert len(code.code_sessions(manager, {"cohort_id": str(cohort["id"])})) == 1
    due = code.code_sessions_due(manager, {"at": "2027-01-01T09:00:00Z", "within_days": "90"})
    assert due == []
    learner_pos = code.code_learner_position(manager, {"learner_id": str(learner["id"])})
    assert learner_pos["xp_approved"] == 91
    cohort_pos = code.code_cohort_position(manager, {"cohort_id": str(cohort["id"])})
    assert cohort_pos["approved"] == 1
    mentor_pos = code.code_mentor_position(
        manager, {"mentor_id": str(mentor["id"]), "cohort_id": str(cohort["id"])}
    )
    assert mentor_pos["reviews"] == 2
    summary = code.code_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"}
    )
    assert summary["submissions"] == 1
    quote = code.code_quote(
        ctx_factory("viewer"),
        {
            "difficulty": "core",
            "tests_passed": "17",
            "tests_total": "20",
            "days_late": "2",
            "weekly_cents": "1500",
        },
    )
    assert quote["xp"] == 91
    graduated = code.code_learner_graduate(manager, {"learner_id": str(learner["id"])})
    assert graduated["status"] == "graduated"
