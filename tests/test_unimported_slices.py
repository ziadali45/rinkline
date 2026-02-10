"""Progression: assessment strands, badges, and readiness.

Split from the grouped unimported-slices suite; the sharpening,
certifications, and subject-access tests now live in their own
files and the permission pins stay here. Assertions unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import progression
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAY = datetime(2027, 5, 1, tzinfo=UTC)


def _coach(store: Store, name: str = "Coach Ada", level: int = 5) -> Record:
    return store.create(
        "coaches",
        {
            "name": name,
            "certified_level": level,
            "hourly_rate_cents": 6_000,
            "max_students": min(12, 4 + 2 * level),
        },
    )


def test_assessment_strand_floor_beats_average() -> None:
    assert progression.assessment_result(90, 90, 90) == "distinction"
    assert progression.assessment_result(85, 85, 85) == "distinction"
    assert progression.assessment_result(70, 70, 70) == "pass"
    assert progression.assessment_result(100, 100, 49) == "retry"
    assert progression.assessment_result(60, 60, 60) == "retry"
    with pytest.raises(ValidationError, match="technique_score must be 0-100"):
        progression.assessment_result(101, 50, 50)


def test_badge_needs_score_coach_level_and_uniqueness(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    with pytest.raises(ValidationError, match="at least 75"):
        progression.award_badge(store, "Sam Skater", 3, "edges", "2027-02-01T10:00:00Z", cid, 74)
    badge = progression.award_badge(
        store, "Sam Skater", 3, "edges", "2027-02-01T10:00:00Z", cid, 75
    )
    assert badge["status"] == "awarded"
    with pytest.raises(ConflictError, match="already holds"):
        progression.award_badge(store, "sam skater", 3, "edges", "2027-02-02T10:00:00Z", cid, 90)
    junior = _coach(store, "Coach Ben", level=2)
    with pytest.raises(ValidationError, match="certified to that level"):
        progression.award_badge(
            store, "Sam Skater", 4, "turns", "2027-02-03T10:00:00Z", int(junior["id"]), 90
        )
    store.transition("badge_awards", int(badge["id"]), "revoked")
    reawarded = progression.award_badge(
        store, "Sam Skater", 3, "edges", "2027-03-01T10:00:00Z", cid, 88
    )
    assert reawarded["status"] == "awarded"


def test_recorded_assessment_derives_result_and_summary(store: Store) -> None:
    coach = _coach(store)
    entry = progression.record_assessment(
        store, "Sam Skater", int(coach["id"]), 3, "2027-02-10T10:00:00Z", 90, 80, 85
    )
    assert entry["result"] == "distinction"
    assert entry["average_score"] == 85.0
    summary = progression.progression_summary(store, JAN, MAY)
    assert summary["assessments"] == 1
    assert summary["students_assessed"] == 1


def test_availability_windows_refuse_overlap_and_marathons(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    store.create(
        "coach_availability",
        {
            "coach_id": cid,
            "starts_at": "2027-02-01T08:00:00Z",
            "ends_at": "2027-02-01T12:00:00Z",
            "note": "",
        },
    )
    with pytest.raises(ConflictError, match="overlaps"):
        store.create(
            "coach_availability",
            {
                "coach_id": cid,
                "starts_at": "2027-02-01T11:00:00Z",
                "ends_at": "2027-02-01T13:00:00Z",
                "note": "",
            },
        )
    with pytest.raises(ValidationError, match="at most 12 hours"):
        store.create(
            "coach_availability",
            {
                "coach_id": cid,
                "starts_at": "2027-02-02T06:00:00Z",
                "ends_at": "2027-02-02T19:00:00Z",
                "note": "",
            },
        )


def test_progress_report_readiness_needs_three_verified(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    for skill, score in (("glides", 80), ("stops", 76), ("edges", 79)):
        row = store.create(
            "skill_milestones",
            {
                "student_name": "Sam Skater",
                "coach_id": cid,
                "level": 3,
                "skill": skill,
                "score": score,
                "achieved_at": "2027-02-01T10:00:00Z",
            },
        )
        store.transition("skill_milestones", int(row["id"]), "verified")
    rows = store.list("skill_milestones")
    report = progression.progress_report("Sam Skater", rows)
    assert report["ready_for_assessment"] is True
    assert report["next_level"] == 4
    assert report["average_score_at_level"] == 78.33
    thin = progression.progress_report("Sam Skater", rows[:2])
    assert thin["ready_for_assessment"] is False
    assert thin["next_level"] is None


def test_unimported_slice_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "certifications requirements")
    require_permission(ctx_factory("viewer").actor, "sharpening quote")
    require_permission(ctx_factory("viewer").actor, "subjectaccess catalogue")
    for command in ("certifications list", "sharpening quality-summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("manager").actor, "subjectaccess requests")
    require_permission(ctx_factory("admin").actor, "subjectaccess requests")
