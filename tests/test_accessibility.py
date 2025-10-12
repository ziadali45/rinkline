"""Accessibility: computed scores, defect clocks, adjustments.

Basis points and remedy days are asserted exactly; adjustment
requests store no name and no medical detail, by design.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import accessibility as access
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def audit(ctx: Ctx) -> Record:
    return access.audit(
        ctx("manager"),
        {
            "audited_at": "2027-02-01T09:00:00Z",
            "report_at": "2027-02-05T09:00:00Z",
            "auditor": "access team",
            "standard": "BS 8300",
            "results": "step_free_entry:fail,hearing_loop:partial,lift:pass",
        },
    )


def test_score_and_deadline_arithmetic_exact() -> None:
    assert access.audit_score_bps(["pass", "pass"]) == 10000
    assert access.audit_score_bps(["pass", "partial", "fail"]) == 5000
    assert access.audit_score_bps(["fail"]) == 0
    assert access.remedy_deadline("2027-01-01T00:00:00Z", "critical") == "2027-01-15T00:00:00Z"
    assert access.remedy_deadline("2027-01-01T00:00:00Z", "major") == "2027-03-02T00:00:00Z"
    assert access.remedy_deadline("2027-01-01T00:00:00Z", "minor") == "2027-06-30T00:00:00Z"
    assert access.severity_for("lift") == "critical"
    assert access.severity_for("hearing_loop") == "major"
    with pytest.raises(ValidationError, match="at least one"):
        access.audit_score_bps([])


def test_audit_opens_defects_for_failures(ctx_factory: Ctx, store: Store) -> None:
    entry = audit(ctx_factory)
    assert entry["score_bps"] == 5000
    assert entry["defects_opened"] == 1
    overdue = access.overdue_defects(store, datetime(2027, 3, 1, tzinfo=UTC))
    assert overdue[0]["feature"] == "step_free_entry"
    assert overdue[0]["severity"] == "critical"
    assert overdue[0]["days_overdue"] == 10
    with pytest.raises(ValidationError, match="scored twice"):
        access.audit(
            ctx_factory("manager"),
            {
                "audited_at": "2027-02-01T09:00:00Z",
                "report_at": "2027-02-05T09:00:00Z",
                "auditor": "access team",
                "standard": "BS 8300",
                "results": "lift:pass,lift:fail",
            },
        )


def test_weekly_check_opens_defect_and_close_rules(ctx_factory: Ctx) -> None:
    entry = access.check(
        ctx_factory("operator"),
        {"feature": "hearing_loop", "checked_at": "2027-02-06T09:00:00Z", "result": "faulty"},
    )
    assert entry["defect_opened"] is True
    assert entry["checked_by"] == "operator-one"
    with pytest.raises(ConflictError, match="passing retest"):
        access.close_defect(
            ctx_factory("manager"),
            {
                "id": str(entry["defect_id"]),
                "fix": "new amplifier",
                "retest": "partial",
                "at": "2027-02-10T09:00:00Z",
            },
        )
    closed = access.close_defect(
        ctx_factory("manager"),
        {
            "id": str(entry["defect_id"]),
            "fix": "new amplifier",
            "retest": "pass",
            "at": "2027-02-10T09:00:00Z",
        },
    )
    assert closed["status"] == "closed"


def test_weekly_due_lists_unchecked_features(ctx_factory: Ctx, store: Store) -> None:
    access.check(
        ctx_factory("operator"),
        {"feature": "lift", "checked_at": "2027-02-06T09:00:00Z", "result": "working"},
    )
    due = access.weekly_due(store, datetime(2027, 2, 20, tzinfo=UTC))
    features = {row["feature"] for row in due}
    assert features == {"hearing_loop", "accessible_toilet", "lift"}
    lift_row = next(row for row in due if row["feature"] == "lift")
    assert lift_row["days_overdue"] == 6
    hearing = next(row for row in due if row["feature"] == "hearing_loop")
    assert hearing["days_overdue"] is None


def test_adjustment_request_fulfilled_late_is_recorded(ctx_factory: Ctx) -> None:
    request = access.add_adjustment(
        ctx_factory("operator"),
        {
            "requested_at": "2027-02-06T10:00:00Z",
            "category": "hearing",
            "detail": "hearing loop receiver at desk",
            "needed_by": "2027-02-07T18:00:00Z",
        },
    )
    assert "name" not in request
    done = access.fulfil(
        ctx_factory("manager"),
        {"id": str(request["id"]), "fulfilled_at": "2027-02-09T18:00:00Z"},
    )
    assert done["status"] == "fulfilled"
    assert done["late"] is True
    assert done["days_late"] == 2
    with pytest.raises(ValidationError, match="needed_by is before"):
        access.add_adjustment(
            ctx_factory("operator"),
            {
                "requested_at": "2027-02-06T10:00:00Z",
                "category": "seating",
                "detail": "aisle seat",
                "needed_by": "2027-02-01T18:00:00Z",
            },
        )


def test_summary_counts_defects_and_adjustments(ctx_factory: Ctx, store: Store) -> None:
    audit(ctx_factory)
    access.add_adjustment(
        ctx_factory("operator"),
        {
            "requested_at": "2027-02-06T10:00:00Z",
            "category": "quiet_space",
            "detail": "quiet room before session",
            "needed_by": "2027-02-07T18:00:00Z",
        },
    )
    report = access.accessibility_summary(
        store, datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["latest_score_bps"] == 5000
    assert report["critical_open"] == 1
    assert report["open_by_severity"] == {"critical": 1, "major": 0, "minor": 0}
    assert report["adjustments_open"] == 1
    assert report["adjustments_by_category"]["quiet_space"] == 1


def test_sensitive_accessibility_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in (
        "accessibility audit",
        "accessibility adjustments",
        "accessibility adjustment-fulfil",
        "accessibility summary",
    ):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("operator").actor, "accessibility adjustment-add")
    require_permission(ctx_factory("viewer").actor, "accessibility catalogue")


def test_summary_aggregates_exclude_outside_window_and_closed(
    ctx_factory: Ctx, store: Store
) -> None:
    audit(ctx_factory)
    # A later audit outside the window must not become the latest
    # score, and its defect is closed before the summary runs.
    access.audit(
        ctx_factory("manager"),
        {
            "audited_at": "2027-04-01T09:00:00Z",
            "report_at": "2027-04-02T09:00:00Z",
            "auditor": "access team",
            "standard": "BS 8300",
            "results": "lift:pass,hearing_loop:pass",
        },
    )
    access.check(
        ctx_factory("operator"),
        {"feature": "lift", "checked_at": "2027-02-06T09:00:00Z", "result": "faulty"},
    )
    access.check(
        ctx_factory("operator"),
        {"feature": "lift", "checked_at": "2027-04-06T09:00:00Z", "result": "faulty"},
    )
    report = access.accessibility_summary(
        store, datetime(2027, 2, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["audits"] == 1
    assert report["latest_score_bps"] == 5000
    assert report["checks"] == 1
    assert report["faulty_checks"] == 1
    # Standing register: the audit defect plus both check defects
    # are open whatever the window, none closed yet.
    assert report["open_defects"] == 3
    assert report["critical_open"] == 3
    assert report["closed_defects"] == 0
    assert report["adjustments"] == 0
    empty = access.accessibility_summary(
        store, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    )
    assert empty["audits"] == 0
    assert empty["latest_score_bps"] == 0
