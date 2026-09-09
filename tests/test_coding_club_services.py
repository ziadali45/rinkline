"""Coding club: scores, experience, cohorts, reviews, sessions (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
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
    run_cli_surface(
        ctx_factory,
        "coding club",
        [
            viewer(
                code.code_catalogue,
                {},
                save="catalogue",
                checks=(("contains:languages", "python"),),
            ),
            manager(
                code.code_cohort_add,
                {
                    "code": "PY-27",
                    "name": "Python Spring",
                    "language": "python",
                    "starts_at": "2027-01-11T18:00:00Z",
                    "ends_at": "2027-04-05T20:00:00Z",
                    "capacity": "12",
                    "weekly_fee_cents": "1500",
                },
                save="cohort",
            ),
            manager(
                code.code_mentor_add,
                {
                    "name": "Mentor Meg",
                    "email": "meg@example.org",
                    "specialty": "python",
                    "max_learners": "12",
                },
                save="mentor",
            ),
            operator(
                code.code_enrol,
                {
                    "cohort_id": ref("cohort"),
                    "name": "Learner Lou",
                    "email": "lou@example.org",
                    "level": "beginner",
                    "joined_at": "2027-01-05T09:00:00Z",
                },
                save="learner",
            ),
            operator(
                code.code_learner_activate,
                {"learner_id": ref("learner")},
                checks=(("status", "active"),),
            ),
            manager(
                code.code_project_add,
                {
                    "cohort_id": ref("cohort"),
                    "title": "Ledger CLI",
                    "difficulty": "core",
                    "due_at": "2027-02-01T18:00:00Z",
                },
                save="project",
            ),
            operator(
                code.code_submit,
                {
                    "project_id": ref("project"),
                    "learner_id": ref("learner"),
                    "submitted_at": "2027-02-03T09:00:00Z",
                    "tests_passed": "17",
                    "tests_total": "20",
                },
                save="submission",
                checks=(("xp", 91),),
            ),
            operator(
                code.code_review,
                {
                    "submission_id": ref("submission"),
                    "mentor_id": ref("mentor"),
                    "reviewed_at": "2027-02-05T09:00:00Z",
                    "verdict": "changes_requested",
                },
                save="reviewed",
                checks=(("submission_status", "changes_requested"),),
            ),
            operator(
                code.code_resubmit,
                {"submission_id": ref("submission")},
                checks=(("status", "submitted"),),
            ),
            operator(
                code.code_review,
                {
                    "submission_id": ref("submission"),
                    "mentor_id": ref("mentor"),
                    "reviewed_at": "2027-02-07T09:00:00Z",
                    "verdict": "approved",
                },
            ),
            operator(
                code.code_session_add,
                {
                    "cohort_id": ref("cohort"),
                    "mentor_id": ref("mentor"),
                    "starts_at": "2027-01-11T18:00:00Z",
                    "ends_at": "2027-01-11T20:00:00Z",
                    "topic": "Functions and tests",
                },
                save="session",
                checks=(("minutes", 120),),
            ),
            operator(
                code.code_session_hold, {"session_id": ref("session")}, checks=(("status", "held"),)
            ),
            manager(code.code_cohorts, {"language": "python"}, checks=(("len", 1),)),
            manager(code.code_mentors, {"specialty": "python"}, checks=(("len", 1),)),
            manager(code.code_learners, {"cohort_id": ref("cohort")}, checks=(("len", 1),)),
            manager(code.code_projects, {"cohort_id": ref("cohort")}, checks=(("len", 1),)),
            manager(code.code_submissions, {"project_id": ref("project")}, checks=(("len", 1),)),
            manager(code.code_reviews, {"verdict": "approved"}, checks=(("len", 1),)),
            manager(code.code_sessions, {"cohort_id": ref("cohort")}, checks=(("len", 1),)),
            manager(
                code.code_sessions_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                save="due",
                checks=(("", []),),
            ),
            manager(
                code.code_learner_position,
                {"learner_id": ref("learner")},
                save="learner_pos",
                checks=(("xp_approved", 91),),
            ),
            manager(
                code.code_cohort_position,
                {"cohort_id": ref("cohort")},
                save="cohort_pos",
                checks=(("approved", 1),),
            ),
            manager(
                code.code_mentor_position,
                {"mentor_id": ref("mentor"), "cohort_id": ref("cohort")},
                save="mentor_pos",
                checks=(("reviews", 2),),
            ),
            manager(
                code.code_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"},
                save="summary",
                checks=(("submissions", 1),),
            ),
            viewer(
                code.code_quote,
                {
                    "difficulty": "core",
                    "tests_passed": "17",
                    "tests_total": "20",
                    "days_late": "2",
                    "weekly_cents": "1500",
                },
                save="quote",
                checks=(("xp", 91),),
            ),
            manager(
                code.code_learner_graduate,
                {"learner_id": ref("learner")},
                save="graduated",
                checks=(("status", "graduated"),),
            ),
        ],
    )
