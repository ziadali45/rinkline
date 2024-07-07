"""Volunteers: checks, induction, caps, actual hours."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import volunteers
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def volunteer(ctx: Ctx, name: str = "Vic Volunteer") -> Record:
    return volunteers.add_volunteer(
        ctx("manager"),
        {
            "name": name,
            "email": "vic@example.org",
            "duty": "steward",
            "background_check_expires_at": "2027-06-01T00:00:00Z",
            "induction_at": "2027-01-05T09:00:00Z",
        },
    )


def assign(
    ctx: Ctx,
    person: Record,
    starts: str = "2027-01-11T09:00:00Z",
    ends: str = "2027-01-11T13:00:00Z",
    duty: str = "steward",
) -> Record:
    return volunteers.assign(
        ctx("operator"),
        {
            "volunteer_id": str(person["id"]),
            "duty": duty,
            "starts_at": starts,
            "ends_at": ends,
        },
    )


def test_week_start_is_monday_utc() -> None:
    # 2027-01-13 is a Wednesday; its week starts Monday 2027-01-11.
    assert volunteers.week_start_text("2027-01-13T15:00:00Z") == "2027-01-11T00:00:00Z"
    assert volunteers.week_start_text("2027-01-11T00:00:00Z") == "2027-01-11T00:00:00Z"
    assert volunteers.week_start_text("2027-01-17T23:00:00Z") == "2027-01-11T00:00:00Z"


def test_induction_and_background_check_boundaries(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    with pytest.raises(ConflictError, match="before the volunteer's induction"):
        assign(ctx_factory, person, "2027-01-05T08:00:00Z", "2027-01-05T10:00:00Z")
    with pytest.raises(ConflictError, match="background check expires"):
        assign(ctx_factory, person, "2027-05-31T22:00:00Z", "2027-06-01T01:00:00Z")
    # Ending exactly at expiry is allowed: the check covers the duty.
    edge = assign(ctx_factory, person, "2027-05-31T20:00:00Z", "2027-06-01T00:00:00Z")
    assert edge["status"] == "scheduled"
    with pytest.raises(ValidationError, match="expire after induction"):
        volunteers.add_volunteer(
            ctx_factory("manager"),
            {
                "name": "Late Check",
                "email": "late@example.org",
                "duty": "driver",
                "background_check_expires_at": "2027-01-01T00:00:00Z",
                "induction_at": "2027-01-05T09:00:00Z",
            },
        )


def test_overlap_day_and_week_caps(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    assign(ctx_factory, person)  # Mon 09:00-13:00, 240 minutes
    with pytest.raises(ConflictError, match="overlaps assignment"):
        assign(ctx_factory, person, "2027-01-11T12:00:00Z", "2027-01-11T14:00:00Z")
    assign(ctx_factory, person, "2027-01-11T13:00:00Z", "2027-01-11T17:00:00Z")
    # Day is now exactly 480 minutes; one more minute that day refuses.
    with pytest.raises(ValidationError, match="scheduled day would pass 480"):
        assign(ctx_factory, person, "2027-01-11T17:00:00Z", "2027-01-11T18:00:00Z")
    assign(ctx_factory, person, "2027-01-12T09:00:00Z", "2027-01-12T17:00:00Z")
    assign(ctx_factory, person, "2027-01-13T09:00:00Z", "2027-01-13T13:00:00Z")
    # Week is exactly 1,200 minutes; Thursday would pass the cap.
    with pytest.raises(ValidationError, match="scheduled week would pass 1200"):
        assign(ctx_factory, person, "2027-01-14T09:00:00Z", "2027-01-14T10:00:00Z")
    # Next week is a fresh allowance.
    assign(ctx_factory, person, "2027-01-18T09:00:00Z", "2027-01-18T13:00:00Z")


def test_single_assignment_over_eight_hours_refused(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    with pytest.raises(ValidationError, match="at most 480 minutes"):
        assign(ctx_factory, person, "2027-01-11T08:00:00Z", "2027-01-11T17:00:00Z")


def test_complete_records_actual_minutes_with_overrun_cap(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    entry = assign(ctx_factory, person)  # 240 scheduled minutes
    with pytest.raises(ValidationError, match="actual_minutes must be 1-300"):
        volunteers.complete(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "actual_minutes": "301", "at": "2027-01-11T14:00:00Z"},
        )
    done = volunteers.complete(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "actual_minutes": "285", "at": "2027-01-11T14:00:00Z"},
    )
    assert done["status"] == "completed"
    assert done["actual_minutes"] == 285


def test_no_show_and_cancel_timing(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    entry = assign(ctx_factory, person)
    with pytest.raises(ConflictError, match="cannot be a no-show yet"):
        volunteers.no_show(
            ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-01-11T12:00:00Z"}
        )
    missed = volunteers.no_show(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-01-11T13:00:00Z"}
    )
    assert missed["actual_minutes"] == 0
    later = assign(ctx_factory, person, "2027-01-12T09:00:00Z", "2027-01-12T11:00:00Z")
    with pytest.raises(ConflictError, match="has started"):
        volunteers.cancel(
            ctx_factory("operator"), {"id": str(later["id"]), "at": "2027-01-12T09:30:00Z"}
        )
    cancelled = volunteers.cancel(
        ctx_factory("operator"), {"id": str(later["id"]), "at": "2027-01-12T08:00:00Z"}
    )
    assert cancelled["status"] == "cancelled"


def test_suspended_volunteer_cannot_be_assigned(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    volunteers.set_status(
        ctx_factory("manager"),
        {"id": str(person["id"]), "status": "suspended", "at": "2027-01-06T09:00:00Z"},
    )
    with pytest.raises(ConflictError, match="is suspended"):
        assign(ctx_factory, person)
    volunteers.set_status(
        ctx_factory("manager"),
        {"id": str(person["id"]), "status": "active", "at": "2027-01-07T09:00:00Z"},
    )
    assert assign(ctx_factory, person)["status"] == "scheduled"


def test_hours_expiring_and_permissions(ctx_factory: Ctx) -> None:
    person = volunteer(ctx_factory)
    entry = assign(ctx_factory, person, duty="scorekeeper")
    volunteers.complete(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "actual_minutes": "240", "at": "2027-01-11T13:00:00Z"},
    )
    report = volunteers.hours(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert report["actual_minutes"] == 240
    assert report["by_volunteer"]["Vic Volunteer"]["assignments"] == 1
    assert report["by_duty_minutes"] == {"scorekeeper": 240}
    soon = volunteers.expiring(ctx_factory("manager"), {"at": "2027-05-15T00:00:00Z", "days": "30"})
    assert [row["id"] for row in soon] == [person["id"]]
    assert soon[0]["days_left"] == 17
    catalogue = volunteers.duties(ctx_factory("viewer"), {})
    assert catalogue["max_week_minutes"] == 1_200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "volunteers list")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "volunteers assign")
