"""Safeguarding: referral clocks, separation of duties, bars."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import safeguarding
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def high_case(ctx: Ctx) -> Record:
    return safeguarding.report(
        ctx("manager"),
        {
            "reported_at": "2027-03-01T09:00:00Z",
            "subject_ref": "CHILD-7",
            "category": "neglect",
            "severity": "high",
            "immediate_action": "child kept with designated lead",
        },
    )


def test_referral_deadlines_computed() -> None:
    assert safeguarding.referral_deadline("2027-03-01T09:00:00Z", "high") == "2027-03-02T09:00:00Z"
    assert (
        safeguarding.referral_deadline("2027-03-01T09:00:00Z", "medium") == "2027-03-04T09:00:00Z"
    )
    assert safeguarding.referral_deadline("2027-03-01T09:00:00Z", "low") is None
    assert (
        safeguarding.is_late_referral("2027-03-01T09:00:00Z", "high", "2027-03-02T09:00:01Z")
        is True
    )
    assert (
        safeguarding.is_late_referral("2027-03-01T09:00:00Z", "high", "2027-03-02T09:00:00Z")
        is False
    )


def test_high_severity_needs_immediate_action(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="immediate action"):
        safeguarding.report(
            ctx_factory("manager"),
            {
                "reported_at": "2027-03-01T09:00:00Z",
                "subject_ref": "CHILD-8",
                "category": "physical",
                "severity": "high",
            },
        )


def test_late_referral_recorded_not_backdated(ctx_factory: Ctx) -> None:
    case = high_case(ctx_factory)
    assert case["referral_deadline_at"] == "2027-03-02T09:00:00Z"
    referred = safeguarding.refer(
        ctx_factory("manager"), {"id": str(case["id"]), "referred_at": "2027-03-03T10:00:00Z"}
    )
    assert referred["late_referral"] is True
    report = safeguarding.summary(
        ctx_factory("manager"), {"from": "2027-03-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"}
    )
    assert report["late_referrals"] == 1
    assert "CHILD-7" not in str(report)


def test_reporter_cannot_close_own_case(ctx_factory: Ctx) -> None:
    case = high_case(ctx_factory)
    # Reporter is manager-one; admin-one is a different person.
    closed = safeguarding.close(
        ctx_factory("admin"),
        {"id": str(case["id"]), "outcome": "support_plan", "at": "2027-03-10T09:00:00Z"},
    )
    assert closed["closed_by"] == "admin-one"
    case2 = safeguarding.report(
        ctx_factory("admin"),
        {
            "reported_at": "2027-03-05T09:00:00Z",
            "subject_ref": "CHILD-9",
            "category": "bullying",
            "severity": "low",
        },
    )
    with pytest.raises(ConflictError, match="cannot close their own"):
        safeguarding.close(
            ctx_factory("admin"),
            {"id": str(case2["id"]), "outcome": "no_further_action", "at": "2027-03-11T09:00:00Z"},
        )


def test_bars_and_sensitive_permissions(ctx_factory: Ctx) -> None:
    safeguarding.bar(
        ctx_factory("admin"),
        {"person_ref": "ADULT-3", "barred_at": "2027-03-01T12:00:00Z", "reason": "statutory bar"},
    )
    assert (
        safeguarding.check_bar(ctx_factory("manager"), {"person_ref": "ADULT-3"})["barred"] is True
    )
    with pytest.raises(ConflictError, match="already barred"):
        safeguarding.bar(
            ctx_factory("admin"),
            {"person_ref": "ADULT-3", "barred_at": "2027-03-02T12:00:00Z", "reason": "again"},
        )
    for command in ("safeguarding cases", "safeguarding close", "safeguarding bar"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("manager").actor, command)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "safeguarding report")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "safeguarding summary")
