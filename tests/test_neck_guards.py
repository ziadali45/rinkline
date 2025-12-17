"""Per-slice tests for neck_guards, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import neck_guards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_neck_guard_levels_abrasion_and_overdue() -> None:
    assert neck_guards.required_level("neck", "adult") == 3
    assert neck_guards.required_level("neck", "youth") == 4
    assert neck_guards.required_level("wrist", "youth") == 2
    assert neck_guards.inspection_passes(False, 20) is True
    assert neck_guards.inspection_passes(False, 21) is False
    assert neck_guards.inspection_passes(True, 0) is False
    assert neck_guards.overdue_days("2027-01-10T09:00:00Z", "2027-01-10T09:00:00Z") == 0
    assert neck_guards.overdue_days("2027-01-10T09:00:00Z", "2027-01-13T10:00:00Z") == 3


def test_neck_guard_youth_level_quarantine_and_lost_charge(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="need cut level 3"):
        neck_guards.register_guard(store, "NG-0", "neck", "youth", 2, 3000)
    guard = neck_guards.register_guard(store, "NG-1", "neck", "youth", 3, 3000)
    gid = int(guard["id"])
    with pytest.raises(ConflictError, match="under the level 4"):
        neck_guards.issue_guard(
            store,
            gid,
            "Young Player",
            "U14",
            "youth",
            "2027-01-10T09:00:00Z",
            "2027-01-17T09:00:00Z",
        )
    issue = neck_guards.issue_guard(
        store,
        gid,
        "Adult Player",
        "Seniors",
        "adult",
        "2027-01-10T09:00:00Z",
        "2027-01-17T09:00:00Z",
    )
    assert issue["cut_level"] == 3
    returned = neck_guards.return_guard(store, int(issue["id"]), "2027-01-20T09:00:00Z")
    assert returned["overdue_days"] == 3
    failed = neck_guards.inspect_guard(
        store, gid, "2027-01-20T10:00:00Z", "Inspector Ina", False, 25
    )
    assert failed["passed"] == 0
    assert failed["guard_status"] == "quarantined"
    with pytest.raises(ConflictError, match="is quarantined"):
        neck_guards.issue_guard(
            store,
            gid,
            "Adult Player",
            "Seniors",
            "adult",
            "2027-01-21T09:00:00Z",
            "2027-01-28T09:00:00Z",
        )
    order = neck_guards.order_replacement(store, gid, "2027-01-21T09:00:00Z", "GuardCo", 3200)
    with pytest.raises(ValidationError, match="before ordered_at"):
        neck_guards.receive_replacement(store, int(order["id"]), "2027-01-20T09:00:00Z")
    neck_guards.receive_replacement(store, int(order["id"]), "2027-01-25T09:00:00Z")
    assert store.get("neck_guards", gid)["status"] == "retired"
    wrist = neck_guards.register_guard(store, "WG-1", "wrist", "adult_m", 2, 2000)
    wrist_issue = neck_guards.issue_guard(
        store,
        int(wrist["id"]),
        "Adult Player",
        "Seniors",
        "adult",
        "2027-01-10T09:00:00Z",
        "2027-01-17T09:00:00Z",
    )
    lost = neck_guards.mark_lost(store, int(wrist_issue["id"]), "2027-01-18T09:00:00Z")
    assert lost["charge_cents"] == 4500
    summary = neck_guards.guard_summary(store, JAN, FEB)
    assert summary["issues"] == 2
    assert summary["lost_charge_cents"] == 4500
    assert summary["inspections_failed"] == 1
    assert summary["order_cost_cents"] == 3200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "neckguards issues")
    require_permission(ctx_factory("viewer").actor, "neckguards guards")
