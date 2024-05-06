"""Coach education: verified credits, rolling window, compliance."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import coach_education, lessons
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def make_coach(ctx: Ctx, name: str = "Iris Coach") -> Record:
    return lessons.add_coach(
        ctx("manager"),
        {
            "name": name,
            "certified_level": "5",
            "hourly_rate_cents": "6000",
            "max_students": "12",
        },
    )


def record(
    ctx: Ctx,
    coach: Record,
    course: str = "Edge control clinic",
    credits: str = "12",
    completed_at: str = "2027-01-10T09:00:00Z",
) -> Record:
    return coach_education.record_education(
        ctx("operator"),
        {
            "coach_id": str(coach["id"]),
            "course_name": course,
            "provider": "Skate Federation",
            "credits": credits,
            "completed_at": completed_at,
            "certificate_ref": "CERT-100",
        },
    )


def verify(ctx: Ctx, entry: Record, at: str = "2027-01-12T09:00:00Z") -> Record:
    return coach_education.verify_education(ctx("manager"), {"id": str(entry["id"]), "at": at})


def test_record_then_verify_stamps_manager(ctx_factory: Ctx) -> None:
    coach = make_coach(ctx_factory)
    entry = record(ctx_factory, coach)
    assert entry["status"] == "recorded"
    assert entry["verified_by"] is None
    verified = verify(ctx_factory, entry)
    assert verified["status"] == "verified"
    assert verified["verified_by"] == "manager-one"
    assert verified["verified_at"] == "2027-01-12T09:00:00Z"
    with pytest.raises(ValidationError, match="before the course"):
        verify(ctx_factory, record(ctx_factory, coach, course="Jumps"), at="2027-01-01T09:00:00Z")


def test_duplicate_course_same_day_refused(ctx_factory: Ctx) -> None:
    coach = make_coach(ctx_factory)
    record(ctx_factory, coach)
    with pytest.raises(ConflictError, match="already recorded"):
        record(ctx_factory, coach, course="edge control clinic")
    other_day = record(ctx_factory, coach, completed_at="2027-02-10T09:00:00Z")
    assert other_day["status"] == "recorded"
    with pytest.raises(ValidationError, match="credits must be <= 40"):
        record(ctx_factory, coach, course="Marathon course", credits="41")


def test_compliance_counts_verified_only(ctx_factory: Ctx) -> None:
    coach = make_coach(ctx_factory)
    verify(ctx_factory, record(ctx_factory, coach, credits="12"))
    record(
        ctx_factory, coach, course="Spin clinic", credits="10", completed_at="2027-02-10T09:00:00Z"
    )
    answer = coach_education.education_compliance(
        ctx_factory("operator"), {"coach_id": str(coach["id"]), "at": "2027-03-01T09:00:00Z"}
    )
    assert answer["verified_credits"] == 12
    assert answer["pending_credits"] == 10
    assert answer["credits_missing"] == 8
    assert answer["compliant"] is False
    assert answer["oldest_counting_at"] == "2027-01-10T09:00:00Z"


def test_credits_age_out_of_rolling_window(ctx_factory: Ctx) -> None:
    coach = make_coach(ctx_factory)
    verify(ctx_factory, record(ctx_factory, coach, credits="20"))
    inside = coach_education.education_compliance(
        ctx_factory("operator"), {"coach_id": str(coach["id"]), "at": "2028-01-09T09:00:00Z"}
    )
    assert inside["compliant"] is True
    assert inside["verified_credits"] == 20
    outside = coach_education.education_compliance(
        ctx_factory("operator"), {"coach_id": str(coach["id"]), "at": "2028-01-11T09:00:00Z"}
    )
    assert outside["compliant"] is False
    assert outside["verified_credits"] == 0
    assert outside["oldest_counting_at"] is None


def test_reject_and_summary(ctx_factory: Ctx) -> None:
    coach = make_coach(ctx_factory)
    other = make_coach(ctx_factory, name="Paul Coach")
    verify(ctx_factory, record(ctx_factory, coach, credits="20"))
    rejected = coach_education.reject_education(
        ctx_factory("manager"), {"id": str(record(ctx_factory, other)["id"])}
    )
    assert rejected["status"] == "rejected"
    summary = coach_education.education_summary(
        ctx_factory("manager"), {"at": "2027-03-01T09:00:00Z"}
    )
    assert summary["coaches"] == 2
    assert summary["compliant"] == 1
    assert summary["non_compliant"] == 1
    assert summary["rows"][0]["coach_name"] == "Iris Coach"
    assert not Actor(id=1, name="ola", role="operator").can("certifications education-list")
    assert Actor(id=2, name="mia", role="manager").can("certifications education-verify")
