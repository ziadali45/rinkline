"""Accessibility: computed scores, defect clocks, weekly checks."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import accessibility
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError

Ctx = Callable[[str], Context]


def test_score_and_deadline_arithmetic() -> None:
    assert accessibility.audit_score_bps(["pass", "pass"]) == 10000
    assert accessibility.audit_score_bps(["pass", "partial", "fail"]) == 5000
    assert (
        accessibility.remedy_deadline("2027-01-01T00:00:00Z", "critical") == "2027-01-15T00:00:00Z"
    )
    assert accessibility.remedy_deadline("2027-01-01T00:00:00Z", "minor") == "2027-06-30T00:00:00Z"


def test_audit_opens_defects_for_failures(ctx_factory: Ctx) -> None:
    entry = accessibility.audit(
        ctx_factory("manager"),
        {
            "audited_at": "2027-02-01T09:00:00Z",
            "report_at": "2027-02-05T09:00:00Z",
            "auditor": "access team",
            "standard": "BS 8300",
            "results": "step_free_entry:fail,hearing_loop:partial,lift:pass",
        },
    )
    assert entry["score_bps"] == 5000
    assert entry["defects_opened"] == 1
    overdue = accessibility.overdue(ctx_factory("manager"), {"at": "2027-03-01T00:00:00Z"})
    assert overdue[0]["feature"] == "step_free_entry"
    assert overdue[0]["severity"] == "critical"


def test_weekly_check_and_close_rules(ctx_factory: Ctx) -> None:
    entry = accessibility.check(
        ctx_factory("operator"),
        {"feature": "hearing_loop", "checked_at": "2027-02-06T09:00:00Z", "result": "faulty"},
    )
    assert entry["defect_opened"] is True
    with pytest.raises(ConflictError, match="passing retest"):
        accessibility.close_defect(
            ctx_factory("manager"),
            {
                "id": str(entry["defect_id"]),
                "fix": "new amplifier",
                "retest": "partial",
                "at": "2027-02-10T09:00:00Z",
            },
        )
    closed = accessibility.close_defect(
        ctx_factory("manager"),
        {
            "id": str(entry["defect_id"]),
            "fix": "new amplifier",
            "retest": "pass",
            "at": "2027-02-10T09:00:00Z",
        },
    )
    assert closed["status"] == "closed"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "accessibility audit")
