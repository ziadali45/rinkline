"""Staff time off: allowances, overlaps, shift clashes, balances."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import staff, staff_timeoff
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_member(ctx: Ctx, name: str = "Ivy Tech") -> Record:
    return staff.add_member(
        ctx("manager"),
        {
            "name": name,
            "role_title": "ice_technician",
            "hourly_wage_cents": "2000",
            "hired_at": "2026-01-05T09:00:00Z",
        },
    )


def request(
    ctx: Ctx,
    member: Record,
    starts_at: str = "2027-03-01T00:00:00Z",
    ends_at: str = "2027-03-06T00:00:00Z",
    kind: str = "annual",
) -> Record:
    return staff_timeoff.request_time_off(
        ctx("operator"),
        {
            "staff_id": str(member["id"]),
            "starts_at": starts_at,
            "ends_at": ends_at,
            "kind": kind,
            "reason": "family trip",
        },
    )


def test_leave_days_round_up_partial_days(ctx_factory: Ctx) -> None:
    assert staff_timeoff.leave_days("2027-03-01T00:00:00Z", "2027-03-06T00:00:00Z") == 5
    assert staff_timeoff.leave_days("2027-03-01T09:00:00Z", "2027-03-02T10:00:00Z") == 2
    member = add_member(ctx_factory)
    made = request(ctx_factory, member)
    assert made["days"] == 5
    assert made["status"] == "requested"


def test_overlapping_live_requests_refused(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    request(ctx_factory, member)
    with pytest.raises(ConflictError, match="overlaps time-off request"):
        request(
            ctx_factory,
            member,
            starts_at="2027-03-05T00:00:00Z",
            ends_at="2027-03-08T00:00:00Z",
            kind="unpaid",
        )
    back_to_back = request(
        ctx_factory,
        member,
        starts_at="2027-03-06T00:00:00Z",
        ends_at="2027-03-08T00:00:00Z",
    )
    assert back_to_back["days"] == 2


def test_annual_allowance_enforced_on_approval(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    long_leave = request(
        ctx_factory, member, starts_at="2027-03-01T00:00:00Z", ends_at="2027-03-26T00:00:00Z"
    )
    approved = staff_timeoff.approve_time_off(
        ctx_factory("manager"), {"id": str(long_leave["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    assert approved["days"] == 25
    assert approved["decided_by"] == "manager-one"
    extra = request(
        ctx_factory, member, starts_at="2027-06-01T00:00:00Z", ends_at="2027-06-03T00:00:00Z"
    )
    with pytest.raises(ValidationError, match="annual allowance is 25"):
        staff_timeoff.approve_time_off(
            ctx_factory("manager"), {"id": str(extra["id"]), "at": "2027-05-01T09:00:00Z"}
        )
    denied = staff_timeoff.deny_time_off(
        ctx_factory("manager"), {"id": str(extra["id"]), "at": "2027-05-02T09:00:00Z"}
    )
    assert denied["status"] == "denied"


def test_approval_blocked_by_scheduled_shift_unless_sick(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    shift = staff.add_shift(
        ctx_factory("operator"),
        {
            "staff_id": str(member["id"]),
            "starts_at": "2027-03-02T09:00:00Z",
            "ends_at": "2027-03-02T17:00:00Z",
            "area": "ice",
        },
    )
    annual = request(ctx_factory, member)
    with pytest.raises(ConflictError, match="sit inside this leave"):
        staff_timeoff.approve_time_off(
            ctx_factory("manager"), {"id": str(annual["id"]), "at": "2027-02-01T09:00:00Z"}
        )
    staff_timeoff.deny_time_off(
        ctx_factory("manager"), {"id": str(annual["id"]), "at": "2027-02-01T10:00:00Z"}
    )
    sick = request(ctx_factory, member, kind="sick")
    approved = staff_timeoff.approve_time_off(
        ctx_factory("manager"), {"id": str(sick["id"]), "at": "2027-03-01T08:00:00Z"}
    )
    assert approved["displaced_shift_ids"] == [shift["id"]]


def test_cancel_before_start_only(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    made = request(ctx_factory, member)
    with pytest.raises(ConflictError, match="already started"):
        staff_timeoff.cancel_time_off(
            ctx_factory("operator"), {"id": str(made["id"]), "at": "2027-03-02T09:00:00Z"}
        )
    cancelled = staff_timeoff.cancel_time_off(
        ctx_factory("operator"), {"id": str(made["id"]), "at": "2027-02-20T09:00:00Z"}
    )
    assert cancelled["status"] == "cancelled"


def test_balance_report_exact(ctx_factory: Ctx) -> None:
    member = add_member(ctx_factory)
    approved = request(ctx_factory, member)
    staff_timeoff.approve_time_off(
        ctx_factory("manager"), {"id": str(approved["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    request(ctx_factory, member, starts_at="2027-06-01T00:00:00Z", ends_at="2027-06-04T00:00:00Z")
    balance = staff_timeoff.leave_balance(
        ctx_factory("manager"), {"staff_id": str(member["id"]), "year": "2027"}
    )
    assert balance["kinds"]["annual"] == {
        "allowance_days": 25,
        "approved_days": 5,
        "pending_days": 3,
        "remaining_days": 20,
    }
    assert balance["kinds"]["sick"]["remaining_days"] == 10
    assert balance["kinds"]["unpaid"]["allowance_days"] is None
    assert not Actor(id=1, name="ola", role="operator").can("staff timeoff-list")
    assert Actor(id=2, name="mia", role="manager").can("staff timeoff-balance")
