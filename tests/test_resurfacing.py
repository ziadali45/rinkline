"""Resurfacing operations: plan, log, and sheet closing rules."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import resurfacing_ops
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _plan(store: Store, sheet_id: int, planned_at: str, reason: str = "routine") -> Record:
    return store.create(
        "resurfacing_schedules",
        {"sheet_id": sheet_id, "planned_at": planned_at, "window_minutes": 30, "reason": reason},
    )


def test_resurfacing_complete_closes_plan_log_and_sheet(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    plan = _plan(store, int(sheet["id"]), "2027-01-10T06:00:00Z")
    ctx = ctx_factory("operator")
    # 61 minutes early is refused; exactly 60 is the allowance.
    with pytest.raises(ValidationError, match="over 60 minutes before"):
        resurfacing_ops.complete(
            ctx,
            {
                "id": str(plan["id"]),
                "completed_at": "2027-01-10T04:59:00Z",
                "thickness_before_mm": "38",
                "thickness_after_mm": "35",
                "water_litres": "420",
            },
        )
    done = resurfacing_ops.complete(
        ctx,
        {
            "id": str(plan["id"]),
            "completed_at": "2027-01-10T05:00:00Z",
            "thickness_before_mm": "38",
            "thickness_after_mm": "35",
            "water_litres": "420",
            "blade_changed": "true",
        },
    )
    assert done["status"] == "completed"
    assert done["window_end"] == "2027-01-10T06:30:00Z"
    assert done["log"]["operator"] == "operator-one"
    assert done["log_id"] == done["log"]["id"]
    updated_sheet = store.get("ice_sheets", int(sheet["id"]))
    assert updated_sheet["current_thickness_mm"] == 35
    assert updated_sheet["last_resurfaced_at"] == "2027-01-10T05:00:00Z"
    # A completed plan cannot be completed again.
    with pytest.raises(ConflictError, match="is completed"):
        resurfacing_ops.complete(
            ctx,
            {
                "id": str(plan["id"]),
                "completed_at": "2027-01-10T06:10:00Z",
                "thickness_before_mm": "35",
                "thickness_after_mm": "34",
                "water_litres": "400",
            },
        )


def test_resurfacing_due_overdue_sweep_and_summary(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    sid = int(sheet["id"])
    early = _plan(store, sid, "2027-01-10T06:00:00Z")
    late = _plan(store, sid, "2027-01-10T20:00:00Z", "post_game")
    done_plan = _plan(store, sid, "2027-01-11T06:00:00Z")
    ctx = ctx_factory("operator")
    resurfacing_ops.complete(
        ctx,
        {
            "id": str(done_plan["id"]),
            "completed_at": "2027-01-11T06:05:00Z",
            "thickness_before_mm": "37",
            "thickness_after_mm": "35",
            "water_litres": "410",
        },
    )
    due = resurfacing_ops.due(ctx, {"at": "2027-01-10T00:00:00Z", "within_hours": "12"})
    assert [row["id"] for row in due] == [early["id"]]
    assert due[0]["window_end"] == "2027-01-10T06:30:00Z"
    with pytest.raises(ValidationError, match="must not be negative"):
        resurfacing_ops.due(ctx, {"at": "2027-01-10T00:00:00Z", "within_hours": "-1"})
    # At exactly the window end the plan is not yet overdue.
    assert resurfacing_ops.overdue(ctx, {"at": "2027-01-10T06:30:00Z"}) == []
    overdue = resurfacing_ops.overdue(ctx, {"at": "2027-01-10T06:31:00Z"})
    assert [row["id"] for row in overdue] == [early["id"]]
    swept = resurfacing_ops.sweep_missed(ctx, {"at": "2027-01-10T21:00:00Z"})
    assert swept["missed_ids"] == [early["id"], late["id"]]
    assert swept["missed"] == 2
    assert store.get("resurfacing_schedules", int(late["id"]))["status"] == "missed"
    summary = resurfacing_ops.summary(
        ctx, {"from": "2027-01-10T00:00:00Z", "to": "2027-01-12T00:00:00Z"}
    )
    assert summary["plans"] == 3
    assert summary["by_status"] == {"completed": 1, "missed": 2}
    assert summary["by_reason"] == {"routine": 2, "post_game": 1}
    assert summary["completion_rate"] == round(1 / 3, 4)
    empty = resurfacing_ops.summary(
        ctx, {"from": "2027-03-01T00:00:00Z", "to": "2027-03-02T00:00:00Z"}
    )
    assert empty["completion_rate"] is None
    require_permission(ctx_factory("viewer").actor, "resurfacing due")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "resurfacing complete")
